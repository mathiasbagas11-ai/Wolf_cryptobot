"""Offline backtest for cross-sectional beta-neutral funding carry (``/carrytest``).

Tests Engine 1 from the ``@ludoonchart`` autonomous trading desk guide using
key-less public OKX USDT-SWAP APIs (funding history + daily perp candles on the
same venue, avoiding US geo-blocks on Binance/Bybit), with zero LLM tokens and
zero effect on the live bot or v2:

* **Universe:** top 20 most liquid OKX ``*-USDT-SWAP`` perpetuals by 24h USD
  notional volume (always including ``BTC-USDT-SWAP`` for beta & crash dial).
* **Signal (strictly causal, ranked daily at 00:00 UTC):**
  ``funding_i = 0.5 * last_settlement + 0.5 * mean(last 6 settlements)``
  strictly before the day opens; ``annual_i = funding_i * 3 * 365``.
* **Book:** short top 5 ``annual_i`` (longs overpay), long bottom 5 ``annual_i``
  (shorts overpay). Weights ``~ 1 / vol_i`` (20d rolling realized vol), scaled
  for BTC beta neutrality (``sum(w_i * beta_i) ~ 0``), capped at 15% gross per
  coin (``TRADER.md`` limit), unit gross ``<= 1.0``.
* **Cost filter:** hold flat on days when expected 7-day portfolio carry does
  not clear ``2 * round_trip_cost`` (default 20bps round-trip = 10bps/side,
  charged on exact daily weight turnover).
* **Crash dial (strictly causal):** halve gross exposure (``0.5x``) whenever
  trailing 10d BTC volatility or trailing 3d market funding swing is in the top
  5% of its own expanding past history.
* **PROVE & BREAK stress suite:**
  1. Separate **funding PnL** vs **price PnL** vs **fees** (fails if funding
     does not drive >= 50% of gross profit).
  2. **2x costs** stress (40bps round-trip) — must stay net positive.
  3. **Drop top 3 coins** (by net contribution) — must stay net positive.
  4. **Worst months / worst 30d window** + first-half vs second-half split.
  5. **Random-book permutation baseline** (500 draws, permuting coin labels
     across the exact daily price/funding matrix so cross-coin correlations,
     volatility clustering, and turnover are preserved).
  6. **Kill Board** death conditions printed from the backtest numbers.

Offline research tool only — never touches signals, detectors, gates, or v2.
"""

from __future__ import annotations

import logging
import math
import random
import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

import requests

log = logging.getLogger("wolf.carrytest")

# Pre-registered constants (fixed before any live read).
TOP_N = 20
DAYS = 180
DAY_MS = 86_400_000
WARMUP_DAYS = 20
LEG_SIZE = 5
HOLD_DAYS = 7
MAX_COIN_WEIGHT = 0.15

FEE_BPS = 20.0          # 10bps taker per side (20bps round trip)
STRESS_FEE_BPS = 40.0   # 2x cost stress (fees + slippage)

DRAWS = 500
SEED = 42
PASS_LINE = 97.5
MIN_COINS = 12
MIN_ACTIVE_DAYS = 45
MIN_FUNDING_SHARE = 0.50

BTC_INST = "BTC-USDT-SWAP"

_OKX_TICKERS_URL = "https://www.okx.com/api/v5/market/tickers"
_OKX_FUNDING_URL = "https://www.okx.com/api/v5/public/funding-rate-history"
_OKX_HIST_CANDLES_URL = "https://www.okx.com/api/v5/market/history-candles"
_OKX_CANDLES_URL = "https://www.okx.com/api/v5/market/candles"
_HEADERS = {"User-Agent": "wolf/1.0"}

_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_TTL_S = 6 * 3600


# ── pure helpers ────────────────────────────────────────────────────────────

def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return default if math.isnan(out) or math.isinf(out) else out
    except (TypeError, ValueError):
        return default


def _dedupe_sort(rows: list[tuple[int, float]]) -> list[tuple[int, float]]:
    by_ts: dict[int, float] = {}
    for ts, val in rows:
        by_ts[int(ts)] = float(val)
    return sorted(by_ts.items(), key=lambda pair: pair[0])


def _pctile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(q * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def _fmt_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


def _fmt_month(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m")


def _coin_short(inst_id: str) -> str:
    return inst_id.replace("-USDT-SWAP", "")


def _rolling_vol_and_beta(
    coin_rets: Sequence[float],
    btc_rets: Sequence[float],
) -> tuple[float, float]:
    """Return ``(daily_vol, beta_to_btc)`` over aligned trailing daily returns."""
    n = min(len(coin_rets), len(btc_rets))
    if n < 5:
        return 0.0, 1.0
    xs = btc_rets[-n:]
    ys = coin_rets[-n:]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    var_x = sum((x - mean_x) ** 2 for x in xs) / max(n - 1, 1)
    var_y = sum((y - mean_y) ** 2 for y in ys) / max(n - 1, 1)
    cov_xy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / max(n - 1, 1)
    vol = math.sqrt(max(var_y, 0.0))
    beta = (cov_xy / var_x) if var_x > 1e-12 else 1.0
    beta = max(-2.0, min(3.0, beta))
    return vol, beta


def _build_beta_neutral_weights(
    short_coins: Sequence[str],
    long_coins: Sequence[str],
    vols: dict[str, float],
    betas: dict[str, float],
    max_weight: float = MAX_COIN_WEIGHT,
) -> dict[str, float]:
    """Build inverse-vol, BTC beta-neutral weights with per-coin gross cap."""
    if not short_coins or not long_coins:
        return {}

    def _inv_vol_leg(coins: Sequence[str]) -> dict[str, float]:
        raw = {c: 1.0 / max(vols.get(c, 0.02), 0.005) for c in coins}
        total = sum(raw.values())
        if total <= 0:
            return {}
        return {c: v / total for c, v in raw.items()}

    long_unit = _inv_vol_leg(long_coins)   # sums to +1.0
    short_unit = _inv_vol_leg(short_coins)  # sums to +1.0

    beta_l = sum(w * betas.get(c, 1.0) for c, w in long_unit.items())
    beta_s = sum(w * betas.get(c, 1.0) for c, w in short_unit.items())

    # Choose long gross g_l and short gross g_s (g_l + g_s = 1.0) so that
    # g_l * beta_l - g_s * beta_s = 0  =>  g_l = beta_s / (beta_l + beta_s).
    if beta_l > 0.05 and beta_s > 0.05 and (beta_l + beta_s) > 0.1:
        g_l = beta_s / (beta_l + beta_s)
        g_l = max(0.30, min(0.70, g_l))
        g_s = 1.0 - g_l
    else:
        g_l = 0.5
        g_s = 0.5

    weights: dict[str, float] = {}
    for c, w in long_unit.items():
        weights[c] = min(w * g_l, max_weight)
    for c, w in short_unit.items():
        weights[c] = -min(w * g_s, max_weight)

    gross = sum(abs(w) for w in weights.values())
    if gross > 1.0 and gross > 0:
        scale = 1.0 / gross
        weights = {c: w * scale for c, w in weights.items()}
    return weights


# ── keyless OKX public fetchers ─────────────────────────────────────────────

def fetch_okx_universe(
    session: requests.Session,
    top_n: int = TOP_N,
    timeout: float = 10.0,
) -> tuple[list[str], bool]:
    """Return top ``top_n`` OKX ``*-USDT-SWAP`` instruments by 24h USD volume."""
    try:
        resp = session.get(
            _OKX_TICKERS_URL,
            params={"instType": "SWAP"},
            timeout=timeout,
            headers=_HEADERS,
        )
    except requests.RequestException as exc:
        log.warning("OKX SWAP tickers fetch failed: %s", exc)
        return [], False
    if resp.status_code in (403, 429, 451):
        return [], True
    if resp.status_code != 200:
        return [], False
    try:
        payload = resp.json()
    except ValueError:
        return [], False
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return [], False

    ranked: list[tuple[float, str]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        inst_id = str(item.get("instId") or "")
        if not inst_id.endswith("-USDT-SWAP"):
            continue
        last = _f(item.get("last"))
        vol_ccy = _f(item.get("volCcy24h"))
        notional = vol_ccy * last
        if notional <= 0:
            notional = _f(item.get("vol24h")) * last
        if notional > 0:
            ranked.append((notional, inst_id))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    picks = [inst for _, inst in ranked[:top_n]]
    if BTC_INST not in picks and any(inst == BTC_INST for _, inst in ranked):
        picks = [BTC_INST] + picks[: max(top_n - 1, 0)]
    return picks, False


def fetch_okx_candles(
    session: requests.Session,
    inst_id: str,
    start_ms: int,
    end_ms: int,
    timeout: float = 10.0,
) -> tuple[list[tuple[int, float]], bool]:
    """Fetch OKX 1Dutc perp close prices over ``[start_ms, end_ms]``."""
    rows: list[tuple[int, float]] = []
    blocked = False

    # First grab latest ~100 daily bars from /market/candles (includes latest closed days),
    # then page backwards with /market/history-candles if more history is needed.
    for url in (_OKX_CANDLES_URL, _OKX_HIST_CANDLES_URL):
        after: Optional[int] = int(end_ms) if url == _OKX_HIST_CANDLES_URL else None
        if url == _OKX_HIST_CANDLES_URL and rows:
            oldest_so_far = min(t for t, _ in rows)
            if oldest_so_far <= start_ms:
                break
            after = oldest_so_far
        pages = 0
        while pages < 6:
            pages += 1
            params: dict[str, Any] = {"instId": inst_id, "bar": "1Dutc", "limit": 100}
            if after is not None:
                params["after"] = after
            try:
                resp = session.get(url, params=params, timeout=timeout, headers=_HEADERS)
            except requests.RequestException as exc:
                log.debug("OKX candles error for %s: %s", inst_id, exc)
                break
            if resp.status_code in (403, 429, 451):
                blocked = True
                break
            if resp.status_code != 200:
                break
            try:
                payload = resp.json()
            except ValueError:
                break
            page = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(page, list) or not page:
                break
            oldest = after if after is not None else int(end_ms)
            for item in page:
                if not isinstance(item, list) or len(item) < 5:
                    continue
                # OKX candle: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
                ts = int(_f(item[0], -1))
                close = _f(item[4], 0.0)
                confirm = str(item[8]) if len(item) > 8 else "1"
                if ts < 0 or close <= 0 or confirm == "0":
                    continue
                rows.append((ts, close))
                if ts < oldest:
                    oldest = ts
            if url == _OKX_CANDLES_URL:
                break  # one page of recent candles is enough; history-candles pages older
            if len(page) < 100 or oldest <= start_ms or (after is not None and oldest >= after):
                break
            after = oldest
        if blocked:
            break

    clean = [(t, c) for t, c in _dedupe_sort(rows) if start_ms <= t <= end_ms]
    return clean, blocked


def fetch_okx_funding(
    session: requests.Session,
    inst_id: str,
    start_ms: int,
    end_ms: int,
    timeout: float = 10.0,
) -> tuple[list[tuple[int, float]], bool]:
    """Page OKX swap funding history backwards over ``[start_ms, end_ms]``."""
    rows: list[tuple[int, float]] = []
    after: Optional[int] = int(end_ms)
    blocked = False
    pages = 0
    while after is not None and after > start_ms and pages < 12:
        pages += 1
        params = {"instId": inst_id, "limit": 100, "after": after}
        try:
            resp = session.get(_OKX_FUNDING_URL, params=params, timeout=timeout, headers=_HEADERS)
        except requests.RequestException as exc:
            log.debug("OKX funding error for %s: %s", inst_id, exc)
            break
        if resp.status_code in (403, 429, 451):
            blocked = True
            break
        if resp.status_code != 200:
            break
        try:
            payload = resp.json()
        except ValueError:
            break
        page = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(page, list) or not page:
            break
        oldest = after
        for item in page:
            if not isinstance(item, dict):
                continue
            ts = int(_f(item.get("fundingTime"), -1))
            if ts < 0:
                continue
            rows.append((ts, _f(item.get("fundingRate"))))
            if ts < oldest:
                oldest = ts
        if len(page) < 100 or oldest <= start_ms or oldest >= after:
            break
        after = oldest
    clean = [(t, r) for t, r in _dedupe_sort(rows) if start_ms <= t <= end_ms]
    return clean, blocked


def fetch_all(
    top_n: int = TOP_N,
    days: int = DAYS,
    timeout: float = 10.0,
    sleep_s: float = 0.05,
    session: Optional[requests.Session] = None,
    use_cache: bool = True,
) -> dict:
    """Fetch top-``top_n`` OKX USDT-SWAP daily closes + funding history."""
    cache_key = (top_n, days)
    if use_cache and cache_key in _CACHE:
        ts_cached, cached = _CACHE[cache_key]
        if (time.time() - ts_cached) < _CACHE_TTL_S:
            return cached

    sess = session or requests.Session()
    now_ms = int(time.time() * 1000)
    end_ms = (now_ms // DAY_MS) * DAY_MS
    start_ms = end_ms - (days + WARMUP_DAYS + 5) * DAY_MS

    universe, blocked = fetch_okx_universe(sess, top_n=top_n, timeout=timeout)
    coins: dict[str, dict[str, list[tuple[int, float]]]] = {}
    rate_limited = blocked

    for inst_id in universe:
        candles, c_blk = fetch_okx_candles(sess, inst_id, start_ms, end_ms, timeout=timeout)
        if sleep_s > 0:
            time.sleep(sleep_s)
        if c_blk:
            rate_limited = True
            break
        funding, f_blk = fetch_okx_funding(sess, inst_id, start_ms, end_ms, timeout=timeout)
        if sleep_s > 0:
            time.sleep(sleep_s)
        if f_blk:
            rate_limited = True
            break
        if len(candles) >= WARMUP_DAYS + 10 and len(funding) >= 30:
            coins[inst_id] = {"candles": candles, "funding": funding}

    result = {
        "meta": {
            "venue": "okx",
            "universe_count": len(universe),
            "fetched_coins": len(coins),
            "rate_limited": rate_limited,
            "requested_days": days,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "coins": coins,
    }
    if use_cache and coins:
        _CACHE[cache_key] = (time.time(), result)
    return result


# ── core daily carry simulator ──────────────────────────────────────────────

def _prepare_panel(
    coins_data: dict[str, dict[str, list[tuple[int, float]]]],
    exclude_coins: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Align closes, daily returns, daily funding sums, and pre-open signals."""
    excluded = exclude_coins or set()
    active_coins = [c for c in sorted(coins_data.keys()) if c not in excluded]
    if BTC_INST not in coins_data:
        return {"error": f"missing {BTC_INST} benchmark"}

    btc_map = {t: px for t, px in coins_data[BTC_INST].get("candles") or [] if px > 0}
    days = sorted(btc_map.keys())
    if len(days) < WARMUP_DAYS + 10:
        return {"error": "insufficient BTC daily history"}

    # Build per-coin aligned close map, daily return map, daily funding sum,
    # and causal pre-open signal (0.5 * last_rate + 0.5 * mean(last 6)).
    closes: dict[str, dict[int, float]] = {}
    daily_rets: dict[str, list[Optional[float]]] = {}
    day_funding_sum: dict[str, list[float]] = {}
    pre_signal: dict[str, list[Optional[float]]] = {}

    day_index = {d: i for i, d in enumerate(days)}
    n_days = len(days)

    for inst in sorted(set(active_coins) | {BTC_INST}):
        c_rows = coins_data[inst].get("candles") or []
        c_map = {t: px for t, px in c_rows if px > 0}
        closes[inst] = c_map

        rets: list[Optional[float]] = [None] * n_days
        for i in range(1, n_days):
            p0 = c_map.get(days[i - 1])
            p1 = c_map.get(days[i])
            if p0 and p1 and p0 > 0:
                rets[i] = (p1 / p0) - 1.0
        daily_rets[inst] = rets

        f_rows = _dedupe_sort(list(coins_data[inst].get("funding") or []))
        f_sums = [0.0] * n_days
        sigs: list[Optional[float]] = [None] * n_days

        # Sweep funding rows in O(N + M) strictly causally.
        ptr = 0
        m = len(f_rows)
        for i, d_ts in enumerate(days):
            while ptr < m and f_rows[ptr][0] < d_ts:
                ptr += 1
            if ptr >= 3:
                last_r = f_rows[ptr - 1][1]
                prev6 = [r for _, r in f_rows[max(0, ptr - 6): ptr]]
                sigs[i] = 0.5 * last_r + 0.5 * (sum(prev6) / len(prev6))
            # Sum settlements occurring during [d_ts, next_day_ts)
            next_ts = days[i + 1] if i + 1 < n_days else d_ts + DAY_MS
            q = ptr
            acc = 0.0
            while q < m and f_rows[q][0] < next_ts:
                acc += f_rows[q][1]
                q += 1
            f_sums[i] = acc

        day_funding_sum[inst] = f_sums
        pre_signal[inst] = sigs

    # Trim leading days before any funding history exists across the basket.
    first_sig_idx = None
    for i in range(WARMUP_DAYS, n_days - 1):
        elig_sigs = sum(
            1 for c in active_coins
            if pre_signal[c][i] is not None
            and days[i] in closes[c]
            and days[i + 1] in closes[c]
        )
        if elig_sigs >= 2 * LEG_SIZE:
            first_sig_idx = i
            break

    if first_sig_idx is None:
        return {"error": "insufficient overlapping funding and price history"}

    # Precompute strictly causal rolling 20d vol/beta, 10d BTC vol, 3d market
    # funding swing, and crash dial ONCE per panel so 500 permutation draws
    # stay sub-second instead of recomputing rolling regressions each draw.
    btc_rets_all = daily_rets[BTC_INST]
    btc_vol_10d: list[Optional[float]] = [None] * n_days
    mkt_fund_mean: list[Optional[float]] = [None] * n_days
    mkt_fund_swing: list[Optional[float]] = [None] * n_days

    for i in range(1, n_days):
        window = [r for r in btc_rets_all[max(1, i - 9): i + 1] if r is not None]
        if len(window) >= 5:
            mean_w = sum(window) / len(window)
            var_w = sum((x - mean_w) ** 2 for x in window) / max(len(window) - 1, 1)
            btc_vol_10d[i] = math.sqrt(max(var_w, 0.0))
        sigs_today = [pre_signal[c][i] for c in active_coins if pre_signal[c][i] is not None]
        if sigs_today:
            mkt_fund_mean[i] = sum(sigs_today) / len(sigs_today)
            if i >= 3 and mkt_fund_mean[i - 3] is not None:
                mkt_fund_swing[i] = abs(mkt_fund_mean[i] - mkt_fund_mean[i - 3])

    vols_by_day: list[dict[str, float]] = [{} for _ in range(n_days)]
    betas_by_day: list[dict[str, float]] = [{} for _ in range(n_days)]
    dial_by_day: list[float] = [1.0] * n_days
    btc_vol_hist: list[float] = []
    swing_hist: list[float] = []

    for i in range(first_sig_idx, n_days - 1):
        d_ts = days[i]
        next_ts = days[i + 1]
        cur_btc_vol = btc_vol_10d[i]
        cur_swing = mkt_fund_swing[i]
        dial = 1.0
        if len(btc_vol_hist) >= 20 and cur_btc_vol is not None:
            if cur_btc_vol >= _pctile(sorted(btc_vol_hist), 0.95):
                dial = 0.5
        if len(swing_hist) >= 20 and cur_swing is not None:
            if cur_swing >= _pctile(sorted(swing_hist), 0.95):
                dial = 0.5
        dial_by_day[i] = dial
        if cur_btc_vol is not None:
            btc_vol_hist.append(cur_btc_vol)
        if cur_swing is not None:
            swing_hist.append(cur_swing)

        b_rets = [r for r in btc_rets_all[max(1, i - WARMUP_DAYS + 1): i + 1] if r is not None]
        if len(b_rets) < 10:
            continue
        v_day = vols_by_day[i]
        b_day = betas_by_day[i]
        for c in active_coins:
            if d_ts not in closes[c] or next_ts not in closes[c]:
                continue
            c_rets = [r for r in daily_rets[c][max(1, i - WARMUP_DAYS + 1): i + 1] if r is not None]
            if len(c_rets) < 10:
                continue
            vol, beta = _rolling_vol_and_beta(c_rets, b_rets)
            if vol > 0:
                v_day[c] = vol
                b_day[c] = beta

    return {
        "error": "",
        "days": days,
        "day_index": day_index,
        "first_idx": first_sig_idx,
        "coins": active_coins,
        "closes": closes,
        "daily_rets": daily_rets,
        "day_funding_sum": day_funding_sum,
        "pre_signal": pre_signal,
        "vols_by_day": vols_by_day,
        "betas_by_day": betas_by_day,
        "dial_by_day": dial_by_day,
    }


def simulate_carry(
    panel: dict[str, Any],
    *,
    fee_bps: float = FEE_BPS,
    leg_size: int = LEG_SIZE,
    hold_days: int = HOLD_DAYS,
    max_coin_weight: float = MAX_COIN_WEIGHT,
    coin_perm: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Run the daily beta-neutral carry engine over a prepared panel.

    When ``coin_perm`` is supplied (for the permutation baseline), coin ``c``
    is ranked using ``coin_perm[c]``'s funding signal while still trading and
    paying/receiving coin ``c``'s actual prices, funding, vol, and beta. This
    breaks the funding-to-coin mapping while keeping cross-coin correlations,
    volatility clustering, beta neutralization, crash dial, and turnover intact.
    """
    days: list[int] = panel["days"]
    first_idx: int = panel["first_idx"]
    coins: list[str] = panel["coins"]
    daily_rets = panel["daily_rets"]
    day_funding_sum = panel["day_funding_sum"]
    pre_signal = panel["pre_signal"]
    vols_by_day = panel["vols_by_day"]
    betas_by_day = panel["betas_by_day"]
    dial_by_day = panel["dial_by_day"]
    btc_rets_all = daily_rets[BTC_INST]

    n_days = len(days)
    prev_w: dict[str, float] = {}
    rt_cost = fee_bps / 10_000.0
    one_way_cost = rt_cost / 2.0

    daily_records: list[dict[str, Any]] = []
    coin_net_contrib: dict[str, float] = defaultdict(float)
    coin_fund_contrib: dict[str, float] = defaultdict(float)
    monthly_net: dict[str, float] = defaultdict(float)
    dial_triggers = 0

    for i in range(first_idx, n_days - 1):
        d_ts = days[i]
        dial = dial_by_day[i]
        if dial < 1.0:
            dial_triggers += 1

        vols = vols_by_day[i]
        betas = betas_by_day[i]
        scored: list[tuple[float, str]] = []
        for c in vols:
            sig_src = coin_perm.get(c, c) if coin_perm is not None else c
            sig_val = pre_signal[sig_src][i]
            if sig_val is None:
                continue
            scored.append((sig_val * 3.0 * 365.0, c))

        weights: dict[str, float] = {}
        if len(scored) >= 2 * leg_size:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            short_coins = [c for _, c in scored[:leg_size]]
            long_coins = [c for _, c in scored[-leg_size:]]
            cand_w = _build_beta_neutral_weights(
                short_coins, long_coins, vols, betas, max_weight=max_coin_weight
            )
            # Cost filter: expected funding carry over hold_days > 2 * round_trip_cost.
            exp_carry_hold = 0.0
            for c, w in cand_w.items():
                sig_src = coin_perm.get(c, c) if coin_perm is not None else c
                sig_val = pre_signal[sig_src][i] or 0.0
                exp_carry_hold += (-w) * sig_val * 3.0 * hold_days
            if exp_carry_hold > 2.0 * rt_cost:
                weights = {c: w * dial for c, w in cand_w.items()}

        # Score day i -> i+1 realized PnL decomposition.
        all_keys = set(prev_w.keys()) | set(weights.keys())
        fund_pnl = 0.0
        price_pnl = 0.0
        fee_cost = 0.0
        turnover = 0.0
        for c in all_keys:
            w = weights.get(c, 0.0)
            pw = prev_w.get(c, 0.0)
            dw = abs(w - pw)
            turnover += dw
            c_fee = dw * one_way_cost
            fee_cost += c_fee
            c_fund = 0.0
            c_price = 0.0
            if w != 0.0:
                c_fund = (-w) * day_funding_sum[c][i]
                ret_next = daily_rets[c][i + 1]
                c_price = w * (ret_next if ret_next is not None else 0.0)
                fund_pnl += c_fund
                price_pnl += c_price
            coin_net_contrib[c] += c_fund + c_price - c_fee
            coin_fund_contrib[c] += c_fund

        net_pnl = fund_pnl + price_pnl - fee_cost
        gross_pnl = fund_pnl + price_pnl
        btc_ret_next = btc_rets_all[i + 1] or 0.0
        monthly_net[_fmt_month(d_ts)] += net_pnl

        daily_records.append({
            "day_ms": d_ts,
            "gross": gross_pnl,
            "funding": fund_pnl,
            "price": price_pnl,
            "fee": fee_cost,
            "net": net_pnl,
            "turnover": turnover,
            "gross_exp": sum(abs(w) for w in weights.values()),
            "active": bool(weights),
            "btc_ret": btc_ret_next,
        })
        prev_w = weights

    return _summarise_sim(
        daily_records,
        coin_net_contrib=dict(coin_net_contrib),
        coin_fund_contrib=dict(coin_fund_contrib),
        monthly_net=dict(monthly_net),
        dial_triggers=dial_triggers,
    )


def _summarise_sim(
    records: list[dict[str, Any]],
    *,
    coin_net_contrib: dict[str, float],
    coin_fund_contrib: dict[str, float],
    monthly_net: dict[str, float],
    dial_triggers: int,
) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {
            "days": 0,
            "active_days": 0,
            "total_net_pct": 0.0,
            "total_gross_pct": 0.0,
            "funding_pnl_pct": 0.0,
            "price_pnl_pct": 0.0,
            "fee_cost_pct": 0.0,
            "funding_share": 0.0,
            "apr_pct": 0.0,
            "sharpe": 0.0,
            "max_dd_pct": 0.0,
            "realized_beta": 0.0,
            "avg_turnover": 0.0,
            "first_half_pct": 0.0,
            "second_half_pct": 0.0,
            "worst_30d_pct": 0.0,
            "worst_months": [],
            "top_coins": [],
            "dial_triggers": 0,
            "start_date": "",
            "end_date": "",
        }

    nets = [r["net"] for r in records]
    funds = [r["funding"] for r in records]
    prices = [r["price"] for r in records]
    fees = [r["fee"] for r in records]
    btc_rets = [r["btc_ret"] for r in records]
    active_days = sum(1 for r in records if r["active"])

    # Compounded equity & max drawdown
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in nets:
        eq *= max(1.0 + r, 0.01)
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    total_net = sum(nets)
    total_fund = sum(funds)
    total_price = sum(prices)
    total_fee = sum(fees)
    total_gross = total_fund + total_price
    funding_share = (total_fund / total_gross) if total_gross > 1e-9 else (1.0 if total_fund > 0 and total_gross <= 0 else 0.0)

    mean_d = statistics.fmean(nets)
    sd_d = statistics.stdev(nets) if n > 1 else 0.0
    sharpe = (mean_d / sd_d * math.sqrt(365.0)) if sd_d > 1e-12 else 0.0
    apr_pct = mean_d * 365.0 * 100.0

    _, realized_beta = _rolling_vol_and_beta(nets, btc_rets) if n >= 10 else (0.0, 0.0)

    mid = n // 2
    first_half = sum(nets[:mid]) * 100.0 if mid > 0 else 0.0
    second_half = sum(nets[mid:]) * 100.0 if mid < n else 0.0

    # Worst rolling 30-day cumulative net return
    win = min(30, n)
    worst_30d = min(sum(nets[j: j + win]) for j in range(0, n - win + 1)) * 100.0

    worst_months = sorted(
        [(m, v * 100.0) for m, v in monthly_net.items()],
        key=lambda pair: pair[1],
    )[:3]

    top_coins = sorted(
        [(_coin_short(c), v * 100.0, coin_fund_contrib.get(c, 0.0) * 100.0, c)
         for c, v in coin_net_contrib.items()],
        key=lambda row: row[1],
        reverse=True,
    )

    return {
        "days": n,
        "active_days": active_days,
        "total_net_pct": total_net * 100.0,
        "total_gross_pct": total_gross * 100.0,
        "funding_pnl_pct": total_fund * 100.0,
        "price_pnl_pct": total_price * 100.0,
        "fee_cost_pct": total_fee * 100.0,
        "funding_share": funding_share,
        "apr_pct": apr_pct,
        "sharpe": sharpe,
        "max_dd_pct": max_dd * 100.0,
        "realized_beta": realized_beta,
        "avg_turnover": statistics.fmean([r["turnover"] for r in records]),
        "first_half_pct": first_half,
        "second_half_pct": second_half,
        "worst_30d_pct": worst_30d,
        "worst_months": worst_months,
        "top_coins": top_coins,
        "dial_triggers": dial_triggers,
        "start_date": _fmt_date(records[0]["day_ms"]),
        "end_date": _fmt_date(records[-1]["day_ms"]),
        "_daily_nets": list(nets),
    }


def evaluate(
    data: dict,
    *,
    fee_bps: float = FEE_BPS,
    stress_fee_bps: float = STRESS_FEE_BPS,
    draws: int = DRAWS,
    seed: int = SEED,
    n_trials: Optional[int] = None,
) -> dict:
    """Evaluate Engine 1 + all 4 BREAK stress tests + permutation null + DSR."""
    from wolf.hypotheses import strategy_trial_count
    from wolf.stats import deflated_sharpe

    coins_data = data.get("coins") or {}
    meta = dict(data.get("meta") or {})
    panel = _prepare_panel(coins_data)
    if panel.get("error"):
        return {"meta": meta, "fee_bps": fee_bps, "stress_fee_bps": stress_fee_bps, "error": panel["error"]}

    main = simulate_carry(panel, fee_bps=fee_bps)
    daily_nets = main.pop("_daily_nets", [])
    stress_2x = simulate_carry(panel, fee_bps=stress_fee_bps)
    stress_2x.pop("_daily_nets", None)

    # Stress 2: drop top 3 contributing coins (never drop BTC benchmark from data,
    # only exclude them from the tradable basket if BTC is among top 3).
    top3_insts = {row[3] for row in main["top_coins"][:3]}
    top3_names = [row[0] for row in main["top_coins"][:3]]
    panel_drop3 = _prepare_panel(coins_data, exclude_coins=top3_insts)
    if not panel_drop3.get("error"):
        drop_top3 = simulate_carry(panel_drop3, fee_bps=fee_bps)
        drop_top3.pop("_daily_nets", None)
    else:
        drop_top3 = {"total_net_pct": 0.0, "funding_pnl_pct": 0.0, "error": panel_drop3["error"]}

    # Calibrated random-book baseline: permute coin labels across the exact daily
    # panel so cross-coin return correlations, vol clustering, and turnover match.
    rng = random.Random(seed)
    basket = list(panel["coins"])
    base_nets: list[float] = []
    if len(basket) >= 2 * LEG_SIZE and draws > 0:
        for _ in range(draws):
            shuffled = list(basket)
            rng.shuffle(shuffled)
            perm = dict(zip(basket, shuffled))
            sim_b = simulate_carry(panel, fee_bps=fee_bps, coin_perm=perm)
            base_nets.append(sim_b["total_net_pct"])
    base_sorted = sorted(base_nets)
    base_med = statistics.median(base_sorted) if base_sorted else 0.0
    base_p975 = _pctile(base_sorted, 0.975) if base_sorted else 0.0
    beats_pct = (
        sum(1 for b in base_nets if main["total_net_pct"] > b) / len(base_nets) * 100.0
        if base_nets else 0.0
    )

    trials = int(n_trials) if n_trials is not None else strategy_trial_count()
    dsr_report = deflated_sharpe(daily_nets, n_trials=max(1, trials), periods_per_year=365.0)

    # Pre-registered verdict & failure reasons
    fail_reasons: list[str] = []
    n_coins = len(panel["coins"])
    if n_coins < MIN_COINS or main["active_days"] < MIN_ACTIVE_DAYS:
        verdict = "INCONCLUSIVE"
        if n_coins < MIN_COINS:
            fail_reasons.append(f"coins {n_coins} < {MIN_COINS}")
        if main["active_days"] < MIN_ACTIVE_DAYS:
            fail_reasons.append(f"active_days {main['active_days']} < {MIN_ACTIVE_DAYS}")
    else:
        if main["total_net_pct"] <= 0:
            fail_reasons.append(f"net {main['total_net_pct']:+.2f}% <= 0")
        if main["funding_pnl_pct"] <= 0 or main["funding_share"] < MIN_FUNDING_SHARE:
            fail_reasons.append(
                f"funding share {main['funding_share'] * 100:.0f}% < 50% (price-driven)"
            )
        if stress_2x["total_net_pct"] <= 0:
            fail_reasons.append(f"2x cost ({stress_fee_bps:.0f}bps) {stress_2x['total_net_pct']:+.2f}% <= 0")
        if drop_top3.get("total_net_pct", 0.0) <= 0:
            fail_reasons.append(f"drop top-3 {drop_top3.get('total_net_pct', 0.0):+.2f}% <= 0")
        if main["first_half_pct"] <= 0 or main["second_half_pct"] <= 0:
            fail_reasons.append(
                f"halves split ({main['first_half_pct']:+.2f}% / {main['second_half_pct']:+.2f}%)"
            )
        if beats_pct < PASS_LINE:
            fail_reasons.append(f"beats {beats_pct:.1f}% < {PASS_LINE:.1f}%")
        verdict = "ALIVE" if not fail_reasons else "DEAD"

    # Kill Board thresholds anchored to backtest numbers (PDF Part 8)
    kill_dd_pct = round(max(main["max_dd_pct"] * 1.5, 5.0), 1)
    kill_board = {
        "min_funding_share_30d_pct": 40,
        "max_abs_beta_3d": 0.20,
        "max_dd_pct": kill_dd_pct,
        "spread_below_cost_days": 14,
    }

    return {
        "meta": meta,
        "fee_bps": fee_bps,
        "stress_fee_bps": stress_fee_bps,
        "pass_line": PASS_LINE,
        "draws": draws,
        "coins_tested": n_coins,
        "verdict": verdict,
        "fail_reasons": fail_reasons,
        "main": main,
        "stress_2x": stress_2x,
        "drop_top3": {
            "dropped": top3_names,
            "total_net_pct": drop_top3.get("total_net_pct", 0.0),
            "funding_pnl_pct": drop_top3.get("funding_pnl_pct", 0.0),
            "error": drop_top3.get("error", ""),
        },
        "baseline": {
            "median_pct": base_med,
            "p975_pct": base_p975,
            "beats_pct": beats_pct,
        },
        "dsr": dsr_report,
        "kill_board": kill_board,
        "error": "",
    }


def backtest(
    data: Optional[dict] = None,
    *,
    source: str = "okx",
    months: int = 24,
    cache_dir: Optional[Path] = None,
    fee_bps: float = FEE_BPS,
    stress_fee_bps: float = STRESS_FEE_BPS,
    draws: int = DRAWS,
    seed: int = SEED,
    n_trials: Optional[int] = None,
) -> dict:
    """Fetch public OKX SWAP or Binance Public Data archive history and evaluate."""
    src = (source or "okx").strip().lower()
    if data is None:
        if src == "binance":
            cache_key = ("binance", int(months))
            cached_hit = None
            if cache_key in _CACHE:
                ts_cached, cached = _CACHE[cache_key]
                if (time.time() - ts_cached) < _CACHE_TTL_S:
                    cached_hit = cached
            if cached_hit is not None:
                data = cached_hit
            else:
                from wolf.exchange.binance_archive import BinanceArchiveClient

                data = BinanceArchiveClient(cache_dir=cache_dir).fetch_carry_dataset(
                    months=int(months)
                )
                if data.get("coins"):
                    _CACHE[cache_key] = (time.time(), data)
        else:
            data = fetch_all()
    if not (data.get("coins") or {}):
        label = "Binance Public Data archive" if src == "binance" else "OKX SWAP"
        return {
            "meta": dict(data.get("meta") or {}),
            "fee_bps": fee_bps,
            "stress_fee_bps": stress_fee_bps,
            "error": f"no {label} funding/candle data returned",
        }
    return evaluate(
        data,
        fee_bps=fee_bps,
        stress_fee_bps=stress_fee_bps,
        draws=draws,
        seed=seed,
        n_trials=n_trials,
    )


def render(report: dict) -> str:
    """Render a compact monospaced ``CARRY-TEST`` card suitable for Telegram."""
    if report.get("error"):
        return f"CARRY-TEST | error: {report['error']}"

    meta = report.get("meta") or {}
    venue = meta.get("venue") or "okx"
    is_binance = venue == "binance-archive"
    venue_label = "Binance Archive" if is_binance else "OKX"
    m = report["main"]
    s2 = report["stress_2x"]
    d3 = report["drop_top3"]
    base = report["baseline"]
    dsr = report.get("dsr") or {}
    kb = report["kill_board"]

    rl_txt = " · 429!" if meta.get("rate_limited") else ""
    worst_m_txt = ", ".join(f"{mo} {v:+.2f}%" for mo, v in m["worst_months"]) or "—"
    dropped_txt = ",".join(d3["dropped"]) or "—"

    lines = [
        f"CARRY-TEST | Engine 1 beta-neutral carry | {venue_label} top {TOP_N} (short {LEG_SIZE} / long {LEG_SIZE})",
        f"data     {m['start_date']}..{m['end_date']} ({m['days']}d, active {m['active_days']}d) · "
        f"coins {report['coins_tested']}/{meta.get('universe_count', report['coins_tested'])} · "
        f"fee {report['fee_bps']:.0f}bps{rl_txt}",
        f"verdict  {report['verdict']} | net {m['total_net_pct']:+.2f}% (APR {m['apr_pct']:+.0f}%) · "
        f"Sharpe {m['sharpe']:+.2f} · maxDD {m['max_dd_pct']:.2f}% · beta {m['realized_beta']:+.2f}",
        f"PROVE    funding {m['funding_pnl_pct']:+.2f}% · price {m['price_pnl_pct']:+.2f}% · "
        f"fees -{m['fee_cost_pct']:.2f}% · fundShare {m['funding_share'] * 100:.0f}% (bar >=50%)",
        f"halves   H1 {m['first_half_pct']:+.2f}% / H2 {m['second_half_pct']:+.2f}% · "
        f"dial 0.5x hit {m['dial_triggers']}d · turnover {m['avg_turnover']:.2f}/d",
        f"BREAK    2x cost ({report['stress_fee_bps']:.0f}bps): {s2['total_net_pct']:+.2f}% · "
        f"drop top3 ({dropped_txt}): {d3['total_net_pct']:+.2f}%",
        f"worst    30d {m['worst_30d_pct']:+.2f}% · months: {worst_m_txt}",
        f"null     base med {base['median_pct']:+.2f}% p97.5 {base['p975_pct']:+.2f}% · "
        f"beats {base['beats_pct']:.1f}% (bar >={report['pass_line']:.1f}%, {report['draws']} draws)",
    ]
    if dsr.get("valid"):
        lines.append(
            f"dsr      DSR {dsr['dsr'] * 100:.1f}% "
            f"(N={dsr['n_trials']} trials, min SR* {dsr['sr0_annual']:+.2f}, "
            f"t={dsr['t_stat']:+.2f}, bar >=95%)"
        )
    if report["fail_reasons"]:
        lines.append("failed   " + " ; ".join(report["fail_reasons"]))
    lines.append(
        f"killbrd  fund<={kb['min_funding_share_30d_pct']}% (30d) | |beta|>{kb['max_abs_beta_3d']:.2f} (3d) | "
        f"DD>{kb['max_dd_pct']:.1f}% | spread<cost ({kb['spread_below_cost_days']}d)"
    )
    if is_binance:
        lines.append(
            "note     Offline Binance Public Data UM archive (fixed 20-coin basket, mild survivorship caveat) — never touches live bot or v2."
        )
    else:
        lines.append(
            "note     Offline OKX perp test (daily rebalance, 15% coin cap) — never touches live bot or v2."
        )
    return "\n".join(lines)
