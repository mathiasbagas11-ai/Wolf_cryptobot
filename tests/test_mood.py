"""Tests for wolf/mood.py, monitor-only stamping, /diag by_mood, and /mood."""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from wolf import mood
from wolf.config import Settings
from wolf.detectors.base import Detector, SignalCandidate
from wolf.diagnose import diagnose, render_digest
from wolf.models import Candle, Status
from wolf.notify.commands import CommandRouter
from wolf.notify.telegram import TelegramNotifier
from wolf.screener import Screener
from wolf.tracker import Tracker


def _series_from_closes(closes: list[float], start_ms: int = 1_700_000_000_000) -> list[Candle]:
    return [
        Candle(time=start_ms + i * 3_600_000, open=c, high=c * 1.002, low=c * 0.998, close=c, volume=100.0)
        for i, c in enumerate(closes)
    ]


def test_classify_raw_mood_covers_unknown_sideways_trending_choppy_and_crash():
    # Too short -> UNKNOWN
    assert mood.classify_raw_mood([100.0] * 100)["raw_mood"] == mood.UNKNOWN

    # Calm alternating micro-moves around 100 -> SIDEWAYS
    sideways = [100.0 * (1.001 if i % 2 == 0 else 0.999) for i in range(250)]
    res_sw = mood.classify_raw_mood(sideways)
    assert res_sw["raw_mood"] == mood.SIDEWAYS

    # Smooth steady rally well above SMA200 with low vol percentile -> TRENDING
    # Early bars slightly noisier so ending steady climb stays below 80th vol percentile.
    trending = []
    px = 100.0
    for i in range(250):
        step = 0.0015 if i < 200 else 0.0010
        wobble = (0.004 if i % 2 == 0 else -0.004) if i < 180 else 0.0
        px *= 1.0 + step + wobble
        trending.append(px)
    res_tr = mood.classify_raw_mood(trending)
    assert res_tr["raw_mood"] == mood.TRENDING
    assert res_tr["trend_dist_pct"] >= mood.TREND_BAND_PCT

    # Calm history followed by sharp back-and-forth swings (net 24h near 0) -> CHOPPY
    choppy = [100.0 * (1.001 if i % 2 == 0 else 0.999) for i in range(226)]
    for i in range(24):
        choppy.append(100.0 if i == 23 else 100.0 * (1.02 if i % 2 == 0 else 0.98))
    res_ch = mood.classify_raw_mood(choppy)
    assert res_ch["raw_mood"] == mood.CHOPPY
    assert res_ch["vol_percentile"] >= mood.CHOPPY_VOL_PERCENTILE

    # Calm history followed by sharp 24h selloff -> CRASH
    crash = [100.0 * (1.001 if i % 2 == 0 else 0.999) for i in range(226)]
    for i in range(1, 25):
        crash.append(100.0 * (1.0 - 0.005 * i))
    res_cr = mood.classify_raw_mood(crash)
    assert res_cr["raw_mood"] == mood.CRASH
    assert res_cr["ret_24h_pct"] < -mood.CRASH_MOVE_MULT * res_cr["normal_move_pct"]


def test_apply_hysteresis_ignores_single_bar_spike_and_switches_on_two():
    raws = [mood.SIDEWAYS, mood.SIDEWAYS, mood.CHOPPY, mood.SIDEWAYS, mood.CHOPPY, mood.CHOPPY, mood.UNKNOWN, mood.TRENDING, mood.TRENDING]
    assert mood.apply_hysteresis(raws, confirm_bars=2) == [
        mood.SIDEWAYS,
        mood.SIDEWAYS,
        mood.SIDEWAYS,  # 1-bar spike ignored
        mood.SIDEWAYS,
        mood.SIDEWAYS,  # 1st CHOPPY pending
        mood.CHOPPY,    # 2nd consecutive CHOPPY confirmed
        mood.CHOPPY,    # UNKNOWN holds prior confirmed
        mood.CHOPPY,    # 1st TRENDING pending
        mood.TRENDING,  # 2nd consecutive TRENDING confirmed
    ]


def test_provider_does_not_double_count_same_closed_bar_and_persists_history(store):
    hour_ms = 3_600_000
    base_ms = 1_700_000_000_000 - (1_700_000_000_000 % hour_ms)
    # Build 260 calm closed hourly bars.
    calm = [100.0 * (1.001 if i % 2 == 0 else 0.999) for i in range(260)]
    bars = _series_from_closes(calm, start_ms=base_ms)

    class _ClockClient:
        def __init__(self, series):
            self.series = series

        def get_klines(self, symbol, interval="1h", limit=300):
            return list(self.series[-limit:])

    client = _ClockClient(bars)
    now_s = (bars[-1].time + hour_ms + 60_000) / 1000.0
    provider = mood.MarketMoodProvider(client, store=store, ttl_min=0, clock=lambda: now_s)

    r1 = provider.read(force=True)
    assert r1.mood == mood.SIDEWAYS

    # Append one choppy spike hour -> pending 1/2, confirmed still SIDEWAYS even after 3 polls.
    spike_px = 100.0
    for j in range(12):
        spike_px = 103.0 if j % 2 == 0 else 97.0
        bars.append(Candle(time=bars[-1].time + hour_ms, open=100.0, high=104.0, low=96.0, close=spike_px, volume=200.0))
    # Force-step one single bar first via a fresh choppy window copy.
    one_bar = list(bars[:260]) + [
        Candle(time=bars[259].time + hour_ms, open=100.0, high=108.0, low=92.0, close=105.0, volume=500.0)
    ]
    client.series = one_bar
    now_s = (one_bar[-1].time + hour_ms + 60_000) / 1000.0
    p_first = provider.read(force=True)
    assert p_first.raw_mood == mood.CHOPPY
    assert p_first.mood == mood.SIDEWAYS
    assert p_first.pending_mood == mood.CHOPPY and p_first.pending_count == 1

    # Calling again on the exact same closed bar_ms must NOT advance to confirmed!
    p_repeat = provider.read(force=True)
    assert p_repeat.mood == mood.SIDEWAYS
    assert p_repeat.pending_count == 1

    # Next new closed bar agreeing with CHOPPY flips confirmed to CHOPPY and logs the switch.
    two_bar = list(one_bar) + [
        Candle(time=one_bar[-1].time + hour_ms, open=105.0, high=110.0, low=95.0, close=102.0, volume=500.0)
    ]
    client.series = two_bar
    now_s = (two_bar[-1].time + hour_ms + 60_000) / 1000.0
    p_second = provider.read(force=True)
    assert p_second.mood == mood.CHOPPY
    assert p_second.switched is True
    sw = provider.switches()
    assert len(sw) == 1 and sw[0]["from"] == mood.SIDEWAYS and sw[0]["to"] == mood.CHOPPY

    # History persisted in store.
    saved = store.read(mood.MOOD_STATE_KEY, default={})
    assert len(saved.get("vol_hist") or []) >= 2


def test_provider_fails_open_on_exchange_error(store):
    class _BrokenClient:
        def get_klines(self, *a, **kw):
            raise RuntimeError("venue down")

    provider = mood.MarketMoodProvider(_BrokenClient(), store=store)
    r = provider.read(force=True)
    assert r.mood == mood.UNKNOWN and r.raw_mood == mood.UNKNOWN


def test_screener_stamps_market_mood_without_blocking_or_changing_score(store, fake_client):
    class _AlwaysLong(Detector):
        name = "TEST"
        timeframe = "15m"

        def evaluate(self, symbol, candles, context=None, features=None):
            px = candles[-1].close
            return SignalCandidate(
                symbol=symbol, signal_type="SCREENER", direction="LONG",
                entry_price=px, tp=px * 1.06, sl=px * 0.98,
                score=85, strategy="MOMENTUM", entry_mode="MOMENTUM_NOW",
            )

    class _MoodStub:
        def current(self):
            return mood.CHOPPY

    fake_client.klines["BTCUSDT"] = _series_from_closes([100.0] * 40)
    fake_client.prices["BTCUSDT"] = 100.0
    tracker = Tracker(store, fake_client, Settings().tracker)
    screener = Screener(
        fake_client, tracker, [_AlwaysLong()],
        universe=["BTCUSDT"], mood_provider=_MoodStub(), max_cost_r=0.5,
    )
    sigs = screener.run_cycle()
    assert len(sigs) == 1
    assert sigs[0].market_mood == mood.CHOPPY
    assert sigs[0].score == 85

    # Signal card shows monitor-only Mood line.
    notifier = TelegramNotifier(Settings().telegram)
    card = notifier._signal_card(sigs[0])
    assert "Mood: CHOPPY" in card and "monitor" in card


def test_diagnose_keeps_by_mood_empty_historically_and_grades_when_stamped(store, fake_client):
    tracker = Tracker(store, fake_client, Settings().tracker)
    now = datetime.now(timezone.utc)

    def _add(sym: str, r_val: float, mood_label: str = "", idx: int = 0):
        t = (now - timedelta(hours=idx + 1)).isoformat()
        s = tracker.record_signal(
            symbol=sym, signal_type="SCREENER", direction="LONG",
            entry_price=100.0, tp=106.0, sl=98.0, score=85,
            strategy="MOMENTUM", market_mood=mood_label,
        )
        s.status = Status.TP_HIT.value if r_val > 0 else Status.SL_HIT.value
        s.r_multiple = r_val
        s.pnl_pct = r_val * 2.0
        s.resolved_at = t
        s.exit_time = t
        s.created_at = (now - timedelta(hours=idx + 2)).isoformat()
        return s

    # 1. Historical window without mood labels keeps by_mood empty and n_family unchanged.
    old_rows = [_add(f"OLD{i}USDT", 1.0 if i % 2 == 0 else -1.0, "", i) for i in range(4)]
    store.write("signal_outcomes", [r.to_dict() for r in old_rows])
    d_old = diagnose(tracker, window_hours=48.0)
    assert d_old["by_mood"] == {}
    assert d_old["mood_edge"] is None
    assert "mood:" not in render_digest(d_old)

    # 2. Mixed window (historical archive rows + newly stamped rows) populates by_mood + mood:CALM-STRESS inside BH-FDR.
    stamped = [
        _add("AUSDT", 1.5, mood.TRENDING, 0),
        _add("BUSDT", 0.8, mood.SIDEWAYS, 1),
        _add("CUSDT", -1.0, mood.CHOPPY, 2),
        _add("DUSDT", -1.0, mood.CRASH, 3),
    ]
    store.write("signal_outcomes", [r.to_dict() for r in stamped])
    d_mood = diagnose(tracker, window_hours=48.0)
    assert set(d_mood["by_mood"].keys()) == {
        mood.TRENDING, mood.SIDEWAYS, mood.CHOPPY, mood.CRASH, "NO_MOOD"
    }
    assert "p_adj" in d_mood["by_mood"][mood.TRENDING]
    assert d_mood["mood_edge"] is not None
    assert d_mood["mood_edge"]["gap_r"] > 0
    assert "p_adj" in d_mood["mood_edge"]
    digest = render_digest(d_mood)
    assert "mood:TRENDING" in digest
    assert "mood:CALM-STRESS" in digest


def test_mood_telegram_command_renders_card_and_handles_missing_provider():
    class _StubProvider:
        def read(self, force=False):
            return mood.MoodReading(
                mood=mood.SIDEWAYS, raw_mood=mood.CHOPPY, vol_24h=0.012,
                vol_percentile=84.0, trend_dist_pct=0.5, ret_24h_pct=-0.4,
                normal_move_pct=1.8, bar_time_ms=1_766_000_000_000,
                history_hours=240, pending_mood=mood.CHOPPY, pending_count=1,
            )

        def switches(self):
            return [{"at": "2026-12-22T01:00+00:00", "from": "TRENDING", "to": "SIDEWAYS"}]

    router = CommandRouter(SimpleNamespace(settings=Settings(), mood_provider=_StubProvider()))
    assert "/mood" in router.handle("/help")
    out = router.handle("/mood")
    assert "MARKET MOOD | BTCUSDT 1h | SIDEWAYS" in out
    assert "pending CHOPPY 1/2" in out
    assert "TRENDING-&gt;SIDEWAYS" in out

    router_none = CommandRouter(SimpleNamespace(settings=Settings(), mood_provider=None))
    assert "belum aktif" in router_none.handle("/mood")
