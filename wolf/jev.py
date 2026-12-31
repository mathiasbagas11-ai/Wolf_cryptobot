"""TypeSafe Jev evaluator for diagnostic cards (``/jev``) and signal monitoring.

Calls TypeSafe's System One API (``POST /v1/systemone``) with typed ``noul``
(yes/no probability in ``[0, 1]``) and ``choice`` primitives:

* ``/jev`` — on-demand audit of the rendered ``WOLF-DIAG`` digest, scored side
  by side against Wolf's own deterministic ground truth.
* ``JevSignalJudge`` — optional monitor-only per-signal judge that attaches a
  ``LAYAK`` / ``RAGU`` / ``SKIP`` stamp to each emitted signal for later
  measurement in ``/diag`` (``jev:LAYAK-SKIP``).

Strictly monitor / post-hoc only: it never blocks, vetoes, re-prices, or alters
signals, detectors, gates, or v2 (Rule 1 & Rule 4), and uses only ``requests``.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

import requests

log = logging.getLogger("wolf.jev")

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-latest"
DEFAULT_WINDOW_HOURS = 720.0
YES_THRESHOLD = 0.70
NO_THRESHOLD = 0.30

DIAG_QUESTIONS: dict[str, dict[str, Any]] = {
    "overall_net_positive": {
        "type": "noul",
        "instructions": (
            "Does the overall section of the diagnostic card report a strictly "
            "positive net return after costs (netR > 0)?"
        ),
        "criteria": {
            "true": "Overall netR is greater than 0 (for example +0.01 or higher)",
            "false": "Overall netR is 0 or negative",
        },
    },
    "costs_worsen_result": {
        "type": "noul",
        "instructions": (
            "Does the card show that trading costs reduce overall performance "
            "so that netR is lower than gross meanR?"
        ),
        "criteria": {
            "true": "Overall netR is lower than overall gross meanR",
            "false": "Overall netR is equal to or higher than gross meanR, or costs are not shown",
        },
    },
    "any_strategy_significant": {
        "type": "noul",
        "instructions": (
            "Does any individual strategy row (MOMENTUM, SCALP, SWING, TRAP, "
            "PREPUMP, PREDUMP) show a corrected p-value below 0.05 (padj < 0.05)?"
        ),
        "criteria": {
            "true": "At least one strategy row has padj strictly below 0.05",
            "false": "All strategy rows have padj >= 0.05 (such as 1.000)",
        },
    },
    "trades_overlap": {
        "type": "noul",
        "instructions": (
            "Does the concurrency line show that positions overlap in time "
            "(mean_open clearly above 1 and eff much smaller than n)?"
        ),
        "criteria": {
            "true": "mean_open is greater than 1.5 and effective sample eff is substantially smaller than traded count n",
            "false": "mean_open is near 1 and eff is close to n",
        },
    },
    "ai_confirm_significant": {
        "type": "noul",
        "instructions": "Does the AI verdict section show ai:CONFIRM-REJECT positive with padj < 0.05?",
        "criteria": {
            "true": "ai:CONFIRM-REJECT gap is positive and its padj is below 0.05",
            "false": "ai:CONFIRM-REJECT is negative, missing, or has padj >= 0.05",
        },
    },
    "combo_net_positive": {
        "type": "noul",
        "instructions": "Does the COMBO bucket row report a positive net return after costs?",
        "criteria": {
            "true": "The combo:COMBO row shows net return strictly greater than 0",
            "false": "The combo:COMBO row shows net return <= 0, or is absent",
        },
    },
    "combo_gap_significant": {
        "type": "noul",
        "instructions": "Does the combo:COMBO-OTHER contrast row report padj < 0.05?",
        "criteria": {
            "true": "combo:COMBO-OTHER has padj strictly below 0.05",
            "false": "combo:COMBO-OTHER has padj >= 0.05 or is absent",
        },
    },
    "has_warning_flags": {
        "type": "noul",
        "instructions": (
            "Does the card report any operational warning flags such as EPHEMERAL, "
            "STATE_NOT_PERSISTED, TELEGRAM_TOKEN_SHARED, or missing/stale collectors?"
        ),
        "criteria": {
            "true": "At least one operational warning flag or stale/missing collector warning is listed",
            "false": "No operational warning flags are reported",
        },
    },
    "real_money_action": {
        "type": "choice",
        "instructions": (
            "Based strictly on overall netR, effective sample size eff, and padj values "
            "in this diagnostic card, what is the appropriate real-money status?"
        ),
        "criteria": {
            "pause": "No statistically proven net-positive edge (overall netR <= 0 or no strategy/combo has padj < 0.05)",
            "small_test": "Positive netR with padj < 0.05 on a clear strategy or combo, ready for small real-money testing",
            "full_size": "Strong, statistically proven net-positive edge across a large effective sample",
        },
    },
}

CHECK_LABELS: tuple[tuple[str, str], ...] = (
    ("overall_net_positive", "net > 0"),
    ("costs_worsen_result", "biaya seret"),
    ("any_strategy_significant", "strat sig"),
    ("trades_overlap", "overlap"),
    ("ai_confirm_significant", "ai sig"),
    ("combo_net_positive", "combo net>0"),
    ("combo_gap_significant", "combo sig"),
    ("has_warning_flags", "flag warn"),
)


class JevError(RuntimeError):
    """Raised when TypeSafe's System One API cannot be queried or parsed."""


def noul_label(prob: float) -> str:
    if prob >= YES_THRESHOLD:
        return "YA"
    if prob <= NO_THRESHOLD:
        return "TIDAK"
    return "RAGU"


def _error_message(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return (resp.text or "")[:300].strip() or "(empty body)"
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)[:300]
        if err:
            return str(err)[:300]
        for key in ("message", "detail"):
            if body.get(key):
                return str(body[key])[:300]
    return str(body)[:300]


def query_system_one(
    state: Any,
    questions: dict[str, dict[str, Any]],
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> dict[str, Any]:
    """Call TypeSafe ``POST /v1/systemone`` and return the decoded response."""
    key = (api_key or "").strip()
    if not key:
        raise JevError("TYPESAFE_API_KEY not configured")
    url = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/v1/systemone"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "User-Agent": "wolf/1.0",
    }
    payload = {
        "model": (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "state": state,
        "questions": questions,
    }
    sess = session or requests.Session()
    try:
        resp = sess.post(url, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise JevError(f"request failed: {exc}") from exc
    if resp.status_code != 200:
        raise JevError(f"HTTP {resp.status_code}: {_error_message(resp)}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise JevError("invalid JSON response") from exc
    if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
        raise JevError("response missing 'answers' object")
    return data


def wolf_ground_truth(diag: dict[str, Any]) -> dict[str, bool | str]:
    """Compute Wolf's deterministic ground truth from a ``diagnose()`` dict."""
    overall = diag.get("overall") or {}
    net_r = float(overall.get("net_r", 0.0) or 0.0)
    mean_r = float(overall.get("mean_r", 0.0) or 0.0)
    overall_net_positive = net_r > 0.0
    costs_worsen_result = net_r < mean_r

    any_strategy_significant = any(
        b.get("p_adj") is not None and float(b["p_adj"]) < 0.05
        for b in (diag.get("by_strategy") or {}).values()
        if isinstance(b, dict)
    )

    conc = diag.get("concurrency") or {}
    traded = int((diag.get("sample") or {}).get("traded", 0) or 0)
    trades_overlap = (
        float(conc.get("mean_open", 0.0) or 0.0) > 1.5
        and int(conc.get("eff_n_floor", 0) or 0) < traded
    )

    ai_edge = diag.get("ai_edge") or {}
    ai_confirm_significant = bool(
        ai_edge
        and float(ai_edge.get("gap_r", 0.0) or 0.0) > 0.0
        and ai_edge.get("p_adj") is not None
        and float(ai_edge["p_adj"]) < 0.05
    )

    combo_row = (diag.get("by_combo") or {}).get("COMBO") or {}
    combo_net_val = (
        combo_row.get("measured_net_r")
        if combo_row.get("measured_net_r") is not None
        else combo_row.get("net_r")
    )
    combo_net_positive = combo_net_val is not None and float(combo_net_val) > 0.0

    combo_edge = diag.get("combo_edge") or {}
    combo_gap_significant = bool(
        combo_edge
        and combo_edge.get("p_adj") is not None
        and float(combo_edge["p_adj"]) < 0.05
    )

    col_status = diag.get("collector_status") or {}
    col_warn = any(
        isinstance(v, dict) and v.get("state") in ("absent", "stale", "empty")
        for v in col_status.values()
    )
    has_warning_flags = bool(diag.get("flags")) or col_warn

    real_money_action = (
        "small_test"
        if (any_strategy_significant and overall_net_positive)
        or (combo_net_positive and combo_gap_significant)
        else "pause"
    )
    return {
        "overall_net_positive": overall_net_positive,
        "costs_worsen_result": costs_worsen_result,
        "any_strategy_significant": any_strategy_significant,
        "trades_overlap": trades_overlap,
        "ai_confirm_significant": ai_confirm_significant,
        "combo_net_positive": combo_net_positive,
        "combo_gap_significant": combo_gap_significant,
        "has_warning_flags": has_warning_flags,
        "real_money_action": real_money_action,
    }


def evaluate_diag(
    diag: dict[str, Any],
    digest_text: str,
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> dict[str, Any]:
    """Run all 9 typed primitives over ``digest_text`` and compare vs Wolf."""
    raw = query_system_one(
        digest_text,
        DIAG_QUESTIONS,
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout=timeout,
        session=session,
    )
    answers = raw["answers"]
    truth = wolf_ground_truth(diag)

    checks: list[dict[str, Any]] = []
    agreed = disagreed = uncertain = 0
    for qid, label_name in CHECK_LABELS:
        ans = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
        prob = ans.get("noul")
        expected = bool(truth[qid])
        if isinstance(prob, (int, float)):
            p = max(0.0, min(1.0, float(prob)))
            lbl = noul_label(p)
            if lbl == "RAGU":
                match: Optional[bool] = None
                uncertain += 1
            elif (lbl == "YA") is expected:
                match = True
                agreed += 1
            else:
                match = False
                disagreed += 1
        else:
            p = None
            lbl = "ERR"
            match = None
            uncertain += 1
        checks.append({
            "id": qid,
            "label": label_name,
            "noul": p,
            "jev": lbl,
            "wolf": "YA" if expected else "TIDAK",
            "match": match,
        })

    act_raw = answers.get("real_money_action")
    act_dict = act_raw if isinstance(act_raw, dict) else {}
    choice = {
        "jev": str(act_dict.get("choice") or "unknown"),
        "confidence": act_dict.get("confidence"),
        "probabilities": act_dict.get("probabilities") or {},
        "wolf": str(truth["real_money_action"]),
    }

    return {
        "model": str(raw.get("model") or model or DEFAULT_MODEL),
        "usage": raw.get("usage") or {},
        "window_hours": diag.get("window_hours"),
        "checks": checks,
        "choice": choice,
        "agreed": agreed,
        "disagreed": disagreed,
        "uncertain": uncertain,
    }


def ask_diag(
    question: str,
    digest_text: str,
    window_hours: float,
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> dict[str, Any]:
    """Ask Jev one custom yes/no (``noul``) question about ``digest_text``."""
    q = (question or "").strip()
    if not q:
        raise JevError("empty question")
    raw = query_system_one(
        digest_text,
        {"user_question": {"type": "noul", "instructions": q}},
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout=timeout,
        session=session,
    )
    ans = raw["answers"].get("user_question")
    prob = ans.get("noul") if isinstance(ans, dict) else None
    if not isinstance(prob, (int, float)):
        raise JevError("response missing numeric 'noul' value")
    p = max(0.0, min(1.0, float(prob)))
    return {
        "model": str(raw.get("model") or model or DEFAULT_MODEL),
        "usage": raw.get("usage") or {},
        "window_hours": window_hours,
        "question": q,
        "noul": p,
        "label": noul_label(p),
    }


def _fmt_window(hours: Any) -> str:
    if not hours:
        return "all"
    h = float(hours)
    return f"{int(h)}h" if h.is_integer() else f"{h:g}h"


def render_eval(report: dict[str, Any]) -> str:
    """Render a compact monospaced Jev vs Wolf comparison card."""
    usage = report.get("usage") or {}
    in_tok = usage.get("input_tokens")
    tok_part = f" | in={in_tok} tok" if in_tok is not None else ""
    total = report["agreed"] + report["disagreed"] + report["uncertain"]
    lines = [
        f"JEV EVAL | window={_fmt_window(report.get('window_hours'))} | "
        f"model={report['model']}{tok_part}",
        f"hasil    {report['agreed']}/{total} cocok · {report['disagreed']} beda · "
        f"{report['uncertain']} ragu",
        "cek          jev           wolf   status",
    ]
    for c in report["checks"]:
        p_txt = f"{c['noul']:.2f} {c['jev']:<5}" if isinstance(c["noul"], float) else f"{c['jev']:<10}"
        status = "OK" if c["match"] is True else ("BEDA" if c["match"] is False else "?")
        lines.append(f"{c['label']:<12} {p_txt:<13} {c['wolf']:<6} {status}")

    ch = report["choice"]
    conf = ch.get("confidence")
    conf_txt = f" (conf {conf:.2f})" if isinstance(conf, (int, float)) else ""
    lines.append(f"action   Jev: {ch['jev']}{conf_txt} | Wolf: {ch['wolf']}")
    lines.append("note     Evaluator only — tidak menyentuh sinyal, gate, atau v2.")
    return "\n".join(lines)


def render_ask(report: dict[str, Any]) -> str:
    """Render a compact monospaced card for ``/jev ask``."""
    usage = report.get("usage") or {}
    in_tok = usage.get("input_tokens")
    tok_part = f" | in={in_tok} tok" if in_tok is not None else ""
    lines = [
        f"JEV ASK | window={_fmt_window(report.get('window_hours'))} | "
        f"model={report['model']}{tok_part}",
        f"tanya    {report['question']}",
        f"jawab    {report['label']} (noul {report['noul']:.2f})",
        "note     Evaluator only — tidak menyentuh sinyal, gate, atau v2.",
    ]
    return "\n".join(lines)


# ── Per-signal monitor-only judge ("Hakim Stempel") ─────────────────────
# Runs after all deterministic gates and ONLY annotates the signal with a
# LAYAK / RAGU / SKIP verdict for later statistical grading in /diag. It never
# drops, vetoes, or modifies any signal, stop, target, or v2 position.

SIGNAL_QUESTIONS: dict[str, dict[str, Any]] = {
    "trend_aligned": {
        "type": "noul",
        "instructions": (
            "Is this trading setup aligned with the broader market regime "
            "(not against_regime, not bounce_flagged, and onchain_bias not directly opposing direction)?"
        ),
        "criteria": {
            "true": "against_regime is false, bounce_flagged is false, and on-chain bias does not directly oppose the signal direction",
            "false": "Signal fights the market regime, carries bounce_flagged risk, or contradicts on-chain bias",
        },
    },
    "cost_and_rr_clean": {
        "type": "noul",
        "instructions": (
            "Does this setup have clean reward-to-risk geometry and tolerable trading costs "
            "(rr >= 2.5 and est_cost_r < 0.15)?"
        ),
        "criteria": {
            "true": "rr is at least 2.5 and est_cost_r is below 0.15R with a reasonable stop_pct",
            "false": "rr is below 2.5 or est_cost_r is >= 0.15R (costs eat too much of 1R)",
        },
    },
    "evidence_strong": {
        "type": "noul",
        "instructions": (
            "Is this setup backed by solid detector evidence rather than thin context "
            "(not weak_strategy, high score with meaningful score_parts and reasons)?"
        ),
        "criteria": {
            "true": "weak_strategy is false, score is solid, and score_parts/reasons show real setup triggers",
            "false": "weak_strategy is true, learning_action is BENCH/PENALTY, or evidence is thin/context-only",
        },
    },
    "flow_supportive": {
        "type": "noul",
        "instructions": (
            "Is whale/on-chain and recent candle flow supportive or neutral rather than actively opposing "
            "(whale_stance is not AGAINST and recent price/volume action does not contradict direction)?"
        ),
        "criteria": {
            "true": "whale_stance is WITH or NEUTRAL/NO_DATA and recent candle movement does not strongly oppose the trade direction",
            "false": "whale_stance is AGAINST or recent price/volume strongly contradicts the trade direction",
        },
    },
    "worth_taking": {
        "type": "noul",
        "instructions": (
            "Weighing regime alignment, cost/RR geometry, detector evidence, and flow together, "
            "is this setup strong enough to be considered LAYAK (worth taking)?"
        ),
        "criteria": {
            "true": "Most checks are clean with no major red flag (regime aligned, reasonable cost, solid evidence, non-opposing flow)",
            "false": "Setup has clear red flags (against regime, weak strategy, high cost, opposing whales, or thin evidence)",
        },
    },
    "signal_verdict": {
        "type": "choice",
        "instructions": (
            "Based strictly on the signal brief provided, classify this setup into "
            "LAYAK (attractive), RAGU (borderline/mixed), or SKIP (clear red flags)."
        ),
        "criteria": {
            "LAYAK": "Clean setup aligned with regime, healthy RR and low cost drag, strong evidence, and no opposing flow",
            "RAGU": "Mixed picture — some strengths but also notable friction, thin confirmation, or borderline metrics",
            "SKIP": "Clear red flags such as fighting regime, weak/penalised strategy, high cost drag, or opposing whale flow",
        },
    },
}

SIGNAL_CHECK_LABELS: tuple[tuple[str, str], ...] = (
    ("trend_aligned", "tren"),
    ("cost_and_rr_clean", "cost"),
    ("evidence_strong", "bukti"),
    ("flow_supportive", "flow"),
)

_VALID_VERDICTS = ("LAYAK", "RAGU", "SKIP")


def _compact_recent_bars(candles: Sequence[Any], n: int = 5) -> dict[str, Any]:
    """Summarise the last ``n`` closed candles into ~30 tokens for Jev."""
    if not candles:
        return {}
    window = list(candles[-n:])
    first_open = float(getattr(window[0], "open", 0.0) or 0.0)
    last_close = float(getattr(window[-1], "close", 0.0) or 0.0)
    hi = max(float(getattr(c, "high", 0.0) or 0.0) for c in window)
    lo = min(float(getattr(c, "low", 0.0) or 0.0) for c in window)
    out: dict[str, Any] = {"bars": len(window)}
    if first_open > 0:
        out["change_pct"] = round((last_close - first_open) / first_open * 100.0, 2)
    if lo > 0:
        out["range_pct"] = round((hi - lo) / lo * 100.0, 2)
    vols = [float(getattr(c, "volume", 0.0) or 0.0) for c in candles[-20:]]
    non_zero = [v for v in vols if v > 0]
    if non_zero and vols[-1] > 0:
        avg_vol = sum(non_zero) / len(non_zero)
        if avg_vol > 0:
            out["last_vol_vs_avg"] = round(vols[-1] / avg_vol, 2)
    return out


def build_signal_state(
    candidate: Any,
    context: Any = None,
    candles: Sequence[Any] = (),
    *,
    round_trip_bps: float = 20.0,
    taker_fee_bps: float = 5.0,
) -> dict[str, Any]:
    """Build a compact, signal-time-only JSON state for Jev (~250-350 tokens)."""
    entry = float(getattr(candidate, "entry_price", 0.0) or 0.0)
    sl = float(getattr(candidate, "sl", 0.0) or 0.0)
    tp = float(getattr(candidate, "tp", 0.0) or 0.0)
    direction = str(getattr(candidate, "direction", "") or "").upper()
    risk = abs(entry - sl)
    stop_pct = (risk / entry * 100.0) if entry > 0 else 0.0
    rr = (abs(tp - entry) / risk) if risk > 0 else 0.0

    spread_bps = getattr(candidate, "spread_bps", None)
    effective_rt_bps = (
        (2.0 * taker_fee_bps + float(spread_bps))
        if isinstance(spread_bps, (int, float))
        else float(round_trip_bps)
    )
    est_cost_r = (effective_rt_bps / (stop_pct * 100.0)) if stop_pct > 0 else 0.0

    whale_stance = "NO_DATA"
    whale_net_wallets = 0
    onchain_bias = "NO_DATA"
    coinbase_premium_pct = None
    if context is not None:
        if hasattr(context, "whale_stance") and direction:
            whale_stance = context.whale_stance(direction) or "NO_DATA"
        whale_net_wallets = int(getattr(context, "whale_wallet_count", 0) or 0)
        onchain_bias = getattr(context, "onchain_bias", None) or "NO_DATA"
        coinbase_premium_pct = getattr(context, "coinbase_premium_pct", None)

    state: dict[str, Any] = {
        "symbol": str(getattr(candidate, "symbol", "") or ""),
        "direction": direction,
        "strategy": str(getattr(candidate, "strategy", "") or ""),
        "signal_type": str(getattr(candidate, "signal_type", "") or ""),
        "timeframe": str(getattr(candidate, "timeframe", "") or "15m"),
        "entry_mode": str(getattr(candidate, "entry_mode", "") or ""),
        "geometry": {
            "entry": round(entry, 6),
            "sl": round(sl, 6),
            "tp": round(tp, 6),
            "stop_pct": round(stop_pct, 3),
            "rr": round(rr, 2),
            "spread_bps": round(float(spread_bps), 2) if isinstance(spread_bps, (int, float)) else None,
            "est_cost_r": round(est_cost_r, 3),
        },
        "evidence": {
            "score": int(getattr(candidate, "score", 0) or 0),
            "confluence": str(getattr(candidate, "confluence_level", "") or ""),
            "score_parts": dict(getattr(candidate, "score_parts", None) or {}),
            "reasons": list(getattr(candidate, "reasons", None) or [])[:3],
        },
        "regime_and_flags": {
            "against_regime": bool(getattr(candidate, "against_regime", False)),
            "weak_strategy": bool(getattr(candidate, "weak_strategy", False)),
            "bounce_flagged": bool(getattr(candidate, "bounce_flagged", False)),
            "learning_action": str(getattr(candidate, "learning_action", "") or "NONE"),
        },
        "onchain": {
            "whale_stance": whale_stance,
            "whale_net_wallets": whale_net_wallets,
            "onchain_bias": onchain_bias,
            "coinbase_premium_pct": coinbase_premium_pct,
        },
    }
    recent = _compact_recent_bars(candles)
    if recent:
        state["recent_bars"] = recent
    return state


def _normalize_signal_verdict(raw_choice: Any, worth_prob: Optional[float]) -> str:
    txt = str(raw_choice or "").strip().upper()
    if txt in _VALID_VERDICTS:
        return txt
    if isinstance(worth_prob, (int, float)):
        if worth_prob >= YES_THRESHOLD:
            return "LAYAK"
        if worth_prob <= NO_THRESHOLD:
            return "SKIP"
    return "RAGU"


def evaluate_signal(
    state: dict[str, Any],
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> dict[str, Any]:
    """Ask TypeSafe Jev to judge one signal state (monitor-only)."""
    raw = query_system_one(
        state,
        SIGNAL_QUESTIONS,
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout=timeout,
        session=session,
    )
    answers = raw["answers"]

    checks: dict[str, float] = {}
    summary_parts: list[str] = []
    for qid, short_label in SIGNAL_CHECK_LABELS:
        ans = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
        prob = ans.get("noul")
        if isinstance(prob, (int, float)):
            p = max(0.0, min(1.0, float(prob)))
            checks[qid] = round(p, 2)
            summary_parts.append(f"{short_label}:{noul_label(p)}")

    worth_raw = answers.get("worth_taking")
    worth_val = worth_raw.get("noul") if isinstance(worth_raw, dict) else None
    score: Optional[float] = None
    if isinstance(worth_val, (int, float)):
        score = round(max(0.0, min(1.0, float(worth_val))), 3)
        checks["worth_taking"] = round(score, 2)

    verdict_raw = answers.get("signal_verdict")
    verdict_dict = verdict_raw if isinstance(verdict_raw, dict) else {}
    verdict = _normalize_signal_verdict(verdict_dict.get("choice"), score)

    conf_raw = verdict_dict.get("confidence")
    if isinstance(conf_raw, (int, float)):
        confidence = int(round(max(0.0, min(1.0, float(conf_raw))) * 100))
    elif score is not None:
        confidence = int(round((score if verdict == "LAYAK" else (1.0 - score if verdict == "SKIP" else 0.5)) * 100))
    else:
        confidence = 0

    return {
        "verdict": verdict,
        "confidence": confidence,
        "score": score,
        "summary": " · ".join(summary_parts),
        "checks": checks,
        "model": str(raw.get("model") or model or DEFAULT_MODEL),
        "usage": raw.get("usage") or {},
    }


class JevSignalJudge:
    """Monitor-only per-signal judge backed by TypeSafe Jev.

    Never raises out of :meth:`judge` and never blocks a signal. Any transport,
    auth, quota, or schema error is returned as ``verdict="ERR"`` so the
    diagnostic can report failure rates honestly without silencing signals.
    """

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 15.0,
        round_trip_bps: float = 20.0,
        taker_fee_bps: float = 5.0,
        session: Optional[requests.Session] = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        self._base_url = (base_url or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
        self._timeout = float(timeout)
        self._round_trip_bps = float(round_trip_bps)
        self._taker_fee_bps = float(taker_fee_bps)
        self._session = session

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def judge(
        self,
        candidate: Any,
        context: Any = None,
        candles: Sequence[Any] = (),
    ) -> dict[str, Any]:
        """Score a candidate in monitor mode; always returns a dict."""
        if not self.available:
            return {"verdict": "", "confidence": 0, "score": None, "summary": "", "checks": {}}
        state = build_signal_state(
            candidate,
            context=context,
            candles=candles,
            round_trip_bps=self._round_trip_bps,
            taker_fee_bps=self._taker_fee_bps,
        )
        try:
            return evaluate_signal(
                state,
                api_key=self._api_key,
                model=self._model,
                base_url=self._base_url,
                timeout=self._timeout,
                session=self._session,
            )
        except Exception as exc:
            err = str(exc).strip()[:120] or exc.__class__.__name__
            log.warning(
                "Jev signal judge failed for %s %s (monitor mode, signal unaffected): %s",
                getattr(candidate, "symbol", "?"),
                getattr(candidate, "direction", "?"),
                err,
            )
            return {
                "verdict": "ERR",
                "confidence": 0,
                "score": None,
                "summary": err,
                "checks": {},
            }


# ── Carry-test evaluator (/carrytest jev) ───────────────────────────────
# Audits the rendered CARRY-TEST card against the Engine 1 PROVE/BREAK rules
# and compares Jev's ALIVE/DEAD/INCONCLUSIVE call against Wolf's deterministic
# ground truth.

CARRY_QUESTIONS: dict[str, dict[str, Any]] = {
    "net_positive": {
        "type": "noul",
        "instructions": "Does the CARRY-TEST card report a strictly positive net return after fees (net > 0%)?",
        "criteria": {
            "true": "Headline net return is strictly greater than 0%",
            "false": "Headline net return is 0% or negative",
        },
    },
    "funding_drives_profit": {
        "type": "noul",
        "instructions": "Does the PROVE line show positive funding PnL with fundShare >= 50% of gross profit?",
        "criteria": {
            "true": "Funding PnL is positive and fundShare is at least 50%",
            "false": "Funding PnL is <= 0 or fundShare is below 50% (price-driven)",
        },
    },
    "survives_2x_cost": {
        "type": "noul",
        "instructions": "Does the BREAK line show the strategy stays net-positive when costs double (40bps)?",
        "criteria": {
            "true": "The 2x cost return is strictly greater than 0%",
            "false": "The 2x cost return is 0% or negative",
        },
    },
    "survives_drop_top3": {
        "type": "noul",
        "instructions": "Does the BREAK line show the strategy stays net-positive after removing the top 3 coins?",
        "criteria": {
            "true": "The drop top3 return is strictly greater than 0%",
            "false": "The drop top3 return is 0% or negative",
        },
    },
    "both_halves_positive": {
        "type": "noul",
        "instructions": "Does the halves line show BOTH H1 and H2 strictly positive?",
        "criteria": {
            "true": "Both H1 > 0% and H2 > 0%",
            "false": "Either H1 <= 0% or H2 <= 0%",
        },
    },
    "beats_random_null": {
        "type": "noul",
        "instructions": "Does the null line show beats >= 97.5% against the random-book permutation baseline?",
        "criteria": {
            "true": "beats percentage is at least 97.5%",
            "false": "beats percentage is strictly below 97.5%",
        },
    },
    "carry_verdict": {
        "type": "choice",
        "instructions": (
            "Based strictly on the CARRY-TEST card, should Engine 1 (beta-neutral funding carry) "
            "be classified as ALIVE (passes all PROVE/BREAK/null bars for paper testing), "
            "DEAD (failed one or more bars), or INCONCLUSIVE (insufficient sample)?"
        ),
        "criteria": {
            "ALIVE": "Passes net>0, funding>=50% share, 2x cost>0, drop top3>0, both halves>0, and beats>=97.5%",
            "DEAD": "Has enough sample but fails one or more PROVE, BREAK, halves, or null bars",
            "INCONCLUSIVE": "Card reports INCONCLUSIVE due to too few coins or active days",
        },
    },
}

CARRY_CHECK_LABELS: tuple[tuple[str, str], ...] = (
    ("net_positive", "net > 0"),
    ("funding_drives_profit", "fund >=50%"),
    ("survives_2x_cost", "2x cost>0"),
    ("survives_drop_top3", "drop3 > 0"),
    ("both_halves_positive", "H1&H2 > 0"),
    ("beats_random_null", "beats>=97.5"),
)


def carry_ground_truth(report: dict[str, Any]) -> dict[str, bool | str]:
    """Compute Wolf's deterministic ground truth from a ``carrytest.evaluate()`` dict."""
    m = report.get("main") or {}
    s2 = report.get("stress_2x") or {}
    d3 = report.get("drop_top3") or {}
    base = report.get("baseline") or {}
    return {
        "net_positive": float(m.get("total_net_pct", 0.0) or 0.0) > 0.0,
        "funding_drives_profit": (
            float(m.get("funding_pnl_pct", 0.0) or 0.0) > 0.0
            and float(m.get("funding_share", 0.0) or 0.0) >= 0.50
        ),
        "survives_2x_cost": float(s2.get("total_net_pct", 0.0) or 0.0) > 0.0,
        "survives_drop_top3": float(d3.get("total_net_pct", 0.0) or 0.0) > 0.0,
        "both_halves_positive": (
            float(m.get("first_half_pct", 0.0) or 0.0) > 0.0
            and float(m.get("second_half_pct", 0.0) or 0.0) > 0.0
        ),
        "beats_random_null": float(base.get("beats_pct", 0.0) or 0.0) >= float(report.get("pass_line", 97.5) or 97.5),
        "carry_verdict": str(report.get("verdict") or "DEAD"),
    }


def evaluate_carry(
    report: dict[str, Any],
    card_text: str,
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> dict[str, Any]:
    """Run all 7 carry primitives over ``card_text`` and compare vs Wolf."""
    raw = query_system_one(
        card_text,
        CARRY_QUESTIONS,
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout=timeout,
        session=session,
    )
    answers = raw["answers"]
    truth = carry_ground_truth(report)

    checks: list[dict[str, Any]] = []
    agreed = disagreed = uncertain = 0
    for qid, label_name in CARRY_CHECK_LABELS:
        ans = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
        prob = ans.get("noul")
        expected = bool(truth[qid])
        if isinstance(prob, (int, float)):
            p = max(0.0, min(1.0, float(prob)))
            lbl = noul_label(p)
            if lbl == "RAGU":
                match: Optional[bool] = None
                uncertain += 1
            elif (lbl == "YA") is expected:
                match = True
                agreed += 1
            else:
                match = False
                disagreed += 1
        else:
            p = None
            lbl = "ERR"
            match = None
            uncertain += 1
        checks.append({
            "id": qid,
            "label": label_name,
            "noul": p,
            "jev": lbl,
            "wolf": "YA" if expected else "TIDAK",
            "match": match,
        })

    v_raw = answers.get("carry_verdict")
    v_dict = v_raw if isinstance(v_raw, dict) else {}
    choice = {
        "jev": str(v_dict.get("choice") or "unknown").upper(),
        "confidence": v_dict.get("confidence"),
        "wolf": str(truth["carry_verdict"]),
    }
    return {
        "model": str(raw.get("model") or model or DEFAULT_MODEL),
        "usage": raw.get("usage") or {},
        "checks": checks,
        "choice": choice,
        "agreed": agreed,
        "disagreed": disagreed,
        "uncertain": uncertain,
    }


def render_carry_eval(report: dict[str, Any]) -> str:
    """Render a compact monospaced Jev vs Wolf audit card for ``/carrytest jev``."""
    usage = report.get("usage") or {}
    in_tok = usage.get("input_tokens")
    tok_part = f" | in={in_tok} tok" if in_tok is not None else ""
    total = report["agreed"] + report["disagreed"] + report["uncertain"]
    lines = [
        f"JEV CARRY AUDIT | model={report['model']}{tok_part}",
        f"hasil    {report['agreed']}/{total} cocok · {report['disagreed']} beda · {report['uncertain']} ragu",
        "cek          jev           wolf   status",
    ]
    for c in report["checks"]:
        p_txt = f"{c['noul']:.2f} {c['jev']:<5}" if isinstance(c["noul"], float) else f"{c['jev']:<10}"
        status = "OK" if c["match"] is True else ("BEDA" if c["match"] is False else "?")
        lines.append(f"{c['label']:<12} {p_txt:<13} {c['wolf']:<6} {status}")
    ch = report["choice"]
    conf = ch.get("confidence")
    conf_txt = f" (conf {conf:.2f})" if isinstance(conf, (int, float)) else ""
    lines.append(f"verdict  Jev: {ch['jev']}{conf_txt} | Wolf: {ch['wolf']}")
    return "\n".join(lines)


