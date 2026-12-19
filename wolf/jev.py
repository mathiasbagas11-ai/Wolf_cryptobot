"""On-demand TypeSafe Jev evaluator for diagnostic cards (``/jev``).

Calls TypeSafe's System One API (``POST /v1/systemone``) with typed ``noul``
(yes/no probability in ``[0, 1]``) and ``choice`` primitives against the
rendered ``WOLF-DIAG`` digest, and scores each answer side by side against
Wolf's own deterministic ground truth computed from the ``diag`` dict.

Strictly a post-hoc evaluator: it never touches signals, detectors, gates, or
v2 (Rule 1 & Rule 4), and uses only ``requests`` (no extra SDK dependency).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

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
