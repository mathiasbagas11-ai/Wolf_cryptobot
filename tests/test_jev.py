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
