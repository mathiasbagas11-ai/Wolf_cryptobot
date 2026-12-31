"""Signal outcome tracker — the core of the bot.

Every signal the bot emits is recorded as PENDING. On each tracking cycle the
tracker replays the 15m candles since the signal was created and advances its
lifecycle:

    PENDING --(price touches entry)--> ACTIVE --(TP rungs)--> TP_HIT
                                             \\--(stop)------> SL_HIT
    PENDING --(entry never touched, timeout)-> INVALIDATED
    ACTIVE  --(timeout, in profit/loss)------> EXPIRED_WIN / EXPIRED_LOSS

Design notes (improvements over the previous bot):
* No module-level mutable state. The :class:`Tracker` owns its dependencies
  (state store, exchange client, settings) which are injected explicitly, so it
  can be constructed in a test with fakes.
* All persistence goes through :class:`~wolf.state.StateStore` (atomic + locked).
* Per-signal evaluation is wrapped so a single bad symbol cannot wedge the whole
  batch — every other signal still resolves and state is still saved.
* Exceptions are caught narrowly and logged, never silently swallowed.
"""

from __future__ import annotations

import logging
import math
import statistics
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from wolf.config import LadderSettings, TrackerSettings
from wolf.exchange import BinanceClient
from wolf.models import Direction, EntryMode, Signal, Status, TpRung
from wolf.state import StateStore

log = logging.getLogger("wolf.tracker")

# Below this many graded trades, a win rate is a small-sample artefact rather
# than a finding — a "0.0% WR" off one trade says nothing about the strategy.
MIN_GRADED_FOR_VERDICT = 20

PENDING_KEY = "pending_signals"
OUTCOMES_KEY = "signal_outcomes"
#: Every resolved outcome, kept for good. The outcome log above is capped
#: (``max_outcomes``) and drops its oldest rows, so a window longer than the
#: log silently read only what was left — ~25 days on the live deployment.
#: This append-only copy is what long windows read instead.
ARCHIVE_KEY = "signal_outcomes_archive"

# Notify callback: (signal, event, info) -> None. ``event`` is one of
# ACTIVATED | TP_HIT | RESOLVED.
NotifyFn = Callable[[Signal, str, dict], None]


def _parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def normalize_ladder(
    tps: Optional[list[dict]],
    tp: float,
    sl: float,
    entry: float,
    is_long: bool,
) -> list[TpRung]:
    """Build a clean TP ladder ordered nearest-to-entry first.

    Rungs on the wrong side of entry (i.e. not in profit territory) are dropped.
    If no valid ladder is supplied, falls back to a single rung at ``tp``.

    Allocations are repaired rather than trusted, so that whatever comes in,
    the ladder that comes out closes exactly 100% of the position and a scaled
    exit can never leak or double-count size. A rung may arrive without one (a
    hand-posted API signal, a ladder stored before the field existed), and
    dropping an invalid rung changes what the survivors should carry.

    A ladder that specifies *no* allocations is split evenly rather than given
    the configured front-loaded weights. Silence is not a preference: assuming
    50/30/20 for an old two-rung ladder would retroactively re-grade outcomes
    that were booked under an even split, quietly rewriting recorded history.
    Detectors state their allocations explicitly, so only legacy rungs land
    here.
    """
    rungs: list[TpRung] = []
    for raw in tps or []:
        try:
            price = float(raw["price"])
            level = int(raw.get("level", 0))
        except (KeyError, TypeError, ValueError):
            continue
        if not price or not level:
            continue
        if (is_long and price > entry) or (not is_long and price < entry):
            rungs.append(TpRung(
                level=level,
                price=price,
                allocation=float(raw.get("allocation") or 0.0),
                r_multiple=float(raw.get("r_multiple") or 0.0),
            ))
    if not rungs and tp:
        if (is_long and tp > entry) or (not is_long and tp < entry):
            rungs.append(TpRung(level=1, price=float(tp)))
    rungs.sort(key=lambda r: r.price, reverse=not is_long)

    supplied = sum(r.allocation for r in rungs)
    even = 1 / len(rungs) if rungs else 0.0
    risk_per_unit = abs(entry - sl)
    for i, rung in enumerate(rungs):
        rung.level = i + 1
        rung.allocation = round(
            even if supplied <= 0 else rung.allocation / supplied, 6
        )
        if not rung.r_multiple and risk_per_unit > 0:
            rung.r_multiple = round(abs(rung.price - entry) / risk_per_unit, 3)
    return rungs


def _resolved_at(sig: Signal) -> Optional[datetime]:
    """When an outcome was booked, for windowing. ``None`` if unparseable."""
    for value in (sig.resolved_at, sig.exit_time):
        if value:
            try:
                return _parse_iso(value)
            except (ValueError, TypeError):
                continue
    return None


def _risk_pct(sig: Signal) -> float:
    """Distance from entry to stop, in percent — one unit of risk (1R)."""
    if sig.entry_price <= 0:
        return 0.0
    return abs(sig.entry_price - sig.sl) / sig.entry_price * 100


def r_multiple_of(sig: Signal) -> float:
    """PnL in units of the trade's own risk.

    Derived on read rather than trusted from storage, so outcomes booked before
    ``r_multiple`` existed still report correctly — entry and sl are persisted,
    which is all the conversion needs. No backfill migration required.
    """
    if sig.r_multiple is not None:
        return sig.r_multiple
    risk = _risk_pct(sig)
    if not risk or sig.pnl_pct is None:
        return 0.0
    return round(sig.pnl_pct / risk, 3)


def _replay_start_ms(sig: Signal, created_ts: int) -> int:
    """First candle open time the replay may include, inclusive.

    A MOMENTUM_NOW entry is priced at ``closes[-1]`` — the close of the last
    *closed* bar of the detector's own timeframe. On a 1h detector scanned at
    10:07 that price was printed at 10:00, yet the replay only picked up 15m
    bars opening after 10:07, so it started at 10:15. The fifteen minutes in
    between were credited to the entry and hidden from the stop, on exactly
    the kind of fast move that makes a momentum detector fire: the position
    banked the run-up for free and could not be stopped out during it.

    Replaying from the bar the entry price came from closes that window. Only
    immediate entries get it — a RETEST_WAIT entry is a *level*, not a stale
    quote, and must never be activated by price action that predates it.
    """
    # Everything else keeps the old rule: strictly after the signal existed.
    if sig.entry_mode.upper() != EntryMode.MOMENTUM_NOW.value:
        return created_ts + 1
    priced_at = sig.priced_at
    if not priced_at:
        return created_ts + 1
    return int(_parse_iso(priced_at).timestamp() * 1000)


def _activation_time(sig: Signal, created_at: datetime) -> datetime:
    """When the position actually went live.

    For a MOMENTUM_NOW entry that is the moment its price was printed — the
    close of the bar :func:`_replay_start_ms` picks out, not the later moment
    the alert was assembled. Anything else falls back to ``created_at``, as do
    records written before ``activated_at`` was persisted.
    """
    if sig.activated_at:
        try:
            return _parse_iso(sig.activated_at)
        except (ValueError, TypeError):
            pass
    start_ms = _replay_start_ms(sig, int(created_at.timestamp() * 1000))
    return min(created_at, datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc))


def _partial_pnl(
    entry: float,
    is_long: bool,
    ladder: list[TpRung],
    tps_hit: list[int],
    stop_price: float,
) -> float:
    """Blended PnL% of a scaled exit.

    Each *hit* rung's slice is booked at its target price and every remaining
    slice is closed at ``stop_price`` (breakeven once TP1 has moved the stop),
    which is what scores a TP1-banked stop-out as the partial win it is.

    Slices are weighted by each rung's ``allocation``, so a front-loaded ladder
    banks what it actually closes at the near rung instead of assuming every
    rung carries the same size. ``normalize_ladder`` guarantees the weights sum
    to 1; the even-split fallback here only covers a ladder built by hand.
    """
    n = len(ladder)
    if n == 0 or entry <= 0:
        return 0.0

    def pct(px: float) -> float:
        move = (px - entry) if is_long else (entry - px)
        return move / entry * 100

    weights = [r.allocation for r in ladder]
    if sum(weights) <= 0:
        weights = [1 / n] * n
    total_w = sum(weights) or 1.0

    hit = set(tps_hit)
    return sum(
        (w / total_w) * pct(r.price if r.level in hit else stop_price)
        for r, w in zip(ladder, weights)
    )


class EvalResult:
    """Outcome of replaying candles for one signal."""

    __slots__ = (
        "activated",
        "activated_time",
        "tps_hit",
        "tps_meta",
        "terminal",
        "exit_price",
        "exit_time",
        "realized_pnl_pct",
        "timeout_price",
        "mfe_r",
        "mae_r",
    )

    def __init__(self) -> None:
        self.activated: bool = False
        self.activated_time: Optional[datetime] = None
        self.tps_hit: list[int] = []
        self.tps_meta: dict[int, tuple[float, datetime]] = {}
        self.terminal: Optional[Status] = None
        self.exit_price: Optional[float] = None
        self.exit_time: Optional[datetime] = None
        # Blended PnL% of a scaled exit; set only for a partial (TP1-banked) win
        # so _resolve books the realized number instead of the single-exit geom.
        self.realized_pnl_pct: Optional[float] = None
        # Best and worst excursion in R across the live bars, through the
        # bar that resolved the trade; None until the position is live.
        self.mfe_r: Optional[float] = None
        self.mae_r: Optional[float] = None
        # The real market price at a blended timeout, kept because exit_price is
        # then overwritten with a synthetic figure derived from the PnL. It is
        # the only input the blend reads, so a row that has lost it cannot be
        # re-derived or audited — and cannot be told apart from a single exit.
        self.timeout_price: Optional[float] = None


class Tracker:
    def __init__(
        self,
        store: StateStore,
        client: BinanceClient,
        settings: TrackerSettings,
        notify: Optional[NotifyFn] = None,
        account=None,
        learning=None,
        ladder: Optional[LadderSettings] = None,
    ) -> None:
        self._store = store
        self._client = client
        self._settings = settings
        self._ladder = ladder or LadderSettings()
        self._notify = notify or (lambda *_: None)
        self._account = account  # optional PaperAccount for the Trade Report
        self._learning = learning  # optional LearningEngine fed on resolution
        # Guards the compound read-modify-write of pending_signals. StateStore
        # makes each read/write atomic, but record_signal and check_pending each
        # do load -> mutate -> save, which would otherwise interleave when the
        # scheduler runs the `scan` (record) and `track` (check) jobs on separate
        # threads — a lost-update race. This lock serialises those critical
        # sections; reads (active_signals/outcomes/stats) stay lock-free.
        self._lock = threading.RLock()

    # ── persistence helpers ────────────────────────────────────────────
    def _load_pending(self) -> list[Signal]:
        raw = self._store.read(PENDING_KEY, default=[])
        return [Signal.from_dict(d) for d in raw if isinstance(d, dict)]

    def _save_pending(self, signals: list[Signal]) -> None:
        self._store.write(PENDING_KEY, [s.to_dict() for s in signals])

    def _seed_archive(self) -> None:
        """Start the archive from whatever the capped log still holds.

        Rows already trimmed from the log are gone and cannot be recovered;
        everything still in it is copied once, the first time this runs.
        """
        try:
            if self._store.lines_exist(ARCHIVE_KEY):
                return
            rows = [d for d in (self._store.read(OUTCOMES_KEY, default=[]) or [])
                    if isinstance(d, dict)]
            self._store.append_lines(ARCHIVE_KEY, rows)
            if rows:
                log.info("Outcome archive started with %d rows from the capped log", len(rows))
        except Exception:
            log.exception("Could not seed the outcome archive")

    def _append_outcome(self, signal: Signal) -> None:
        cap = self._settings.max_outcomes
        row = signal.to_dict()
        self._seed_archive()
        try:
            self._store.append_lines(ARCHIVE_KEY, [row])
        except Exception:
            # The archive is a measurement aid; a failure to write it must
            # never stop the ledger itself from booking the outcome.
            log.exception("Could not archive outcome %s", signal.id)
        self._store.update(
            OUTCOMES_KEY,
            lambda cur: ((cur or []) + [row])[-cap:],
            default=[],
        )

    # ── recording ──────────────────────────────────────────────────────
    def record_signal(
        self,
        symbol: str,
        signal_type: str,
        direction: str,
        entry_price: float,
        tp: float,
        sl: float,
        score: int = 0,
        confluence_level: str = "",
        reasons: Optional[list[str]] = None,
        score_parts: Optional[dict] = None,
        strategy: str = "CONFIRMED",
        entry_mode: str = EntryMode.RETEST_WAIT.value,
        timeframe: str = "15m",
        tps: Optional[list[dict]] = None,
        ai_verdict: str = "",
        ai_confidence: int = 0,
        ai_rationale: str = "",
        ai_vetoed: bool = False,
        jev_verdict: str = "",
        jev_confidence: int = 0,
        jev_score: Optional[float] = None,
        jev_summary: str = "",
        jev_checks: Optional[dict] = None,
        market_mood: str = "",
        against_regime: bool = False,
        weak_strategy: bool = False,
        learning_action: str = "",
        bounce_flagged: bool = False,
        risk_scale: float = 1.0,
        entry_quoted_live: bool = False,
        spread_bps: Optional[float] = None,
        onchain_bias: str = "",
        whale_stance: str = "",
        whale_net_wallets: int = 0,
        coinbase_premium_pct: Optional[float] = None,
    ) -> Optional[Signal]:
        """Record a freshly-emitted signal as PENDING.

        Returns the stored :class:`Signal`, or ``None`` if the signal was
        rejected (bad prices) or deduplicated.
        """
        try:
            entry = float(entry_price)
            tp_f = float(tp)
            sl_f = float(sl)
        except (TypeError, ValueError):
            log.warning("Reject %s %s: non-numeric prices", symbol, direction)
            return None

        if entry <= 0 or tp_f <= 0 or sl_f <= 0:
            log.warning("Reject %s %s: non-positive prices", symbol, direction)
            return None

        is_long = direction.upper() == Direction.LONG.value
        # Sanity: TP/SL must be on the correct side of entry, otherwise an
        # outcome could be mis-marked as a win when it's actually a loss.
        if is_long and not (tp_f > entry > sl_f):
            log.warning("Reject %s LONG: need tp>entry>sl (%.6g/%.6g/%.6g)", symbol, tp_f, entry, sl_f)
            return None
        if not is_long and not (tp_f < entry < sl_f):
            log.warning("Reject %s SHORT: need tp<entry<sl (%.6g/%.6g/%.6g)", symbol, tp_f, entry, sl_f)
            return None

        # The reward:risk policy is enforced in the screener, which covers every
        # signal the bot generates itself. A hand-posted API signal bypasses
        # that path, so flag it here rather than let a sub-policy trade enter
        # the sample unremarked — deliberate overrides are allowed, silent ones
        # are what quietly drag the measured expectancy down.
        risk_per_unit = abs(entry - sl_f)
        rr = abs(tp_f - entry) / risk_per_unit if risk_per_unit else 0.0
        if rr and rr < self._ladder.rr_target * 0.8:
            log.warning(
                "%s %s recorded at R:R %.2f, below the %.1f target — "
                "expected only for a manual override",
                symbol, direction, rr, self._ladder.rr_target,
            )

        ladder = normalize_ladder(tps, tp_f, sl_f, entry, is_long)
        signal = Signal(
            symbol=symbol,
            signal_type=signal_type,
            direction=direction.upper(),
            entry_price=entry,
            tp=tp_f,
            sl=sl_f,
            score=int(score),
            confluence_level=confluence_level,
            reasons=reasons or [],
            score_parts=dict(score_parts or {}),
            strategy=strategy,
            timeframe=timeframe,
            entry_mode=(entry_mode or EntryMode.RETEST_WAIT.value).upper(),
            tp_ladder=[r.to_dict() for r in ladder],
            timeout_hours=self._settings.timeout_for(signal_type),
            ai_verdict=ai_verdict,
            ai_confidence=ai_confidence,
            ai_rationale=ai_rationale,
            ai_vetoed=ai_vetoed,
            jev_verdict=jev_verdict,
            jev_confidence=int(jev_confidence or 0),
            jev_score=jev_score,
            jev_summary=jev_summary,
            jev_checks=dict(jev_checks or {}),
            market_mood=market_mood,
            onchain_bias=onchain_bias,
            whale_stance=whale_stance,
            whale_net_wallets=whale_net_wallets,
            coinbase_premium_pct=coinbase_premium_pct,
            against_regime=against_regime,
            weak_strategy=weak_strategy,
            learning_action=learning_action,
            bounce_flagged=bounce_flagged,
            risk_scale=risk_scale,
            entry_quoted_live=entry_quoted_live,
            spread_bps=spread_bps,
        )

        dedup_min = self._settings.dedup_for(signal.signal_type)
        with self._lock:
            pending = self._load_pending()
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=dedup_min)
            for existing in pending:
                if (
                    existing.symbol == symbol
                    and existing.direction == signal.direction
                    and existing.status in (Status.PENDING.value, Status.ACTIVE.value)
                ):
                    try:
                        if _parse_iso(existing.created_at) > cutoff:
                            log.debug("Dedup %s %s within %dm", symbol, direction, dedup_min)
                            return None
                    except ValueError:
                        continue

            pending.append(signal)
            self._save_pending(pending)
        log.info(
            "Tracked %s %s @ %.6g | TP %.6g SL %.6g",
            symbol, signal.direction, entry, tp_f, sl_f,
        )
        return signal

    def _advanced_stop(self, current, entry, ladder, rung, first_lvl, is_long):
        """Where the stop sits once ``rung`` has filled.

        Under "breakeven" only the first rung moves it, to entry, and nothing
        moves it again — so a trade that reaches TP2 still hands its last slice
        back to entry if price turns. Under "ladder" every rung pushes the stop
        to the rung beneath it, which for TP1 is the same breakeven move.
        Under "none" it never moves at all: the remainder keeps running against
        the original stop, which is the only setting that lets a banked TP1 end
        up a net loss — and the only one that does not cap most winners at the
        0.5R a breakeven scratch pays.

        The stop is never walked backwards: rungs can fill out of order on a
        single wide bar, and a later rung must not undo an earlier advance.
        """
        if self._ladder.stop_advance == "none":
            return current  # the stop stays where the detector put it
        if rung.level == first_lvl:
            return entry
        if self._ladder.stop_advance != "ladder":
            return current
        below = [r for r in ladder if r.level < rung.level]
        if not below:
            return current
        target = max(below, key=lambda r: r.level).price
        return max(current, target) if is_long else min(current, target)

    # ── evaluation ──────────────────────────────────────────────────────
    def _evaluate(self, sig: Signal, future: list, created_at: datetime, now: datetime) -> EvalResult:
        res = EvalResult()
        is_long = sig.is_long
        entry = sig.entry_price
        ladder = normalize_ladder(sig.tp_ladder, sig.tp, sig.sl, entry, is_long)
        momentum = sig.entry_mode.upper() == EntryMode.MOMENTUM_NOW.value

        res.activated = bool(sig.activated) or momentum
        # A signal that activated on an earlier cycle must resume from the candle
        # it actually activated on, not from created_at. Every cycle replays the
        # whole history, so treating pre-activation candles as live would let them
        # register TP/SL hits the position was never open for — for a RETEST_WAIT
        # long, price sits *above* entry until the retest, which is exactly where
        # the TP rungs are.
        res.activated_time = _activation_time(sig, created_at) if res.activated else None
        eff_sl = sig.sl
        first_lvl = ladder[0].level if ladder else None
        risk_abs = abs(entry - sig.sl)

        for c in future:
            c_time = datetime.fromtimestamp(c.time / 1000, tz=timezone.utc)

            if not res.activated:
                touched = (is_long and c.low <= entry) or (not is_long and c.high >= entry)
                if touched:
                    res.activated = True
                    res.activated_time = c_time
                else:
                    continue
            elif res.activated_time is not None and c_time < res.activated_time:
                continue  # candle predates activation — no position existed yet

            # The excursion is read before any exit rule on this bar, so the
            # bar that closes the trade still counts: a stop-out bar reached
            # at least -1R and says so. On that bar the far side may have
            # traded after the exit, which the bar cannot tell apart; it is
            # the same ambiguity the intrabar rule below resolves, and here
            # it can only widen the figure, never invent a path.
            if risk_abs > 0:
                fav = (c.high - entry) if is_long else (entry - c.low)
                adv = (entry - c.low) if is_long else (c.high - entry)
                res.mfe_r = max(res.mfe_r if res.mfe_r is not None else 0.0, fav / risk_abs)
                res.mae_r = max(res.mae_r if res.mae_r is not None else 0.0, adv / risk_abs)

            # A candle reports its high and its low but not the order they
            # traded in. On a bar wide enough to reach both a take-profit and
            # the stop, that order decides the outcome, so it has to be assumed.
            #
            # With ``intrabar_tp_first`` the order is inferred from the bar's own
            # direction: a bar closing down printed its high first, one closing
            # up printed its low first. Whichever extreme came first is the side
            # that acts first.
            #
            # Inferring beats fixing the order either way. Always taking the stop
            # first writes off a TP1 that plainly filled before the reversal.
            # Always taking the profit first is worse still: the bar that *fills*
            # TP1 routinely dips to entry beforehand, so it would be closed out
            # by the breakeven stop it had just created.
            high_first = c.close < c.open
            tp_side_first = high_first if is_long else not high_first
            stop_acts_first = not (self._ladder.intrabar_tp_first and tp_side_first)

            def _stopped_out() -> bool:
                return (is_long and c.low <= eff_sl) or (not is_long and c.high >= eff_sl)

            def _close_at_stop() -> None:
                banked = first_lvl is not None and first_lvl in res.tps_hit
                if banked and self._settings.tp1_banks_win:
                    # TP1 is already locked in and the stop now sits at breakeven,
                    # so a scaled exit (a slice booked at each hit rung, the rest
                    # at the stop) nets a partial profit — grade it a win.
                    realized = round(
                        _partial_pnl(entry, is_long, ladder, res.tps_hit, eff_sl), 3
                    )
                    res.terminal = Status.TP_HIT
                    res.realized_pnl_pct = realized
                    # Effective single exit price consistent with the blended PnL,
                    # so the report's Entry→Exit never contradicts the PnL%.
                    res.exit_price = (
                        entry * (1 + realized / 100) if is_long
                        else entry * (1 - realized / 100)
                    )
                else:
                    res.terminal = Status.SL_HIT
                    res.exit_price = eff_sl
                res.exit_time = c_time

            if stop_acts_first and _stopped_out():
                _close_at_stop()
                break

            for rung in ladder:
                if rung.level in res.tps_hit:
                    continue
                hit = (is_long and c.high >= rung.price) or (not is_long and c.low <= rung.price)
                if hit:
                    res.tps_hit.append(rung.level)
                    res.tps_meta[rung.level] = (rung.price, c_time)
                    eff_sl = self._advanced_stop(eff_sl, entry, ladder, rung, first_lvl, is_long)

            if ladder and len(res.tps_hit) >= len(ladder):
                # Every rung filled. Book it the same scaled way a partial exit
                # is booked: each rung at its own price, weighted by the size
                # closed there. Pricing the whole position at the final rung
                # pretends nothing was sold on the way up, which overstates a
                # full run by ~76% on the default 50/30/20 ladder — 3.0R booked
                # against the 1.7R the ladder can actually pay.
                realized = round(
                    _partial_pnl(entry, is_long, ladder, res.tps_hit, ladder[-1].price), 3
                )
                res.terminal = Status.TP_HIT
                res.realized_pnl_pct = realized
                res.exit_price = (
                    entry * (1 + realized / 100) if is_long
                    else entry * (1 - realized / 100)
                )
                res.exit_time = c_time
                break

            # The profit side acted first on this bar, so the stop is re-checked
            # against where it stands *now* — a TP1 filled here protects the
            # remainder at breakeven instead of booking a full-R loss.
            if not stop_acts_first and _stopped_out():
                _close_at_stop()
                break

        if res.terminal is None:
            age_hours = (now - created_at).total_seconds() / 3600
            if age_hours >= sig.timeout_hours:
                if not res.activated:
                    res.terminal = Status.INVALIDATED
                    res.exit_price = entry
                    res.exit_time = now
                else:
                    curr = self._client.get_price(sig.symbol)
                    if curr:
                        # A position that banked a rung on the way is no longer
                        # whole, so pricing all of it at the timeout price is
                        # wrong in both directions: it under-books a trade that
                        # drifted back toward entry (the slice sold at the rung
                        # is forgotten) and over-books one parked above the rung
                        # (it pretends nothing was sold there). The two blended
                        # exits below already knew this — "pricing the whole
                        # position at the final rung pretends nothing was sold
                        # on the way up" — and this path simply never got the
                        # same treatment. Booking the whole position at x when
                        # a of it left at R1 is off by a * (x - R1): on the
                        # standard 50/30/20 ladder with TP1 at 1R that is a
                        # full 1R of spread, from -0.5R at the breakeven stop
                        # to nearly +0.5R just under TP2.
                        if ladder and res.tps_hit:
                            pnl_pct = round(
                                _partial_pnl(entry, is_long, ladder, res.tps_hit, curr), 3
                            )
                            res.realized_pnl_pct = pnl_pct
                            res.timeout_price = curr
                        else:
                            pnl_pct = ((curr - entry) if is_long else (entry - curr)) / entry * 100
                        risk = _risk_pct(sig)
                        r = (pnl_pct / risk) if risk else 0.0
                        # Without a dead-band, timing out at +0.01% scored a win
                        # worth as much as a TP hit — which is how a short
                        # timeout manufactures a ~50% win rate out of noise.
                        # The band is judged on the blended figure above, so a
                        # trade whose banked rung carries it clear of the noise
                        # is no longer filed as having said nothing.
                        if abs(r) < self._settings.expiry_flat_r:
                            res.terminal = Status.EXPIRED_FLAT
                        else:
                            res.terminal = Status.EXPIRED_WIN if r > 0 else Status.EXPIRED_LOSS
                        # Same convention the blended exits above use: report an
                        # effective single exit consistent with the PnL, so the
                        # card's Entry->Exit cannot contradict the PnL% beside it.
                        res.exit_price = (
                            (entry * (1 + pnl_pct / 100) if is_long
                             else entry * (1 - pnl_pct / 100))
                            if res.realized_pnl_pct is not None else curr
                        )
                    else:
                        res.terminal = Status.EXPIRED
                        res.exit_price = entry
                    res.exit_time = now
        return res

    def check_pending(self) -> list[Signal]:
        """Advance every pending/active signal; return the resolved ones.

        The load -> evaluate -> save of the pending list runs under the tracker
        lock so a concurrent ``record_signal`` (from the scan job or the API)
        cannot have its append clobbered by this method's save.
        """
        now = datetime.now(timezone.utc)
        still_pending: list[Signal] = []
        resolved: list[Signal] = []
        pending_notifications: list[tuple[Signal, str, dict]] = []

        with self._lock:
            pending = self._load_pending()
            for sig in pending:
                if sig.status not in (Status.PENDING.value, Status.ACTIVE.value):
                    continue
                try:
                    created_at = _parse_iso(sig.created_at)
                except (ValueError, TypeError) as exc:
                    log.warning("Bad created_at for %s: %s — keeping pending", sig.symbol, exc)
                    still_pending.append(sig)
                    continue

                age_hours = (now - created_at).total_seconds() / 3600
                try:
                    candles = self._client.get_klines(
                        sig.symbol, interval="15m", limit=int(max(age_hours + 1, 4) * 4) + 10
                    )
                    created_ts = int(created_at.timestamp() * 1000)
                    start_ts = _replay_start_ms(sig, created_ts)
                    future = [c for c in candles if c.time >= start_ts]
                    res = self._evaluate(sig, future, created_at, now)
                except (KeyError, ValueError, TypeError) as exc:
                    log.warning("Eval failed for %s: %s — keeping pending", sig.symbol, exc)
                    still_pending.append(sig)
                    continue

                prev_activated = bool(sig.activated)
                prev_tps = set(sig.tps_hit)

                if res.activated and not prev_activated:
                    sig.activated = True
                    sig.activated_at = (res.activated_time or now).isoformat()
                    sig.status = Status.ACTIVE.value
                    pending_notifications.append((sig, "ACTIVATED", {"price": sig.entry_price}))

                ladder_n = len(sig.tp_ladder or [])
                for lvl in res.tps_hit:
                    if lvl in prev_tps:
                        continue
                    if res.terminal == Status.TP_HIT and lvl == ladder_n:
                        continue  # final rung is reported by the resolution notif
                    price_t = res.tps_meta.get(lvl, (None, None))[0]
                    pending_notifications.append((sig, "TP_HIT", {"level": lvl, "price": price_t}))
                sig.tps_hit = res.tps_hit
                if res.mfe_r is not None:
                    sig.mfe_r = round(res.mfe_r, 3)
                    sig.mae_r = round(res.mae_r, 3)

                if res.terminal is None:
                    sig.status = Status.ACTIVE.value if res.activated else Status.PENDING.value
                    still_pending.append(sig)
                    continue

                self._resolve(sig, res, created_at, now)
                resolved.append(sig)

            self._save_pending(still_pending)
            for sig in resolved:
                self._append_outcome(sig)

        # Notifications are I/O and don't touch state — fire them outside the lock.
        for sig, event, info in pending_notifications:
            self._safe_notify(sig, event, info)
        for sig in resolved:
            self._safe_notify(sig, "RESOLVED", self._resolution_info(sig))
        return resolved

    def _resolution_info(self, sig: Signal) -> dict:
        """Trade-Report payload: paper-account move + a learned-edge note."""
        if self._learning is not None:
            try:
                self._learning.observe(sig)
            except Exception:  # learning must never break tracking/notify
                log.exception("Learning observe failed for %s", sig.symbol)
        info: dict = {"lesson": self._lesson(sig)}
        if self._account is not None:
            try:
                snapshot = self._account.apply(sig)
            except Exception:  # the account must never break tracking/notify
                log.exception("Paper account update failed for %s", sig.symbol)
                snapshot = None
            if snapshot:
                info.update(snapshot)
        return info

    def _lesson(self, sig: Signal) -> str:
        """One-line record for this strategy, stated without a verdict.

        This line used to end in advice: "edge holding — keep taking these"
        above 55% and a positive average. Both inputs are gross of costs and
        untested for chance, so the advice landed on the owner's phone with every
        trade report while the diag card, which charges costs and FDR, said no
        strategy had an edge. A report that tells a reader to act has to clear
        the bar the card does; this one cannot, so it reports and stops.
        """
        bucket = self.stats().get("by_strategy", {}).get(sig.strategy)
        if not bucket or not bucket.get("total"):
            return f"{sig.strategy}: first graded trade."
        wr = bucket["win_rate"]
        n = bucket["total"]
        avg = bucket["avg_pnl"]
        return (f"{sig.strategy} so far: {wr:.0f}% win over {n} ({avg:+.2f}% avg), "
                "before costs, not tested for luck — see /diag.")

    def _resolve(self, sig: Signal, res: EvalResult, created_at: datetime, now: datetime) -> None:
        exit_price = res.exit_price
        exit_time = res.exit_time or now
        # Measured from when the position went live, not from when the alert
        # was assembled — an immediate entry is priced off an earlier bar
        # close, so those two differ and the exit can legitimately land
        # before ``created_at``.
        opened_at = min(res.activated_time or created_at, created_at)
        hold_hours = max((exit_time - opened_at).total_seconds() / 3600, 0.0)
        if res.realized_pnl_pct is not None:
            # Scaled-exit (TP1-banked) partial win: book the blended realized PnL
            # rather than the single-exit geometry off the breakeven stop.
            pnl = res.realized_pnl_pct
        elif exit_price and sig.entry_price > 0 and res.terminal != Status.INVALIDATED:
            pnl = (
                (exit_price - sig.entry_price) / sig.entry_price * 100
                if sig.is_long
                else (sig.entry_price - exit_price) / sig.entry_price * 100
            )
        else:
            pnl = 0.0
        sig.status = res.terminal.value
        sig.exit_price = exit_price
        sig.timeout_price = res.timeout_price
        sig.exit_time = exit_time.isoformat()
        sig.pnl_pct = round(pnl, 3)
        risk_pct = _risk_pct(sig)
        sig.r_multiple = round(pnl / risk_pct, 3) if risk_pct else 0.0
        sig.hold_hours = round(hold_hours, 2)
        sig.tps_hit = res.tps_hit
        sig.resolved_at = now.isoformat()
        log.info("Resolved %s %s -> %s | PnL %+.2f%%", sig.symbol, sig.direction, sig.status, pnl)

    def _safe_notify(self, sig: Signal, event: str, info: dict) -> None:
        try:
            self._notify(sig, event, info)
        except Exception:  # notification must never break tracking
            log.exception("Notification callback failed for %s/%s", sig.symbol, event)

    # ── queries ─────────────────────────────────────────────────────────
    def mark_conviction(self, considered_ids, picks, source: str = "ai") -> int:
        """Stamp a High-Conviction ranking onto the live signals.

        ``picks`` is ``(id, rank, score, source)`` per pick; ``source`` is the
        ranking's own ("ai", or "heuristic" when the model was unavailable).

        Two different things are recorded and they must not be confused:

        * **First look** — ``conviction_first_rank`` / ``_first_source`` — set
          once, at the first ranking that saw the signal, and never again. This
          is what the diag measures, because it gives every signal exactly one
          chance. A signal already marked considered before first looks were
          recorded is left unrecorded rather than given a late look, which
          would be exactly the bias this field exists to remove.
        * **Best rank** — ``conviction_rank`` and friends — the best the signal
          ever reached, kept for the Trade Report badge. It is biased toward
          long-lived signals by construction and is never read as evidence.

        Runs under the tracker lock, because ``record_signal`` and
        ``check_pending`` both rewrite the pending list.
        """
        considered = set(considered_ids)
        by_id = {pid: (rank, score, src) for pid, rank, score, src in picks}
        considered |= set(by_id)
        if not considered:
            return 0
        touched = 0
        with self._lock:
            pending = self._load_pending()
            for sig in pending:
                if sig.id not in considered:
                    continue
                hit = False
                if not sig.conviction_considered:
                    sig.conviction_considered = True
                    sig.conviction_first_rank = by_id[sig.id][0] if sig.id in by_id else 0
                    sig.conviction_first_source = source
                    hit = True
                if sig.id in by_id:
                    rank, score, src = by_id[sig.id]
                    if not sig.conviction_rank or rank < sig.conviction_rank:
                        sig.conviction_rank = rank
                        sig.conviction_score = score
                        sig.conviction_source = src
                        hit = True
                touched += hit
            if touched:
                self._save_pending(pending)
        return touched

    def active_signals(self) -> list[Signal]:
        return [
            s for s in self._load_pending()
            if s.status in (Status.PENDING.value, Status.ACTIVE.value)
        ]

    def outcomes(self) -> list[Signal]:
        raw = self._store.read(OUTCOMES_KEY, default=[])
        return [Signal.from_dict(d) for d in raw if isinstance(d, dict)]

    def history(self) -> list[Signal]:
        """Every outcome ever archived, merged with the capped log.

        The log wins where both hold a row (it is the copy later corrections,
        such as a re-booking, were written to). Oldest first, by resolution
        time, the same order the log keeps.
        """
        self._seed_archive()
        # The log is taken whole; the archive only adds what the log no longer
        # holds, matched by id. A row with no id cannot be matched, so the
        # archive's copy of one is left out rather than risked twice.
        log_rows = [d for d in (self._store.read(OUTCOMES_KEY, default=[]) or [])
                    if isinstance(d, dict)]
        in_log = {d.get("id") for d in log_rows if d.get("id")}
        older: dict[str, dict] = {}
        for d in self._store.read_lines(ARCHIVE_KEY):
            if isinstance(d, dict) and d.get("id") and d["id"] not in in_log:
                older[d["id"]] = d  # a later copy of the same row wins
        rows = [Signal.from_dict(d) for d in list(older.values()) + log_rows]

        def _when(sig: Signal) -> datetime:
            t = _resolved_at(sig)
            if t is None:
                return datetime.min.replace(tzinfo=timezone.utc)
            return t if t.tzinfo else t.replace(tzinfo=timezone.utc)

        rows.sort(key=_when)
        return rows

    def stats(self, window_hours: Optional[float] = None) -> dict:
        """Aggregate win-rate / PnL stats over resolved outcomes.

        ``window_hours=None`` reports all-time. Passing the report interval makes
        a daily message describe *that day* — cumulative figures blend every day
        since startup, which can show improvement while the run deteriorates.
        """
        outcomes = self.outcomes()
        if window_hours and window_hours > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
            # Records with no usable timestamp predate the field and are old by
            # definition, so they fall outside any recent window.
            outcomes = [o for o in outcomes if (ts := _resolved_at(o)) is not None and ts >= cutoff]
        active_sigs = self.active_signals()
        graded = [o for o in outcomes if Status(o.status).is_win or Status(o.status).is_loss]
        wins = [o for o in graded if Status(o.status).is_win]
        total = len(graded)
        win_rate = (len(wins) / total * 100) if total else 0.0
        pnls = [o.pnl_pct for o in graded if o.pnl_pct is not None]
        avg_pnl = (sum(pnls) / len(pnls)) if pnls else 0.0

        def _bucket_group(outcomes_iter, key_fn) -> dict[str, dict]:
            buckets: dict[str, dict] = {}
            for o in outcomes_iter:
                b = buckets.setdefault(
                    key_fn(o), {"wins": 0, "total": 0, "pnl": 0.0, "r": 0.0, "_rs": []}
                )
                b["total"] += 1
                b["pnl"] += o.pnl_pct or 0.0
                r = r_multiple_of(o)
                b["r"] += r
                b["_rs"].append(r)
                if Status(o.status).is_win:
                    b["wins"] += 1
            for b in buckets.values():
                rs = b.pop("_rs")
                n = b["total"]
                b["win_rate"] = round(b["wins"] / n * 100, 1) if n else 0.0
                b["avg_pnl"] = round(b["pnl"] / n, 3) if n else 0.0
                # Targets are ATR multiples, so percent averages are dominated by
                # whichever volatile symbols happened to trade. R is comparable.
                b["avg_r"] = round(b["r"] / n, 3) if n else 0.0
                # Spread of R, and the standard error that follows from it. An
                # average alone cannot say whether a strategy is losing or merely
                # unlucky, which is what let a 12-trade sample drive live gating.
                b["sd_r"] = round(statistics.stdev(rs), 3) if n > 1 else 0.0
                b["se_r"] = round(b["sd_r"] / math.sqrt(n), 3) if n > 1 else 0.0
                b["conclusive"] = n >= MIN_GRADED_FOR_VERDICT
            return buckets

        by_strategy = _bucket_group(graded, lambda o: o.strategy)

        # Emit counts: all recorded signals (active + all resolved), not just graded.
        # This lets us compare "how many fired" vs "how many got resolved" per detector.
        emitted_by_strategy: dict[str, int] = {}
        active_count_by_strategy: dict[str, int] = {}
        for sig in active_sigs:
            emitted_by_strategy[sig.strategy] = emitted_by_strategy.get(sig.strategy, 0) + 1
            active_count_by_strategy[sig.strategy] = active_count_by_strategy.get(sig.strategy, 0) + 1
        for o in outcomes:  # ALL resolved (graded + invalidated + expired)
            emitted_by_strategy[o.strategy] = emitted_by_strategy.get(o.strategy, 0) + 1
        for name, bucket in by_strategy.items():
            bucket["emitted"] = emitted_by_strategy.get(name, bucket["total"])
            bucket["active"] = active_count_by_strategy.get(name, 0)
        # Create zero-stat entries for strategies that only have active signals
        # (no resolved outcomes yet), so the per-detector emit count is visible.
        for name, emitted in emitted_by_strategy.items():
            if name not in by_strategy:
                by_strategy[name] = {
                    "wins": 0, "total": 0, "pnl": 0.0,
                    "win_rate": 0.0, "avg_pnl": 0.0,
                    "emitted": emitted,
                    "active": active_count_by_strategy.get(name, 0),
                }

        # AI verdict breakdown: was the AI predictive?
        # "NO_AI" = AI was not configured; "ABSTAIN" = AI ran but couldn't decide.
        by_ai_verdict = _bucket_group(graded, lambda o: o.ai_verdict if o.ai_verdict else "NO_AI")

        # Veto signal: win rate of signals the AI flagged as REJECT+high-confidence
        # (ai_vetoed=True). If this is significantly lower than overall, enabling
        # veto mode would have improved results.
        vetoed = [o for o in graded if o.ai_vetoed]
        vetoed_wins = sum(1 for o in vetoed if Status(o.status).is_win)
        vetoed_win_rate = round(vetoed_wins / len(vetoed) * 100, 1) if vetoed else None

        # On-chain monitoring: is any of the new data actually predictive?
        #
        # Only the whale veto gates anything today; valuation and the Coinbase
        # premium reach the AI debate, which is itself in monitor mode. So these
        # buckets are the evidence for deciding whether any of them should be
        # promoted to a real gate — the same measure-then-enable path the regime
        # and AI flags already follow.
        #
        # "NO_DATA" is kept separate from "NEUTRAL" throughout: a collector that
        # was off is not the same finding as a collector that looked and found
        # nothing, and merging them would quietly dilute whatever effect exists.
        by_whale_stance = _bucket_group(
            graded, lambda o: getattr(o, "whale_stance", "") or "NO_DATA"
        )
        by_onchain_bias = _bucket_group(
            graded, lambda o: getattr(o, "onchain_bias", "") or "NO_DATA"
        )

        # Risk-gate monitoring: win-rate of signals that fought the regime or came
        # from a flagged strategy. If these underperform, promoting the gate to a
        # hard block (REGIME_HARD_BLOCK / AUTOPAUSE_HARD_BLOCK) is justified.
        def _flag_win_rate(predicate) -> tuple[int, Optional[float]]:
            sub = [o for o in graded if predicate(o)]
            if not sub:
                return 0, None
            sub_wins = sum(1 for o in sub if Status(o.status).is_win)
            return len(sub), round(sub_wins / len(sub) * 100, 1)

        against_regime_count, against_regime_win_rate = _flag_win_rate(lambda o: o.against_regime)
        weak_flag_count, weak_flag_win_rate = _flag_win_rate(lambda o: o.weak_strategy)

        # Bounce-guard monitoring: W/L + avg PnL of shorts flagged for bounce
        # risk. This is the what-if sample that decides when to flip the guard
        # from monitor to live (and how to calibrate the size/score knobs).
        bounce_sub = [o for o in graded if getattr(o, "bounce_flagged", False)]
        bounce_flag_count, bounce_flag_win_rate = _flag_win_rate(
            lambda o: getattr(o, "bounce_flagged", False)
        )
        bounce_pnls = [o.pnl_pct for o in bounce_sub if o.pnl_pct is not None]
        bounce_flag_avg_pnl = round(sum(bounce_pnls) / len(bounce_pnls), 3) if bounce_pnls else None

        # Expectancy spans every outcome that actually took a position, scratches
        # included: a breakeven or flat exit really happened, tied up risk and
        # paid fees, so dropping it from the average would flatter the result.
        traded = [o for o in outcomes if o.status != Status.INVALIDATED.value]
        avg_r = (sum(r_multiple_of(o) for o in traded) / len(traded)) if traded else 0.0

        # The win rate this ladder actually needed, from realised wins and
        # losses rather than from the configured geometry. They are not the
        # same number: a front-loaded scale-out plus a breakeven stop means the
        # typical winner banks ~0.5R, not the ladder's 1.7R ceiling, and the
        # ceiling version understates the requirement by roughly half.
        win_rs = [r for r in (r_multiple_of(o) for o in traded) if r > 0]
        loss_rs = [-r for r in (r_multiple_of(o) for o in traded) if r < 0]
        avg_win_r = (sum(win_rs) / len(win_rs)) if win_rs else 0.0
        avg_loss_r = (sum(loss_rs) / len(loss_rs)) if loss_rs else 0.0
        need_wr = (
            avg_loss_r / (avg_win_r + avg_loss_r) * 100
            if (avg_win_r + avg_loss_r) else 0.0
        )

        return {
            "window_hours": window_hours,
            "total_resolved": len(outcomes),
            "total_graded": total,
            "total_traded": len(traded),
            "wins": len(wins),
            "losses": total - len(wins),
            "flat": sum(1 for o in outcomes if o.status == Status.EXPIRED_FLAT.value),
            "invalidated": sum(1 for o in outcomes if o.status == Status.INVALIDATED.value),
            "win_rate": round(win_rate, 1),
            "avg_pnl_pct": round(avg_pnl, 3),
            "avg_r": round(avg_r, 3),
            "avg_win_r": round(avg_win_r, 3),
            "avg_loss_r": round(avg_loss_r, 3),
            "breakeven_win_rate": round(need_wr, 1),
            "conclusive": total >= MIN_GRADED_FOR_VERDICT,
            "active": len(active_sigs),
            "by_strategy": by_strategy,
            "by_ai_verdict": by_ai_verdict,
            "by_whale_stance": by_whale_stance,
            "by_onchain_bias": by_onchain_bias,
            "vetoed_count": len(vetoed),
            "vetoed_win_rate": vetoed_win_rate,
            "against_regime_count": against_regime_count,
            "against_regime_win_rate": against_regime_win_rate,
            "weak_flag_count": weak_flag_count,
            "weak_flag_win_rate": weak_flag_win_rate,
            "bounce_flag_count": bounce_flag_count,
            "bounce_flag_win_rate": bounce_flag_win_rate,
            "bounce_flag_avg_pnl": bounce_flag_avg_pnl,
        }
