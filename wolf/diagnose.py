"""Diagnostics — the derived statistics behind a performance verdict.

The Telegram card answers "how did it go". This module answers "does that mean
anything", which is a different question and the one that kept being re-derived
by hand from a lossy summary.

Four things the aggregate card cannot say, and this can:

* **How noisy the average is.** An expectancy without its standard error is not
  evidence. Reporting a mean of +0.085R over 226 trades sounds like an edge; the
  same number with se 0.094 is a coin flip.
* **What "no edge" would have looked like.** A win rate is meaningless against
  50%: a ladder with a 1.5R stop and a 3R target pays out ~25% of the time under
  a driftless random walk. The baseline is derived per strategy from the
  geometry those trades actually carried.
* **What the trade cost.** Targets are ATR multiples, so 1R is often well under
  1% and round-trip fees can exceed the gross edge outright. Expectancy is
  reported net.
* **How many independent observations there really are.** Positions held
  simultaneously in a correlated market are not independent samples, so the
  nominal count overstates the evidence.

Verdicts are deliberately hard to earn: below ``MIN_CONCLUSIVE_TRADES`` graded
trades, or |t| under ``CONCLUSIVE_T``, the answer is INCONCLUSIVE regardless of
how the sample looks. With samples this size that is usually the correct answer,
and a diagnostic that cannot say "I don't know" is a machine for manufacturing
confidence.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Iterable, Optional

from wolf.config import LadderSettings, instance_label, state_is_persistent, volume_mount
from wolf.market import age_minutes
from wolf.models import Signal, Status
from wolf.stats import DEFAULT_FDR, benjamini_hochberg, mean_gap, t_to_p
from wolf.tracker import Tracker, _parse_iso, _risk_pct, r_multiple_of

# A verdict needs both a real sample and a real signal-to-noise ratio.
MIN_CONCLUSIVE_TRADES = 100
CONCLUSIVE_T = 2.0
# Below this fraction of the whole sample's spread, a bucket's own standard
# deviation is treated as collapsed rather than small — see _summarise.
DEGENERATE_SD_FRACTION = 0.25

# One-sided 95% bound, matching the auto-pause gate.
CI_Z = 1.96

# Share of the signals the AI layer actually ran on that it may fail before the
# failures are called out. Every abstention is a fault, so the honest floor is
# zero; this is set where an occasional transient stops being occasional. Above
# it the abstentions are systematic enough to bias the verdict sample as well
# as thin it — the signals the layer fails on are not a random subset of the
# signals it sees, so what survives is not a fair sample of its opinions.
AI_DEGRADED_ABSTAIN_RATE = 0.10

# Verdicts
INCONCLUSIVE = "INCONCLUSIVE"
EDGE_POSITIVE = "EDGE_POSITIVE"
EDGE_NEGATIVE = "EDGE_NEGATIVE"
NET_NEGATIVE_AFTER_COST = "NET_NEGATIVE_AFTER_COST"


def _safe_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return _parse_iso(value)
    except (ValueError, TypeError):
        return None


def _no_edge_win_rate(sig: Signal, tp1_banks_win: bool) -> Optional[float]:
    """Win rate this trade's own geometry would produce with no edge at all.

    Under a driftless walk the chance of touching barrier A before barrier B is
    B/(A+B). With the stop trailing to entry after the first rung:

        P(TP1 first)      = d_sl / (d_sl + d_tp1)
        P(final | TP1)    = d_tp1 / d_tp_last

    When TP1 banks a partial win, reaching TP1 is already a win; otherwise only
    the full ladder counts. Returns ``None`` when the geometry is unusable.
    """
    entry, sl = sig.entry_price, sig.sl
    if entry <= 0 or sl <= 0:
        return None
    rungs = sorted(
        (float(r["price"]) for r in (sig.tp_ladder or []) if r.get("price")),
        reverse=not sig.is_long,
    )
    if not rungs:
        return None
    d_sl = abs(entry - sl)
    d_tp1 = abs(rungs[0] - entry)
    d_last = abs(rungs[-1] - entry)
    if d_sl <= 0 or d_tp1 <= 0 or d_last <= 0:
        return None

    p_tp1 = d_sl / (d_sl + d_tp1)
    if tp1_banks_win:
        return p_tp1 * 100
    return p_tp1 * (d_tp1 / d_last) * 100


def concurrency(outcomes: Iterable[Signal]) -> dict:
    """How many positions were open at once, as a check on independence.

    Trades running side by side in a correlated market share most of their move,
    so the nominal count overstates how much was actually observed. Sweeping the
    open/close events gives the average overlap; dividing by it yields the
    worst case (perfectly correlated) — a floor on the effective sample, not an
    estimate of it.
    """
    events: list[tuple[datetime, int]] = []
    for o in outcomes:
        start = _safe_dt(o.activated_at) or _safe_dt(o.created_at)
        end = _safe_dt(o.resolved_at) or _safe_dt(o.exit_time)
        if start and end and end >= start:
            events.append((start, 1))
            events.append((end, -1))
    if not events:
        return {"mean_open": 0.0, "max_open": 0, "eff_n_floor": 0}

    events.sort(key=lambda e: e[0])
    open_now = 0
    peak = 0
    weighted = 0.0
    span = 0.0
    prev = events[0][0]
    for ts, delta in events:
        gap = (ts - prev).total_seconds()
        if gap > 0 and open_now > 0:
            weighted += open_now * gap
            span += gap
        open_now += delta
        peak = max(peak, open_now)
        prev = ts
    mean_open = (weighted / span) if span else 0.0
    n = len(events) // 2
    return {
        "mean_open": round(mean_open, 2),
        "max_open": peak,
        "eff_n_floor": int(n / mean_open) if mean_open >= 1 else n,
    }


#: Conviction labels whose membership depends on how the trade resolved;
#: printed for the count, never tested (see the FDR family in ``diagnose``).
OUTCOME_DEFINED_CONV = frozenset({"UNRANKED"})


def _conviction_label(o) -> str:
    """The room's verdict at its first look at this signal — and only that.

    Deliberately not the best rank ever reached. Rankings run hourly, losers
    stop out within a look or two, winners stay live for dozens: under "ever
    picked" a picker with no skill has picked nearly every winner and passed
    nearly every loser, and prints a gap of about +1.15R — the same size as the
    first reading this bucket produced. One look per signal removes that.
    SCORE_ORDERED is a first look the model did not make (it was unavailable
    and the room sorted by score); it is not a verdict and never pools with
    AI_PICK. UNRANKED is an absence: never looked at, or looked at before
    first looks were recorded.
    """
    first = getattr(o, "conviction_first_rank", None)
    if first is None:
        return "UNRANKED"
    if getattr(o, "conviction_first_source", "") != "ai":
        return "SCORE_ORDERED"
    return "AI_PICK" if first else "PASSED"


def _ladder_economics(traded: list) -> dict:
    """How far the ladder actually runs, and what that demands of the win rate.

    A reward:risk ratio describes the *last* rung. What decides whether the
    system makes money is the average R of a winner, and with a front-loaded
    scale-out plus a breakeven stop those are very different numbers: banking
    50% at 1R and scratching the rest returns +0.5R, not the ladder's 1.7R
    ceiling. Quoting the ceiling understates the required win rate by half.

    So the breakeven win rate here is derived from realised wins and losses
    rather than from the configured geometry. It answers "what would this have
    needed", which is the only version that can be checked against the win rate
    actually achieved.
    """
    wins = [r_multiple_of(o) for o in traded if r_multiple_of(o) > 0]
    losses = [-r_multiple_of(o) for o in traded if r_multiple_of(o) < 0]
    avg_win = statistics.fmean(wins) if wins else 0.0
    avg_loss = statistics.fmean(losses) if losses else 0.0

    # How deep into the ladder the winners got. A runner that never pays means
    # the far rungs are decoration and the geometry should be re-cut.
    filled: dict[int, int] = {}
    for o in traded:
        for level in (o.tps_hit or []):
            filled[level] = filled.get(level, 0) + 1
    n = len(traded)

    breakeven_wr = (avg_loss / (avg_win + avg_loss) * 100) if (avg_win + avg_loss) else 0.0
    return {
        "avg_win_r": round(avg_win, 3),
        "avg_loss_r": round(avg_loss, 3),
        "breakeven_win_rate": round(breakeven_wr, 1),
        "rung_fill_rate": {
            f"tp{lvl}": round(filled.get(lvl, 0) / n * 100, 1) for lvl in (1, 2, 3)
        } if n else {},
    }


def _summarise(rs: list[float], cost_r: float, sd_floor: float = 0.0,
               overlap: float = 1.0) -> dict:
    """Mean, spread and verdict for one population of R-multiples.

    ``sd_floor`` guards against a spread that collapsed rather than one that is
    genuinely small. This ladder quantises its outcomes — a stop pays -1.0R, a
    banked TP1 pays 0.5R, a full run 1.7R — so a handful of trades landing on
    the same rung is ordinary, and it breaks the t-statistic in both
    directions at once. Three SWING trades all at exactly -1.0R gave sd=0, se=0
    and t=0, reading as "no evidence" for a sample that lost unanimously; two
    PREDUMP trades at 0.499 and 0.500 gave sd=0.001 and t=999, reading as
    overwhelming proof of an edge.

    Neither sample knows anything about variance. Substituting the spread of
    the whole traded sample says so honestly: these outcomes vary about as much
    as every other bucket's, and this one is simply too small to have shown it.

    ``overlap`` is the mean number of positions open at once. Nine positions
    running through the same BTC move are not nine observations of anything —
    they are one move recorded nine times, and a standard error computed on the
    nominal count says otherwise. The error is scaled by ``sqrt(overlap)`` and
    the degrees of freedom divided by it, which is the same worst case
    ``eff_n_floor`` has been reporting two lines below all along while every t
    on the card was quoted without it. One card, two standards, and the reader
    left to reconcile them on exactly the rows they would act on.

    The undiscounted figures travel as ``t_nominal`` and ``se_nominal`` so the
    size of the discount is visible rather than taken on trust.
    """
    n = len(rs)
    if n == 0:
        return {
            "n": 0, "eff_n": 0, "mean_r": 0.0, "sd_r": 0.0, "se_r": 0.0, "t": 0.0,
            "se_nominal": 0.0, "t_nominal": 0.0, "df": 0,
            "ci95": [0.0, 0.0], "net_r": 0.0, "verdict": INCONCLUSIVE,
        }
    mean = statistics.fmean(rs)
    sd = statistics.stdev(rs) if n > 1 else 0.0
    # Only a collapsed spread is replaced; a merely narrow one is left alone.
    eff_sd = max(sd, sd_floor) if sd < sd_floor * DEGENERATE_SD_FRACTION else sd
    se_nominal = eff_sd / math.sqrt(n) if eff_sd else 0.0
    # Below 1 there is no overlap to charge for, and a fractional divisor would
    # invent precision rather than remove it.
    m = max(1.0, overlap)
    se = se_nominal * math.sqrt(m)
    t = mean / se if se else 0.0
    eff_n = max(1, int(n / m))
    half = CI_Z * se
    net = mean - cost_r

    if n < MIN_CONCLUSIVE_TRADES or abs(t) < CONCLUSIVE_T:
        verdict = INCONCLUSIVE
    elif mean < 0:
        verdict = EDGE_NEGATIVE
    elif net < 0:
        # A gross edge that does not survive its own trading costs.
        verdict = NET_NEGATIVE_AFTER_COST
    else:
        verdict = EDGE_POSITIVE

    return {
        "n": n,
        "eff_n": eff_n,
        "mean_r": round(mean, 3),
        "sd_r": round(sd, 3),
        "se_r": round(se, 3),
        "t": round(t, 2),
        # Degrees of freedom follow the effective count, so the p-value the FDR
        # family is built from is charged the same discount as the t it reads.
        # Not floored at 1: a bucket whose effective sample is a single
        # observation has measured nothing, and t_to_p returning 1.0 for df=0
        # is how that gets said. Flooring it would let one trade — or a dozen
        # trades that were all the same market move — claim a finding.
        "df": eff_n - 1,
        "se_nominal": round(se_nominal, 3),
        "t_nominal": round(mean / se_nominal, 2) if se_nominal else 0.0,
        "ci95": [round(mean - half, 3), round(mean + half, 3)],
        "net_r": round(net, 3),
        "verdict": verdict,
    }


def _abstain_reasons(outcomes: list) -> dict[str, int]:
    """Why the AI layer failed, counted, most common first.

    Every abstention is a fault. ``Decision.ABSTAIN`` is documented as "AI
    layer unavailable / errored" and is set at exactly three places, all of
    them failure paths: no usable arbiter, a role that raised, or an arbiter
    that answered without a verdict. An AI that looked and had no opinion
    returns NEUTRAL instead. So a count of abstentions is a count of failures,
    and the count alone does not say which.

    The provider's own sentence is kept, not just the class of fault:
    "NO_JSON" says the arbiter did not return a verdict, and only the message
    says whether that was an expired key, a spent balance, or a model
    answering in prose — three different remedies, two of which are not code
    changes at all.
    """
    reasons: dict[str, int] = {}
    for o in outcomes:
        head, _, rest = (o.ai_rationale or "").partition(":")
        head = head.strip()
        if not head.startswith("ABSTAIN/"):
            continue
        key = head.split("/", 1)[1]
        if rest.strip():
            key = f"{key}: {rest.strip()}"
        reasons[key] = reasons.get(key, 0) + 1
    return dict(sorted(reasons.items(), key=lambda kv: -kv[1]))


#: Built from the detectors themselves rather than restated here, so the set
#: cannot drift from what the detectors actually write into ``score_parts``.
#: Cached because the label function runs once per outcome per bucket, and
#: constructing six detectors to read a class attribute is not free.
@lru_cache(maxsize=1)
def _primary_components() -> dict[str, frozenset]:
    from wolf.detectors import default_detectors

    return {
        d.name: frozenset(getattr(d, "primary_components", ()) or ())
        for d in default_detectors()
    }


#: Spread tiers for the liquidity split, in basis points. Fixed before any
#: reading rather than cut at the card's own median or tertiles: a cut that
#: moves with each window cannot be pooled across cards, and one chosen after
#: looking would be the threshold picked on the trades it is scored against.
#: Roughly: majors quote under 2bps, mid-caps 2-8, a thin or freshly rotated
#: alt 8 and up.
LIQ_TIGHT_BPS = 2.0
LIQ_WIDE_BPS = 8.0


def _liquidity_label(outcome) -> str:
    """TIGHT / MID / WIDE by the spread the signal faced when it was emitted.

    ``NO_SPREAD`` is its own label for the same reason ``UNRECORDED`` is on the
    evidence split: rows from before the spread was recorded, or whose book
    read failed, are missing data rather than a liquidity tier.
    """
    spread = getattr(outcome, "spread_bps", None)
    if spread is None:
        return "NO_SPREAD"
    if spread < LIQ_TIGHT_BPS:
        return "TIGHT"
    if spread < LIQ_WIDE_BPS:
        return "MID"
    return "WIDE"


#: The composite rule, fixed on 2026-10-24 before any trade could be scored
#: against it. Its three parts were each picked because they looked good on
#: the first /diag 600 read (whale WITH, a book under the WIDE edge, PRIMARY
#: evidence), so scoring the combination on those same trades would grade the
#: rule on the data that chose it, which flatters it almost every time. Only
#: signals *created* after this instant are scored; everything earlier is left
#: out by name. Do not edit the rule or the date after the first reading —
#: a moved goalpost re-opens the very bias this exists to close.
COMBO_SINCE = datetime(2026, 10, 24, tzinfo=timezone.utc)


def _combo_label(outcome) -> str:
    """COMBO when a signal passes all three filters, OTHER when it does not.

    ``BEFORE`` marks signals created before the rule was written; they are
    dropped from the bucket entirely rather than reported, because they are
    the sample the rule was fitted to. Missing data counts as not passing:
    a signal with no whale read or no recorded spread is OTHER, as written
    down on the day.
    """
    created = _safe_dt(getattr(outcome, "created_at", None))
    if created is None or created < COMBO_SINCE:
        return "BEFORE"
    spread = getattr(outcome, "spread_bps", None)
    if (
        (getattr(outcome, "whale_stance", "") or "") == "WITH"
        and spread is not None and spread < LIQ_WIDE_BPS
        and _evidence_label(outcome) == "PRIMARY"
    ):
        return "COMBO"
    return "OTHER"


#: Trading sessions for the sweep-context split, by the UTC hour the signal was
#: created. Fixed on 2026-11-08 before any reading, as four non-overlapping
#: blocks covering the day: Tokyo until London opens, London until New York
#: opens, New York until its close, and the quiet hours after. A cut drawn
#: after looking at the hours would be the "best hour" search the journal page
#: refuses to show, so these edges do not move.
SESSION_EDGES_UTC = (("ASIA", 0, 7), ("LONDON", 7, 13), ("NEWYORK", 13, 21), ("LATE", 21, 24))
#: The detectors that trade a liquidity sweep and reclaim — the bot's version
#: of the SMC method the owner brought in. Only these are split by session.
SWEEP_STRATEGIES = frozenset({"TRAP", "SCALP"})
#: The one contrast the split was built to test, named before any read: the
#: AMD reading says a sweep in the London/New York "manipulation" hours is the
#: real one and an Asian-hours sweep is noise.
SESSION_ACTIVE = frozenset({"LONDON", "NEWYORK"})


def _session_label(outcome) -> str:
    """The session a sweep signal was created in; ``NOT_SWEEP`` for the rest.

    ``NOT_SWEEP`` and ``NO_TIME`` are dropped from the bucket rather than
    reported: other strategies are not what the question is about, and a row
    with no parseable creation time has no session.
    """
    if (getattr(outcome, "strategy", "") or "").upper() not in SWEEP_STRATEGIES:
        return "NOT_SWEEP"
    created = _safe_dt(getattr(outcome, "created_at", None))
    if created is None:
        return "NO_TIME"
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    hour = created.astimezone(timezone.utc).hour
    for name, start, end in SESSION_EDGES_UTC:
        if start <= hour < end:
            return name
    return "NO_TIME"


def _archive_span(rows, tracker) -> dict:
    """How far back the outcomes behind this card reach, and from where.

    Printed because the card used to read a capped log without saying so: a
    window longer than the log was silently a shorter window.
    """
    earliest = None
    for o in rows:
        t = _safe_dt(getattr(o, "resolved_at", None) or getattr(o, "exit_time", None))
        if t is None:
            continue
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        if earliest is None or t < earliest:
            earliest = t
    try:
        log_rows = len(tracker.outcomes())
    except Exception:
        log_rows = None
    return {"rows": len(rows), "log_rows": log_rows,
            "from": earliest.strftime("%Y-%m-%d") if earliest else None}


def _evidence_label(outcome) -> str:
    """PRIMARY when the signal carried its detector's own evidence, else THIN.

    ``UNRECORDED`` is its own label and never folded into either: signals from
    before the composition was persisted, and detectors that have not declared
    a primary set, are absences of data rather than thin setups. Calling them
    THIN would manufacture a finding out of a schema change.
    """
    parts = getattr(outcome, "score_parts", None)
    if not parts:
        return "UNRECORDED"
    primaries = _primary_components().get(getattr(outcome, "strategy", ""), frozenset())
    if not primaries:
        return "UNRECORDED"
    return "PRIMARY" if any(parts.get(name) for name in primaries) else "THIN"


def _spread_status(tracker) -> str:
    """The screener's own last word on why the book ticker did or did not answer.

    Counting uncovered signals states a symptom. "The venue served nothing",
    "the request failed" and "the symbols came back under other names" are
    three different faults behind that one symptom, two of which are not code
    changes at all.
    """
    try:
        row = tracker._store.read("spread_status", default=None) or {}
    except Exception:
        return ""
    status = str(row.get("status") or "")
    at = str(row.get("at") or "")
    return f"{status} @ {at}" if status and at else status


def _chase_drops(tracker, window_hours=None) -> dict:
    """What the chase gate rejected, and how far past the quote it had run.

    The gate drops candidates before ``record_signal``, so nothing it rejects
    appears anywhere else on this card — not in ``traded``, not in a bucket, not
    in the strategy rows. That is the same self-blinding shape as the AI and
    whale vetoes, and it is worse here for being invisible: a gate rejecting
    most of a strategy's setups and a gate that never fires produce an identical
    card. This says which, and by how much, so the limit can eventually be
    argued from drops rather than from a number somebody picked.
    """
    try:
        rows = tracker._store.read("chase_drops", default=None) or []
    except Exception:
        return {}
    if not isinstance(rows, list) or not rows:
        return {}
    if window_hours:
        cut = datetime.now(timezone.utc) - timedelta(hours=window_hours)
        kept = []
        for r in rows:
            try:
                if datetime.fromisoformat(str(r.get("at"))) >= cut:
                    kept.append(r)
            except ValueError:
                continue
        rows = kept
    if not rows:
        return {}
    by_strategy: dict[str, int] = {}
    chases: list[float] = []
    for r in rows:
        by_strategy[str(r.get("strategy") or "?")] = (
            by_strategy.get(str(r.get("strategy") or "?"), 0) + 1
        )
        try:
            chases.append(float(r.get("chase_r")))
        except (TypeError, ValueError):
            continue
    chases.sort()
    return {
        "n": len(rows),
        "by_strategy": dict(sorted(by_strategy.items(), key=lambda kv: -kv[1])),
        "median_chase_r": chases[len(chases) // 2] if chases else None,
        "max_chase_r": chases[-1] if chases else None,
    }


#: The store keys the on-chain collectors write, and the bucket prefix each one
#: feeds. A block that renders as nothing has to be able to say which.
_COLLECTOR_KEYS = {
    "whale": "whale_hyperliquid",
    "onchain": "onchain_valuation",
}

#: Blocks whose emptiness is not a collector fault. "learn" carries no snapshot
#: — an all-NONE column means the engine simply had nothing to say, which is a
#: finding rather than an outage, and quoting a collector status for it would
#: name a fault that does not exist.
_NO_COLLECTOR = ("learn", "conv", "liq", "combo", "sess", "jev", "mood")


def _collector_status(tracker, key: str) -> str:
    """Why a collector's dimension is empty: never ran, went stale, or covered nothing.

    The spread collector already reports itself, and the difference it made was
    immediate — an uncovered window stopped reading as "no effect found" and
    started reading as "not measured yet". The on-chain dimensions had no such
    line, so when their buckets vanished from the card the reader was left with
    silence, which is indistinguishable from a collector that ran and found
    nothing worth labelling.

    Three states, three different things to do, and none of them is code:
    absent means the collector never wrote, stale means it stopped writing, and
    a fresh snapshot covering symbols the bot does not trade means the universes
    have drifted apart.
    """
    try:
        doc = tracker._store.read(key, default=None)
    except Exception:
        return "state unreadable"
    if not isinstance(doc, dict):
        return "the collector has never written a snapshot"
    age = age_minutes(doc.get("ts"))
    symbols = doc.get("symbols")
    covered = len(symbols) if isinstance(symbols, dict) else 0
    when = f"{age:.0f}m old" if age is not None else "undated"
    if age is None:
        # An undated snapshot is treated as stale everywhere else; say so here
        # rather than quoting a coverage count nothing will act on.
        return f"snapshot is undated, so it is never used ({covered} symbols)"

    # The collector already records what it asked for and whether a rate limit
    # cut the run short. Both were being discarded here, which turned a
    # producer-side fault — "it only got two of the fifteen it wanted" — into a
    # reader-side observation about coverage, and sent anyone chasing it to the
    # wrong half of the system.
    requested = doc.get("requested")
    scope = (
        f"{covered} of {requested} symbols"
        if isinstance(requested, int) and requested > 0 else f"{covered} symbols"
    )
    limited = " (rate limited)" if doc.get("rate_limited") else ""
    if not covered:
        return f"snapshot {when} but carries no symbols{limited}"
    return (
        f"snapshot {when}, {scope}{limited} — "
        f"none of them traded in this window"
    )


def _measured_cost(rows: list, taker_fee_bps: float, round_trip_bps: float) -> dict:
    """Fee-and-spread cost priced from the spread each signal actually faced.

    Two taker fees plus one full spread — the position is opened at the ask and
    closed at the bid — and only the fees are the same on every symbol. The
    configured constant charges the whole book one number, which models a range
    spanning better than a basis point on BTC to ten on a freshly-rotated alt as
    a single point.

    **This is not the same quantity as the constant it sits beside.**
    ``round_trip_cost_bps`` is documented as taker fees both sides *plus
    slippage*; what is measured here has no slippage term in it at all, because
    a paper ledger has no fill to price one from. Two spreads under 10bps
    therefore make the measured figure land below the assumption every time,
    and a reader comparing them straight would conclude costs are cheaper than
    modelled when in fact one component is simply absent. The difference is
    returned as ``slippage_residual_bps`` and printed, so the comparison states
    what separates the two numbers instead of implying nothing does.

    Reported *alongside* the constant-based figure rather than replacing it.
    The sample straddles the change: signals booked before the spread was
    recorded carry none, and quietly re-pricing the old ones against a number
    they never saw would move every figure on the card mid-measurement, which
    is the era break this report has already had to drop a sample over once.

    Cost is averaged per trade rather than taken at the median risk, because
    expectancy is a mean and it is the mean that ``netR`` subtracts.

    Returns ``{}`` when nothing in the sample carries a spread.
    """
    priced = [
        (o, o.spread_bps, risk)
        for o in rows
        if getattr(o, "spread_bps", None) is not None
        and (risk := _risk_pct(o)) > 0
    ]
    if not priced:
        return {"covered": 0, "sample": len(rows)}

    spreads = [s for _, s, _ in priced]
    costs = [((2 * taker_fee_bps + s) / 100.0) / risk for _, s, risk in priced]
    median_spread = statistics.median(spreads)
    fee_spread = 2 * taker_fee_bps + median_spread
    return {
        "covered": len(priced),
        "sample": len(rows),
        "median_spread_bps": round(median_spread, 2),
        "min_spread_bps": round(min(spreads), 2),
        "max_spread_bps": round(max(spreads), 2),
        # Named for what it contains. It was called a "round trip", which is
        # what the assumption is also called, and two different quantities
        # under one name is how the missing component stayed invisible.
        "median_fee_spread_bps": round(fee_spread, 2),
        # What the assumption carries and this measurement does not. Negative
        # means the observed fees and spread have already overrun the constant,
        # so the constant is not merely missing slippage — it is too small.
        "slippage_residual_bps": round(round_trip_bps - fee_spread, 2),
        "cost_r": round(statistics.fmean(costs), 3),
    }


def _apply_fdr(families: tuple[dict, ...], fdr: float = DEFAULT_FDR) -> None:
    """Attach false-discovery-rate control across every bucket, in place.

    The family is the set of buckets the digest prints, because that is the set
    a reader actually scans. Each bucket's t is converted to a two-sided
    p-value on its own degrees of freedom, the whole family goes through
    Benjamini-Hochberg together, and each bucket carries away its raw p, its
    adjusted p and whether it survives.

    A bucket with fewer than two trades has no degrees of freedom and no
    p-value to adjust; it is scored 1.0, which keeps it in the family — it was
    still one of the rows on the card — without letting it claim anything.
    """
    buckets = [b for family in families for b in family.values()]
    if not buckets:
        return
    # Most buckets are one-sample tests on their own n, so n-1 is the default.
    # A two-sample contrast carries its own Welch degrees of freedom and says
    # so explicitly, because n-1 would overstate them and thin every p-value in
    # the family — the one direction this correction must not err in.
    raw = [
        t_to_p(b.get("t", 0.0), int(b.get("df", b.get("n", 0) - 1)))
        for b in buckets
    ]
    rejected, adjusted = benjamini_hochberg(raw, fdr)
    for bucket, p, adj, keep in zip(buckets, raw, adjusted, rejected):
        bucket["p_raw"] = round(p, 4)
        bucket["p_adj"] = round(adj, 4)
        bucket["fdr_survives"] = bool(keep)


def _token_conflict(tracker, window_hours: float) -> Optional[dict]:
    """The poller's record of Telegram 409s, if one landed in the window."""
    try:
        row = tracker._store.read("telegram_poll_conflict", default=None) or {}
    except Exception:
        return None
    last = row.get("last_at")
    if not last:
        return None
    try:
        at = datetime.fromisoformat(last)
    except (TypeError, ValueError):
        return None
    hours = window_hours if window_hours and window_hours > 0 else 24.0
    if datetime.now(timezone.utc) - at > timedelta(hours=hours):
        return None
    return {"count": int(row.get("count") or 0), "last_at": last}


def diagnose(
    tracker: Tracker,
    *,
    window_hours: Optional[float] = None,
    round_trip_bps: float = 20.0,
    taker_fee_bps: float = 5.0,
    max_cost_r: Optional[float] = None,
    tp1_banks_win: bool = False,
    state_dir: str = "",
    ai_available: Optional[bool] = None,
) -> dict:
    """Compute the full diagnostic over resolved outcomes.

    ``round_trip_bps`` is the assumed all-in cost of a trade (taker fees both
    sides plus slippage). It is converted into R using the median risk distance,
    because that is the unit the strategies actually target.

    ``taker_fee_bps`` prices the separate, *measured* figure reported beside it,
    which is fees plus the recorded spread and carries no slippage term. The two
    are different sums and the digest says so; see :func:`_measured_cost`.
    """
    # The archive, not the capped log: a window longer than the log used to
    # read only the rows that had survived the trim, with nothing on the card
    # to say so.
    history = getattr(tracker, "history", None)
    outcomes = history() if callable(history) else tracker.outcomes()
    archive_span = _archive_span(outcomes, tracker)
    if window_hours and window_hours > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
        outcomes = [
            o for o in outcomes
            if (ts := (_safe_dt(o.resolved_at) or _safe_dt(o.exit_time))) is not None
            and ts >= cutoff
        ]

    traded = [o for o in outcomes if o.status != Status.INVALIDATED.value]
    graded = [o for o in traded if Status(o.status).is_graded]

    def _cost_r(rows: list) -> tuple[float, float]:
        """Return ``(median 1R %, cost in R)`` for one population.

        Cost has to be computed from *that* population's own risk unit. A
        strategy stopping 0.12% from entry pays 1.67R in fees on a 20bps round
        trip, while one stopping 0.80% away pays 0.25R — charging both the
        portfolio median inverts their ranking outright, which is exactly what
        it did: the strategy reported as the only net-positive one was in fact
        paying fourteen times its own risk unit more than the report showed.
        """
        risks = [r for r in (_risk_pct(o) for o in rows) if r > 0]
        median = statistics.median(risks) if risks else 0.0
        return median, ((round_trip_bps / 100.0) / median if median else 0.0)

    median_1r, cost_r = _cost_r(traded)

    # Every figure below is charged this. Nine positions running through the
    # same BTC move are one move recorded nine times, and until now the card
    # said so on the concurrency line while quoting every t as though the
    # nominal count were the evidence.
    conc = concurrency(traded)
    overlap = conc["mean_open"]

    overall = _summarise([r_multiple_of(o) for o in traded], cost_r, 0.0, overlap)
    # The whole sample's spread is the reference every bucket is measured
    # against, so a bucket whose own spread collapsed borrows this one.
    sample_sd = overall["sd_r"]

    by_strategy: dict[str, dict] = {}
    for name in sorted({o.strategy for o in traded}):
        rows = [o for o in traded if o.strategy == name]
        graded_rows = [o for o in rows if Status(o.status).is_graded]
        strat_1r, strat_cost_r = _cost_r(rows)
        summary = _summarise(
            [r_multiple_of(o) for o in rows], strat_cost_r, sample_sd, overlap
        )
        summary["cost_r"] = round(strat_cost_r, 3)

        wins = sum(1 for o in graded_rows if Status(o.status).is_win)
        wr = (wins / len(graded_rows) * 100) if graded_rows else 0.0
        baselines = [
            b for b in (_no_edge_win_rate(o, tp1_banks_win) for o in rows) if b is not None
        ]
        no_edge = statistics.fmean(baselines) if baselines else None
        # How far the observed win rate sits from its own no-edge baseline, in
        # binomial standard deviations. Answers "is 33% good?" — which depends
        # entirely on the ladder, not on 50%.
        wr_z = None
        if no_edge is not None and graded_rows:
            p = no_edge / 100
            sd = math.sqrt(len(graded_rows) * p * (1 - p))
            if sd > 0:
                # Charged for overlap like every other statistic here. A win
                # rate counted over positions that shared one market move is
                # no more independent than the R-multiples they produced, and
                # leaving this one undiscounted would rebuild the very
                # inconsistency the rest of this change removes.
                wr_z = round(
                    (wins - len(graded_rows) * p) / (sd * math.sqrt(max(1.0, overlap))), 2
                )

        summary.update({
            "graded": len(graded_rows),
            "win_rate": round(wr, 1),
            "no_edge_win_rate": round(no_edge, 1) if no_edge is not None else None,
            "win_rate_z": wr_z,
            "median_1r_pct": round(strat_1r, 3),
        })
        by_strategy[name] = summary

    def _buckets_by(label_of) -> dict[str, dict]:
        """Split the traded sample on one label and summarise each side.

        Every dimension gets the same statistics as ``by_strategy``, because
        the question is always the same one — does this population's mean R
        differ from zero by enough to act on.
        """
        buckets: dict[str, dict] = {}
        for label in sorted({label_of(o) for o in traded}):
            rows = [o for o in traded if label_of(o) == label]
            graded_rows = [o for o in rows if Status(o.status).is_graded]
            _, bucket_cost_r = _cost_r(rows)
            summary = _summarise(
                [r_multiple_of(o) for o in rows], bucket_cost_r, sample_sd, overlap
            )
            wins = sum(1 for o in graded_rows if Status(o.status).is_win)
            summary.update({
                "graded": len(graded_rows),
                "win_rate": round(wins / len(graded_rows) * 100, 1) if graded_rows else 0.0,
            })
            buckets[label] = summary
        return buckets

    # On-chain dimensions: is any of the collected data actually predictive?
    # Today only the whale gate acts on any of it; these buckets are what
    # should decide whether the others earn a gate too, or whether the whale
    # threshold is set anywhere near right.
    #
    # NO_DATA stays its own bucket: a collector that was off is not a finding,
    # and folding it into NEUTRAL would dilute whatever real effect exists.
    def _onchain_buckets(key: str) -> dict[str, dict]:
        return _buckets_by(lambda o: getattr(o, key, "") or "NO_DATA")

    by_whale_stance = _onchain_buckets("whale_stance")
    by_onchain_bias = _onchain_buckets("onchain_bias")

    # Does the AI layer's verdict carry any information?
    #
    # This bucket exists because of the decision to keep the layer out of the
    # signal path. A live veto blinds itself: the signals it drops never become
    # outcomes, so a REJECT can never be checked against what the trade would
    # have done. In monitor mode every verdict is attached to a trade that ran
    # anyway, which makes this the only arrangement where the question is
    # answerable at all — and leaving it unmeasured would waste the only
    # advantage the arrangement buys.
    #
    # ABSTAIN and NO_AI stay separate for the same reason NO_DATA does: an
    # abstention is a failure of the layer, never an opinion it held, and a
    # switched-off layer never tried. Folding either into NEUTRAL would label a
    # missing verdict as a considered one.
    by_ai_verdict = _buckets_by(lambda o: o.ai_verdict or "NO_AI")

    # What the learning engine wanted to do, scored against what the trades
    # then did. This is the whole return on moving it to monitor mode: a bench
    # that fires can never be checked, because the symbol it silences stops
    # producing the outcomes that would settle it. Recorded instead, the
    # judgment becomes a bucket like any other, and "should this symbol have
    # been benched" turns into a question with an answer.
    by_learning_action = _buckets_by(
        lambda o: getattr(o, "learning_action", "") or "NONE"
    )

    # What the High-Conviction room thought of each signal the first time it
    # saw it, scored against what the trade then did. PASSED is the contrast
    # that means something: same book, same moment, the room chose against
    # them. See _conviction_label for why this is first look and not "ever
    # picked" — the first version of this bucket used the latter and could not
    # tell a skilled room from a coin.
    by_conviction = _buckets_by(_conviction_label)

    # Did the signal carry its detector's own primary evidence, or did it clear
    # the threshold on context alone?
    #
    # A score hides its composition, and the components behind one are not
    # interchangeable. PREDUMP reaches its threshold from a bearish divergence —
    # the tell its own docstring calls the strongest — and also from a stack of
    # awards that are near-coin-flips in any uptrend: measured over 1320 bars,
    # `vwap_premium` lands on 50.3% of them and `bear_fvg_above` on 49.5%,
    # against 2.5% for the divergence. Roughly a quarter of the signals in that
    # sweep carried neither a divergence nor a rejection candle, and read as a
    # description of a healthy uptrend rather than of distribution.
    #
    # Pooled under one strategy name those two populations answer neither
    # question, and this is the cheap way to separate them: the comparison is
    # paired inside a strategy, so the market move largely cancels, and the
    # standing lesson is that paired questions resolve at a fraction of the
    # sample a level question needs.
    #
    # Kept to two labels on purpose. Bucketing on the full component set would
    # be more informative per row and worse overall — every bucket enters the
    # same BH-FDR family, so cardinality is paid for by every other dimension
    # on the card.
    by_evidence = _buckets_by(_evidence_label)

    # Do thin books drag the result? Asked because costs are most of the loss
    # and the cost gate turned out not to be a lever (tighter-cost-gate): it
    # trades cost for gross one for one, so the question moves to whether some
    # population is gross-positive and merely paying too much to show it. Each
    # tier also carries its own measured fee+spread, because the assumed 20bps
    # charges a major and a thin alt the same, and that is the very difference
    # this split exists to see. Read the gross column for edge and the net one
    # for whether it survives; the tiers are not paired, so this is a level
    # question and needs far more sample than the paired ones.
    def _with_measured_cost(buckets: dict[str, dict], label_of) -> dict[str, dict]:
        for label, cell in buckets.items():
            rows = [o for o in traded if label_of(o) == label]
            measured = _measured_cost(rows, taker_fee_bps, round_trip_bps)
            if measured.get("cost_r") is not None:
                cell["median_spread_bps"] = measured["median_spread_bps"]
                cell["fee_spread_r"] = measured["cost_r"]
                cell["net_fee_spread_r"] = round(cell["mean_r"] - measured["cost_r"], 3)
        return buckets

    by_liquidity = _with_measured_cost(_buckets_by(_liquidity_label), _liquidity_label)

    # The pre-registered composite (see COMBO_SINCE). Scored only on signals
    # created after the rule was written, so the BEFORE rows are not a bucket
    # at all: reporting them would put the in-sample reading back on the card
    # beside the honest one. The gap is the number that matters, so it is
    # computed directly and joins the FDR family like the AI contrast.
    by_combo = _with_measured_cost(
        {k: v for k, v in _buckets_by(_combo_label).items() if k != "BEFORE"},
        _combo_label,
    )
    combo_edge = mean_gap(
        [r_multiple_of(o) for o in traded if _combo_label(o) == "COMBO"],
        [r_multiple_of(o) for o in traded if _combo_label(o) == "OTHER"],
        overlap,
    )

    # Does session context make a sweep better? Asked because the SMC method
    # the owner brought in waits for a sweep in the London/New York hours and the bot's
    # sweep detectors take one at any hour. Only TRAP and SCALP are split, by
    # the UTC hour of creation, at edges fixed before any read; the one gap the
    # question names joins the FDR family. A level question across hours, so
    # it needs far more than one card, and nothing about a session filters a
    # signal.
    by_session = _with_measured_cost(
        {k: v for k, v in _buckets_by(_session_label).items()
         if k not in ("NOT_SWEEP", "NO_TIME")},
        _session_label,
    )
    session_edge = mean_gap(
        [r_multiple_of(o) for o in traded if _session_label(o) in SESSION_ACTIVE],
        [r_multiple_of(o) for o in traded
         if _session_label(o) not in SESSION_ACTIVE | {"NOT_SWEEP", "NO_TIME"}],
        overlap,
    )

    # Each bucket above is measured against zero, which on a system whose
    # overall mean is negative answers a question nobody asked: every bucket
    # will read negative because every bucket pays the same costs. What decides
    # whether the verdict is worth anything is the *gap* between the two
    # opinionated buckets, so that contrast is computed directly rather than
    # left to a reader eyeballing two rows that were never compared.
    # Charged the same independence discount the concurrency line reports. The
    # contrast used to be quoted on the nominal count while eff_n_floor sat two
    # lines below saying the sample was a third that size — and the reader was
    # left to reconcile them, which on the one row anybody would act on is not
    # a reconciliation anyone performs.
    ai_edge = mean_gap(
        [r_multiple_of(o) for o in traded if o.ai_verdict == "CONFIRM"],
        [r_multiple_of(o) for o in traded if o.ai_verdict == "REJECT"],
        overlap,
    )

    # TypeSafe Jev per-signal monitor buckets. Kept empty until at least one
    # signal carries a Jev verdict so historical windows do not add a NO_JEV
    # row to the BH-FDR family. Once populated, LAYAK/RAGU/SKIP/ERR (and NO_JEV
    # on mixed windows) are scored beside measured fee+spread costs, and the
    # LAYAK-SKIP contrast joins the same FDR family as ai:CONFIRM-REJECT.
    _jev_label = lambda o: (getattr(o, "jev_verdict", "") or "NO_JEV")
    _raw_jev = _buckets_by(_jev_label)
    by_jev_verdict = (
        _with_measured_cost(_raw_jev, _jev_label)
        if any(k != "NO_JEV" for k in _raw_jev)
        else {}
    )
    jev_edge = mean_gap(
        [r_multiple_of(o) for o in traded if getattr(o, "jev_verdict", "") == "LAYAK"],
        [r_multiple_of(o) for o in traded if getattr(o, "jev_verdict", "") == "SKIP"],
        overlap,
    )

    # 4-state market mood monitor buckets (TRENDING/SIDEWAYS/CHOPPY/CRASH).
    # Kept empty until at least one signal carries market_mood so historical
    # windows do not add NO_MOOD to the BH-FDR family.
    from wolf.mood import CALM_MOODS, STRESS_MOODS

    _mood_label = lambda o: (getattr(o, "market_mood", "") or "NO_MOOD")
    _raw_mood = _buckets_by(_mood_label)
    by_mood = (
        _with_measured_cost(_raw_mood, _mood_label)
        if any(k != "NO_MOOD" for k in _raw_mood)
        else {}
    )
    mood_edge = mean_gap(
        [r_multiple_of(o) for o in traded if getattr(o, "market_mood", "") in CALM_MOODS],
        [r_multiple_of(o) for o in traded if getattr(o, "market_mood", "") in STRESS_MOODS],
        overlap,
    )

    # Whale stance crossed with strategy, because the one-dimensional split
    # cannot tell a real effect from a bookkeeping artefact. If the strategies
    # that lose are also the ones whose signals whales happen to agree with,
    # "trading with whales loses" is just those strategies losing, re-labelled.
    # Only the cross-tab separates the two, and the answer decides whether the
    # whale veto is filtering the right side.
    def _whale_by_strategy() -> dict[str, dict]:
        out: dict[str, dict] = {}
        for strategy in sorted({o.strategy or "?" for o in traded}):
            rows = [o for o in traded if (o.strategy or "?") == strategy]
            cells: dict[str, dict] = {}
            for stance in sorted({(o.whale_stance or "NO_DATA") for o in rows}):
                cell = [o for o in rows if (o.whale_stance or "NO_DATA") == stance]
                graded_cell = [o for o in cell if Status(o.status).is_graded]
                wins = sum(1 for o in graded_cell if Status(o.status).is_win)
                cells[stance] = {
                    "n": len(cell),
                    "graded": len(graded_cell),
                    "win_rate": round(wins / len(graded_cell) * 100, 1) if graded_cell else 0.0,
                    "mean_r": round(
                        statistics.fmean([r_multiple_of(o) for o in cell]), 3
                    ) if cell else 0.0,
                }
            out[strategy] = cells
        return out

    whale_by_strategy = _whale_by_strategy()

    status_counts: dict[str, int] = {}
    for o in outcomes:
        status_counts[o.status] = status_counts.get(o.status, 0) + 1

    ai_verdicts: dict[str, int] = {}
    for o in traded:
        key = o.ai_verdict or "NO_AI"
        ai_verdicts[key] = ai_verdicts.get(key, 0) + 1
    abstain_rate = (
        (ai_verdicts.get("ABSTAIN", 0) + ai_verdicts.get("NO_AI", 0)) / len(traded)
        if traded else 0.0
    )

    jev_verdicts: dict[str, int] = {}
    if by_jev_verdict:
        for o in traded:
            jkey = getattr(o, "jev_verdict", "") or "NO_JEV"
            jev_verdicts[jkey] = jev_verdicts.get(jkey, 0) + 1
    jev_ran = sum(v for k, v in jev_verdicts.items() if k != "NO_JEV")
    jev_errors = jev_verdicts.get("ERR", 0)
    jev_error_rate = (jev_errors / jev_ran) if jev_ran else 0.0

    # Multiplicity. Every bucket above carries its own t, and a reader scanning
    # a dozen of them for the convincing one is running a dozen tests while
    # judging each at the bar for a single test. At eleven buckets and p<0.05
    # that manufactures about one apparent finding per digest out of pure
    # noise. Adjusting them as one family puts the corrected number on the row,
    # so the correction does not depend on the reader remembering to make it.
    #
    # ``overall`` is deliberately excluded. It is the one question the bot was
    # built to answer, fixed before any data arrived; the buckets are a search
    # across subgroups. Folding the pre-registered question into the family it
    # was not part of would penalise it for tests it never ran.
    # The AI buckets and the contrast drawn from them are rows on the same
    # card, so they join the same family rather than getting a private bar.
    # This raises the threshold every other bucket has to clear, which is the
    # point: the reader who scans the strategy rows is now scanning the AI rows
    # too, and the correction has to know that.
    # conv:UNRANKED is printed but kept out of the family. Its membership is
    # decided by the outcome: a signal lands there when it resolved before the
    # hourly ranking first looked at it, which is mostly a fast stop. A bucket
    # chosen by how quickly a trade lost will always "survive" a test of
    # whether it lost, and on 2026-11-20 it became the first starred row any
    # card had printed. It answers nothing a filter could use before entry.
    families = [by_strategy, by_whale_stance, by_onchain_bias, by_ai_verdict,
                by_learning_action, by_evidence,
                {k: v for k, v in by_conviction.items() if k not in OUTCOME_DEFINED_CONV},
                by_liquidity, by_combo, by_session]
    if by_jev_verdict:
        families.append(by_jev_verdict)
    if by_mood:
        families.append(by_mood)
    if ai_edge is not None:
        families.append({"ai_edge": ai_edge})
    if jev_edge is not None:
        families.append({"jev_edge": jev_edge})
    if mood_edge is not None:
        families.append({"mood_edge": mood_edge})
    if combo_edge is not None:
        families.append({"combo_edge": combo_edge})
    if session_edge is not None:
        families.append({"session_edge": session_edge})
    _apply_fdr(tuple(families))

    ladder = _ladder_economics(traded)

    flags = []
    # Same durability test the startup card uses. The old check here only asked
    # whether the path was absolute, which passes /app/state_data — absolute and
    # still inside the container, so it is wiped exactly like a relative path.
    if state_dir and not state_is_persistent(state_dir):
        flags.append("STATE_NOT_PERSISTED")
    # Another process polling this bot's Telegram token: a second copy of the
    # bot, wherever it runs. Counted by the poller from Telegram's 409s.
    shared_token = _token_conflict(tracker, window_hours)
    if shared_token:
        flags.append(f"TELEGRAM_TOKEN_SHARED(x{shared_token['count']})")
    # Failures of the AI layer, counted over the signals it actually ran on.
    # NO_AI is excluded deliberately: a layer that is switched off never tried,
    # which is a configuration choice and not a fault, and folding it in here
    # would make a disabled AI read as a broken one.
    ai_ran = sum(v for k, v in ai_verdicts.items() if k != "NO_AI")
    ai_abstained = ai_verdicts.get("ABSTAIN", 0)
    ai_failure_rate = (ai_abstained / ai_ran) if ai_ran else 0.0
    abstain_reasons = _abstain_reasons(traded)
    # The flag carries only the leading fault: the full ranked list is printed
    # on the ai block above it, and a flags line long enough to wrap is a line
    # that gets skimmed past.
    detail = next(
        (f"{k} x{v}" for k, v in abstain_reasons.items()), ""
    )

    if traded and abstain_rate >= 0.99:
        flags.append(f"AI_NEVER_DECIDES({detail})" if detail else "AI_NEVER_DECIDES")
    elif ai_failure_rate > AI_DEGRADED_ABSTAIN_RATE:
        # The old card only spoke at total failure, so a layer failing on half
        # its signals counted the abstentions and never said why — the same
        # silence that let a 29/29 run go unnoticed, one degree quieter.
        flags.append(
            f"AI_DEGRADED({ai_abstained}/{ai_ran}={ai_failure_rate:.0%}"
            + (f" {detail}" if detail else "") + ")"
        )
    if jev_ran and jev_error_rate > AI_DEGRADED_ABSTAIN_RATE:
        flags.append(f"JEV_DEGRADED({jev_errors}/{jev_ran}={jev_error_rate:.0%})")
    if ai_available is False:
        flags.append("AI_CLIENT_UNAVAILABLE")
    unpriced = status_counts.get(Status.EXPIRED.value, 0)
    if unpriced:
        flags.append(f"UNPRICED_EXITS={unpriced}")
    if not tp1_banks_win:
        flags.append("TP1_BANKS_WIN_OFF")
    # Scaling out caps a perfect run: most of the size is sold before the last
    # rung, so no single trade can pay what the final rung is worth. An average
    # winner above that ceiling is arithmetically impossible, which means the
    # grading is wrong — not that the strategy is exceptional. Say so loudly,
    # because every number downstream inherits the error and they all look good.
    ceiling = LadderSettings().full_run_r
    if ladder["avg_win_r"] > ceiling:
        flags.append(f"AVG_WIN_ABOVE_LADDER_CEILING={ladder['avg_win_r']:.2f}R>{ceiling:.2f}R")

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_hours": window_hours,
        "sample": {
            "traded": len(traded),
            "graded": len(graded),
            "flat": status_counts.get(Status.EXPIRED_FLAT.value, 0),
            "invalidated": status_counts.get(Status.INVALIDATED.value, 0),
            "unpriced": unpriced,
        },
        "cost": {
            "round_trip_bps": round_trip_bps,
            "median_1r_pct": round(median_1r, 3),
            "cost_r": round(cost_r, 3),
            "measured": _measured_cost(traded, taker_fee_bps, round_trip_bps),
            "taker_fee_bps": taker_fee_bps,
            # The gate as the running process has it, not as the operator
            # believes they set it. An env var that never reached the
            # container leaves the code default in force and nothing on the
            # card contradicts the intention — which is how a threshold can be
            # "deployed" for days while every signal it was meant to reject
            # still arrives.
            "max_cost_r": max_cost_r,
            "min_1r_pct": (
                round((round_trip_bps / 100.0) / max_cost_r, 3)
                if max_cost_r else None
            ),
            "spread_status": _spread_status(tracker),
        },
        "chase": _chase_drops(tracker, window_hours),
        "overall": overall,
        "ladder": ladder,
        "by_strategy": by_strategy,
        "by_whale_stance": by_whale_stance,
        "whale_by_strategy": whale_by_strategy,
        "by_onchain_bias": by_onchain_bias,
        "by_ai_verdict": by_ai_verdict,
        "by_jev_verdict": by_jev_verdict,
        "by_mood": by_mood,
        "by_learning_action": by_learning_action,
        "by_evidence": by_evidence,
        "by_conviction": by_conviction,
        "by_liquidity": by_liquidity,
        "by_combo": by_combo,
        "combo_edge": combo_edge,
        "by_session": by_session,
        "session_edge": session_edge,
        "ai_edge": ai_edge,
        "jev_edge": jev_edge,
        "mood_edge": mood_edge,
        "collector_status": {
            label: _collector_status(tracker, key)
            for label, key in _COLLECTOR_KEYS.items()
        },
        "status_counts": status_counts,
        "ai_verdicts": ai_verdicts,
        "ai_abstain_reasons": abstain_reasons,
        "ai_failure_rate": round(ai_failure_rate, 3),
        "jev_verdicts": jev_verdicts,
        "jev_error_rate": round(jev_error_rate, 3),
        "concurrency": conc,
        "flags": flags,
        "token_conflict": shared_token,
        "state_dir": state_dir,
        "state_persistent": state_is_persistent(state_dir) if state_dir else None,
        "volume_mount": volume_mount(),
        "instance": instance_label(),
        "history": archive_span,
        "thresholds": {
            "min_conclusive_trades": MIN_CONCLUSIVE_TRADES,
            "conclusive_t": CONCLUSIVE_T,
        },
    }


def _gate_lines(cost: dict) -> list[str]:
    """The cost gate as the running process holds it.

    Printed beside the strategy rows it decides, because the failure this
    catches is silent by construction: an environment variable that never
    reached the container leaves the code default in force, every signal the
    new threshold was meant to reject keeps arriving, and no figure on the
    card says which threshold was actually applied. Reporting the derived
    minimum 1R as well makes the check a glance — compare it to the 1R column
    on each strategy row and a gate that is not biting is obvious.
    """
    max_cost_r = cost.get("max_cost_r")
    if max_cost_r is None:
        return []
    floor = cost.get("min_1r_pct")
    return [
        f"gate     max_cost_r={max_cost_r:g} => rejects 1R < "
        f"{floor:.2f}%" if floor else f"gate     max_cost_r={max_cost_r:g}"
    ]


def _measured_cost_lines(cost: dict) -> list[str]:
    """The spread-priced cost, when any of the sample carries a spread.

    Prints the range as well as the middle. A median alone would hide the very
    thing the measurement was added to expose: that one configured constant is
    standing in for symbols whose real spreads differ by an order of
    magnitude.

    The two figures are named for what each one contains, and the difference
    between them is spelled out. Printed side by side under one word — "round
    trip" for both — the measured number reads as a cheaper version of the
    assumed one, when the truthful reading is that it is a *different sum*: the
    constant carries a slippage allowance and the measurement has no slippage
    term at all. On a paper ledger there is no fill to price one from, so the
    honest move is to say what is missing rather than to invent a number for it
    or to let the comparison imply nothing is.
    """
    m = cost.get("measured") or {}
    covered, sample = m.get("covered", 0), m.get("sample", 0)
    if not covered:
        # Say nothing at all only when the field has never been populated;
        # once collection starts, silence would read as "no difference found".
        if not sample:
            return []
        why = cost.get("spread_status") or "collector has not reported yet"
        return [
            f"spread   no signal in this window recorded a spread "
            f"(0/{sample}) — cost above is the configured constant",
            f"         collector: {why}",
        ]
    residual = m["slippage_residual_bps"]
    if residual >= 0:
        gap = (
            f"incl. {residual:.2f}bps slippage the book cannot price "
            f"(paper ledger, no fill)"
        )
    else:
        # The constant is not merely missing a component; the observed fees and
        # spread already exceed it, so netR is understating the cost outright.
        gap = (
            f"but fees+spread overrun it by {-residual:.2f}bps — "
            f"constant too small, before any slippage"
        )
    return [
        f"spread   {m['median_spread_bps']:.2f}bps median "
        f"[{m['min_spread_bps']:.2f}..{m['max_spread_bps']:.2f}] "
        f"over {covered}/{sample} signals",
        f"         + 2x{cost['taker_fee_bps']:g}bps taker => "
        f"{m['median_fee_spread_bps']:.2f}bps fee+spread, "
        f"measured cost={m['cost_r']:.3f}R",
        f"         assumed {cost['round_trip_bps']:g}bps => "
        f"{cost['cost_r']:.3f}R, {gap}",
    ]


def _fdr_col(bucket: dict) -> str:
    """The bucket's multiplicity-adjusted p, formatted for the row.

    Empty when no adjustment was made, so a digest built before the family
    existed still renders rather than raising. A surviving bucket is marked
    ``*`` — the only mark on the card that means "this one cleared the bar the
    whole table was judged at", which is a different and much rarer claim than
    the t beside it.
    """
    if "p_adj" not in bucket:
        return ""
    mark = "*" if bucket.get("fdr_survives") else " "
    return f"padj={bucket['p_adj']:.3f}{mark} "


def _chase_lines(chase: dict) -> list[str]:
    """One line for what the chase gate rejected, or nothing when it did not.

    Silence here means the gate did not fire in this window, which is a real
    reading. Before the drops were recorded, silence and "the gate rejected most
    of MOMENTUM's setups" looked exactly the same on this card.
    """
    if not chase or not chase.get("n"):
        return []
    by = " ".join(f"{k}={v}" for k, v in (chase.get("by_strategy") or {}).items())
    med, mx = chase.get("median_chase_r"), chase.get("max_chase_r")
    tail = ""
    if med is not None and mx is not None:
        tail = f" — chase median {med:.2f}R max {mx:.2f}R"
    return [
        f"chase    {chase['n']} candidate(s) dropped for running past the quote "
        f"({by}){tail}",
        f"         never reached the ledger — not in traded, not in any bucket",
    ]


def render_digest(diag: dict) -> str:
    """Render the diagnostic as a compact fixed-shape text block.

    Small enough to paste back into a conversation whole, and ordered so the
    verdict and the evidence behind it sit together — the numbers a reader would
    need to disagree with the verdict are on the same line as the verdict.
    """
    s, c, o = diag["sample"], diag["cost"], diag["overall"]
    win = diag.get("window_hours")
    lines = [
        f"WOLF-DIAG v1 | {diag['generated_at']} | window={f'{win:g}h' if win else 'all'}",
        f"sample   traded={s['traded']} graded={s['graded']} flat={s['flat']} "
        f"invalid={s['invalidated']} unpriced={s['unpriced']}",
        f"cost     {c['round_trip_bps']:g}bps / 1R={c['median_1r_pct']:.2f}% => {c['cost_r']:.3f}R",
        *_gate_lines(c),
        *_measured_cost_lines(c),
        *_chase_lines(diag.get("chase") or {}),
        f"overall  meanR={o['mean_r']:+.3f} sdR={o['sd_r']:.2f} n={o['n']} "
        f"eff={o.get('eff_n', o['n'])} se={o['se_r']:.3f} t={o['t']:+.2f} "
        f"(nom {o.get('t_nominal', o['t']):+.2f}) "
        f"ci95=[{o['ci95'][0]:+.3f},{o['ci95'][1]:+.3f}]",
        f"         netR={o['net_r']:+.3f}  => {o['verdict']}",
    ]
    for name, b in diag["by_strategy"].items():
        base = "n/a" if b["no_edge_win_rate"] is None else f"{b['no_edge_win_rate']:.1f}"
        z = "n/a" if b["win_rate_z"] is None else f"{b['win_rate_z']:+.2f}"
        lines.append(
            f"{name:<9} n={b['n']} graded={b['graded']} wr={b['win_rate']:.1f} "
            f"noedge_wr={base} wr_z={z}"
        )
        lines.append(
            f"{'':<9} meanR={b['mean_r']:+.3f} sd={b['sd_r']:.2f} t={b['t']:+.2f} "
            f"{_fdr_col(b)}"
            f"ci95=[{b['ci95'][0]:+.3f},{b['ci95'][1]:+.3f}] 1R={b['median_1r_pct']:.2f}% "
            f"cost={b.get('cost_r', 0):.2f}R netR={b['net_r']:+.3f} => {b['verdict']}"
        )
    # On-chain and AI evidence. Each block is printed only once a bucket with a
    # real label exists, so a deployment with the collectors off does not carry
    # three lines of NO_DATA forever, and one with the AI switched off does not
    # carry a NO_AI row that answers nothing.
    for label, sentinel, buckets in (
        ("whale", "NO_DATA", diag.get("by_whale_stance") or {}),
        ("onchain", "NO_DATA", diag.get("by_onchain_bias") or {}),
        ("ai", "NO_AI", diag.get("by_ai_verdict") or {}),
        ("jev", "NO_JEV", diag.get("by_jev_verdict") or {}),
        ("mood", "NO_MOOD", diag.get("by_mood") or {}),
        ("learn", "NONE", diag.get("by_learning_action") or {}),
        ("evidence", "UNRECORDED", diag.get("by_evidence") or {}),
        ("conv", "UNRANKED", diag.get("by_conviction") or {}),
        ("liq", "NO_SPREAD", diag.get("by_liquidity") or {}),
        ("combo", "", diag.get("by_combo") or {}),
        ("sess", "", diag.get("by_session") or {}),
    ):
        real = {k: v for k, v in buckets.items() if k != sentinel}
        if not real:
            # Silence here reads as "measured, nothing to report", which is the
            # one thing it does not mean. Say which collector is quiet and why,
            # for the same reason the spread line does.
            why = (diag.get("collector_status") or {}).get(label)
            if why and buckets and label not in _NO_COLLECTOR:
                lines.append(f"{label + ':':<9} no {label} label on any signal — {why}")
            continue
        for name, b in buckets.items():
            lines.append(
                # Width fits the longest label the buckets can produce
                # ("onchain:SUPPORTS_SHORT"), so the columns stay aligned.
                f"{label + ':' + name:<22} n={b['n']} graded={b['graded']} "
                f"wr={b['win_rate']:.1f} meanR={b['mean_r']:+.3f} t={b['t']:+.2f} "
                f"{_fdr_col(b)}=> {b['verdict']}"
                + (" | outcome-defined (resolved before the first ranking), not tested"
                   if label == "conv" and name in OUTCOME_DEFINED_CONV else "")
                + (f" | spread {b['median_spread_bps']:.1f}bps fee+spread="
                   f"{b['fee_spread_r']:.3f}R net={b['net_fee_spread_r']:+.3f}"
                   if "fee_spread_r" in b else "")
            )

    # The contrast the AI rows exist to support. Printed on its own line rather
    # than left as a subtraction for the reader, because the two means it draws
    # from carry standard errors that do not appear on either row and the gap
    # is far noisier than either mean.
    combo_gap = diag.get("combo_edge")
    if combo_gap:
        lines.append(
            f"{'combo:COMBO-OTHER':<22} gap={combo_gap['gap_r']:+.3f}R "
            f"se={combo_gap['se_r']:.3f} t={combo_gap['t']:+.2f} df={combo_gap['df']} "
            f"{_fdr_col(combo_gap)}(n={combo_gap['n_a']}v{combo_gap['n_b']} "
            f"eff={combo_gap['eff_n']} nom_t={combo_gap['t_nominal']:+.2f})"
        )
    elif not diag.get("by_combo"):
        lines.append(
            f"{'combo:':<9} rule fixed {COMBO_SINCE:%Y-%m-%d} "
            "— no signal created since then has resolved in this window"
        )

    sess_gap = diag.get("session_edge")
    if sess_gap:
        lines.append(
            f"{'sess:LDN+NY-ASIA+LATE':<22} gap={sess_gap['gap_r']:+.3f}R "
            f"se={sess_gap['se_r']:.3f} t={sess_gap['t']:+.2f} df={sess_gap['df']} "
            f"{_fdr_col(sess_gap)}(TRAP+SCALP only, n={sess_gap['n_a']}v{sess_gap['n_b']} "
            f"eff={sess_gap['eff_n']} nom_t={sess_gap['t_nominal']:+.2f})"
        )

    gap = diag.get("ai_edge")
    if gap:
        lines.append(
            f"{'ai:CONFIRM-REJECT':<22} gap={gap['gap_r']:+.3f}R "
            f"se={gap['se_r']:.3f} t={gap['t']:+.2f} df={gap['df']} "
            f"{_fdr_col(gap)}(n={gap['n_a']}v{gap['n_b']} "
            f"eff={gap['eff_n']} nom_t={gap['t_nominal']:+.2f})"
        )

    jgap = diag.get("jev_edge")
    if jgap:
        lines.append(
            f"{'jev:LAYAK-SKIP':<22} gap={jgap['gap_r']:+.3f}R "
            f"se={jgap['se_r']:.3f} t={jgap['t']:+.2f} df={jgap['df']} "
            f"{_fdr_col(jgap)}(n={jgap['n_a']}v{jgap['n_b']} "
            f"eff={jgap['eff_n']} nom_t={jgap['t_nominal']:+.2f})"
        )

    mgap = diag.get("mood_edge")
    if mgap:
        lines.append(
            f"{'mood:CALM-STRESS':<22} gap={mgap['gap_r']:+.3f}R "
            f"se={mgap['se_r']:.3f} t={mgap['t']:+.2f} df={mgap['df']} "
            f"{_fdr_col(mgap)}(n={mgap['n_a']}v{mgap['n_b']} "
            f"eff={mgap['eff_n']} nom_t={mgap['t_nominal']:+.2f})"
        )

    # Cross-tab, printed only when a whale stance actually varies within a
    # strategy — that is the only case where it can separate a whale effect
    # from the strategy mix, and the only case worth the extra lines.
    cross = diag.get("whale_by_strategy") or {}
    informative = {
        name: cells for name, cells in cross.items()
        if len([k for k in cells if k != "NO_DATA"]) >= 2
    }
    for name, cells in informative.items():
        lines.append(
            f"wxs:{name:<18} " + "  ".join(
                f"{stance}(n={c['n']},wr={c['win_rate']:.0f},R={c['mean_r']:+.2f})"
                for stance, c in sorted(cells.items())
            )
        )

    if diag.get("state_dir"):
        mark = "ok" if diag.get("state_persistent") else "EPHEMERAL"
        mount = diag.get("volume_mount") or "none detected"
        lines.append(f"state    {diag['state_dir']} [{mark}] volume_mount={mount}")
    if diag.get("instance"):
        lines.append(f"instance {diag['instance']}")
    hist = diag.get("history") or {}
    if hist.get("rows"):
        lines.append(
            f"history  {hist['rows']} resolved rows on record from {hist['from']} "
            f"(archive + capped log of {hist['log_rows']})"
        )
    lad = diag.get("ladder") or {}
    if lad.get("avg_win_r") or lad.get("avg_loss_r"):
        fill = lad.get("rung_fill_rate") or {}
        lines.append(
            f"ladder   avgWin={lad['avg_win_r']:+.2f}R avgLoss=-{lad['avg_loss_r']:.2f}R "
            f"=> needs WR>{lad['breakeven_win_rate']:.1f}%  "
            + " ".join(f"{k}={v:.0f}%" for k, v in fill.items())
        )
    if diag["status_counts"]:
        lines.append(
            "status   " + " ".join(f"{k}={v}" for k, v in sorted(diag["status_counts"].items()))
        )
    conc = diag["concurrency"]
    lines.append(
        f"concur   mean_open={conc['mean_open']} max_open={conc['max_open']} "
        f"eff_n_floor={conc['eff_n_floor']} — every se, t and ci95 above is "
        f"charged this"
    )
    if diag["ai_verdicts"]:
        lines.append(
            "ai       " + " ".join(f"{k}={v}" for k, v in sorted(diag["ai_verdicts"].items()))
        )
        # Printed whenever anything abstained, at any rate. An abstention is a
        # failure of the layer, never an opinion it held, so the count is only
        # half a sentence: it says how often the AI failed and not once what
        # went wrong. Two of the three faults are fixed outside this codebase.
        reasons = diag.get("ai_abstain_reasons") or {}
        if reasons:
            rate = diag.get("ai_failure_rate", 0.0)
            lines.append(f"         abstained on {rate:.0%} of the signals it ran on:")
            for reason, count in list(reasons.items())[:3]:
                lines.append(f"           x{count} {reason}")
    if diag.get("jev_verdicts"):
        lines.append(
            "jev      " + " ".join(f"{k}={v}" for k, v in sorted(diag["jev_verdicts"].items()))
        )
    if diag["flags"]:
        lines.append("flags    " + " ".join(diag["flags"]))
    if diag.get("token_conflict"):
        tc = diag["token_conflict"]
        lines.append(
            f"telegram another process is polling this bot token (last {tc['last_at'][:16]}Z): "
            "a second copy of the bot is running and posting to this chat"
        )
    n_family = -sum(1 for k in (diag.get("by_conviction") or {}) if k in OUTCOME_DEFINED_CONV) + sum(
        len(diag.get(k) or {})
        for k in ("by_strategy", "by_whale_stance", "by_onchain_bias",
                  "by_ai_verdict", "by_jev_verdict", "by_mood", "by_learning_action", "by_evidence",
                  "by_conviction", "by_liquidity", "by_combo", "by_session")
    ) + (1 if diag.get("ai_edge") else 0) + (1 if diag.get("jev_edge") else 0) \
        + (1 if diag.get("mood_edge") else 0) \
        + (1 if diag.get("combo_edge") else 0) + (1 if diag.get("session_edge") else 0)
    if n_family:
        lines.append(
            f"fdr      padj = p across all {n_family} buckets at FDR "
            f"{DEFAULT_FDR:.2f} (* = survives); overall is not in the family"
        )
    return "\n".join(lines)
