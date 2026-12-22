"""Tests for wolf/news/scorer.py — anti-hallucination text scoring foundation."""

from __future__ import annotations

import math

import pytest

from wolf.ai.base import LLMClient, NullLLMClient
from wolf.news.scorer import (
    TextScorer,
    breakeven_hit_rate,
    calibration_table,
    prompt_hash,
    verify_quote,
)


class _StubLLM(LLMClient):
    def __init__(self, responses: list[dict], model: str = "stub-v1") -> None:
        self._responses = list(responses)
        self._model = model
        self._idx = 0

    def complete(self, system: str, user: str, *, max_tokens: int = 1024) -> str:
        return ""

    def complete_json(self, system: str, user: str, schema: dict, *, max_tokens: int = 1024) -> dict:
        out = self._responses[self._idx % len(self._responses)]
        self._idx += 1
        return out


def test_verified_quote_returns_from_data_and_product_signal():
    text = "Solana Foundation announces major mainnet validator upgrade tomorrow."
    llm = _StubLLM([{
        "score": 2,
        "relevance": 0.9,
        "novelty": 0.8,
        "exact_quote": "major mainnet validator upgrade",
    }])
    res = TextScorer(llm).score("SOL", text)
    assert res.fact_tag == "[FROM DATA]"
    assert res.quote_verified is True
    assert res.rejected_reason == ""
    assert math.isclose(res.signal, 2 * 0.9 * 0.8, abs_tol=1e-4)
    assert res.prompt_hash == prompt_hash()
    assert res.model_version == "stub-v1"
    assert res.scored_at


def test_hallucinated_quote_is_caught_zeroed_and_tagged_guess():
    text = "Ethereum core developers scheduled a routine meeting."
    llm = _StubLLM([{
        "score": 2,
        "relevance": 1.0,
        "novelty": 1.0,
        "exact_quote": "SEC approves spot ETH staking",
    }])
    res = TextScorer(llm).score("ETH", text)
    assert res.quote_verified is False
    assert res.signal == 0.0
    assert res.fact_tag == "[GUESS]"
    assert res.rejected_reason == "quote_not_found"


def test_single_word_or_too_short_quote_cannot_pass_the_lie_detector():
    text = "Bitcoin rally continues after ETF inflows."
    assert verify_quote("Bitcoin", text) is False
    assert verify_quote("ETF in", text) is False
    assert verify_quote("  bitcoin   rally ", text) is True


def test_multi_run_sign_disagreement_marks_unclear_and_zeroes_signal():
    text = "XRP faces renewed scrutiny even as payment volume rises sharply."
    llm = _StubLLM([
        {"score": 1, "relevance": 0.9, "novelty": 0.7, "exact_quote": "payment volume rises sharply"},
        {"score": -1, "relevance": 0.9, "novelty": 0.7, "exact_quote": "faces renewed scrutiny"},
    ])
    res = TextScorer(llm, repeats=2).score("XRP", text)
    assert res.unclear is True
    assert res.signal == 0.0
    assert res.fact_tag == "[GUESS]"
    assert res.rejected_reason == "runs_disagreed"
    assert res.runs == 2


def test_prompt_hash_and_model_version_are_stamped_even_on_rejection():
    res = TextScorer(NullLLMClient(), model_version="none-1").score("BTC", "Some text here.")
    assert res.rejected_reason == "llm_unavailable"
    assert res.fact_tag == "[GUESS]"
    assert res.prompt_hash == prompt_hash()
    assert len(res.prompt_hash) == 12
    assert res.model_version == "none-1"


def test_calibration_table_reports_measured_hit_rate_per_non_empty_bucket():
    records = [
        {"signal": 0.2, "correct": True, "r": 0.5},
        {"signal": -0.4, "correct": False, "r": -1.0},
        {"signal": 1.7, "correct": True, "r": 1.5},
        {"signal": 1.8, "correct": True, "r": 1.0},
    ]
    rows = calibration_table(records)
    assert len(rows) == 2
    assert rows[0] == {"bucket": "0.0-0.5", "n": 2, "measured_hit_rate_pct": 50.0, "mean_r": -0.25}
    assert rows[1] == {"bucket": "1.5-2.0", "n": 2, "measured_hit_rate_pct": 100.0, "mean_r": 1.25}


def test_breakeven_hit_rate_matches_exact_cost_formula():
    assert math.isclose(breakeven_hit_rate(1.0, 1.0, 0.10), 55.0, abs_tol=1e-9)
    assert math.isclose(breakeven_hit_rate(2.0, 1.0, 0.10), 36.6666666667, abs_tol=1e-6)
    with pytest.raises(ValueError):
        breakeven_hit_rate(0.0, 1.0, 0.10)
