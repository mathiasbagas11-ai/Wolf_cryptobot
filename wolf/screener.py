"""Screening orchestration.

The :class:`Screener` is the thin replacement for the old 11k-line "hub". It
fetches candles for a universe of symbols, runs each detector, records the best
candidate per symbol with the tracker, and announces it. All collaborators are
injected, so the orchestration logic itself is tiny and testable.

Improvements over the original:
* **Shared indicator cache** — :class:`~wolf.indicator_cache.CandleFeatures` is
  built once per symbol and passed to every detector so RSI / ATR / MACD /
  volume-ratio are computed a single time instead of five.
* **Conflict detection** — when both a LONG and a SHORT detector trigger on the
  same symbol in the same cycle, the market is likely choppy; the symbol is
  skipped rather than arbitrarily picking the higher score.
* **Multi-detector confluence bonus** — when two or more detectors agree on
  direction, the best candidate earns +10 score points and is promoted to HIGH
  confluence, signalling unusually strong agreement.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional, Sequence

from wolf.config import RiskSettings
from wolf.detectors.base import Detector, SignalCandidate
from wolf.exchange import BinanceClient
from wolf.indicator_cache import CandleFeatures
from wolf.models import INTERVAL_MS, Direction, EntryMode
from wolf.notify import TelegramNotifier
from wolf.regime import BEARISH, BULLISH, NEUTRAL, UNKNOWN
from wolf.regime_composite import MarketContext
from wolf.tracker import Tracker

log = logging.getLogger("wolf.screener")

#: Where the last book-spread fetch outcome is stored, for the digest to read.
SPREAD_STATUS_KEY = "spread_status"

#: Where the losers of the per-symbol ``max(score)`` contest are recorded.
#:
#: Written only once the winner has actually become a signal, which is the
#: point rather than a limitation: a contest whose winner was itself dropped
#: later has no outcome to pair against, so recording it would add rows the
#: comparison can never use. What lands here is always a matched pair — one
#: real outcome, one replayable alternative, same symbol, same bar.
CONTESTS_KEY = "score_contests"
CONTESTS_MAX = 300

#: Where candidates dropped by the chase gate are recorded.
#:
#: The gate is the fourth instance of this project's signature fault: it decides
#: what does not happen, so what it drops never becomes an outcome and its own
#: correctness cannot be judged. Widening it would only move the blind spot, and
#: there is no trade in the ledger that would justify a new limit. Recording the
#: drops changes no behaviour and is the only thing that makes the question
#: answerable later — how often the gate fires, on which strategy, and how far
#: past the quote the price had actually gone.
CHASE_DROPS_KEY = "chase_drops"

#: How many drops to keep. A rolling window, because the question is a rate over
#: recent cycles, not a permanent audit log the store would have to grow forever.
CHASE_DROPS_MAX = 300

# Reversal setups intentionally fade the trend, so the regime filter exempts
# them — only trend-following detectors are gated for fighting the tape.
COUNTER_TREND_TYPES: frozenset[str] = frozenset({"SCALP", "PREDUMP", "TRAP"})

# Score penalties applied in monitor mode so a flagged signal reads as lower
# quality without being dropped.
REGIME_PENALTY = 15
WEAK_STRATEGY_PENALTY = 10

# Liquid USDT pairs scanned each cycle. Kept as a plain constant; override via
# the constructor for tests or custom universes.
DEFAULT_UNIVERSE: tuple[str, ...] = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "TONUSDT",
    "SUIUSDT", "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT",
)


#: Bar length per interval, used to tell a closed candle from a forming one.
def drop_forming(candles: list, interval: str, now_ms: Optional[int] = None) -> list:
    """Drop the trailing candle if it has not closed yet.

    Exchanges return the in-progress bar as the last element, and every
    detector reads ``candles[-1]``. On 15m with a 10-minute scan that was a
    small inaccuracy; once detectors moved to 1h and 4h it became the dominant
    one, because a 4h bar is on average two hours from being decided and gets
    re-evaluated about two dozen times before it settles.

    Everything the detectors judge is a property of a *finished* bar — the
    close relative to a level, the wick that makes a rejection candle, the
    body direction. Reading them off a bar that is still forming means acting
    on a shape that can still become its own opposite. MOMENTUM's comment
    already said it enters on "the confirmation bar"; this is what makes that
    true.

    Unknown intervals are left untouched: dropping a real bar on a guess would
    be its own bug.
    """
    if not candles:
        return candles
    span = INTERVAL_MS.get(interval)
    if span is None:
        return candles
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    return candles[:-1] if candles[-1].time + span > now else candles


def _loser_spec(candidate: SignalCandidate) -> dict:
    """Everything needed to replay a displaced candidate, and nothing else.

    The geometry is copied rather than rebuilt: a loser carries the entry, stop
    and ladder its own detector chose, and re-deriving them later from a policy
    would grade a trade the detector never proposed.
    """
    return {
        "strategy": candidate.strategy,
        "signal_type": candidate.signal_type,
        "direction": candidate.direction,
        "score": candidate.score,
        "entry_price": candidate.entry_price,
        "sl": candidate.sl,
        "tp": candidate.tp,
        "tps": candidate.tps,
        "timeframe": candidate.timeframe,
        "entry_mode": candidate.entry_mode,
        "max_chase_r": candidate.max_chase_r,
    }


def _rebuild_ladder(tps, tp, quoted: float, sl: float, live: float, is_long: bool):
    """The ladder moved to a new entry with the stop left where it was.

    Each rung keeps the R multiple it was placed at, measured on the new risk
    unit. Shared by the winner's re-quote and every loser's, because the two
    must move by the same rule or the contest compares two different trades.
    """
    risk = abs(quoted - sl)
    new_risk = abs(live - sl)
    sign = 1 if is_long else -1
    rebuilt = []
    for i, rung in enumerate(tps or [], start=1):
        r = rung.get("r_multiple")
        if not r:
            # Hand-built rung with no R stamped: keep its distance in R by
            # reading it off the entry it was placed against.
            r = abs(rung["price"] - quoted) / risk
        rebuilt.append({**rung, "level": rung.get("level", i), "price": live + sign * new_risk * r})
    if rebuilt:
        new_tp = rebuilt[-1]["price"]
    else:
        new_tp = live + sign * new_risk * (abs(tp - quoted) / risk)
    return rebuilt or None, new_tp


def _requote_spec(spec: dict, live: float, default_limit: float) -> dict:
    """Move a displaced candidate to the price the winner was actually entered at.

    The winner is re-quoted at the live price before it is recorded; the losers
    used to be snapshotted one step earlier, at the bar close. So every contest
    compared a winner entered up to half an R late, on a stretched risk unit and
    a ladder pushed further out, against a loser filled at a price that was no
    longer available — and the loser won any outcome that was not a mutual
    stop-out. TRAP and SCALP share their entry, stop and ladder rule exactly,
    and still split 16 ahead to 34 behind on the first read; that was this.

    A loser goes through the same rule the winner did. One that rule would have
    dropped — run past its own chase limit, or already through its stop — could
    not have been traded either, and is marked so rather than graded on a fill
    that never existed.
    """
    out = dict(spec)
    if str(spec.get("entry_mode") or "").upper() != EntryMode.MOMENTUM_NOW.value:
        out["requote"] = "level"  # a pending entry is a level, not a quote
        return out
    try:
        quoted, sl = float(spec["entry_price"]), float(spec["sl"])
    except (KeyError, TypeError, ValueError):
        out["requote"] = "unbuildable"
        return out
    risk = abs(quoted - sl)
    if quoted <= 0 or risk <= 0 or not live or live <= 0:
        out["requote"] = "unbuildable"
        return out
    is_long = str(spec.get("direction") or "").upper() == Direction.LONG.value
    drift = (live - quoted) if is_long else (quoted - live)
    limit = spec.get("max_chase_r")
    limit = default_limit if limit is None else float(limit)
    out["quoted_entry"] = quoted
    if drift / risk > limit:
        out["requote"] = "chase_drop"
        return out
    if (is_long and live <= sl) or (not is_long and live >= sl):
        out["requote"] = "past_stop"
        return out
    tps, tp = _rebuild_ladder(spec.get("tps"), float(spec.get("tp") or quoted), quoted, sl, live, is_long)
    out.update({"entry_price": live, "tps": tps, "tp": tp, "requote": "live"})
    return out


def _onchain_annotations(context, direction: str) -> dict:
    """Snapshot the on-chain dimensions onto a signal, as they were at entry.

    Taken at record time on purpose: re-reading the collectors when the trade
    resolves would answer a different question. What matters is whether what was
    knowable *when the signal fired* predicted how it turned out.
    """
    if context is None:
        return {}
    return {
        "onchain_bias": getattr(context, "onchain_bias", None) or "",
        "whale_stance": (context.whale_stance(direction)
                         if hasattr(context, "whale_stance") else ""),
        "whale_net_wallets": getattr(context, "whale_wallet_count", 0),
        "coinbase_premium_pct": getattr(context, "coinbase_premium_pct", None),
    }


class Screener:
    def __init__(
        self,
        client: BinanceClient,
        tracker: Tracker,
        detectors: Sequence[Detector],
        notifier: Optional[TelegramNotifier] = None,
        universe: Sequence[str] = DEFAULT_UNIVERSE,
        interval: str = "15m",
        candle_limit: int = 150,
        context_provider=None,
        validator=None,
        jev_judge=None,
        mood_provider=None,
        veto_min_confidence: int = 70,
        regime_provider=None,
        account=None,
        risk: Optional[RiskSettings] = None,
        universe_provider=None,
        min_rr: float = 1.5,
        round_trip_bps: float = 20.0,
        taker_fee_bps: float = 5.0,
        max_cost_r: float = 0.5,
        max_chase_r: float = 0.5,
        learning=None,
        macro_provider=None,
        whale_veto_enabled: bool = True,
        whale_veto_min_wallets: int = 5,
    ) -> None:
        self._client = client
        self._tracker = tracker
        self._detectors = list(detectors)
        self._notifier = notifier
        self._universe = list(universe)
        self._interval = interval
        self._candle_limit = candle_limit
        self._context_provider = context_provider
        self._validator = validator
        self._jev_judge = jev_judge
        self._mood_provider = mood_provider
        self._veto_min_confidence = veto_min_confidence
        self._regime_provider = regime_provider
        self._macro_provider = macro_provider
        self._account = account
        self._risk = risk or RiskSettings()
        self._universe_provider = universe_provider
        self._min_rr = min_rr
        self._round_trip_bps = round_trip_bps
        self._taker_fee_bps = taker_fee_bps
        self._max_cost_r = max_cost_r
        self._max_chase_r = max_chase_r
        self._learning = learning
        # Read off the engine's own settings rather than taking another
        # constructor argument, so the two can never be configured apart: the
        # thing that decides and the thing that applies the decision are one
        # switch.
        self._learning_hard_block = bool(
            getattr(getattr(learning, "_settings", None), "hard_block", False)
        )
        self._whale_veto_enabled = whale_veto_enabled
        self._whale_veto_min_wallets = whale_veto_min_wallets

    @property
    def detector_names(self) -> list[str]:
        return [d.name for d in self._detectors]

    def current_universe(self) -> list[str]:
        """Resolve the symbols to scan — dynamic when a provider is set."""
        if self._universe_provider is not None:
            symbols = self._universe_provider.symbols()
            if symbols:
                return symbols
        return list(self._universe)

    @property
    def universe_size(self) -> int:
        return len(self.current_universe())

    def _build_context(self, symbol: str):
        if self._context_provider is None:
            return None
        try:
            return self._context_provider.build(symbol)
        except (ValueError, KeyError, TypeError):
            log.exception("Context build failed for %s", symbol)
            return None

    def _build_features(self, candles) -> Optional[CandleFeatures]:
        """Compute shared indicators once for the given candle set."""
        if not candles:
            return None
        try:
            return CandleFeatures.build(candles)
        except Exception:
            log.exception("Feature pre-computation failed")
            return None

    def required_timeframes(self) -> list[str]:
        """Every interval the configured detectors read, deduplicated."""
        seen: list[str] = []
        for d in self._detectors:
            tf = getattr(d, "timeframe", self._interval)
            if tf not in seen:
                seen.append(tf)
        return seen or [self._interval]

    def _fetch_series(self, symbol: str) -> dict:
        """Fetch one candle series per timeframe the detectors need.

        A detector's timeframe decides the size of everything downstream: the
        stop is an ATR multiple, so a 15m setup risks a fraction of a percent
        and resolves within hours, while the identical logic on 4h candles
        risks several percent and takes days. Running every detector on one
        interval is what made every signal a scalp regardless of its name.
        """
        series: dict[str, list] = {}
        for tf in self.required_timeframes():
            try:
                candles = self._client.get_klines(symbol, tf, self._candle_limit)
            except Exception:
                log.exception("Kline fetch failed for %s %s", symbol, tf)
                continue
            candles = drop_forming(candles, tf)
            if candles:
                series[tf] = candles
        return series

    def _best_candidate(
        self, symbol: str, series, context, features: Optional[CandleFeatures] = None
    ) -> Optional[SignalCandidate]:
        """Evaluate all detectors; apply conflict check and confluence bonus.

        ``series`` maps timeframe -> candles. A bare list is accepted too and
        treated as the screener's own interval, so single-timeframe callers
        (``scan_symbol``, tests) keep working unchanged.
        """
        if not isinstance(series, dict):
            series = {self._interval: series}
        # Features are cached per timeframe: they are derived from the candles,
        # so one cache per series, not one per symbol.
        feature_cache: dict[str, Optional[CandleFeatures]] = {}
        if features is not None:
            feature_cache[self._interval] = features

        all_candidates: list[SignalCandidate] = []
        for detector in self._detectors:
            tf = getattr(detector, "timeframe", self._interval)
            candles = series.get(tf)
            if not candles:
                continue
            if tf not in feature_cache:
                feature_cache[tf] = self._build_features(candles)
            try:
                candidate = detector.evaluate(symbol, candles, context, feature_cache[tf])
            except (ValueError, KeyError, TypeError, IndexError):
                log.exception("Detector %s crashed on %s", detector.name, symbol)
                continue
            if candidate:
                all_candidates.append(candidate)

        if not all_candidates:
            return None

        # Conflict detection: if detectors disagree on direction (both LONG and
        # SHORT passed their own quality threshold), the market is choppy or
        # transitioning — emit nothing rather than guess.
        long_triggered = any(c.direction == "LONG" for c in all_candidates)
        short_triggered = any(c.direction == "SHORT" for c in all_candidates)
        if long_triggered and short_triggered:
            log.info(
                "Signal conflict on %s (LONG vs SHORT both triggered) — skipping choppy setup",
                symbol,
            )
            return None

        # Select best by score. The scores being compared are not on a common
        # scale — each detector's own gates guarantee a different floor — so
        # the losers are recorded on the winner and written out once it becomes
        # a signal, turning "is MOMENTUM worse" into a paired question asked of
        # the same symbol and bar.
        best = max(all_candidates, key=lambda c: c.score)
        best.losers = [_loser_spec(c) for c in all_candidates if c is not best]

        # Multi-detector confluence: when ≥2 detectors agree on direction, the
        # setup is stronger than any single indicator suggests.  Add a flat
        # bonus and promote confluence_level so the operator can see it.
        agreeing = [c for c in all_candidates if c.direction == best.direction and c is not best]
        if agreeing:
            best.score = min(best.score + 10, 100)
            strats = "+".join(c.strategy for c in agreeing)
            best.reasons.insert(0, f"Confluence [{best.strategy}+{strats}]")
            best.confluence_level = "HIGH"

        return best

    def scan_symbol(self, symbol: str) -> Optional[SignalCandidate]:
        """Return the highest-scoring candidate for ``symbol`` this cycle."""
        series = self._fetch_series(symbol)
        if not series:
            return None
        return self._best_candidate(symbol, series, self._build_context(symbol))

    def _fetch_tf_candles(self, symbol: str) -> dict:
        """Fetch higher-TF candles for AI multi-timeframe context."""
        tf_candles: dict = {}
        for tf in ("1d", "4h", "1h", "30m"):
            try:
                c = self._client.get_klines(symbol, tf, 50)
                if c:
                    tf_candles[tf] = c
            except Exception:
                pass
        return tf_candles

    def _whale_vetoed(self, candidate: SignalCandidate, context) -> bool:
        """Drop a candidate that strong whale coordination contradicts.

        Runs *before* :meth:`_apply_validator` on purpose. This gate is a dict
        lookup against an already-collected snapshot — free — while the debate
        is three LLM calls per candidate. Checking the cheap disqualifier first
        means a signal the whales already contradict never reaches the model.

        It lives here rather than inside a detector because detectors are pure
        functions of candles plus context and are unit-tested that way; a gate
        that reasons about *whether to believe* a setup is orchestration, the
        same layer that already holds the regime, cost and R:R gates.

        The bar is deliberately higher than the alert threshold: three wallets
        is enough to be worth reporting, but overriding a technical setup takes
        five. Whales are wrong often enough that a thin majority should not
        silence the rest of the system.
        """
        if not self._whale_veto_enabled or context is None:
            return False
        if not context.whales_oppose(candidate.direction, self._whale_veto_min_wallets):
            return False
        log.info(
            "Whale veto %s %s: %d wallet(s) coordinated %s against it",
            candidate.symbol, candidate.direction,
            context.whale_wallet_count, context.whale_coordination,
        )
        return True

    def _apply_validator(self, candidate: SignalCandidate, context, candles=(), tf_candles: dict = {}) -> None:
        """Run the AI debate and annotate the candidate. Monitor mode: never blocks.

        The verdict is stored on the candidate (and later the Signal) so we can
        compare AI-flagged vs AI-confirmed signals' win-rates over time.
        """
        if self._validator is None:
            return
        verdict = self._validator.validate(candidate, context, candles=candles, tf_candles=tf_candles)
        candidate.ai_verdict = verdict.decision
        candidate.ai_confidence = verdict.confidence
        candidate.ai_rationale = verdict.rationale
        if verdict.is_reject and verdict.confidence >= self._veto_min_confidence:
            candidate.ai_vetoed = True
            log.info(
                "AI would veto %s %s (%d%%) — monitor mode, sending anyway: %s",
                candidate.symbol, candidate.direction, verdict.confidence, verdict.rationale,
            )
        elif verdict.rationale:
            log.info(
                "AI %s %s %s (%d%%): %s",
                verdict.decision, candidate.symbol, candidate.direction,
                verdict.confidence, verdict.rationale,
            )

    def _apply_jev_judge(self, candidate: SignalCandidate, context, candles=()) -> None:
        """Run TypeSafe Jev judge and annotate the candidate. Monitor mode: never blocks."""
        if self._jev_judge is None:
            return
        try:
            res = self._jev_judge.judge(candidate, context, candles=candles)
        except Exception as exc:
            err = str(exc).strip()[:120] or exc.__class__.__name__
            log.warning(
                "Jev judge raised unexpectedly on %s %s (monitor mode): %s",
                candidate.symbol, candidate.direction, err,
            )
            candidate.jev_verdict = "ERR"
            candidate.jev_confidence = 0
            candidate.jev_score = None
            candidate.jev_summary = err
            candidate.jev_checks = {}
            return
        if not isinstance(res, dict) or not res.get("verdict"):
            return
        candidate.jev_verdict = str(res["verdict"])
        candidate.jev_confidence = int(res.get("confidence") or 0)
        candidate.jev_score = res.get("score")
        candidate.jev_summary = str(res.get("summary") or "")
        candidate.jev_checks = dict(res.get("checks") or {})
        log.info(
            "Jev %s %s %s (%d%%, noul=%s): %s",
            candidate.jev_verdict, candidate.symbol, candidate.direction,
            candidate.jev_confidence, candidate.jev_score, candidate.jev_summary,
        )

    def _apply_learning(self, candidate: SignalCandidate) -> bool:
        """Record what memory would do; act only in hard mode. True to keep.

        Monitor by default, and for the reason every other veto in this project
        ended up there. A bench is an absorbing state: the symbol stops emitting
        signals, so its record never grows, so the bench can never be checked
        against what those trades would have done. It is the AI veto's blind
        spot wearing a friendlier name — and it fires on eight trades, where a
        pure coin flip returns two wins or fewer 14.5% of the time.

        The score delta is withheld too, which the sibling gates do not do. It
        is not cosmetic here: score decides which detector's candidate wins a
        symbol, and bounce-risk shorts must clear ``bounce_min_score``, so a
        swing of up to 15 points changes which signals exist at all. Left on, a
        strategy the freeze is meant to hold still keeps drifting on samples of
        five.
        """
        if self._learning is None:
            return True
        adj = self._learning.adjustment(candidate.symbol, candidate.strategy)
        hard = self._learning_hard_block

        if adj.blacklisted:
            candidate.learning_action = "BENCH"
            if hard:
                log.info("Learning skip %s: %s", candidate.symbol, adj.reason)
                return False
            candidate.reasons.insert(0, f"[monitor] {adj.reason}")
            log.info("Flagged %s — learning would bench it (monitor): %s",
                     candidate.symbol, adj.reason)
            return True

        if adj.delta:
            candidate.learning_action = "BOOST" if adj.delta > 0 else "PENALTY"
            if hard:
                candidate.score = int(max(0, min(100, candidate.score + adj.delta)))
                candidate.reasons.insert(0, adj.reason)
            else:
                candidate.reasons.insert(0, f"[monitor] {adj.reason}")
        return True

    # ── risk gates ──────────────────────────────────────────────────────────
    # Drawdown is a hard pause when armed (off by default); regime + auto-pause
    # default to MONITOR (flag + down-score, still emit) and become hard blocks
    # via RiskSettings.
    def _current_regime(self) -> str:
        if not self._risk.regime_filter_enabled or self._regime_provider is None:
            return UNKNOWN
        return self._regime_provider.bias()

    def _current_context(self) -> MarketContext:
        """Resolve the macro backdrop once per cycle.

        Prefers the composite provider (trend + flow dims); falls back to a
        trend-only context when only the legacy regime provider is wired, so
        existing behaviour and tests are unchanged when no macro provider is set.
        """
        if self._macro_provider is not None:
            try:
                return self._macro_provider.snapshot()
            except Exception:  # a macro hiccup must never break the scan
                log.warning("Composite regime snapshot failed", exc_info=True)
        return MarketContext(trend=self._current_regime())

    def _current_mood(self) -> str:
        """Resolve the 4-state market mood label once per cycle (monitor only)."""
        if self._mood_provider is None:
            return ""
        try:
            mood = str(self._mood_provider.current() or "").strip().upper()
            return "" if mood == UNKNOWN else mood
        except Exception:  # a mood hiccup must never break the scan
            log.warning("Market mood snapshot failed", exc_info=True)
            return ""

    def _drawdown_paused(self) -> bool:
        """True when paper equity has fallen far enough below its peak to pause.

        Disabled at ``drawdown_pause_pct <= 0``, which is the default: the bot
        places no orders, so the throttle guards no capital and its only real
        effect is to stop recording signals during the drawdown that most needs
        recording.
        """
        if self._account is None or self._risk.drawdown_pause_pct <= 0:
            return False
        try:
            return self._account.drawdown_pct() >= self._risk.drawdown_pause_pct
        except Exception:  # equity read must never break the scan
            log.exception("Drawdown check failed")
            return False

    def _weak_strategies(self) -> set[str]:
        """Strategies whose realized edge is *confidently* below the floor.

        Two corrections over gating on average PnL percent:

        **Unit.** Targets are ATR multiples, so a percent average is dominated by
        whichever volatile symbols happened to trade — the same -1R loss reads as
        -0.3% on a quiet coin and -3% on a volatile one. Over four days of live
        data the percent and R averages disagreed in *sign* on 6 of 16
        strategy-days, so the gate was reading a number that did not describe the
        strategy's risk-adjusted edge.

        **Evidence.** Comparing a point estimate to a threshold ignores how noisy
        that estimate is. At the old 12-trade minimum the standard error is
        roughly 0.4R — wide enough that a strategy at +0.2R and one at -0.2R are
        indistinguishable. The gate flagged ~78% of all signals, and the flagged
        ones went on to *outperform* the average, which is what an anti-predictive
        filter looks like.

        So a strategy is paused only when the upper bound of its one-sided
        confidence interval is still below the floor — i.e. when being wrong is
        unlikely, not merely when the sample happens to look bad.
        """
        try:
            by_strategy = self._tracker.stats().get("by_strategy", {})
        except Exception:
            log.exception("Stats read failed for auto-pause")
            return set()

        floor = self._risk.autopause_min_expectancy_r
        z = self._risk.autopause_confidence_z
        weak: set[str] = set()
        for name, b in by_strategy.items():
            n = b.get("total", 0)
            if n < self._risk.autopause_min_trades:
                continue
            avg_r = b.get("avg_r")
            if avg_r is None:
                continue
            upper = avg_r + z * b.get("se_r", 0.0)
            if upper < floor:
                weak.add(name)
                log.info(
                    "Auto-pause %s: %.3fR over %d (95%% upper %.3fR < floor %.2fR)",
                    name, avg_r, n, upper, floor,
                )
        return weak

    def _fights_regime(self, candidate: SignalCandidate, regime: str) -> bool:
        """True when a trend-following entry trades against the broad market."""
        if regime in (NEUTRAL, UNKNOWN):
            return False
        if candidate.signal_type in COUNTER_TREND_TYPES:
            return False  # reversal setups are meant to fade the tape
        if regime == BEARISH and candidate.direction == "LONG":
            return True
        if regime == BULLISH and candidate.direction == "SHORT":
            return True
        return False

    def _gate_candidate(self, candidate: SignalCandidate, regime: str, weak: set[str]) -> bool:
        """Apply the regime + auto-pause gates. Returns True if hard-blocked.

        In monitor mode the candidate is flagged and down-scored in place but
        still emitted; in hard mode the method signals the caller to drop it.
        """
        if self._fights_regime(candidate, regime):
            if self._risk.regime_hard_block:
                log.info("Blocked %s %s — against %s regime", candidate.symbol, candidate.direction, regime)
                return True
            candidate.against_regime = True
            candidate.score = max(0, candidate.score - REGIME_PENALTY)
            log.info("Flagged %s %s against %s regime (monitor)", candidate.symbol, candidate.direction, regime)

        if candidate.strategy in weak:
            if self._risk.autopause_hard_block:
                log.info("Blocked %s — strategy %s auto-paused", candidate.symbol, candidate.strategy)
                return True
            candidate.weak_strategy = True
            candidate.score = max(0, candidate.score - WEAK_STRATEGY_PENALTY)
            log.info("Flagged %s — strategy %s underperforming (monitor)", candidate.symbol, candidate.strategy)

        return False

    def _reprice_at_market(self, candidate: SignalCandidate) -> bool:
        """Re-quote a market entry at the live price. Returns True to drop it.

        Detectors price at ``closes[-1]`` — the close of the last *closed* bar
        of their own timeframe — so a 1h setup found at 10:07 quotes the 10:00
        price, and a 4h setup can quote one four hours old. Sending that as
        "enter now" asks for a fill at a price that no longer exists, and every
        distance in the card is measured from it.

        The stop stays where the detector put it: it marks a level in the
        market — beyond a swept wick, or an ATR band around the move — not an
        offset from whatever price happened to be quoted. So re-quoting the
        entry changes the risk unit, and the ladder is rebuilt around the new
        one, each rung landing at the R-multiple it was placed at.

        Past ``max_chase_r`` in the trade's favour the setup is not re-quoted
        but abandoned. The stop has not moved, so chasing buys a smaller move
        for the same loss — and the part of the move that was meant to pay has
        already happened without us.

        A detector may raise that limit for itself via
        :attr:`SignalCandidate.max_chase_r`. How far a setup may run before it
        stops being the same setup is a property of the setup, not of the bot:
        the global default is sized for mean reversion, where price leaving the
        level is what invalidates it, and applied unchanged to a breakout it
        rejects the move the breakout was placed to catch.
        """
        if candidate.entry_mode.upper() != EntryMode.MOMENTUM_NOW.value:
            return False  # a pending entry is a level, not a quote
        quoted, sl = candidate.entry_price, candidate.sl
        risk = abs(quoted - sl)
        if quoted <= 0 or risk <= 0:
            return False
        try:
            live = self._client.get_price(candidate.symbol)
        except Exception as exc:  # pragma: no cover - network shapes vary
            log.debug("No live price for %s: %s — keeping quoted entry", candidate.symbol, exc)
            return False
        if not live or live <= 0:
            return False

        is_long = candidate.direction.upper() == Direction.LONG.value
        drift = (live - quoted) if is_long else (quoted - live)
        limit = candidate.max_chase_r if candidate.max_chase_r is not None else self._max_chase_r
        if drift / risk > limit:
            log.info(
                "Skip %s %s: ran %.2fR past the %.6g entry before the alert (limit %.2f)",
                candidate.symbol, candidate.direction, drift / risk, quoted, limit,
            )
            self._record_chase_drop(candidate, quoted, live, drift / risk, limit)
            return True
        # Moved the other way and through the stop: the setup is already dead.
        if (is_long and live <= sl) or (not is_long and live >= sl):
            log.info("Skip %s %s: price is already past the stop", candidate.symbol, candidate.direction)
            return True

        candidate.tps, candidate.tp = _rebuild_ladder(
            candidate.tps, candidate.tp, quoted, sl, live, is_long
        )
        candidate.entry_price = live
        candidate.entry_quoted_live = True
        # The candidates this one displaced are moved to the same price by the
        # same rule, so the contest audit compares two trades that could both
        # have been entered at this moment. See _requote_spec.
        if candidate.losers:
            candidate.losers = [
                _requote_spec(spec, live, self._max_chase_r) for spec in candidate.losers
            ]
        return False

    def _too_expensive(self, candidate: SignalCandidate) -> bool:
        """Reject a setup whose stop is too tight to survive its own costs.

        Reward:risk says nothing about whether a trade is *affordable*. A stop
        0.12% from entry is a perfectly good 1:3 on paper, but a 20bps round
        trip is 1.67R of that risk unit — the position is a guaranteed loser
        before price moves at all, and no win rate can rescue it.

        This is the gate the R:R check cannot be: both are ratios, but this one
        compares the risk unit to a fixed cost in percent, so it bites exactly
        where volatility is too low for the stop the detector chose.
        """
        entry, sl = candidate.entry_price, candidate.sl
        if entry <= 0:
            return False
        risk_pct = abs(entry - sl) / entry * 100
        if risk_pct <= 0:
            return False
        spread = getattr(candidate, "spread_bps", None)
        taker_bps = getattr(self, "_taker_fee_bps", 5.0)
        if spread is not None and spread > 0:
            effective_bps = max(self._round_trip_bps, 2.0 * taker_bps + spread)
        else:
            effective_bps = self._round_trip_bps
        cost_r = (effective_bps / 100.0) / risk_pct
        if cost_r > self._max_cost_r:
            log.debug(
                "Skip %s %s: 1R is %.3f%% so costs (%.1fbps, spread=%s) eat %.2fR (limit %.2f)",
                candidate.symbol, candidate.direction, risk_pct, effective_bps,
                f"{spread:.1f}bps" if spread is not None else "n/a",
                cost_r, self._max_cost_r,
            )
            return True
        return False

    def _apply_bounce_guard(self, candidate: SignalCandidate, ctx: MarketContext) -> bool:
        """Risk-scale a SHORT facing bounce/squeeze risk. Returns True to drop.

        Applies to *every* SHORT, including counter-trend setups the regime
        filter exempts — the bounce risk is a distinct axis (squeeze), not a
        trend-alignment question. In ``monitor`` mode nothing changes: the
        candidate is flagged and the what-if is logged so we collect a clean
        W/L sample. In ``live`` mode the size factor is applied and a short
        below the elevated score floor is dropped.
        """
        if not self._risk.composite_regime_enabled:
            return False
        if candidate.direction != "SHORT" or not ctx.short_reversal_risk:
            return False

        would_pass = candidate.score >= self._risk.bounce_min_score
        candidate.bounce_flagged = True
        reason = self._bounce_reason(ctx)

        if self._risk.bounce_guard_mode == "live":
            candidate.risk_scale = self._risk.bounce_size_factor
            if not would_pass:
                log.info("BOUNCE-GUARD (live): dropped SHORT %s %s score=%d < %d | %s",
                         candidate.symbol, candidate.signal_type, candidate.score,
                         self._risk.bounce_min_score, reason)
                return True
            log.info("BOUNCE-GUARD (live): scaled SHORT %s %s ×%.2f | %s",
                     candidate.symbol, candidate.signal_type, candidate.risk_scale, reason)
            return False

        # monitor: observe only
        log.info("BOUNCE-GUARD (monitor): SHORT %s %s score=%d | %s — would ×%.2f, "
                 "need score≥%d (%s)",
                 candidate.symbol, candidate.signal_type, candidate.score, reason,
                 self._risk.bounce_size_factor, self._risk.bounce_min_score,
                 "PASS" if would_pass else "FILTER")
        return False

    def _active_counts(self) -> tuple[dict[str, int], dict[str, int]]:
        """Snapshot open-position counts (PENDING + ACTIVE) per strategy and per
        direction. Read once per cycle so the cap is consistent across the scan.
        """
        by_strategy: dict[str, int] = {}
        by_direction: dict[str, int] = {}
        try:
            active = self._tracker.active_signals()
        except Exception:
            log.exception("Active-signals read failed for position cap")
            return by_strategy, by_direction
        for s in active:
            by_strategy[s.strategy] = by_strategy.get(s.strategy, 0) + 1
            by_direction[s.direction] = by_direction.get(s.direction, 0) + 1
        return by_strategy, by_direction

    def _capped(
        self,
        candidate: SignalCandidate,
        by_strategy: dict[str, int],
        by_direction: dict[str, int],
    ) -> bool:
        """True when emitting ``candidate`` would exceed the per-strategy or
        per-direction concurrent-position cap. A cap <= 0 disables that limit.
        """
        cap_s = self._risk.max_active_per_strategy
        held_s = by_strategy.get(candidate.strategy, 0)
        if cap_s > 0 and held_s >= cap_s:
            log.info("Capped %s — %s already has %d active (max %d)",
                     candidate.symbol, candidate.strategy, held_s, cap_s)
            return True
        cap_d = self._risk.max_active_per_direction
        held_d = by_direction.get(candidate.direction, 0)
        if cap_d > 0 and held_d >= cap_d:
            log.info("Capped %s — %s already has %d active (max %d)",
                     candidate.symbol, candidate.direction, held_d, cap_d)
            return True
        return False

    @staticmethod
    def _bounce_reason(ctx: MarketContext) -> str:
        bits = [f"sentiment={ctx.sentiment}", f"usdt_d={ctx.usdt_d}"]
        if ctx.fng_value is not None:
            bits.append(f"fng={ctx.fng_value}")
        if ctx.usdtd_change_24h is not None:
            bits.append(f"usdtd_24h={ctx.usdtd_change_24h:+.2f}%")
        return " ".join(bits)

    def _book_spreads(self) -> dict[str, float]:
        """Top-of-book spread (bps) per symbol, or ``{}`` if unavailable.

        Never raises: a book ticker that fails is a missing measurement, not a
        reason to skip a scan cycle. The signals emitted meanwhile record no
        spread and are counted as uncovered.

        The outcome is written to the store rather than only logged. A digest
        that reports "0 of 36 signals recorded a spread" states the symptom and
        cannot state the fault, and the three candidates — the venue served
        nothing, the request failed, or the symbols came back under names the
        universe does not use — have three different remedies. Only one of them
        is a code change, and none of them is visible from the card without
        this. Same reasoning as naming the ABSTAIN causes rather than counting
        them.
        """
        try:
            spreads = self._client.get_book_spread() or {}
        except Exception as exc:
            log.warning("Book spread unavailable this cycle", exc_info=True)
            self._record_spread_status(f"ERROR/{type(exc).__name__}: {exc}"[:200])
            return {}
        if not spreads:
            tried = ", ".join(getattr(self._client, "source_names", []) or ["?"])
            self._record_spread_status(
                f"EMPTY: no venue served a book ticker (tried {tried})"
            )
            return {}
        universe = set(self.current_universe())
        matched = len(universe & set(spreads))
        if not matched:
            sample = ", ".join(sorted(spreads)[:3])
            self._record_spread_status(
                f"UNMATCHED: {len(spreads)} symbols served, none in the universe "
                f"(venue names e.g. {sample})"[:200]
            )
            return {}
        venue = getattr(self._client, "last_spread_source", "") or "?"
        self._record_spread_status(
            f"OK: {matched}/{len(universe)} symbols priced by {venue}"
        )
        return spreads

    def _record_spread_status(self, status: str) -> None:
        """Persist the last spread-fetch outcome for the digest to report."""
        try:
            self._tracker._store.write(SPREAD_STATUS_KEY, {
                "status": status,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            })
        except Exception:  # never let bookkeeping break a scan cycle
            log.debug("Could not record spread status", exc_info=True)

    def _record_chase_drop(
        self, candidate: SignalCandidate, quoted: float, live: float,
        chase_r: float, limit: float,
    ) -> None:
        """Persist one chase-gate rejection so the gate can be judged later.

        Enough of the setup is kept to grade the drop after the fact — the
        symbol, when it happened, and the price it would have been entered at.
        Nothing here reaches ``record_signal``: the candidate is still dropped
        and the paper ledger is unchanged. The point is to stop the gate being
        the one filter whose output nobody can see.
        """
        try:
            now = datetime.now(timezone.utc)
            row = {
                # Stable identity so the grading job can write a verdict back
                # onto this exact row. The store holds a rolling window, so an
                # index is not a name — it shifts as older drops age out.
                "id": f"{candidate.symbol}_{int(now.timestamp() * 1000)}",
                "at": now.isoformat(timespec="seconds"),
                "symbol": candidate.symbol,
                "strategy": candidate.strategy,
                # The tracker keys its timeout off signal_type, not strategy,
                # and the two differ for MOMENTUM ("SCREENER"). Grading a drop
                # means replaying it under the timeout it would have had, so
                # the type is recorded rather than guessed back from the name.
                "signal_type": candidate.signal_type,
                "timeframe": candidate.timeframe,
                "direction": candidate.direction,
                "score": candidate.score,
                "quoted": quoted,
                "live": live,
                "sl": candidate.sl,
                "chase_r": round(chase_r, 3),
                "limit": limit,
            }
            self._tracker._store.update(
                CHASE_DROPS_KEY,
                lambda cur: ((cur or []) + [row])[-CHASE_DROPS_MAX:],
                default=[],
            )
        except Exception:  # never let bookkeeping break a scan cycle
            log.debug("Could not record chase drop", exc_info=True)

    def _record_contest(self, candidate: SignalCandidate, signal) -> None:
        """Persist the candidates this signal displaced, paired to its outcome.

        Nothing here changes what the bot trades. The losers were already
        discarded by ``_best_candidate``; this only stops them being discarded
        *invisibly*, so the winner's result can later be set against what the
        alternative would have returned on the same symbol and bar.
        """
        if not candidate.losers:
            return
        try:
            row = {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "symbol": candidate.symbol,
                "signal_id": getattr(signal, "id", "") or "",
                "winner": {
                    "strategy": candidate.strategy,
                    "score": candidate.score,
                    "direction": candidate.direction,
                },
                "losers": candidate.losers,
            }
            self._tracker._store.update(
                CONTESTS_KEY,
                lambda cur: ((cur or []) + [row])[-CONTESTS_MAX:],
                default=[],
            )
        except Exception:  # never let bookkeeping break a scan cycle
            log.debug("Could not record score contest for %s", candidate.symbol, exc_info=True)

    def run_cycle(self) -> list:
        """Scan the whole universe; record + announce any new signals."""
        recorded = []
        # Resolve cycle-wide risk state once, not per symbol.
        if self._drawdown_paused():
            log.warning(
                "Drawdown %.1f%% ≥ %.1f%% — new entries paused this cycle",
                self._account.drawdown_pct(), self._risk.drawdown_pause_pct,
            )
            return recorded
        ctx = self._current_context()
        regime = ctx.trend
        mood = self._current_mood()
        weak = self._weak_strategies()
        # One book-ticker request covers every symbol, so the spread snapshot
        # is cycle-wide like the rest of the state above. A venue that serves
        # no book ticker yields {} and every signal this cycle records no
        # spread, which the diagnostic reports as uncovered rather than
        # silently charging it the configured constant.
        spreads = self._book_spreads()
        active_by_strategy, active_by_direction = self._active_counts()
        for symbol in self.current_universe():
            series = self._fetch_series(symbol)
            candles = series.get(self._interval) or next(iter(series.values()), [])
            if not series:
                continue
            context = self._build_context(symbol)
            candidate = self._best_candidate(symbol, series, context)
            if not candidate:
                continue
            candidate.spread_bps = spreads.get(symbol)
            candidate.market_mood = mood
            if not self._apply_learning(candidate):
                continue
            if self._gate_candidate(candidate, regime, weak):
                continue
            if self._capped(candidate, active_by_strategy, active_by_direction):
                continue
            if self._apply_bounce_guard(candidate, ctx):
                continue
            # Re-quote before the ratio gates, so they judge the trade as it
            # can actually be entered rather than as it looked one bar ago.
            if self._reprice_at_market(candidate):
                continue
            rr = abs(candidate.tp - candidate.entry_price) / max(abs(candidate.entry_price - candidate.sl), 1e-9)
            if rr < self._min_rr:
                log.debug("Skip %s %s: R:R %.2f < %.1f", candidate.symbol, candidate.direction, rr, self._min_rr)
                continue
            if self._too_expensive(candidate):
                continue
            # Gate order is a cost decision: the whale veto is a free dict
            # lookup, the debate below is three LLM calls. Cheap gate first.
            if self._whale_vetoed(candidate, context):
                continue
            tf_candles = self._fetch_tf_candles(symbol) if self._validator is not None else {}
            self._apply_validator(candidate, context, candles, tf_candles)
            self._apply_jev_judge(candidate, context, candles)
            signal = self._tracker.record_signal(
                symbol=candidate.symbol,
                signal_type=candidate.signal_type,
                direction=candidate.direction,
                entry_price=candidate.entry_price,
                tp=candidate.tp,
                sl=candidate.sl,
                score=candidate.score,
                confluence_level=candidate.confluence_level,
                reasons=candidate.reasons,
                # Which components produced the score, so a resolved trade can
                # be asked what evidence it was built on rather than only how
                # much of it there was.
                score_parts=candidate.score_parts,
                strategy=candidate.strategy,
                timeframe=candidate.timeframe,
                entry_mode=candidate.entry_mode,
                tps=candidate.tps,
                ai_verdict=candidate.ai_verdict,
                ai_confidence=candidate.ai_confidence,
                ai_rationale=candidate.ai_rationale,
                ai_vetoed=candidate.ai_vetoed,
                jev_verdict=candidate.jev_verdict,
                jev_confidence=candidate.jev_confidence,
                jev_score=candidate.jev_score,
                jev_summary=candidate.jev_summary,
                jev_checks=candidate.jev_checks,
                market_mood=candidate.market_mood,
                against_regime=candidate.against_regime,
                weak_strategy=candidate.weak_strategy,
                learning_action=candidate.learning_action,
                bounce_flagged=candidate.bounce_flagged,
                risk_scale=candidate.risk_scale,
                entry_quoted_live=candidate.entry_quoted_live,
                # What the round trip actually costs on this symbol, as
                # quoted when the signal fired. See Signal.spread_bps.
                spread_bps=candidate.spread_bps,
                # On-chain context as it stood when the signal fired. Recorded
                # for later analysis, not acted on — the whale veto above is the
                # only one of these with teeth today, and whether the others
                # earn any is exactly what this sample is meant to answer.
                **_onchain_annotations(context, candidate.direction),
            )
            if signal is None:
                continue
            self._record_contest(candidate, signal)
            # Count this fresh position toward the cap for later symbols this cycle.
            active_by_strategy[candidate.strategy] = active_by_strategy.get(candidate.strategy, 0) + 1
            active_by_direction[candidate.direction] = active_by_direction.get(candidate.direction, 0) + 1
            recorded.append(signal)
            if self._notifier is not None:
                self._notifier.announce_signal(signal)
        log.info("Scan cycle complete: %d new signal(s)", len(recorded))
        return recorded
