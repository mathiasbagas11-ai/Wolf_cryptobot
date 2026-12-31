"""Offline backtest for the simplified multi-TF SMA100 pullback + funding squeeze rule.

Compares two variants side-by-side on identical Binance Vision 5m UM candles and
historical funding rates — **offline only**, zero effect on the live bot or v2:

* **Variant A (``SMA100_ONLY``):** fresh transition into ``5m<SMA100, 10m<SMA100,
  15m>SMA100, 1h>SMA100`` (``↓ ↓ ↑ ↑``), entering LONG on the next 5m open.
* **Variant B (``SMA100_CROWDED_SHORT``):** identical trigger **plus** the latest
  settled funding rate strictly at or before the signal bar is
  ``<= funding_max`` (default ``-0.0005``, i.e. ``-0.05%``).

Strictly causal rules:
* Higher-timeframe ``10m``, ``15m``, and ``1h`` closes are rolled from **closed**
  ``5m`` bars only — a bucket updates its rolling ``SMA100`` only once the final
  ``5m`` bar of that bucket has closed.
* Entry fills at the **next** ``5m`` bar's ``open`` (never the signal bar close).
* Intrabar stop/target ties resolve **stop-first** (conservative).
* Every trade pays ``cost_bps`` round-trip (default ``20 bps``), expressed in R
  against the trade's own ``stop_pct``.

Usage::

    python3 -m wolf.squeezetest --months 6 --cache-dir data/binance_cache
"""

from __future__ import annotations

import argparse
import bisect
import math
import statistics
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from wolf.exchange.binance_archive import BinanceArchiveClient, DEFAULT_UM_SYMBOLS
from wolf.models import Candle

BAR_5M_MS = 5 * 60 * 1000
BAR_10M_MS = 10 * 60 * 1000
BAR_15M_MS = 15 * 60 * 1000
BAR_1H_MS = 60 * 60 * 1000
DEFAULT_SMA_PERIOD = 100
DEFAULT_STOP_PCT = 2.0
DEFAULT_TARGET_R = 2.0
DEFAULT_MAX_HOLD_BARS = 288  # 24h of 5m bars
DEFAULT_COST_BPS = 20.0
DEFAULT_FUNDING_MAX = -0.0005  # -0.05% per settlement (decimal)


@dataclass(frozen=True)
class TradeResult:
    symbol: str
    variant: str
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    exit_reason: str  # "STOP" | "TARGET" | "TIME" | "FUNDING_FLIP"
    gross_r: float
    cost_r: float
    net_r: float
    hold_bars: int
    mfe_pct: float
    mae_pct: float
    funding_at_entry: Optional[float]


@dataclass(frozen=True)
class VariantSummary:
    variant: str
    trades: int
    wins: int
    win_rate: float
    gross_mean_r: float
    net_mean_r: float
    total_net_r: float
    max_dd_r: float
    h1_net_mean_r: Optional[float]
    h2_net_mean_r: Optional[float]
    avg_hold_min: float
    median_mfe_pct: float
    median_mae_pct: float


class _RollingSMA:
    """Fixed-length rolling simple moving average with O(1) push."""

    def __init__(self, period: int = DEFAULT_SMA_PERIOD) -> None:
        self.period = int(period)
        self._buf: deque[float] = deque()
        self._sum = 0.0

    def push(self, value: float) -> Optional[float]:
        if not math.isfinite(value) or value <= 0:
            return self.value
        self._buf.append(value)
        self._sum += value
        if len(self._buf) > self.period:
            self._sum -= self._buf.popleft()
        return self.value

    @property
    def value(self) -> Optional[float]:
        if len(self._buf) < self.period:
            return None
        return self._sum / self.period


class _CausalMultiTFSMA:
    """Tracks closed-bar ``SMA`` across ``5m``, ``10m``, ``15m``, and ``1h``."""

    def __init__(self, period: int = DEFAULT_SMA_PERIOD) -> None:
        self._sma_5m = _RollingSMA(period)
        self._sma_10m = _RollingSMA(period)
        self._sma_15m = _RollingSMA(period)
        self._sma_1h = _RollingSMA(period)

        self._cur_bucket: dict[str, int] = {}
        self._cur_close: dict[str, float] = {}

    def _update_htf(self, key: str, sma: _RollingSMA, ts_ms: int, bucket_ms: int, close: float) -> None:
        bucket = ts_ms // bucket_ms
        prev_bucket = self._cur_bucket.get(key)
        if prev_bucket is not None and bucket > prev_bucket:
            sma.push(self._cur_close[key])
        self._cur_bucket[key] = bucket
        self._cur_close[key] = close

    def step(self, candle: Candle) -> Optional[tuple[bool, bool, bool, bool]]:
        """Consume one closed ``5m`` candle and return ``(above_5m, 10m, 15m, 1h)``.

        Returns ``None`` until all four timeframes have accumulated ``period``
        strictly closed bars.
        """
        c = candle.close
        if not math.isfinite(c) or c <= 0:
            return None
        ts = candle.time
        self._sma_5m.push(c)
        self._update_htf("10m", self._sma_10m, ts, BAR_10M_MS, c)
        self._update_htf("15m", self._sma_15m, ts, BAR_15M_MS, c)
        self._update_htf("1h", self._sma_1h, ts, BAR_1H_MS, c)

        s5 = self._sma_5m.value
        s10 = self._sma_10m.value
        s15 = self._sma_15m.value
        s1h = self._sma_1h.value
        if any(v is None for v in (s5, s10, s15, s1h)):
            return None
        return (c > s5, c > s10, c > s15, c > s1h)  # type: ignore[operator]


def _latest_funding(
    funding_ts: Sequence[int],
    funding_rates: Sequence[float],
    as_of_ms: int,
) -> Optional[float]:
    """Return latest settled funding rate with timestamp ``<= as_of_ms``."""
    if not funding_ts:
        return None
    idx = bisect.bisect_right(funding_ts, as_of_ms) - 1
    if idx < 0:
        return None
    return funding_rates[idx]


def is_pullback_up(state: Optional[tuple[bool, bool, bool, bool]]) -> bool:
    """True for ``↓ ↓ ↑ ↑`` (below 5m & 10m SMA100, above 15m & 1h SMA100)."""
    return state == (False, False, True, True)


def simulate_symbol(
    symbol: str,
    candles_5m: Sequence[Candle],
    funding: Sequence[tuple[int, float]] = (),
    *,
    variant: str = "SMA100_ONLY",
    require_crowded_short: bool = False,
    funding_max: float = DEFAULT_FUNDING_MAX,
    sma_period: int = DEFAULT_SMA_PERIOD,
    stop_pct: float = DEFAULT_STOP_PCT,
    target_r: float = DEFAULT_TARGET_R,
    max_hold_bars: int = DEFAULT_MAX_HOLD_BARS,
    cost_bps: float = DEFAULT_COST_BPS,
    exit_on_funding_flip: bool = False,
) -> list[TradeResult]:
    """Run one causal single-position-at-a-time simulation on ``symbol``."""
    if stop_pct <= 0 or target_r <= 0 or max_hold_bars <= 0:
        raise ValueError("stop_pct, target_r, and max_hold_bars must be positive")
    n = len(candles_5m)
    if n < sma_period + 2:
        return []

    sorted_funding = sorted(funding, key=lambda pair: pair[0])
    f_ts = [p[0] for p in sorted_funding]
    f_rates = [p[1] for p in sorted_funding]

    mtf = _CausalMultiTFSMA(period=sma_period)
    cost_r = (cost_bps / 100.0) / stop_pct
    trades: list[TradeResult] = []
    prev_match = False
    busy_until = -1

    for i in range(n - 1):
        bar = candles_5m[i]
        state = mtf.step(bar)
        match = is_pullback_up(state)
        fresh = match and not prev_match
        prev_match = match

        if i < busy_until or not fresh:
            continue

        fund_now = _latest_funding(f_ts, f_rates, bar.time + BAR_5M_MS)
        if require_crowded_short:
            if fund_now is None or fund_now > funding_max:
                continue

        entry_idx = i + 1
        entry_bar = candles_5m[entry_idx]
        entry_price = entry_bar.open
        if entry_price <= 0 or not math.isfinite(entry_price):
            continue

        stop_price = entry_price * (1.0 - stop_pct / 100.0)
        target_price = entry_price * (1.0 + (stop_pct * target_r) / 100.0)
        risk_abs = entry_price - stop_price
        if risk_abs <= 0:
            continue

        last_idx = min(n - 1, entry_idx + max_hold_bars - 1)
        exit_idx = last_idx
        exit_price = candles_5m[last_idx].close
        exit_reason = "TIME"
        mfe_pct = 0.0
        mae_pct = 0.0

        for j in range(entry_idx, last_idx + 1):
            b = candles_5m[j]
            hi_pct = (b.high - entry_price) / entry_price * 100.0
            lo_pct = (b.low - entry_price) / entry_price * 100.0
            if hi_pct > mfe_pct:
                mfe_pct = hi_pct
            if lo_pct < mae_pct:
                mae_pct = lo_pct

            # Conservative tie-breaking: stop checked before target on same bar.
            if b.low <= stop_price:
                exit_idx = j
                exit_price = stop_price
                exit_reason = "STOP"
                break
            if b.high >= target_price:
                exit_idx = j
                exit_price = target_price
                exit_reason = "TARGET"
                break
            if exit_on_funding_flip and j + 1 <= last_idx:
                fj = _latest_funding(f_ts, f_rates, b.time + BAR_5M_MS)
                if fj is not None and fj >= 0.0:
                    exit_idx = j + 1
                    exit_price = candles_5m[j + 1].open
                    exit_reason = "FUNDING_FLIP"
                    break

        gross_r = (exit_price - entry_price) / risk_abs
        net_r = gross_r - cost_r
        hold_bars = (exit_idx - entry_idx) + 1
        busy_until = exit_idx

        trades.append(
            TradeResult(
                symbol=symbol,
                variant=variant,
                entry_time=entry_bar.time,
                exit_time=candles_5m[exit_idx].time,
                entry_price=entry_price,
                exit_price=exit_price,
                exit_reason=exit_reason,
                gross_r=gross_r,
                cost_r=cost_r,
                net_r=net_r,
                hold_bars=hold_bars,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
                funding_at_entry=fund_now,
            )
        )

    return trades


def summarize(variant: str, trades: Sequence[TradeResult]) -> VariantSummary:
    if not trades:
        return VariantSummary(
            variant=variant,
            trades=0,
            wins=0,
            win_rate=0.0,
            gross_mean_r=0.0,
            net_mean_r=0.0,
            total_net_r=0.0,
            max_dd_r=0.0,
            h1_net_mean_r=None,
            h2_net_mean_r=None,
            avg_hold_min=0.0,
            median_mfe_pct=0.0,
            median_mae_pct=0.0,
        )

    ordered = sorted(trades, key=lambda t: (t.entry_time, t.symbol))
    n = len(ordered)
    wins = sum(1 for t in ordered if t.net_r > 0)
    gross_mean = sum(t.gross_r for t in ordered) / n
    net_mean = sum(t.net_r for t in ordered) / n
    total_net = sum(t.net_r for t in ordered)

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in ordered:
        equity += t.net_r
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

    mid = n // 2
    h1 = sum(t.net_r for t in ordered[:mid]) / mid if mid > 0 else None
    h2 = sum(t.net_r for t in ordered[mid:]) / (n - mid) if (n - mid) > 0 else None

    return VariantSummary(
        variant=variant,
        trades=n,
        wins=wins,
        win_rate=(wins / n) * 100.0,
        gross_mean_r=gross_mean,
        net_mean_r=net_mean,
        total_net_r=total_net,
        max_dd_r=max_dd,
        h1_net_mean_r=h1,
        h2_net_mean_r=h2,
        avg_hold_min=(sum(t.hold_bars for t in ordered) / n) * 5.0,
        median_mfe_pct=statistics.median(t.mfe_pct for t in ordered),
        median_mae_pct=statistics.median(t.mae_pct for t in ordered),
    )


def render_report(
    summaries: Sequence[VariantSummary],
    *,
    months: int,
    symbols: Sequence[str],
    stop_pct: float,
    target_r: float,
    cost_bps: float,
    funding_max: float,
) -> str:
    lines = [
        f"SQUEEZE-TEST | SMA100 (5m↓ 10m↓ 15m↑ 1h↑) | {len(symbols)} coins x {months}m",
        f"rules    stop={stop_pct:.2f}% target={target_r:.2f}R cost={cost_bps:.0f}bps "
        f"funding_max={funding_max * 100:.3f}%",
        "-" * 78,
        f"{'variant':<22} {'n':>5} {'wr%':>6} {'grossR':>8} {'netR':>8} {'sumR':>8} {'ddR':>7} {'H1':>7} {'H2':>7}",
    ]
    for s in summaries:
        h1 = f"{s.h1_net_mean_r:+.3f}" if s.h1_net_mean_r is not None else "  n/a"
        h2 = f"{s.h2_net_mean_r:+.3f}" if s.h2_net_mean_r is not None else "  n/a"
        lines.append(
            f"{s.variant:<22} {s.trades:>5} {s.win_rate:>5.1f}% "
            f"{s.gross_mean_r:>+8.3f} {s.net_mean_r:>+8.3f} {s.total_net_r:>+8.1f} "
            f"{s.max_dd_r:>7.1f} {h1:>7} {h2:>7}"
        )
    lines.append("-" * 78)
    for s in summaries:
        if s.trades:
            lines.append(
                f"{s.variant:<22} hold={s.avg_hold_min:.0f}m  "
                f"median MFE=+{s.median_mfe_pct:.2f}%  MAE={s.median_mae_pct:.2f}%"
            )
    return "\n".join(lines)


def run_backtest(
    dataset: dict[str, tuple[Sequence[Candle], Sequence[tuple[int, float]]]],
    *,
    stop_pct: float = DEFAULT_STOP_PCT,
    target_r: float = DEFAULT_TARGET_R,
    max_hold_bars: int = DEFAULT_MAX_HOLD_BARS,
    cost_bps: float = DEFAULT_COST_BPS,
    funding_max: float = DEFAULT_FUNDING_MAX,
    exit_on_funding_flip: bool = False,
) -> list[VariantSummary]:
    trades_a: list[TradeResult] = []
    trades_b: list[TradeResult] = []
    for sym, (candles, funding) in sorted(dataset.items()):
        trades_a.extend(
            simulate_symbol(
                sym,
                candles,
                funding,
                variant="SMA100_ONLY",
                require_crowded_short=False,
                stop_pct=stop_pct,
                target_r=target_r,
                max_hold_bars=max_hold_bars,
                cost_bps=cost_bps,
                exit_on_funding_flip=False,
            )
        )
        trades_b.extend(
            simulate_symbol(
                sym,
                candles,
                funding,
                variant="SMA100_CROWDED_SHORT",
                require_crowded_short=True,
                funding_max=funding_max,
                stop_pct=stop_pct,
                target_r=target_r,
                max_hold_bars=max_hold_bars,
                cost_bps=cost_bps,
                exit_on_funding_flip=exit_on_funding_flip,
            )
        )
    return [
        summarize("SMA100_ONLY", trades_a),
        summarize("SMA100_CROWDED_SHORT", trades_b),
    ]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline backtest: multi-TF SMA100 pullback (↓↓↑↑) vs + negative funding."
    )
    parser.add_argument(
        "--symbols",
        default=",".join(DEFAULT_UM_SYMBOLS),
        help="Comma-separated UM symbols (default: DEFAULT_UM_SYMBOLS).",
    )
    parser.add_argument("--months", type=int, default=6, help="Completed UTC months to load.")
    parser.add_argument(
        "--cache-dir",
        default="data/binance_cache",
        help="Disk cache directory for Binance Vision CSV archives.",
    )
    parser.add_argument("--stop-pct", type=float, default=DEFAULT_STOP_PCT)
    parser.add_argument("--target-r", type=float, default=DEFAULT_TARGET_R)
    parser.add_argument("--max-hold-hours", type=float, default=24.0)
    parser.add_argument("--cost-bps", type=float, default=DEFAULT_COST_BPS)
    parser.add_argument(
        "--funding-max-pct",
        type=float,
        default=DEFAULT_FUNDING_MAX * 100.0,
        help="Max settled funding rate in percent (default -0.05 = -0.05%%).",
    )
    parser.add_argument(
        "--exit-on-funding-flip",
        action="store_true",
        help="For Variant B, exit next bar open when settled funding returns >= 0.",
    )
    args = parser.parse_args(argv)

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    max_hold_bars = max(1, int(round(args.max_hold_hours * 12)))
    funding_max = args.funding_max_pct / 100.0

    client = BinanceArchiveClient(cache_dir=Path(args.cache_dir))
    dataset: dict[str, tuple[Sequence[Candle], Sequence[tuple[int, float]]]] = {}
    for sym in symbols:
        candles, c_blk = client.fetch_klines(sym, "5m", months=args.months, market="um")
        if c_blk:
            print(f"[warn] blocked/rate-limited fetching klines for {sym}")
            break
        funding, f_blk = client.fetch_funding(sym, months=args.months)
        if f_blk:
            print(f"[warn] blocked/rate-limited fetching funding for {sym}")
            break
        if candles:
            dataset[sym] = (candles, funding)
            print(f"loaded {sym}: {len(candles)} 5m bars, {len(funding)} funding rows")

    summaries = run_backtest(
        dataset,
        stop_pct=args.stop_pct,
        target_r=args.target_r,
        max_hold_bars=max_hold_bars,
        cost_bps=args.cost_bps,
        funding_max=funding_max,
        exit_on_funding_flip=args.exit_on_funding_flip,
    )
    print()
    print(
        render_report(
            summaries,
            months=args.months,
            symbols=list(dataset.keys()),
            stop_pct=args.stop_pct,
            target_r=args.target_r,
            cost_bps=args.cost_bps,
            funding_max=funding_max,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
