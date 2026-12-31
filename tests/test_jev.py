"""Tests for wolf/jev.py and the /jev Telegram evaluator command."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from wolf import jev
from wolf.config import Settings
from wolf.notify.commands import CommandRouter


class _FakeResp:
    def __init__(self, status_code: int, body: dict | str) -> None:
        self.status_code = status_code
        self._body = body
        self.text = body if isinstance(body, str) else ""

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class _FakeSession:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return self._resp


def _sample_diag(*, net_r: float = -0.11, mean_r: float = -0.02, strat_padj: float = 1.0,
                 mean_open: float = 5.6, eff_n_floor: int = 80, traded: int = 456,
                 ai_gap: float = 0.05, ai_padj: float = 1.0,
                 combo_net: float = 0.003, combo_padj: float = 1.0,
                 flags: list[str] | None = None,
                 collector_status: dict | None = None) -> dict:
    return {
        "window_hours": 720.0,
        "sample": {"traded": traded},
        "overall": {"mean_r": mean_r, "net_r": net_r},
        "by_strategy": {
            "MOMENTUM": {"p_adj": strat_padj},
            "SCALP": {"p_adj": 1.0},
        },
        "concurrency": {"mean_open": mean_open, "eff_n_floor": eff_n_floor},
        "ai_edge": {"gap_r": ai_gap, "p_adj": ai_padj},
        "by_combo": {"COMBO": {"measured_net_r": combo_net, "net_r": combo_net - 0.02}},
        "combo_edge": {"gap_r": 0.12, "p_adj": combo_padj},
        "flags": list(flags or []),
        "collector_status": dict(collector_status or {}),
    }


def _all_answers(*, real_money: str = "pause", overrides: dict | None = None) -> dict:
    answers = {
        "overall_net_positive": {"type": "noul", "noul": 0.05},
        "costs_worsen_result": {"type": "noul", "noul": 0.96},
        "any_strategy_significant": {"type": "noul", "noul": 0.04},
        "trades_overlap": {"type": "noul", "noul": 0.95},
        "ai_confirm_significant": {"type": "noul", "noul": 0.08},
        "combo_net_positive": {"type": "noul", "noul": 0.88},
        "combo_gap_significant": {"type": "noul", "noul": 0.07},
        "has_warning_flags": {"type": "noul", "noul": 0.12},
        "real_money_action": {
            "type": "choice",
            "choice": real_money,
            "confidence": 0.91,
            "probabilities": {"pause": 0.91, "small_test": 0.07, "full_size": 0.02},
        },
    }
    if overrides:
        answers.update(overrides)
    return {"model": "jev-1.16.0", "answers": answers, "usage": {"input_tokens": 512, "output_tokens": 42}}


def test_query_system_one_sends_bearer_auth_and_typesafe_payload():
    sess = _FakeSession(_FakeResp(200, _all_answers()))
    out = jev.query_system_one(
        "WOLF-DIAG v1",
        jev.DIAG_QUESTIONS,
        api_key="ts_secret",
        model="jev-1.16.0",
        base_url="https://api.typesafe.ai/",
        session=sess,
    )
    assert out["model"] == "jev-1.16.0"
    assert len(sess.calls) == 1
    call = sess.calls[0]
    assert call["url"] == "https://api.typesafe.ai/v1/systemone"
    assert call["headers"]["Authorization"] == "Bearer ts_secret"
    assert call["json"]["model"] == "jev-1.16.0"
    assert call["json"]["state"] == "WOLF-DIAG v1"
    for qid, _ in jev.CHECK_LABELS:
        q = call["json"]["questions"][qid]
        assert q["type"] == "noul"
        assert set(q["criteria"].keys()) == {"true", "false"}


def test_query_system_one_surfaces_provider_error_message_on_http_failure():
    sess = _FakeSession(_FakeResp(401, {"error": {"message": "Invalid API key"}}))
    with pytest.raises(jev.JevError, match="HTTP 401: Invalid API key"):
        jev.query_system_one("state", {"q": {"type": "noul", "instructions": "Ok?"}}, api_key="bad", session=sess)


def test_wolf_ground_truth_matches_losing_and_significant_diag_books():
    losing = jev.wolf_ground_truth(_sample_diag(flags=["TELEGRAM_TOKEN_SHARED(x5)"]))
    assert losing["overall_net_positive"] is False
    assert losing["costs_worsen_result"] is True
    assert losing["any_strategy_significant"] is False
    assert losing["trades_overlap"] is True
    assert losing["ai_confirm_significant"] is False
    assert losing["combo_net_positive"] is True
    assert losing["combo_gap_significant"] is False
    assert losing["has_warning_flags"] is True
    assert losing["real_money_action"] == "pause"

    winning = jev.wolf_ground_truth(_sample_diag(
        net_r=0.18, mean_r=0.25, strat_padj=0.02, combo_padj=0.01,
        collector_status={"whale": {"state": "fresh"}},
    ))
    assert winning["overall_net_positive"] is True
    assert winning["any_strategy_significant"] is True
    assert winning["combo_gap_significant"] is True
    assert winning["has_warning_flags"] is False
    assert winning["real_money_action"] == "small_test"


def test_evaluate_diag_counts_agreements_disagreements_and_uncertain_nouls():
    diag = _sample_diag()
    payload = _all_answers(overrides={
        "any_strategy_significant": {"type": "noul", "noul": 0.85},  # disagrees (Wolf False)
        "combo_net_positive": {"type": "noul", "noul": 0.50},        # uncertain (RAGU)
    })
    sess = _FakeSession(_FakeResp(200, payload))
    rep = jev.evaluate_diag(diag, "WOLF-DIAG v1", api_key="k", session=sess)
    assert rep["agreed"] == 6
    assert rep["disagreed"] == 1
    assert rep["uncertain"] == 1
    card = jev.render_eval(rep)
    assert "6/8 cocok · 1 beda · 1 ragu" in card
    assert "BEDA" in card and "?" in card
    assert "Jev: pause (conf 0.91) | Wolf: pause" in card
    assert "tidak menyentuh sinyal" in card


def test_ask_diag_maps_noul_probability_to_ya_ragu_and_tidak():
    for prob, expected in ((0.89, "YA"), (0.50, "RAGU"), (0.12, "TIDAK")):
        sess = _FakeSession(_FakeResp(200, {
            "model": "jev-1.16.0",
            "answers": {"user_question": {"type": "noul", "noul": prob}},
            "usage": {"input_tokens": 120},
        }))
        rep = jev.ask_diag("Biaya bikin rugi?", "WOLF-DIAG v1", 720.0, api_key="k", session=sess)
        assert rep["label"] == expected
        card = jev.render_ask(rep)
        assert f"{expected} (noul {prob:.2f})" in card


def test_jev_command_explains_missing_api_key_without_calling_network(monkeypatch):
    called = False

    def _boom(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("must not call API")

    monkeypatch.setattr(jev, "evaluate_diag", _boom)
    app = SimpleNamespace(settings=Settings(typesafe_api_key=""), tracker=None, analyze=None)
    out = CommandRouter(app).handle("/jev")
    assert "TYPESAFE_API_KEY" in out
    assert not called


def test_jev_and_jev_ask_route_through_telegram_commands_and_render_cards(monkeypatch):
    import wolf.app as app_mod
    import wolf.diagnose as diag_mod

    monkeypatch.setattr(app_mod, "ai_status", lambda app: {"available": False})
    monkeypatch.setattr(diag_mod, "diagnose", lambda *a, **kw: _sample_diag())
    monkeypatch.setattr(diag_mod, "render_digest", lambda d: "WOLF-DIAG v1 | stub")
    monkeypatch.setattr(
        jev,
        "evaluate_diag",
        lambda diag, digest, **kw: {
            "model": "jev-1.16.0",
            "usage": {"input_tokens": 300},
            "window_hours": diag["window_hours"],
            "checks": [{"id": "a", "label": "net > 0", "noul": 0.1, "jev": "TIDAK", "wolf": "TIDAK", "match": True}],
            "choice": {"jev": "pause", "confidence": 0.9, "probabilities": {}, "wolf": "pause"},
            "agreed": 1,
            "disagreed": 0,
            "uncertain": 0,
        },
    )
    monkeypatch.setattr(
        jev,
        "ask_diag",
        lambda q, digest, hrs, **kw: {
            "model": "jev-1.16.0",
            "usage": {"input_tokens": 200},
            "window_hours": hrs,
            "question": q,
            "noul": 0.92,
            "label": "YA",
        },
    )

    app = SimpleNamespace(settings=Settings(typesafe_api_key="k"), tracker=object(), analyze=None)
    router = CommandRouter(app)
    assert router.handle("/jev").startswith("<pre>JEV EVAL")
    ask_out = router.handle("/jev ask apakah biaya bikin rugi?")
    assert ask_out.startswith("<pre>JEV ASK")
    assert "YA (noul 0.92)" in ask_out
    assert "Pakai:" in router.handle("/jev ask")
    assert "Pakai:" in router.handle("/jev abc")


def test_typesafe_api_key_is_redacted_in_settings_describe():
    desc = Settings(typesafe_api_key="super-secret-token").describe()
    assert desc["typesafe_api_key"] is True
    assert "super-secret-token" not in str(desc)


# ── Per-signal monitor-only judge ("Hakim Stempel") tests ───────────────

def _signal_answers(
    *,
    verdict: str = "LAYAK",
    confidence: float = 0.84,
    worth: float = 0.81,
    trend: float = 0.90,
    cost: float = 0.85,
    evidence: float = 0.78,
    flow: float = 0.55,
) -> dict:
    return {
        "model": "jev-1.16.0",
        "answers": {
            "trend_aligned": {"type": "noul", "noul": trend},
            "cost_and_rr_clean": {"type": "noul", "noul": cost},
            "evidence_strong": {"type": "noul", "noul": evidence},
            "flow_supportive": {"type": "noul", "noul": flow},
            "worth_taking": {"type": "noul", "noul": worth},
            "signal_verdict": {
                "type": "choice",
                "choice": verdict,
                "confidence": confidence,
                "probabilities": {"LAYAK": 0.84, "RAGU": 0.11, "SKIP": 0.05},
            },
        },
        "usage": {"input_tokens": 310, "output_tokens": 35},
    }


def _sample_candidate(**overrides):
    from wolf.detectors.base import SignalCandidate

    defaults = dict(
        symbol="BTCUSDT",
        signal_type="SCREENER",
        direction="LONG",
        entry_price=100.0,
        sl=98.0,
        tp=106.0,
        score=86,
        strategy="MOMENTUM",
        confluence_level="HIGH",
        reasons=["Breakout above 50-bar high", "Volume 2.4x"],
        score_parts={"breakout": 40, "volume": 25, "trend": 21},
        timeframe="15m",
        entry_mode="MOMENTUM_NOW",
        spread_bps=2.0,
    )
    defaults.update(overrides)
    return SignalCandidate(**defaults)


def test_build_signal_state_computes_geometry_cost_onchain_and_recent_bars():
    from wolf.models import Candle

    cand = _sample_candidate(spread_bps=4.0, against_regime=True)
    ctx = SimpleNamespace(
        onchain_bias="SUPPORTS_LONG",
        whale_wallet_count=3,
        coinbase_premium_pct=0.05,
        whale_stance=lambda d: "WITH",
    )
    candles = [
        Candle(time=i * 900_000, open=100.0 + i, high=102.0 + i, low=99.0 + i, close=101.0 + i, volume=100.0 + i * 10)
        for i in range(6)
    ]
    state = jev.build_signal_state(cand, context=ctx, candles=candles, round_trip_bps=20.0, taker_fee_bps=5.0)
    assert state["symbol"] == "BTCUSDT"
    assert state["geometry"]["stop_pct"] == 2.0
    assert state["geometry"]["rr"] == 3.0
    # 2*5bps fee + 4bps spread = 14bps over 200bps stop = 0.07R
    assert state["geometry"]["est_cost_r"] == 0.07
    assert state["regime_and_flags"]["against_regime"] is True
    assert state["onchain"]["whale_stance"] == "WITH"
    assert state["recent_bars"]["bars"] == 5
    assert "change_pct" in state["recent_bars"]


def test_evaluate_signal_returns_verdict_confidence_score_and_compact_summary():
    sess = _FakeSession(_FakeResp(200, _signal_answers()))
    state = jev.build_signal_state(_sample_candidate())
    res = jev.evaluate_signal(state, api_key="ts_key", session=sess)
    assert res["verdict"] == "LAYAK"
    assert res["confidence"] == 84
    assert res["score"] == 0.81
    assert res["summary"] == "tren:YA · cost:YA · bukti:YA · flow:RAGU"
    assert res["checks"]["trend_aligned"] == 0.90
    assert res["checks"]["worth_taking"] == 0.81


def test_evaluate_signal_falls_back_to_worth_taking_when_choice_is_unrecognised():
    payload = _signal_answers(verdict="MAYBE", worth=0.18)
    sess = _FakeSession(_FakeResp(200, payload))
    res = jev.evaluate_signal({"symbol": "ETHUSDT"}, api_key="ts_key", session=sess)
    assert res["verdict"] == "SKIP"


def test_jev_signal_judge_never_raises_on_api_failure_and_marks_err():
    sess = _FakeSession(_FakeResp(503, {"error": {"message": "Upstream timeout"}}))
    judge = jev.JevSignalJudge("ts_key", session=sess)
    res = judge.judge(_sample_candidate())
    assert res["verdict"] == "ERR"
    assert res["confidence"] == 0
    assert res["score"] is None
    assert "HTTP 503: Upstream timeout" in res["summary"]


def test_jev_signal_judge_is_noop_when_api_key_is_blank():
    judge = jev.JevSignalJudge("")
    assert judge.available is False
    res = judge.judge(_sample_candidate())
    assert res["verdict"] == ""


def test_screener_stamps_jev_verdict_and_never_blocks_on_skip_or_error(tmp_path):
    from wolf.config import RiskSettings, TrackerSettings
    from wolf.detectors.base import Detector
    from wolf.models import Candle, Signal
    from wolf.screener import Screener
    from wolf.state import StateStore
    from wolf.tracker import Tracker

    class _StubDetector(Detector):
        name = "MOMENTUM"
        min_candles = 1

        def evaluate(self, symbol, candles, context=None, features=None):
            return _sample_candidate(symbol=symbol)

    class _StubClient:
        def get_klines(self, symbol, interval, limit):
            return [
                Candle(time=1_000_000 + i * 900_000, open=99.0, high=101.0, low=98.5, close=100.0, volume=100.0)
                for i in range(5)
            ]

        def get_price(self, symbol):
            return 100.0

        def get_book_tickers(self):
            return {"BTCUSDT": (99.99, 100.01)}

    class _SkipJudge:
        def judge(self, candidate, context=None, candles=()):
            return {
                "verdict": "SKIP",
                "confidence": 91,
                "score": 0.14,
                "summary": "tren:TIDAK · cost:YA · bukti:TIDAK · flow:TIDAK",
                "checks": {"trend_aligned": 0.12, "worth_taking": 0.14},
            }

    store = StateStore(str(tmp_path / "s1"))
    tracker = Tracker(store, _StubClient(), TrackerSettings())
    announced: list[Signal] = []
    notifier = SimpleNamespace(announce_signal=announced.append)
    screener = Screener(
        _StubClient(), tracker, [_StubDetector()],
        notifier=notifier,
        universe=["BTCUSDT"],
        jev_judge=_SkipJudge(),
        risk=RiskSettings(regime_filter_enabled=False),
        whale_veto_enabled=False,
    )
    signals = screener.run_cycle()
    assert len(signals) == 1
    sig = signals[0]
    assert sig.jev_verdict == "SKIP"
    assert sig.jev_confidence == 91
    assert sig.jev_score == 0.14
    assert "tren:TIDAK" in sig.jev_summary
    assert sig.jev_checks["trend_aligned"] == 0.12
    assert len(announced) == 1

    # Round-trip persistence & backward compatibility without jev_* keys.
    reloaded = Signal.from_dict(sig.to_dict())
    assert reloaded.jev_verdict == "SKIP"
    assert reloaded.jev_score == 0.14
    legacy_dict = {k: v for k, v in sig.to_dict().items() if not k.startswith("jev_")}
    legacy = Signal.from_dict(legacy_dict)
    assert legacy.jev_verdict == ""
    assert legacy.jev_score is None

    # A crashing judge must still let the signal through as ERR.
    class _CrashJudge:
        def judge(self, candidate, context=None, candles=()):
            raise RuntimeError("boom")

    store2 = StateStore(str(tmp_path / "s2"))
    tracker2 = Tracker(store2, _StubClient(), TrackerSettings())
    screener2 = Screener(
        _StubClient(), tracker2, [_StubDetector()],
        universe=["BTCUSDT"],
        jev_judge=_CrashJudge(),
        risk=RiskSettings(regime_filter_enabled=False),
        whale_veto_enabled=False,
    )
    signals2 = screener2.run_cycle()
    assert len(signals2) == 1
    assert signals2[0].jev_verdict == "ERR"
    assert "boom" in signals2[0].jev_summary


def test_telegram_signal_card_renders_jev_block_and_omits_when_empty():
    from wolf.config import TelegramSettings
    from wolf.models import Signal
    from wolf.notify.telegram import TelegramNotifier

    notifier = TelegramNotifier(TelegramSettings())
    plain = Signal(
        symbol="BTCUSDT", signal_type="SCREENER", direction="LONG",
        entry_price=100.0, tp=106.0, sl=98.0, score=85, strategy="MOMENTUM",
    )
    assert "Jev:" not in notifier._signal_card(plain)

    layak = Signal(
        symbol="BTCUSDT", signal_type="SCREENER", direction="LONG",
        entry_price=100.0, tp=106.0, sl=98.0, score=85, strategy="MOMENTUM",
        jev_verdict="LAYAK", jev_confidence=84, jev_score=0.81,
        jev_summary="tren:YA · cost:YA · bukti:YA · flow:RAGU",
    )
    card = notifier._signal_card(layak)
    assert "Jev: ✅ <b>LAYAK</b> (84% · noul 0.81) — <i>monitor</i>" in card
    assert "tren:YA · cost:YA · bukti:YA · flow:RAGU" in card

    err_sig = Signal(
        symbol="ETHUSDT", signal_type="SCREENER", direction="SHORT",
        entry_price=100.0, tp=94.0, sl=102.0, score=80, strategy="SCALP",
        jev_verdict="ERR", jev_summary="HTTP 429: rate limit",
    )
    err_card = notifier._signal_card(err_sig)
    assert "Jev: ⚠️ gagal nilai (HTTP 429: rate limit)" in err_card


def test_diagnose_scores_jev_buckets_layak_skip_gap_and_degraded_flag(tmp_path):
    from datetime import datetime, timedelta, timezone

    from wolf.config import TrackerSettings
    from wolf.diagnose import diagnose, render_digest
    from wolf.models import Signal, Status
    from wolf.state import StateStore
    from wolf.tracker import Tracker

    now = datetime.now(timezone.utc)

    def _outcome(idx: int, jev_verdict: str, status: Status, r_mult: float) -> dict:
        created = (now - timedelta(hours=idx * 3 + 2)).isoformat()
        resolved = (now - timedelta(hours=idx * 3 + 1)).isoformat()
        return Signal(
            id=f"SIG_{idx}",
            symbol=f"COIN{idx}USDT",
            signal_type="SCREENER",
            direction="LONG",
            entry_price=100.0,
            tp=106.0,
            sl=98.0,
            score=85,
            strategy="MOMENTUM",
            created_at=created,
            activated=True,
            activated_at=created,
            resolved_at=resolved,
            exit_time=resolved,
            status=status.value,
            pnl_pct=r_mult * 2.0,
            r_multiple=r_mult,
            spread_bps=2.0,
            jev_verdict=jev_verdict,
        ).to_dict()

    # 1. Historical window without any Jev labels keeps by_jev_verdict empty.
    store_old = StateStore(str(tmp_path / "old"))
    store_old.write("signal_outcomes", [_outcome(i, "", Status.TP_HIT, 1.0) for i in range(4)])
    tracker_old = Tracker(store_old, None, TrackerSettings())
    d_old = diagnose(tracker_old, window_hours=720)
    assert d_old["by_jev_verdict"] == {}
    assert d_old["jev_edge"] is None
    assert "jev:" not in render_digest(d_old)

    # 2. Mixed LAYAK vs SKIP window populates buckets, contrast gap, and digest lines.
    rows = (
        [_outcome(i, "LAYAK", Status.TP_HIT, 1.0 + 0.15 * (i % 3)) for i in range(1, 7)]
        + [_outcome(i, "SKIP", Status.SL_HIT, -1.0 + 0.10 * (i % 2)) for i in range(7, 13)]
    )
    store_jev = StateStore(str(tmp_path / "jev"))
    store_jev.write("signal_outcomes", rows)
    tracker_jev = Tracker(store_jev, None, TrackerSettings())
    d_jev = diagnose(tracker_jev, window_hours=720)
    assert set(d_jev["by_jev_verdict"].keys()) == {"LAYAK", "SKIP"}
    assert "p_adj" in d_jev["by_jev_verdict"]["LAYAK"]
    assert d_jev["jev_edge"] is not None
    assert d_jev["jev_edge"]["gap_r"] > 0
    assert "p_adj" in d_jev["jev_edge"]
    digest = render_digest(d_jev)
    assert "jev:LAYAK" in digest
    assert "jev:SKIP" in digest
    assert "jev:LAYAK-SKIP" in digest
    assert "jev      LAYAK=6 SKIP=6" in digest

    # 3. High Jev error rate raises JEV_DEGRADED flag.
    err_rows = [_outcome(i, "ERR", Status.SL_HIT, -1.0) for i in range(1, 5)] + [
        _outcome(5, "LAYAK", Status.TP_HIT, 1.0)
    ]
    store_err = StateStore(str(tmp_path / "err"))
    store_err.write("signal_outcomes", err_rows)
    tracker_err = Tracker(store_err, None, TrackerSettings())
    d_err = diagnose(tracker_err, window_hours=720)
    assert any(f.startswith("JEV_DEGRADED(4/5=80%)") for f in d_err["flags"])


def test_jev_signal_monitor_env_flag_and_app_wiring(monkeypatch, tmp_path):
    from wolf.app import build_application

    monkeypatch.setenv("JEV_SIGNAL_MONITOR", "false")
    assert Settings.from_env().jev_signal_monitor is False

    app_on = build_application(Settings(
        state_dir=str(tmp_path / "on"),
        typesafe_api_key="ts_live",
        jev_signal_monitor=True,
    ))
    assert app_on.screener._jev_judge is not None
    assert app_on.screener._jev_judge.available is True

    app_off = build_application(Settings(
        state_dir=str(tmp_path / "off"),
        typesafe_api_key="ts_live",
        jev_signal_monitor=False,
    ))
    assert app_off.screener._jev_judge is None

    app_nokey = build_application(Settings(
        state_dir=str(tmp_path / "nokey"),
        typesafe_api_key="",
        jev_signal_monitor=True,
    ))
    assert app_nokey.screener._jev_judge is None

