"""Offline walk-forward test for delta-neutral funding-rate farming (``/fundtest``).

Tests the hedged funding-farming idea from the trading-desk guide using free,
key-less public APIs (Hyperliquid + Bybit / OKX / Binance), with zero LLM
tokens and zero effect on the live bot or v2:

* **Rule S (steady):** over the prior 15-day train window, keep only coin+side
  pairs where the Hyperliquid leg got paid in >= 80% of hours AND the net
  hedged spread against the best CEX venue (after 20bps two-leg round-trip
  fees) was positive; take up to 5 coins.
* **Rule P (peak):** same train window and top-5 cap, but without the 80%
  persistence filter — chases last window's highest raw spread.

A 24-hour gap separates every train window from its 15-day out-of-sample test
window, and folds step chronologically across ~92 days. Venue choice, side,
and coin selection read ONLY the train window; OOS scoring uses the next 15
days untouched. Both rules are also tested at 40bps (slippage stress) and
compared against a fold-coherent random-book permutation baseline drawn from
the same eligible coins and folds.

Positive funding rate means longs pay shorts (standard across Hyperliquid,
Bybit, OKX, Binance). ``side = +1`` is LONG Hyperliquid / SHORT hedge;
``side = -1`` is SHORT Hyperliquid / LONG hedge. Gross return on notional is
``side * (hedge_sum - hl_sum)``; net subtracts the two-leg round-trip fee.

This test models **funding cashflow only** — it does not model basis moves,
intra-period liquidation on a sharp wick, or margin rebalancing.
"""

from __future__ import annotations

import logging
import math
import random
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

import requests

log = logging.getLogger("wolf.fundtest")

# Fixed constants (pre-registered before any live read).
TOP_N = 25
DAYS = 92
HOUR_MS = 3_600_000
TRAIN_HOURS = 15 * 24
GAP_HOURS = 24
TEST_HOURS = 15 * 24
FOLD_COUNT = 5

STEADY_MIN_FRAC = 0.80
MIN_COVERAGE = 0.80
MAX_PICKS = 5

FEE_BPS = 20.0          # 2x (0.045% + 0.055%) two-leg round-trip taker fees
STRESS_FEE_BPS = 40.0   # fees + slippage stress

DRAWS = 500
SEED = 42
PASS_LINE = 97.5
MIN_POSITIONS = 10
MIN_ACTIVE_FOLDS = 3

HEDGE_VENUES = ("bybit", "okx", "binance")

_HL_INFO_URL = "https://api.hyperliquid.xyz/info"
_BYBIT_FUNDING_URL = "https://api.bybit.com/v5/market/funding/history"
_OKX_FUNDING_URL = "https://www.okx.com/api/v5/public/funding-rate-history"
_BINANCE_FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
_HEADERS = {"User-Agent": "wolf/1.0"}

_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_TTL_S = 6 * 3600


# ── pure helpers ────────────────────────────────────────────────────────────

def hedge_symbol(hl_coin: str, venue: str) -> str:
    """Map a Hyperliquid coin name (e.g. ``kPEPE``, ``BTC``) to a CEX symbol."""
    v = venue.lower()
    if hl_coin.startswith("k") and len(hl_coin) > 1 and hl_coin[1:].isupper():
        base = hl_coin[1:]
        if v in ("binance", "bybit"):
            return f"1000{base}USDT"
        if v == "okx":
            return f"{base}-USDT-SWAP"
    else:
        c = hl_coin.upper()
        if v in ("binance", "bybit"):
            return f"{c}USDT"
        if v == "okx":
            return f"{c}-USDT-SWAP"
    raise ValueError(f"Unknown hedge venue: {venue!r}")


def window_funding(
    hl_rows: Sequence[tuple[int, float]],
    hedge_rows: Sequence[tuple[int, float]],
    side: int,
    start_ms: int,
    end_ms: int,
    fee_bps: float,
) -> dict[str, float | int]:
    """Compute exact funding cashflow and paid-hour fraction on ``[start_ms, end_ms)``.

    Convention (universal across HL, Binance, Bybit, OKX):
    positive rate = longs pay shorts.
    ``side = +1`` → LONG HL / SHORT hedge.
    ``side = -1`` → SHORT HL / LONG hedge.
    """
    hl_win = [r for t, r in hl_rows if start_ms <= t < end_ms]
    hedge_win = [r for t, r in hedge_rows if start_ms <= t < end_ms]
    hl_sum = sum(hl_win)
    hedge_sum = sum(hedge_win)
    gross = side * (hedge_sum - hl_sum)
    net = gross - fee_bps / 10_000.0
    paid_frac = (
        sum(1 for r in hl_win if (-side * r) > 0) / len(hl_win)
        if hl_win
        else 0.0
    )
    return {
        "hl_count": len(hl_win),
        "hedge_count": len(hedge_win),
        "hl_sum": hl_sum,
        "hedge_sum": hedge_sum,
        "gross": gross,
        "net": net,
        "paid_frac": paid_frac,
    }


def _dedupe_sort(rows: list[tuple[int, float]]) -> list[tuple[int, float]]:
    by_ts: dict[int, float] = {}
    for ts, rate in rows:
        by_ts[int(ts)] = float(rate)
    return sorted(by_ts.items(), key=lambda pair: pair[0])


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return default if math.isnan(out) else out
    except (TypeError, ValueError):
        return default


def _pctile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(q * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def _fmt_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


# ── public keyless fetchers ─────────────────────────────────────────────────

def fetch_hyperliquid_universe(
    session: requests.Session,
    top_n: int = TOP_N,
    timeout: float = 10.0,
) -> list[str]:
    """Return top ``top_n`` Hyperliquid perp names by 24h volume (preserving case)."""
    try:
        resp = session.post(
            _HL_INFO_URL,
            json={"type": "metaAndAssetCtxs"},
            timeout=timeout,
            headers=_HEADERS,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("Hyperliquid universe fetch failed: %s", exc)
        return []
    if not (isinstance(payload, list) and len(payload) == 2):
        return []
    meta, ctxs = payload
    universe = meta.get("universe") if isinstance(meta, dict) else None
    if not isinstance(universe, list) or not isinstance(ctxs, list):
        return []
    ranked: list[tuple[float, str]] = []
    for coin_meta, ctx in zip(universe, ctxs):
        if not (isinstance(coin_meta, dict) and isinstance(ctx, dict)):
            continue
        name = coin_meta.get("name")
        if not name:
            continue
        vol = _f(ctx.get("dayNtlVlm"))
        if vol <= 0:
            vol = _f(ctx.get("openInterest")) * _f(ctx.get("markPx"))
        ranked.append((vol, str(name)))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [name for _, name in ranked[:top_n]]


def fetch_hyperliquid_funding(
    session: requests.Session,
    coin: str,
    start_ms: int,
    end_ms: int,
    timeout: float = 10.0,
) -> tuple[list[tuple[int, float]], bool]:
    """Page Hyperliquid ``fundingHistory`` forward over ``[start_ms, end_ms)``."""
    rows: list[tuple[int, float]] = []
    cursor = int(start_ms)
    rate_limited = False
    while cursor < end_ms:
        try:
            resp = session.post(
                _HL_INFO_URL,
                json={
                    "type": "fundingHistory",
                    "coin": coin,
                    "startTime": cursor,
                    "endTime": int(end_ms),
                },
                timeout=timeout,
                headers=_HEADERS,
            )
        except requests.RequestException as exc:
            log.debug("Hyperliquid funding error for %s: %s", coin, exc)
            break
        if resp.status_code in (403, 429):
            rate_limited = True
            break
        if resp.status_code != 200:
            break
        try:
            page = resp.json()
        except ValueError:
            break
        if not isinstance(page, list) or not page:
            break
        max_t = cursor - 1
        for item in page:
            if not isinstance(item, dict):
                continue
            ts = int(_f(item.get("time"), -1))
            if ts < 0:
                continue
            rows.append((ts, _f(item.get("fundingRate"))))
            if ts > max_t:
                max_t = ts
        if len(page) < 500 or max_t < cursor:
            break
        cursor = max_t + 1
    clean = [(t, r) for t, r in _dedupe_sort(rows) if start_ms <= t < end_ms]
    return clean, rate_limited


def fetch_bybit_funding(
    session: requests.Session,
    symbol: str,
    start_ms: int,
    end_ms: int,
    timeout: float = 10.0,
) -> tuple[list[tuple[int, float]], bool]:
    """Page Bybit linear perp funding history backwards over ``[start_ms, end_ms)``."""
    rows: list[tuple[int, float]] = []
    cursor_end = int(end_ms)
    blocked = False
    while cursor_end > start_ms:
        params = {
            "category": "linear",
            "symbol": symbol,
            "limit": 200,
            "endTime": cursor_end,
        }
        try:
            resp = session.get(_BYBIT_FUNDING_URL, params=params, timeout=timeout, headers=_HEADERS)
        except requests.RequestException as exc:
            log.debug("Bybit funding error for %s: %s", symbol, exc)
            break
        if resp.status_code in (403, 429):
            blocked = True
            break
        if resp.status_code != 200:
            break
        try:
            payload = resp.json()
        except ValueError:
            break
        result = payload.get("result") if isinstance(payload, dict) else None
        page = result.get("list") if isinstance(result, dict) else None
        if not isinstance(page, list) or not page:
            break
        oldest = cursor_end
        for item in page:
            if not isinstance(item, dict):
                continue
            ts = int(_f(item.get("fundingRateTimestamp"), -1))
            if ts < 0:
                continue
            rows.append((ts, _f(item.get("fundingRate"))))
            if ts < oldest:
                oldest = ts
        if len(page) < 200 or oldest <= start_ms or oldest >= cursor_end:
            break
        cursor_end = oldest - 1
    clean = [(t, r) for t, r in _dedupe_sort(rows) if start_ms <= t < end_ms]
    return clean, blocked


def fetch_okx_funding(
    session: requests.Session,
    inst_id: str,
    start_ms: int,
    end_ms: int,
    timeout: float = 10.0,
) -> tuple[list[tuple[int, float]], bool]:
    """Page OKX swap funding history backwards over ``[start_ms, end_ms)``."""
    rows: list[tuple[int, float]] = []
    after: Optional[int] = int(end_ms)
    blocked = False
    while after is not None and after > start_ms:
        params = {"instId": inst_id, "limit": 100, "after": after}
        try:
            resp = session.get(_OKX_FUNDING_URL, params=params, timeout=timeout, headers=_HEADERS)
        except requests.RequestException as exc:
            log.debug("OKX funding error for %s: %s", inst_id, exc)
            break
        if resp.status_code in (403, 429):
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
    clean = [(t, r) for t, r in _dedupe_sort(rows) if start_ms <= t < end_ms]
    return clean, blocked


def fetch_binance_funding(
    session: requests.Session,
    symbol: str,
    start_ms: int,
    end_ms: int,
    timeout: float = 10.0,
) -> tuple[list[tuple[int, float]], bool]:
    """Fetch Binance USD-M funding history over ``[start_ms, end_ms)``.

    Returns ``blocked=True`` on HTTP 451/403 so callers stop hitting a
    geo-blocked venue for the remaining coins.
    """
    rows: list[tuple[int, float]] = []
    cursor = int(start_ms)
    blocked = False
    while cursor < end_ms:
        params = {
            "symbol": symbol,
            "startTime": cursor,
            "endTime": int(end_ms),
            "limit": 1000,
        }
        try:
            resp = session.get(_BINANCE_FUNDING_URL, params=params, timeout=timeout, headers=_HEADERS)
        except requests.RequestException as exc:
            log.debug("Binance funding error for %s: %s", symbol, exc)
            break
        if resp.status_code in (451, 403):
            blocked = True
            break
        if resp.status_code == 429:
            blocked = True
            break
        if resp.status_code != 200:
            break
        try:
            page = resp.json()
        except ValueError:
            break
        if not isinstance(page, list) or not page:
            break
        max_t = cursor - 1
        for item in page:
            if not isinstance(item, dict):
                continue
            ts = int(_f(item.get("fundingTime"), -1))
            if ts < 0:
                continue
            rows.append((ts, _f(item.get("fundingRate"))))
            if ts > max_t:
                max_t = ts
        if len(page) < 1000 or max_t < cursor:
            break
        cursor = max_t + 1
    clean = [(t, r) for t, r in _dedupe_sort(rows) if start_ms <= t < end_ms]
    return clean, blocked


def fetch_all(
    top_n: int = TOP_N,
    days: int = DAYS,
    timeout: float = 10.0,
    sleep_s: float = 0.05,
    session: Optional[requests.Session] = None,
) -> dict:
    """Fetch Hyperliquid + hedge-venue funding histories with a 6h TTL cache."""
    key = (top_n, days)
    now_s = time.time()
    cached = _CACHE.get(key)
    if cached and (now_s - cached[0]) < _CACHE_TTL_S:
        return cached[1]

    sess = session or requests.Session()
    end_ms = (int(now_s * 1000) // HOUR_MS) * HOUR_MS
    start_ms = end_ms - days * 24 * HOUR_MS

    universe = fetch_hyperliquid_universe(sess, top_n=top_n, timeout=timeout)
    coins: dict[str, dict] = {}
    blocked_venues: set[str] = set()
    rate_limited: list[str] = []

    for coin in universe:
        hl_rows, hl_limited = fetch_hyperliquid_funding(sess, coin, start_ms, end_ms, timeout=timeout)
        if hl_limited:
            rate_limited.append("hyperliquid")
            if not hl_rows:
                break
        if sleep_s > 0:
            time.sleep(sleep_s)

        hedges: dict[str, list[tuple[int, float]]] = {}
        for venue in HEDGE_VENUES:
            if venue in blocked_venues:
                continue
            sym = hedge_symbol(coin, venue)
            if venue == "bybit":
                rows, is_blocked = fetch_bybit_funding(sess, sym, start_ms, end_ms, timeout=timeout)
            elif venue == "okx":
                rows, is_blocked = fetch_okx_funding(sess, sym, start_ms, end_ms, timeout=timeout)
            else:
                rows, is_blocked = fetch_binance_funding(sess, sym, start_ms, end_ms, timeout=timeout)
            if is_blocked:
                blocked_venues.add(venue)
            if rows:
                hedges[venue] = rows
            if sleep_s > 0:
                time.sleep(sleep_s)

        coins[coin] = {"hl": hl_rows, "hedges": hedges}

    data = {
        "coins": coins,
        "end_ms": end_ms,
        "meta": {
            "top_n": top_n,
            "days": days,
            "universe_count": len(universe),
            "fetched_coins": len(coins),
            "blocked_venues": sorted(blocked_venues),
            "rate_limited": sorted(set(rate_limited)),
        },
    }
    if coins:
        _CACHE[key] = (now_s, data)
    return data


# ── walk-forward evaluation ─────────────────────────────────────────────────

def build_folds(end_ms: int, fold_count: int = FOLD_COUNT) -> list[dict[str, int]]:
    """Build strictly chronological, disjoint 15d OOS folds with an 8h gap."""
    aligned = (int(end_ms) // HOUR_MS) * HOUR_MS
    folds: list[dict[str, int]] = []
    for k in range(fold_count):
        test_end = aligned - (fold_count - 1 - k) * TEST_HOURS * HOUR_MS
        test_start = test_end - TEST_HOURS * HOUR_MS
        train_end = test_start - GAP_HOURS * HOUR_MS
        train_start = train_end - TRAIN_HOURS * HOUR_MS
        folds.append({
            "index": k + 1,
            "train_start": train_start,
            "train_end": train_end,
            "test_start": test_start,
            "test_end": test_end,
        })
    return folds


def _select_rule_picks(
    candidates: dict[str, dict[int, dict]],
    *,
    require_steady: bool,
) -> list[dict]:
    chosen: list[dict] = []
    for coin, by_side in candidates.items():
        best_for_coin: Optional[dict] = None
        for side, info in by_side.items():
            if info["train_net"] <= 0:
                continue
            if require_steady and info["paid_frac"] < STEADY_MIN_FRAC:
                continue
            if best_for_coin is None or info["train_net"] > best_for_coin["train_net"]:
                best_for_coin = {
                    "coin": coin,
                    "side": side,
                    "venue": info["venue"],
                    "train_net": info["train_net"],
                    "paid_frac": info["paid_frac"],
                }
        if best_for_coin is not None:
            chosen.append(best_for_coin)
    chosen.sort(key=lambda p: (-p["train_net"], p["coin"]))
    return chosen[:MAX_PICKS]


def _summarise_rule(
    fold_results: list[dict],
    baseline_means: list[float],
    rule_name: str,
) -> dict:
    n_folds = len(fold_results)
    fold_nets = [f["net"] for f in fold_results]
    fold_stress = [f["stress_net"] for f in fold_results]
    all_positions = [p for f in fold_results for p in f["positions"]]
    total_positions = len(all_positions)
    active_folds = sum(1 for f in fold_results if f["positions"])

    mean_fold_net = statistics.fmean(fold_nets) if n_folds else 0.0
    mean_stress_net = statistics.fmean(fold_stress) if n_folds else 0.0
    mid = n_folds // 2
    first_half = statistics.fmean(fold_nets[:mid]) if mid > 0 else 0.0
    second_half = statistics.fmean(fold_nets[mid:]) if (n_folds - mid) > 0 else 0.0

    baseline_sorted = sorted(baseline_means)
    baseline_median = statistics.median(baseline_sorted) if baseline_sorted else 0.0
    baseline_p975 = _pctile(baseline_sorted, 0.975)
    beats_pct = (
        sum(1 for b in baseline_means if mean_fold_net > b) / len(baseline_means) * 100.0
        if baseline_means
        else 0.0
    )

    wins = sum(1 for p in all_positions if p["net"] > 0)
    win_rate_pct = (wins / total_positions * 100.0) if total_positions else 0.0
    worst_pos = min(all_positions, key=lambda p: p["net"]) if all_positions else None
    best_pos = max(all_positions, key=lambda p: p["net"]) if all_positions else None

    if total_positions < MIN_POSITIONS or active_folds < MIN_ACTIVE_FOLDS:
        verdict = "INCONCLUSIVE"
    elif mean_fold_net > 0 and first_half > 0 and second_half > 0 and beats_pct >= PASS_LINE:
        verdict = "PASS"
    else:
        verdict = "REJECTED"

    return {
        "rule": rule_name,
        "verdict": verdict,
        "total_positions": total_positions,
        "active_folds": active_folds,
        "folds_total": n_folds,
        "mean_fold_net_pct": mean_fold_net * 100.0,
        "mean_stress_net_pct": mean_stress_net * 100.0,
        "apr_notional_pct": mean_fold_net * (365.0 / 15.0) * 100.0,
        "first_half_pct": first_half * 100.0,
        "second_half_pct": second_half * 100.0,
        "win_rate_pct": win_rate_pct,
        "baseline_median_pct": baseline_median * 100.0,
        "baseline_p975_pct": baseline_p975 * 100.0,
        "beats_pct": beats_pct,
        "worst_position": worst_pos,
        "best_position": best_pos,
        "folds": fold_results,
    }


def evaluate(
    data: dict,
    *,
    fee_bps: float = FEE_BPS,
    stress_fee_bps: float = STRESS_FEE_BPS,
    draws: int = DRAWS,
    seed: int = SEED,
) -> dict:
    """Run the walk-forward evaluation on a fetched or synthetic ``data`` dict."""
    coins_data = data.get("coins") or {}
    end_ms = int(data.get("end_ms") or 0)
    folds = build_folds(end_ms, FOLD_COUNT) if end_ms > 0 else []
    min_hl_train = TRAIN_HOURS * MIN_COVERAGE
    min_hl_test = TEST_HOURS * MIN_COVERAGE

    steady_folds: list[dict] = []
    peak_folds: list[dict] = []
    fold_eligible_coins: list[list[str]] = []
    fold_eligible_venues: list[dict[str, list[str]]] = []
    oos_cache: list[dict[tuple[str, str, int], dict]] = []

    for fold in folds:
        ts0, ts1 = fold["train_start"], fold["train_end"]
        os0, os1 = fold["test_start"], fold["test_end"]

        candidates: dict[str, dict[int, dict]] = {}
        eligible_coins: list[str] = []
        eligible_venues: dict[str, list[str]] = {}
        fold_oos: dict[tuple[str, str, int], dict] = {}

        for coin, entry in coins_data.items():
            hl_rows = entry.get("hl") or []
            hedges = entry.get("hedges") or {}
            hl_tr_n = sum(1 for t, _ in hl_rows if ts0 <= t < ts1)
            hl_os_n = sum(1 for t, _ in hl_rows if os0 <= t < os1)
            if hl_tr_n < min_hl_train or hl_os_n < min_hl_test:
                continue

            venues_ok: list[str] = []
            for venue, h_rows in hedges.items():
                h_tr_n = sum(1 for t, _ in h_rows if ts0 <= t < ts1)
                h_os_n = sum(1 for t, _ in h_rows if os0 <= t < os1)
                if h_tr_n >= 1 and h_os_n >= 1:
                    venues_ok.append(venue)
            if not venues_ok:
                continue

            eligible_coins.append(coin)
            eligible_venues[coin] = venues_ok
            candidates[coin] = {}

            for side in (1, -1):
                best_venue = ""
                best_train: Optional[dict] = None
                for venue in venues_ok:
                    h_rows = hedges[venue]
                    tr = window_funding(hl_rows, h_rows, side, ts0, ts1, fee_bps)
                    if best_train is None or tr["net"] > best_train["net"]:
                        best_train = tr
                        best_venue = venue
                    os_res = window_funding(hl_rows, h_rows, side, os0, os1, fee_bps)
                    os_stress = window_funding(hl_rows, h_rows, side, os0, os1, stress_fee_bps)
                    fold_oos[(coin, venue, side)] = {
                        "gross": os_res["gross"],
                        "net": os_res["net"],
                        "stress_net": os_stress["net"],
                    }
                if best_train is not None:
                    candidates[coin][side] = {
                        "venue": best_venue,
                        "train_net": best_train["net"],
                        "paid_frac": best_train["paid_frac"],
                    }

        fold_eligible_coins.append(eligible_coins)
        fold_eligible_venues.append(eligible_venues)
        oos_cache.append(fold_oos)

        for target_list, require_steady in ((steady_folds, True), (peak_folds, False)):
            picks = _select_rule_picks(candidates, require_steady=require_steady)
            positions = []
            for p in picks:
                res = fold_oos[(p["coin"], p["venue"], p["side"])]
                positions.append({
                    "fold": fold["index"],
                    "coin": p["coin"],
                    "side": "LONG_HL" if p["side"] == 1 else "SHORT_HL",
                    "venue": p["venue"],
                    "paid_frac": p["paid_frac"],
                    "train_net": p["train_net"],
                    "gross": res["gross"],
                    "net": res["net"],
                    "stress_net": res["stress_net"],
                })
            fold_net = statistics.fmean([p["net"] for p in positions]) if positions else 0.0
            fold_stress = statistics.fmean([p["stress_net"] for p in positions]) if positions else 0.0
            target_list.append({
                "index": fold["index"],
                "train_label": f"{_fmt_date(ts0)}..{_fmt_date(ts1)}",
                "test_label": f"{_fmt_date(os0)}..{_fmt_date(os1)}",
                "eligible": len(eligible_coins),
                "picks": len(positions),
                "net": fold_net,
                "stress_net": fold_stress,
                "positions": positions,
            })

    # Random-book permutation baseline keeping each fold's pick count & eligible universe.
    rng = random.Random(seed)
    n_folds = len(folds)

    def _baseline(rule_folds: list[dict]) -> list[float]:
        if not n_folds or draws <= 0:
            return []
        out: list[float] = []
        for _ in range(draws):
            fold_scores: list[float] = []
            for i in range(n_folds):
                positions = rule_folds[i]["positions"]
                k = len(positions)
                universe = fold_eligible_coins[i]
                if k == 0 or not universe:
                    fold_scores.append(0.0)
                    continue
                sample_coins = rng.sample(universe, min(k, len(universe)))
                sides = [1 if p["side"] == "LONG_HL" else -1 for p in positions[:len(sample_coins)]]
                flip = rng.choice((1, -1))
                vals = []
                for coin, base_side in zip(sample_coins, sides):
                    venue = rng.choice(fold_eligible_venues[i][coin])
                    vals.append(oos_cache[i][(coin, venue, base_side * flip)]["net"])
                fold_scores.append(statistics.fmean(vals))
            out.append(statistics.fmean(fold_scores))
        return out

    steady_base = _baseline(steady_folds)
    peak_base = _baseline(peak_folds)

    steady_summary = _summarise_rule(steady_folds, steady_base, "steady")
    peak_summary = _summarise_rule(peak_folds, peak_base, "peak")

    common_idx = [
        i for i in range(n_folds)
        if steady_folds[i]["picks"] > 0 and peak_folds[i]["picks"] > 0
    ]
    s_minus_p = (
        statistics.fmean([steady_folds[i]["net"] - peak_folds[i]["net"] for i in common_idx]) * 100.0
        if common_idx
        else 0.0
    )

    return {
        "meta": dict(data.get("meta") or {}),
        "fee_bps": fee_bps,
        "stress_fee_bps": stress_fee_bps,
        "pass_line": PASS_LINE,
        "draws": draws,
        "eligible_per_fold": [len(c) for c in fold_eligible_coins],
        "steady": steady_summary,
        "peak": peak_summary,
        "steady_minus_peak_pct": s_minus_p,
        "common_active_folds": len(common_idx),
        "error": "" if folds else "no funding history",
    }


def backtest(
    data: Optional[dict] = None,
    *,
    fee_bps: float = FEE_BPS,
    stress_fee_bps: float = STRESS_FEE_BPS,
    draws: int = DRAWS,
    seed: int = SEED,
) -> dict:
    """Fetch public funding history (unless ``data`` supplied) and evaluate."""
    if data is None:
        data = fetch_all()
    if not (data.get("coins") or {}):
        return {
            "meta": dict(data.get("meta") or {}),
            "fee_bps": fee_bps,
            "stress_fee_bps": stress_fee_bps,
            "pass_line": PASS_LINE,
            "draws": draws,
            "error": "no Hyperliquid funding data returned",
        }
    return evaluate(data, fee_bps=fee_bps, stress_fee_bps=stress_fee_bps, draws=draws, seed=seed)


def _fmt_rule_line(label: str, r: dict) -> str:
    return (
        f"{label:<10} {r['verdict']:<12} "
        f"net {r['mean_fold_net_pct']:+.2f}%/15d (APR {r['apr_notional_pct']:+.0f}%) · "
        f"n={r['total_positions']} folds={r['active_folds']}/{r['folds_total']} · "
        f"WR {r['win_rate_pct']:.0f}%\n"
        f"           halves {r['first_half_pct']:+.2f}% / {r['second_half_pct']:+.2f}% · "
        f"base med {r['baseline_median_pct']:+.2f}% p97.5 {r['baseline_p975_pct']:+.2f}% · "
        f"beats {r['beats_pct']:.1f}% (bar ≥{PASS_LINE:.1f}%)\n"
        f"           stress {STRESS_FEE_BPS:.0f}bps: {r['mean_stress_net_pct']:+.2f}%/15d"
    )


def render(report: dict) -> str:
    """Render a compact monospaced ``FUND-TEST`` card suitable for Telegram."""
    meta = report.get("meta") or {}
    if report.get("error"):
        return f"FUND-TEST | error: {report['error']}"

    blocked = meta.get("blocked_venues") or []
    rl = meta.get("rate_limited") or []
    elig = report.get("eligible_per_fold") or []
    status_bits = [
        f"coins {meta.get('fetched_coins', 0)}/{meta.get('universe_count', 0)}",
        f"elig/fold {','.join(str(x) for x in elig)}",
        f"fee {report['fee_bps']:.0f}bps (stress {report['stress_fee_bps']:.0f}bps)",
    ]
    if blocked:
        status_bits.append(f"blocked: {','.join(blocked)}")
    if rl:
        status_bits.append(f"429: {','.join(rl)}")

    s = report["steady"]
    p = report["peak"]
    lines = [
        f"FUND-TEST | walk-forward 15d->24h gap->15d x{FOLD_COUNT} | top {MAX_PICKS} hedged",
        "data     " + " · ".join(status_bits),
        _fmt_rule_line("S steady", s),
        _fmt_rule_line("P peak", p),
        f"S - P    {report['steady_minus_peak_pct']:+.2f}%/15d across {report['common_active_folds']} common active folds",
        "folds    test window           S(n)      P(n)",
    ]
    for sf, pf in zip(s["folds"], p["folds"]):
        lines.append(
            f"  #{sf['index']}     {sf['test_label']}  "
            f"{sf['net'] * 100:+6.2f}%({sf['picks']}) {pf['net'] * 100:+6.2f}%({pf['picks']})"
        )

    for tag, leg in (("worst S", s["worst_position"]), ("best S", s["best_position"])):
        if leg:
            lines.append(
                f"{tag:<8} f#{leg['fold']} {leg['coin']} {leg['side']}/{leg['venue']} "
                f"net {leg['net'] * 100:+.2f}% (paid {leg['paid_frac'] * 100:.0f}%)"
            )

    lines.append(
        "caveat   funding cashflow only — ignores basis drift, sharp-wick liquidation "
        "and rebalancing. Offline only — changes no signal."
    )
    return "\n".join(lines)
