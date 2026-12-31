"""Anti-hallucination text scorer foundation (measurement-only).

Implements the disciplined LLM-for-text rules from the trading guides:

* **Narrow text task:** turn one piece of text for one asset into
  ``score (-2..+2) x relevance (0..1) x novelty (0..1)``.
* **Exact-quote lie detector:** every non-zero score must carry a verbatim
  multi-word quote from the source text. Plain code verifies it; a missing or
  too-short quote zeroes the signal and tags it ``[GUESS]``.
* **Version stamping:** every score records ``prompt_hash``, ``model_version``
  and UTC ``scored_at`` so a changed prompt never pools with old records.
* **Disagreement check:** when ``repeats >= 2`` and verified non-zero runs
  disagree in sign, the item is marked ``unclear`` and zeroed — skipping is free.
* **Calibration helper:** compare stated signal buckets against measured hit
  rates and compute exact break-even hit rate after costs.

This module is **NOT wired into Screener or Tracker** (Rule 1 & Rule 4). It is
a pure measurement foundation for future forward-only text experiments.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from wolf.ai.base import LLMClient

PROMPT_VERSION = "v1"

_SYSTEM_PROMPT = (
    "You read one news/text item for a single crypto asset and return JSON only.\n"
    "Score ONLY from the supplied text — do not use memory or speculate.\n"
    "Fields:\n"
    "- score: integer from -2 (clearly bearish) to +2 (clearly bullish); 0 if neutral or unrelated.\n"
    "- relevance: float 0.0 to 1.0 (how directly this text is about the asset).\n"
    "- novelty: float 0.0 to 1.0 (1.0 if fresh catalyst/news, 0.0 if recycled/old news).\n"
    "- exact_quote: one verbatim phrase (at least 2 words, >= 8 chars) copied directly from the text "
    "that supports your score. Leave empty if score is 0."
)

SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": -2, "maximum": 2},
        "relevance": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "novelty": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "exact_quote": {"type": "string"},
    },
    "required": ["score", "relevance", "novelty", "exact_quote"],
    "additionalProperties": False,
}

_SIGNAL_BUCKETS: tuple[tuple[float, float], ...] = (
    (0.0, 0.5),
    (0.5, 1.0),
    (1.0, 1.5),
    (1.5, 2.01),
)


def prompt_hash() -> str:
    """Short deterministic SHA-256 fingerprint of ``_SYSTEM_PROMPT``."""
    return hashlib.sha256(_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:12]


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def verify_quote(quote: str, source_text: str) -> bool:
    """Check that ``quote`` is a verbatim multi-word snippet inside ``source_text``.

    Single words or tickers are rejected (>= 8 chars and >= 2 words required) so
    the lie detector cannot be satisfied by simply echoing the coin name.
    """
    norm_quote = _normalise(quote)
    if len(norm_quote) < 8 or len(norm_quote.split()) < 2:
        return False
    norm_source = _normalise(source_text)
    return norm_quote in norm_source


def breakeven_hit_rate(win_pct: float, loss_pct: float, cost_pct: float) -> float:
    """Break-even win rate (%) for a trade winning ``win_pct``, losing ``loss_pct``,
    and paying ``cost_pct`` round-trip cost: ``(L + c) / (W + L) * 100``.
    """
    if win_pct <= 0 or loss_pct <= 0:
        raise ValueError("win_pct and loss_pct must be positive")
    raw = (loss_pct + cost_pct) / (win_pct + loss_pct) * 100.0
    return max(0.0, min(100.0, raw))


def _clamp_int(val: Any, lo: int, hi: int) -> int:
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return 0
    return max(lo, min(hi, n))


def _clamp_float(val: Any, lo: float, hi: float) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(f):
        return 0.0
    return max(lo, min(hi, f))


@dataclass(frozen=True)
class ScoredText:
    asset: str
    score: int
    relevance: float
    novelty: float
    signal: float
    exact_quote: str
    quote_verified: bool
    fact_tag: str
    rejected_reason: str
    prompt_hash: str
    model_version: str
    scored_at: str
    runs: int
    unclear: bool


class TextScorer:
    """Scores one text snippet for one asset with quote verification and stamping."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        model_version: str = "",
        repeats: int = 1,
        max_tokens: int = 256,
    ) -> None:
        self._llm = llm
        self._model_version = model_version or str(getattr(llm, "_model", "") or "")
        self._repeats = max(1, int(repeats))
        self._max_tokens = max_tokens

    def _base(
        self,
        asset: str,
        *,
        score: int = 0,
        relevance: float = 0.0,
        novelty: float = 0.0,
        signal: float = 0.0,
        exact_quote: str = "",
        quote_verified: bool = False,
        fact_tag: str = "[GUESS]",
        rejected_reason: str = "",
        runs: int = 0,
        unclear: bool = False,
    ) -> ScoredText:
        return ScoredText(
            asset=asset.upper(),
            score=score,
            relevance=relevance,
            novelty=novelty,
            signal=signal,
            exact_quote=exact_quote,
            quote_verified=quote_verified,
            fact_tag=fact_tag,
            rejected_reason=rejected_reason,
            prompt_hash=prompt_hash(),
            model_version=self._model_version,
            scored_at=datetime.now(timezone.utc).isoformat(),
            runs=runs,
            unclear=unclear,
        )

    def score(self, asset: str, text: str) -> ScoredText:
        """Score ``text`` for ``asset``; never raises on bad LLM responses."""
        if not (text or "").strip():
            return self._base(asset, rejected_reason="empty_text")
        if not self._llm.available:
            return self._base(asset, rejected_reason="llm_unavailable")

        user_prompt = f"ASSET: {asset.upper()}\nTEXT:\n{text.strip()}"
        verified_runs: list[tuple[int, float, float, str, bool]] = []
        quote_failures = 0

        for _ in range(self._repeats):
            try:
                raw = self._llm.complete_json(
                    _SYSTEM_PROMPT,
                    user_prompt,
                    SCORE_SCHEMA,
                    max_tokens=self._max_tokens,
                )
            except Exception:
                raw = {}
            if not isinstance(raw, dict) or not raw:
                continue

            s = _clamp_int(raw.get("score"), -2, 2)
            rel = _clamp_float(raw.get("relevance"), 0.0, 1.0)
            nov = _clamp_float(raw.get("novelty"), 0.0, 1.0)
            quote = str(raw.get("exact_quote") or "").strip()

            if s != 0:
                if not verify_quote(quote, text):
                    quote_failures += 1
                    continue
                verified_runs.append((s, rel, nov, quote, True))
            else:
                verified_runs.append((0, rel, nov, quote, verify_quote(quote, text) if quote else False))

        if not verified_runs:
            reason = "quote_not_found" if quote_failures > 0 else "empty_response"
            return self._base(asset, rejected_reason=reason, runs=self._repeats)

        nonzero_signs = {1 if r[0] > 0 else -1 for r in verified_runs if r[0] != 0}
        if self._repeats >= 2 and len(nonzero_signs) > 1:
            return self._base(
                asset,
                rejected_reason="runs_disagreed",
                runs=self._repeats,
                unclear=True,
            )

        mean_score = sum(r[0] for r in verified_runs) / len(verified_runs)
        mean_rel = sum(r[1] for r in verified_runs) / len(verified_runs)
        mean_nov = sum(r[2] for r in verified_runs) / len(verified_runs)
        mean_sig = round(
            sum(r[0] * r[1] * r[2] for r in verified_runs) / len(verified_runs),
            4,
        )
        lead_quote = next((r[3] for r in verified_runs if r[4]), "")
        has_verified = any(r[4] for r in verified_runs)

        return self._base(
            asset,
            score=int(round(mean_score)),
            relevance=round(mean_rel, 4),
            novelty=round(mean_nov, 4),
            signal=mean_sig,
            exact_quote=lead_quote,
            quote_verified=has_verified,
            fact_tag="[FROM DATA]",
            rejected_reason="",
            runs=self._repeats,
            unclear=False,
        )


def calibration_table(records: Sequence[dict]) -> list[dict]:
    """Bucket resolved records by ``|signal|`` and report measured hit rates.

    Each record is ``{"signal": float, "correct": bool, "r": Optional[float]}``.
    Empty buckets are omitted so callers never mistake missing data for 0%.
    """
    rows: list[dict] = []
    for lo, hi in _SIGNAL_BUCKETS:
        bucket = [
            rec for rec in records
            if lo <= abs(float(rec.get("signal", 0.0))) < hi
        ]
        if not bucket:
            continue
        hits = sum(1 for rec in bucket if bool(rec.get("correct")))
        r_vals = [float(rec["r"]) for rec in bucket if rec.get("r") is not None]
        label_hi = 2.0 if hi > 2.0 else hi
        rows.append({
            "bucket": f"{lo:.1f}-{label_hi:.1f}",
            "n": len(bucket),
            "measured_hit_rate_pct": round(hits / len(bucket) * 100.0, 1),
            "mean_r": round(sum(r_vals) / len(r_vals), 4) if r_vals else None,
        })
    return rows
