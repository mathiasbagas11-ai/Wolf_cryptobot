"""4-state deterministic market mood monitor (``/mood``).

Labels the broad market (BTCUSDT 1h closed candles by default) every hour as
``TRENDING``, ``SIDEWAYS``, ``CHOPPY``, or ``CRASH`` using transparent,
hand-checkable thresholds plus 2-bar hysteresis so a single noisy candle cannot
flip-flop the label:

* ``CRASH`` — 24h return is negative and exceeds ``3.0 ×`` the median 24h
  absolute move (floored at ``0.5%``).
* ``CHOPPY`` — 24h realized hourly log-return volatility sits at or above the
  ``80th`` percentile of expanding history (persisted up to 365 days).
* ``TRENDING`` — close sits at least ``2.0%`` away from ``SMA(200)``.
* ``SIDEWAYS`` — everything else (calm, no clear trend).

Strictly monitor-only: stamps ``market_mood`` onto emitted signals for later
grading in ``/diag`` (``by_mood`` and ``mood:CALM-STRESS`` inside the shared
BH-FDR family). It never blocks, vetoes, re-scores, or alters any signal, gate,
or v2 position (Rule 1 & Rule 4). Zero LLM calls.
"""

from __future__ import annotations

import logging
import math
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Sequence

from wolf.models import INTERVAL_MS

log = logging.getLogger("wolf.mood")

TRENDING = "TRENDING"
SIDEWAYS = "SIDEWAYS"
CHOPPY = "CHOPPY"
CRASH = "CRASH"
UNKNOWN = "UNKNOWN"

MOOD_LABELS: tuple[str, ...] = (TRENDING, SIDEWAYS, CHOPPY, CRASH)
CALM_MOODS: frozenset[str] = frozenset({TRENDING, SIDEWAYS})
STRESS_MOODS: frozenset[str] = frozenset({CHOPPY, CRASH})

SMA_HOURS = 200
VOL_WINDOW_HOURS = 24
TREND_BAND_PCT = 2.0
CHOPPY_VOL_PERCENTILE = 80.0
CRASH_MOVE_MULT = 3.0
MIN_NORMAL_MOVE = 0.005
HYSTERESIS_BARS = 2

MOOD_STATE_KEY = "market_mood_state"
MAX_HISTORY_HOURS = 365 * 24
MAX_SWITCH_LOG = 200


@dataclass(frozen=True)
class MoodReading:
    """Snapshot of the market mood reading for one closed hourly bar."""

    mood: str = UNKNOWN
    raw_mood: str = UNKNOWN
    vol_24h: float = 0.0
    vol_percentile: float = 0.0
    trend_dist_pct: float = 0.0
    ret_24h_pct: float = 0.0
    normal_move_pct: float = 0.0
    bar_time_ms: int = 0
    history_hours: int = 0
    pending_mood: str = ""
    pending_count: int = 0
    switched: bool = False


def _drop_forming_local(candles: Sequence, interval: str, now_ms: Optional[int] = None) -> list:
    """Drop trailing candle if it has not closed yet (avoids importing screener)."""
    if not candles:
        return []
    span = INTERVAL_MS.get(interval)
    if span is None:
        return list(candles)
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    rows = list(candles)
    return rows[:-1] if rows[-1].time + span > now else rows


def _percentile_rank(values: Sequence[float], current: float) -> float:
    """Mid-rank percentile (0-100) so identical/flat volatility scores 50, not 100."""
    if not values:
        return 0.0
    below = sum(1 for v in values if v < current)
    equal = sum(1 for v in values if v == current)
    return (below + 0.5 * equal) / len(values) * 100.0


def classify_raw_mood(
    closes: Sequence[float],
    extra_vols: Sequence[float] = (),
    extra_moves: Sequence[float] = (),
) -> dict:
    """Classify the newest closed bar into one raw mood state.

    Pure function over ascending positive closes plus optional persisted
    historical 24h volatilities and absolute 24h moves.
    """
    vals = [float(c) for c in closes]
    if len(vals) < SMA_HOURS or any(not math.isfinite(c) or c <= 0.0 for c in vals):
        return {
            "raw_mood": UNKNOWN,
            "vol_24h": 0.0,
            "vol_percentile": 0.0,
            "trend_dist_pct": 0.0,
            "ret_24h_pct": 0.0,
            "normal_move_pct": 0.0,
            "history_hours": len(extra_vols),
        }

    # Hourly log returns: len = len(vals) - 1
    log_rets = [math.log(vals[i] / vals[i - 1]) for i in range(1, len(vals))]
    vols: list[float] = []
    moves: list[float] = []
    # Sliding 24h windows ending at index j (j >= VOL_WINDOW_HOURS).
    for j in range(VOL_WINDOW_HOURS, len(vals)):
        ret_win = log_rets[j - VOL_WINDOW_HOURS: j]
        vols.append(statistics.stdev(ret_win) if len(ret_win) > 1 else 0.0)
        moves.append(abs(vals[j] / vals[j - VOL_WINDOW_HOURS] - 1.0))

    if not vols or not moves:
        return {
            "raw_mood": UNKNOWN,
            "vol_24h": 0.0,
            "vol_percentile": 0.0,
            "trend_dist_pct": 0.0,
            "ret_24h_pct": 0.0,
            "normal_move_pct": 0.0,
            "history_hours": len(extra_vols),
        }

    vol_24h = vols[-1]
    ret_24h = vals[-1] / vals[-1 - VOL_WINDOW_HOURS] - 1.0
    all_vols = [float(v) for v in extra_vols if math.isfinite(v) and v >= 0.0] + vols
    all_moves = [float(m) for m in extra_moves if math.isfinite(m) and m >= 0.0] + moves

    vol_pct = _percentile_rank(all_vols, vol_24h)
    normal_move = max(statistics.median(all_moves), MIN_NORMAL_MOVE)
    sma200 = statistics.fmean(vals[-SMA_HOURS:])
    trend_dist_pct = (vals[-1] - sma200) / sma200 * 100.0 if sma200 > 0 else 0.0

    if ret_24h < 0.0 and abs(ret_24h) > CRASH_MOVE_MULT * normal_move:
        raw_mood = CRASH
    elif vol_pct >= CHOPPY_VOL_PERCENTILE:
        raw_mood = CHOPPY
    elif abs(trend_dist_pct) >= TREND_BAND_PCT:
        raw_mood = TRENDING
    else:
        raw_mood = SIDEWAYS

    return {
        "raw_mood": raw_mood,
        "vol_24h": vol_24h,
        "vol_percentile": vol_pct,
        "trend_dist_pct": trend_dist_pct,
        "ret_24h_pct": ret_24h * 100.0,
        "normal_move_pct": normal_move * 100.0,
        "history_hours": len(all_vols),
    }


def apply_hysteresis(
    raw_labels: Sequence[str],
    confirm_bars: int = HYSTERESIS_BARS,
) -> list[str]:
    """Smooth raw mood labels so switching requires ``confirm_bars`` matches."""
    need = max(1, int(confirm_bars))
    confirmed = UNKNOWN
    pending_mood = ""
    pending_count = 0
    out: list[str] = []

    for label in raw_labels:
        raw = str(label or UNKNOWN)
        if raw == UNKNOWN:
            out.append(confirmed)
            continue
        if confirmed == UNKNOWN:
            confirmed = raw
            pending_mood = ""
            pending_count = 0
            out.append(confirmed)
            continue
        if raw == confirmed:
            pending_mood = ""
            pending_count = 0
            out.append(confirmed)
            continue
        if raw == pending_mood:
            pending_count += 1
        else:
            pending_mood = raw
            pending_count = 1
        if pending_count >= need:
            confirmed = raw
            pending_mood = ""
            pending_count = 0
        out.append(confirmed)
    return out


def _advance_state(
    state: dict,
    raw_mood: str,
    bar_time_ms: int,
    confirm_bars: int,
) -> tuple[str, str, int, bool]:
    """Advance persisted hysteresis state by exactly one new closed bar."""
    confirmed = str(state.get("confirmed") or UNKNOWN)
    pending_mood = str(state.get("pending_mood") or "")
    pending_count = int(state.get("pending_count") or 0)
    need = max(1, int(confirm_bars))
    switched = False

    if raw_mood == UNKNOWN:
        return confirmed, pending_mood, pending_count, False

    if confirmed == UNKNOWN:
        confirmed = raw_mood
        pending_mood = ""
        pending_count = 0
        switched = True
    elif raw_mood == confirmed:
        pending_mood = ""
        pending_count = 0
    else:
        if raw_mood == pending_mood:
            pending_count += 1
        else:
            pending_mood = raw_mood
            pending_count = 1
        if pending_count >= need:
            old = confirmed
            confirmed = raw_mood
            pending_mood = ""
            pending_count = 0
            switched = True
            switches = list(state.get("switches") or [])
            switches.append({
                "at": datetime.fromtimestamp(bar_time_ms / 1000.0, tz=timezone.utc).isoformat(timespec="minutes"),
                "from": old,
                "to": confirmed,
            })
            state["switches"] = switches[-MAX_SWITCH_LOG:]

    state["confirmed"] = confirmed
    state["pending_mood"] = pending_mood
    state["pending_count"] = pending_count
    state["last_bar_ms"] = int(bar_time_ms)
    return confirmed, pending_mood, pending_count, switched


def render_mood(
    reading: MoodReading,
    switches: Sequence[dict] = (),
    symbol: str = "BTCUSDT",
) -> str:
    """Render a compact monospaced ``MARKET MOOD`` card for Telegram."""
    raw_part = reading.raw_mood
    if reading.pending_mood and reading.pending_mood != reading.mood:
        raw_part = f"{reading.raw_mood} (pending {reading.pending_mood} {reading.pending_count}/{HYSTERESIS_BARS})"
    bar_txt = (
        datetime.fromtimestamp(reading.bar_time_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        if reading.bar_time_ms > 0
        else "—"
    )
    lines = [
        f"MARKET MOOD | {symbol} 1h | {reading.mood}",
        f"raw      {raw_part} · bar {bar_txt}",
        f"trend    vs SMA200: {reading.trend_dist_pct:+.2f}% (band ±{TREND_BAND_PCT:.1f}%)",
        f"vol      24h {reading.vol_24h * 100:.2f}% · pct {reading.vol_percentile:.0f}/100 "
        f"(CHOPPY >={CHOPPY_VOL_PERCENTILE:.0f}) · hist {reading.history_hours}h",
        f"move     24h {reading.ret_24h_pct:+.2f}% · normal {reading.normal_move_pct:.2f}% "
        f"(CRASH <-{CRASH_MOVE_MULT * reading.normal_move_pct:.2f}%)",
    ]
    recent = list(switches or [])[-5:]
    if recent:
        lines.append("switches " + " | ".join(
            f"{str(sw.get('at', ''))[5:16]} {sw.get('from', '?')}->{sw.get('to', '?')}"
            for sw in reversed(recent)
        ))
    lines.append("note     Monitor only — tidak memblokir sinyal, gate, atau v2.")
    return "\n".join(lines)


class MarketMoodProvider:
    """Fetches BTC 1h closed candles, persists expanding vol history & hysteresis."""

    def __init__(
        self,
        client,
        store=None,
        *,
        symbol: str = "BTCUSDT",
        interval: str = "1h",
        limit: int = 300,
        confirm_bars: int = HYSTERESIS_BARS,
        ttl_min: int = 10,
        clock=time.time,
    ) -> None:
        self._client = client
        self._store = store
        self._symbol = symbol
        self._interval = interval
        self._limit = int(limit)
        self._confirm_bars = max(1, int(confirm_bars))
        self._ttl_s = max(0, int(ttl_min)) * 60
        self._clock = clock
        self._cached: Optional[MoodReading] = None
        self._cached_at: float = 0.0

    def _load_state(self) -> dict:
        if self._store is None:
            return {}
        try:
            raw = self._store.read(MOOD_STATE_KEY, default={})
            return dict(raw) if isinstance(raw, dict) else {}
        except Exception:
            log.debug("Mood state load failed", exc_info=True)
            return {}

    def _save_state(self, state: dict) -> None:
        if self._store is None:
            return
        try:
            self._store.write(MOOD_STATE_KEY, state)
        except Exception:
            log.debug("Mood state save failed", exc_info=True)

    def read(self, force: bool = False) -> MoodReading:
        """Compute (or return TTL-cached) market mood reading; fail-open on errors."""
        now = self._clock()
        if not force and self._cached is not None and (now - self._cached_at) < self._ttl_s:
            return self._cached

        try:
            raw_candles = self._client.get_klines(self._symbol, self._interval, self._limit)
        except Exception:
            log.warning("Mood kline fetch failed for %s %s", self._symbol, self._interval, exc_info=True)
            return MoodReading(mood=UNKNOWN, raw_mood=UNKNOWN)

        now_ms = int(now * 1000)
        candles = _drop_forming_local(raw_candles or [], self._interval, now_ms=now_ms)
        if not candles:
            return MoodReading(mood=UNKNOWN, raw_mood=UNKNOWN)

        closes = [float(c.close) for c in candles]
        newest_bar_ms = int(candles[-1].time)

        state = self._load_state()
        raw_hist = state.get("vol_hist") or []
        # Keep only rows strictly older than the fetched window's oldest sliding bar
        # so fetched bars and persisted history never double-count the same hours.
        window_start_ms = int(candles[min(VOL_WINDOW_HOURS, len(candles) - 1)].time)
        prior_hist = [
            row for row in raw_hist
            if isinstance(row, (list, tuple)) and len(row) == 3 and int(row[0]) < window_start_ms
        ][-MAX_HISTORY_HOURS:]
        extra_vols = [float(r[1]) for r in prior_hist]
        extra_moves = [float(r[2]) for r in prior_hist]

        info = classify_raw_mood(closes, extra_vols=extra_vols, extra_moves=extra_moves)
        raw_mood = str(info["raw_mood"])
        last_bar_ms = int(state.get("last_bar_ms") or 0)
        confirmed = str(state.get("confirmed") or UNKNOWN)
        pending_mood = str(state.get("pending_mood") or "")
        pending_count = int(state.get("pending_count") or 0)
        switched = False

        if confirmed == UNKNOWN and raw_mood != UNKNOWN:
            # Cold-start causal bootstrap across trailing ~24 closed bars.
            start_end = max(SMA_HOURS, len(closes) - 23)
            boot_raws = [
                classify_raw_mood(closes[:end_idx], extra_vols=extra_vols, extra_moves=extra_moves)["raw_mood"]
                for end_idx in range(start_end, len(closes) + 1)
            ]
            boot_conf = apply_hysteresis(boot_raws, confirm_bars=self._confirm_bars)
            confirmed = boot_conf[-1] if boot_conf else raw_mood
            state["confirmed"] = confirmed
            state["pending_mood"] = ""
            state["pending_count"] = 0
            state["last_bar_ms"] = newest_bar_ms
            pending_mood = ""
            pending_count = 0
            switched = True
            self._append_vol_hist(state, newest_bar_ms, info["vol_24h"], abs(info["ret_24h_pct"]) / 100.0)
            self._save_state(state)
        elif newest_bar_ms > last_bar_ms and raw_mood != UNKNOWN:
            confirmed, pending_mood, pending_count, switched = _advance_state(
                state, raw_mood, newest_bar_ms, self._confirm_bars
            )
            self._append_vol_hist(state, newest_bar_ms, info["vol_24h"], abs(info["ret_24h_pct"]) / 100.0)
            self._save_state(state)

        reading = MoodReading(
            mood=confirmed,
            raw_mood=raw_mood,
            vol_24h=float(info["vol_24h"]),
            vol_percentile=float(info["vol_percentile"]),
            trend_dist_pct=float(info["trend_dist_pct"]),
            ret_24h_pct=float(info["ret_24h_pct"]),
            normal_move_pct=float(info["normal_move_pct"]),
            bar_time_ms=newest_bar_ms,
            history_hours=int(info["history_hours"]),
            pending_mood=pending_mood,
            pending_count=pending_count,
            switched=switched,
        )
        self._cached = reading
        self._cached_at = now
        return reading

    @staticmethod
    def _append_vol_hist(state: dict, bar_ms: int, vol_24h: float, abs_ret_24h: float) -> None:
        hist = [
            row for row in (state.get("vol_hist") or [])
            if isinstance(row, (list, tuple)) and len(row) == 3 and int(row[0]) != int(bar_ms)
        ]
        hist.append([int(bar_ms), round(float(vol_24h), 8), round(float(abs_ret_24h), 8)])
        state["vol_hist"] = hist[-MAX_HISTORY_HOURS:]

    def current(self) -> str:
        """Return confirmed mood label, or ``UNKNOWN`` on outage."""
        return self.read().mood

    def switches(self) -> list[dict]:
        """Return recent confirmed mood transitions from the state store."""
        raw = self._load_state().get("switches") or []
        return [r for r in raw if isinstance(r, dict)]
