# Wolf Cryptobot — working notes for Claude

A crypto signal bot on Railway. It keeps a **paper ledger**: it records
signals and grades outcomes, and it never places an order. Its real product is
not the signals — it is the diagnostic that says whether the signals are worth
anything, and which is usually allowed to answer "not yet".

**Before you finish a commit, update the Status and Broken sections below.**
They are the reason this file exists: a new session should be able to start
here instead of asking for a summary. Leave the rules and lessons alone unless
something genuinely settled them.

## The prime directive

Measure; do not act. Almost every mistake this project has made was acting on
a number that had not earned it. When a change and a measurement compete for
the same hour, the measurement wins.

## Rules that must not be broken

1. **Do not change strategy** until the sample lands (see Status). Bugs and
   measurement faults may be fixed at any time — and a mechanism that corrupts
   the measurement counts as a bug.
2. **Read `padj`, never `t`.** Every bucket goes through BH-FDR.
3. **Check `eff=` before `n=`.** Overlapping positions are not independent
   observations, and the gap is a factor of 2–6.
4. **Never put an LLM on the signal or execution path.** See Lessons.
5. **Do not pool eras.** See Era boundaries.

## How to read a WOLF-DIAG card

In this order, and stop at the first one that fails:

1. `window=` and the era boundaries — is this one bot or several averaged?
2. `eff=` — the real sample. `n=` is the flattering one.
3. `padj` — not `t`, and not `nom`.
4. Shape across rows, not the winning row. A maximum is positive under a null.

`nom` is printed so the size of the overlap discount is visible, never so it
can be preferred. Everything on the card is charged `mean_open`.

The card is allowed to say nothing. At `eff` of 3–6 that is the correct
answer, and a card that could not say it would be a machine for manufacturing
confidence.

## Lessons that cost real time

**Self-blinding.** A live veto cannot be judged: what it drops never becomes an
outcome, so the veto's own correctness is unmeasurable. Found five times — the
AI veto (rejected), the whale veto (identified, still hard-blocking), the
learning blacklist (fixed 2026-09-07, and the worst of them because a bench is
an absorbing state), the chase gate (made visible 2026-09-08, settled
2026-09-17), and `_best_candidate`'s `max(score)` contest (made visible
2026-09-17). **Whenever a component decides what does not happen, ask what it
makes unmeasurable.**

The fifth is the one worth copying, because recording it made an *unaffordable*
question affordable. The chase audit compares drops against different setups, so
it is a level question and duly said nothing (+0.015R, p=0.976). The contest is
the same symbol on the same bar, so the market move cancels and it is paired.
**When a gate discards an alternative, check whether what it discarded is a
matched pair — those are the cheap ones.**

The chase gate also shows the wrong remedy. The first fix widened the limit,
which does not cure self-blinding — it relocates the blind spot, and pays for
the move by changing the geometry of every trade admitted past the old line.
**Recording what a gate drops costs nothing and answers the question; moving a
gate costs a sample and answers a different one.**

**A measurement whose reach shrinks with time has to be taken on a schedule,
not on demand.** The chase audit replayed drops when asked, and its first live
run lost 21 of 48 to "no history reaching back". The replay needs 15m candles
from now back to the drop, so the bars required grow every hour and a venue
serving fewer returns a window that opens too late — which means the skips
correlate with age and with which venue serves the symbol, and the surviving
sample leans toward recent drops on liquid pairs. A 44% loss on a non-random
criterion can manufacture the whole effect it was built to detect. Grading now
runs hourly, once per drop, close to the event, and the verdict is stored.
**Ask when a measurement stops being possible, not only whether it is correct.**

**A sign that holds for four windows is still close to one observation when
the windows overlap.** Three patterns carried on the watch list for weeks all
reversed on the same card (2026-09-18). MOMENTUM had been negative on four
consecutive cards (-0.433, -1.000, -0.786, -0.625) and printed +0.900.
`ai:CONFIRM` had sat at or near the bottom for eight cards and became the best
bucket on it. `learn:BOOST` had been the worst of the learning labels and
became the best, with `PENALTY` taking its place at the bottom. Every one was
`padj = 1.000` every time, and every one was written down as "pattern, not
finding, do not act" — acting on any of them would have been wrong in three
places at once. The windows are 24h while the timeouts run to 48h and beyond,
so consecutive cards share trades: a streak of four is not four observations.
**Count how much of a streak is the same trades before treating its length as
evidence.**

**Buckets on one card are not independent of each other.** The 09-18 card
showed `PREDUMP` n=9, `learn:PENALTY` n=8 and `ai:REJECT` n=4 all at exactly
-1.000 with `sd=0.00`, which reads as three separate confirmations of a loss.
The card had 12 `SL_HIT` in total, so inclusion-exclusion puts at least 5 of
PENALTY's 8 and at least 1 of REJECT's 4 inside PREDUMP's 9: one cluster of
losses in one strategy, seen through every label that correlates with it.
**Before reading several red rows as several findings, bound their overlap
against the card's own status counts.**

**Level questions are unaffordable; paired questions are not.** "Does the bot
make money" needs thousands of trades. "Is rule A better than B on these same
trades" got a decisive answer at n=66, because the market move cancels. Reach
for `/whatif` before reaching for patience.

**An award whose condition the gate has already defined away is free to add
and never pays.** MOMENTUM paid 15 points for an FvG-launch test that probed
the 50-candle extreme it had just cleared against gaps drawn from the last 40
candles. The windows overlap, so a bull gap's lower edge is some in-window
candle's high and the window's minimum low is at or below it by construction —
zero hits over 3738 breakout bars. It read as confluence on the card and as a
`primary_component` in the evidence bucket. **Before trusting an award, ask
which window each side of its comparison comes from; if the gate already fixed
one of them, the test is vacuous.**

**A test that waives the case it exists to catch is worse than no test.** The
guard written to stop a gated constant being listed as a `primary_component`
skipped any detector producing under twenty signals — which was four of six,
including TRAP, the detector it was written for. It passed with the bug
restored. The minimum is now asserted rather than waived, and the one detector
random series genuinely cannot drive is named with its reason. **A skip
condition in a test is a silent exemption; make it fail instead.**

**A score hides its own composition, and a constant among the awards hides
twice.** PREDUMP's `atr/price < 0.1` paid 5 points on 100% of 1320 bars
measured: not a component but a threshold shift wearing evidence's clothes. It
is a gate now, and the same sweep says `vwap_premium` lands on 50.3% of bars
and `bear_fvg_above` on 49.5% against 2.5% for the divergence the docstring
calls the strongest tell — so a quarter of its signals cleared the bar carrying
neither primary. **Ask what fraction of bars each award fires on before reading
any total; anything near 100% is a constant and anything near 50% is a coin.**

**Two numbers under one name is how a component hides.** The cost card quoted
an assumed round trip (fees + slippage) beside a measured one (fees + spread)
and called both a round trip. The diag reported `eff_n_floor` on one line and
undiscounted `t` on the next. In both cases the reader was left to reconcile
figures that were never the same quantity.

**A threshold nobody can reach reads exactly like a market with no setups.**
PREPUMP scored zero signals for months and every reading of that was wrong,
because its hard gate forbade three of the things it awarded points for —
a ceiling of 73 against a threshold of 78. Silence from an unsatisfiable rule
carries no information at all, yet it is indistinguishable on every card from
silence that means "conditions are absent". The tests missed it for the same
reason they usually do: they asserted a signal appeared on a fixture built to
produce one, never that the score it achieved cleared the bar it was graded
against. **When a component gates and scores the same bar, check the two sets
can intersect.**

**A detector that cannot be called looks exactly like a detector being
strict.** TRAP's `evaluate` never grew the `features` parameter the screener
started passing on 2026-08-20, so every call raised TypeError — caught by
`_best_candidate`'s own handler, logged beside real detector faults, and
stepped over. Nineteen days, sixty-five commits, zero signals through every
era the bot has measured. Its docstring pre-explains the silence
("deliberately strict — threshold 80, HIGH conviction only"), so nothing on
any card contradicted it. The tests were green from both sides: every TRAP
test called `evaluate` with two arguments, and every fake detector in the
screener tests carried the correct four-argument one. **Test the pairing, not
the halves — invoke the real collaborators the way production invokes them.**

**An error that runs in both directions is invisible on every card.** Three
exit paths close a scaled position and until 2026-09-18 only two priced it as
scaled: the timeout path booked the whole position at the price on the clock,
as though the slice sold at TP1 were still open. The size of the mistake is
exactly `a * (x - R1)` — the first rung's allocation times how far the timeout
price sits from it — so it is *symmetric* about the rung: it under-books a
trade that drifted back and over-books one parked above. Nothing in meanR
leaned, so no diagnostic could point at it; it only added noise, and moved
trades across the dead band where `EXPIRED_FLAT` drops them out of the win
rate and out of the paper account entirely. It was found by the owner asking
why the balance did not move when TP1 hit, not by any card in six months.
**Ask which quantity is computed in more than one place; the copy added last
is the one that forgot.**

The repair carried its own version of the same shape, and the idempotence test
is the only thing that caught it: the backfill overwrote `exit_price` with a
synthetic figure derived from the blended PnL — which is the convention the
other two paths use, and which destroys the one input the blend reads. Run
twice, it re-blended its own output and booked the rung a second time. There
is no arithmetic that can tell a corrected row from an uncorrected one, because
both satisfy `pnl = (exit/entry - 1)`. **A correction that overwrites its own
input can only be run once; either keep the input or the correction is not a
correction.**

**Predict the number before you write it, or the report will talk you into
its own mistake.** The backfill's report was right on every line but one:
all 36 corrections matched the blend formula exactly when checked from
outside, and the balance line — 2,562.58 → 1,162.36 — read as their plausible
consequence. It was not. The outcome log is capped (`MAX_OUTCOMES`), so
replaying it from the starting balance does not correct the balance, it
**re-anchors it to whenever the surviving rows begin**; a −2.303R correction
over 36 of 500 rows came back as −55%. The only reason it was caught is that
the expected figure had been written down before the write — "−2.3R at 1%
risk is about −2.3%, and if it lands far from that it is not the rebank". The
reasoning that caused it is worth naming too: *the balance compounds, so it
cannot be patched by a delta, so it must be replayed* — true, then a
non-sequitur. `apply` is multiplicative, so the balance is a product and one
changed row patches it by a **ratio**, exactly and order-independently, with
no history at all. **Before a destructive write, state what the number should
be; a report cannot audit its own blind spot.**

**Unequal exposure manufactures skill, and a bias you write down is not a
bias you removed.** The High-Conviction bucket shipped labelling a signal a
pick if it was *ever* picked. Rankings run hourly; losers stop out within a
look or two, winners stay live for dozens — so a picker with no skill at all
has "picked" nearly every winner. Simulated, a random picker prints a +1.15R
gap that way. The first live reading was +1.22R, with an 86% win rate on
picks. The bias had been written down the day the bucket shipped and called
"worth holding", which was wrong: it was the size of the entire effect, and
the reading would have been taken as proof the room works. **Give every unit
exactly one chance to be chosen — or measure what the extra chances are worth
before reading any gap.**

**A pair is only paired if both sides go through the same steps.** The
contest audit was built to cancel the market move by comparing two
candidates on the same symbol and bar — and then recorded the loser one step
before the winner was re-quoted at the live price. The winner always entered
late on a stretched risk unit; the loser was graded on a fill that no longer
existed. Three weeks of pairs were biased against the winner, and the first
read (−0.081R) was taken, written down and moved the registry before the
asymmetry was found. What found it was a count nobody had printed: ties.
TRAP and SCALP use the same entry, stop and ladder rule, so an honest
instrument has to score them level nearly every time; it showed them tied
only 37 times in 87. **When two things that should be identical come out
different, the instrument is measuring itself — and print the ties, because
they are where that shows.** The tie argument itself was only half right,
which is the coda worth keeping: TRAP and SCALP share entry, stop and ladder
but not the timeout (4h against 10h), so any trade still open at 4h *should*
split. The bias was real by mechanism; how much of the 37/87 it explained was
never separated from the timeout. **Before calling two things identical,
list every parameter, not the ones the argument needs.**

**A random baseline must keep the dependence of what it is compared with.**
The first `/ichitest` read passed TK-cross SHORT at "beats 100%". The
baseline drew each random entry on its own, which spread them evenly through
time, while the rule's trades arrive in clusters because ten coins move
together — so the null was far narrower than the rule's own spread. The
random-walk calibration passed because its walks were independent, the one
property the real basket lacks. On walks sharing a common factor, 11% of null
runs landed in tails meant to hold 2.5%. Moving the whole trade set by one
random offset keeps the clustering and calibrates at 1.6%. **Calibrate a null
on data that shares the real data's correlations, not on the simplest data
that runs.** A narrow null only flatters passes; rejections read on it stand.

**A synthetic bar drawn from a few points understates its own range.** The
first `/holdtest` calibration said v2's breakout beat holding on pure noise
two times in three. The cause was not the rule or the portfolio code but the
fake data: bars built from four sub-steps have highs and lows much closer
together than a continuous path, so trailing stops were touched too rarely
and every trade drifted up — about +0.17R a trade on a martingale. Earlier
calibrations hid it because each compared the rule against a baseline run
through the same simulator, so the bias cancelled; a portfolio built another
way does not share it. **When a null calibration leans, check the fake data
before the method — and make bars from enough points that the range is
real.**

**Name the fault, not the symptom.** "The arbiter abstained", "bear is quiet",
"the collector has 2 symbols" are each shared by several unrelated faults with
unrelated remedies. The provider almost always already said which; the bug was
discarding it.

**More data ≠ more evidence.** `eff_n = n / mean_open`. More symbols raises
both, so the effective sample barely moves. Faster scanning finds nothing new
either — detectors read closed bars, and a 10-minute cycle already oversamples
a 1h detector six times.

## Era boundaries — never pool across these

| When | What changed |
|---|---|
| `cf2adac` | buggy era dropped whole |
| ~2026-09-03 | `MAX_COST_R=0.15` gate landed (median 1R 1.14% → 2.2%, cost −46%) |
| 2026-09-04 | AI `thinking` disabled — verdicts changed character, not just availability |
| 2026-09-07 | learning moved to monitor mode |
| 2026-08-20 | TRAP silently uncallable (signature drift) — **zero TRAP signals from here until 2026-09-08** |
| **2026-09-08** | PREPUMP made satisfiable, universe mover lane, TRAP revived — **current sample starts here** |

Eras should be segmented by signal **creation** date. `/diag` and `/whatif`
currently window on **resolution** time; that is a known, unfixed gap.

## Already tested — check before proposing anything

`wolf/hypotheses.json`, readable in Telegram via `/tested`. Thirty-four entries.
`OPEN` (not measured) is deliberately distinct from `INCONCLUSIVE` (measured,
separated nothing). **Add an entry whenever something is settled, and never
duplicate its content into this file** — one of them would go stale.

Six entries added 2026-09-08: `prepump-unsatisfiable-threshold`,
`universe-volume-ranking-is-lagging`, `chase-gate-self-blinding`,
`predump-thin-evidence`, `trap-detector-dead-19-days` and
`gated-awards-are-constants`. One added 2026-09-09:
`momentum-score-cannot-reject`. One added 2026-09-17:
`contest-max-score-self-blinding`. One added 2026-09-18:
`timeout-forgot-the-banked-rung`. One added 2026-09-21:
`replay-over-a-truncated-log`. One added 2026-09-24:
`conviction-room-picks-unrecorded`. **`chase-gate-self-blinding` moved OPEN →
INCONCLUSIVE on 2026-09-17 — the limit is not a lever; do not re-open it.**
**`contest-max-score-self-blinding` moved OPEN → INCONCLUSIVE on 2026-10-20 —
max(score) is not a lever either; the floor-bias worry is closed.**
One added 2026-11-02: `btc-beta-explains-the-ledger` — **ADOPTED the same
day** on its pre-registered read (material; see Status). One added
2026-11-06: `elliott-wave2-entry` — **REJECTED the same day** on its
pre-registered ten-coin read (see Status). One added 2026-11-08:
`sweep-session-context` — **REJECTED 2026-11-10** on its first read (gap
−0.018R; see Status). One added 2026-11-13: `ichimoku-textbook-entries`
(OPEN; decided 11-16 on the corrected baseline: TK-cross SHORT passes offline, TK LONG and cloud breakout rejected; a forward paper read is offered, not built). One added 2026-11-22: `trend-and-relative-momentum` — **REJECTED the same day** (A beats 95% against a 97.5% bar; B 85% and negative 2024+). One added 2026-11-22: `trend-breakout-forward-paper` (OPEN, A run forward on paper with a 300-trade kill rule). Two added 2026-11-22: `average-down-half-gap` (**REJECTED the same day**, gap +0.013R at t 1.82 against t ≥ 2; tail 50% deeper) and `v2-persistence-label` (OPEN, read at 300 v2 trades). One added 2026-11-22: `daily-zone-fade` — **REJECTED the same day** (naive coverage 55% at ±0.25 ADR vs the video's ~88%; fade 66% win, −0.078R net, beats 89%). One added 2026-11-22: `trend-pullback-sweep` — **REJECTED 2026-11-25** (gross −0.009R, net −0.314R, beats 27%; see Status). One added 2026-11-25: `v2-rule-on-lower-timeframes` — **REJECTED 2026-11-25** (1h net −0.028, beats 92%; 15m net −0.269, beats 64%; no v3). One added 2026-11-25: `v2-rule-daily-spot-long` — **REJECTED 2026-11-25** (net +0.354R but random-day longs earn +0.194R; beats 90% against 98.33%). One added 2026-11-25: `breakout-vs-regime-hold` — **REJECTED 2026-12-13** (Sharpe +0.95 vs +1.02, beats in 39.1% of resamples, halves split; see Status). One added 2026-11-26: `openbot-llm-challenger` (OPEN, read at 100 closed trades; owner turned OpenBot off 12-18 for token cost, final trade count not yet read). One added 2026-12-19: `funding-rate-steady-farm` — **REJECTED 2026-12-20** (S steady -0.06%/15d, beats 79.6%; P peak +0.48%/15d, beats 100%, failed first half -0.02% and funding-only caveat; see Status). Two added 2026-12-20: `jev-signal-monitor` (OPEN, monitor-only per-signal stamp, read at `eff>=30`) and `cross-sectional-funding-carry` — **INCONCLUSIVE 2026-12-20** (active 16/93d < 45; net +9.90% was 84% price luck — funding +1.86% vs fees −1.73%, fundShare 16%, drop top-3 −1.24%, beats 84.4%; do not build paper engine or retune).

Large rejections worth knowing without opening it: exit-geometry re-cut (was
believed the biggest lever; measured across 6 variants, does not move),
tighter entries for win rate, cost-model refinement, LLM in the signal path,
and the 350-trade sample target.

## Status — 2026-12-22, Binance archive, DSR, mood monitor, simpler Telegram card & Obsidian Slate dashboard

- **Binance Public Data archive** (`wolf/exchange/binance_archive.py`): key-less `data.binance.vision` monthly ZIP loader (UM/spot klines + UM funding, atomic disk cache, µs/ms/s normalizer) wired to `/carrytest binance [months] [jev]` with survivorship caveat.
- **Deflated Sharpe Ratio & hypothesis discipline** (`wolf/stats.py`, `wolf/hypotheses.py`, `wolf/hypotheses.json`): pure-Python DSR (`/dsr`), mandatory `kind` and `counterparty_thesis` for `strategy`/`filter` entries (50 entries, 36 strategy/filter trials).
- **4-state BTC 1h Market Mood monitor** (`wolf/mood.py`): deterministic `TRENDING`/`SIDEWAYS`/`CHOPPY`/`CRASH`/`UNKNOWN` with 2-bar hysteresis, strictly monitor-only (`/mood`, stamped on signals, `/diag` `by_mood` + `mood:CALM-STRESS` inside BH-FDR).
- **Simplified Telegram signal card** (`wolf/notify/telegram.py`): keeps familiar vertical order & `DIVIDER` rhythm (`Entry → TP1/2/3 → SL → Score/R:R/Mood → 2-line Plan → Jev → Reason`) while stripping clutter (`NEW SIGNAL`, `/100 · HIGH`, `MOMENTUM_NOW`, `1.0R`, balance/BE WR, and `[monitor]` telemetry lines from `Reason`); `/calc` retains full `render_plan`.
- **Dashboard UI redesigned** (PR #57, `dashboard/` only): Obsidian Slate terminal layout on `wolf-cryptobot.vercel.app`.

No live detector, gate, threshold, or v2 rule changed (Rule 1 & Rule 4). Local compatible suite: 1149 passed, 0 failed (9 optional-dep test files skipped in offline sandbox due to absent `numpy`/`pandas`/`apscheduler`/`httpx`). Working tree clean after commit.

### Start here (handoff written 2026-10-20 for the next session)

**Talking to the owner.** Reports go in plain, casual Bahasa Indonesia —
the owner asked for "bahasa yang paling mudah dipahami" after a technical
reply lost them. Lead with the conclusion, use simple tables and everyday
analogies, keep jargon (eff, padj, R) out of the headline or explain it in
one clause, and end with exactly what they should type or do next. Anything
the owner has to run should be one Telegram command, not a shell step: they
operate from a phone, and `railway ssh` was a dead end.

**How cards arrive.** The owner pastes `/diag` cards (24h, usually stamped
~05:27 UTC), sometimes several days at once and sometimes the same card
twice. Pool only disjoint windows, count a duplicate once, and say which
days are missing. Running totals live in the dated blocks below; the latest
is the twenty-card block.

**Where the evidence stands (450 trades, 09-21 → 10-19).**
- Bot overall: **−0.027R before costs, −0.111R after**, t −1.95 on 19
  day-level df. Flat before costs, slowly losing after them. Not yet
  settled, but the shape is no longer in doubt.
- **No strategy has a demonstrated edge.** MOMENTUM is the only one positive
  in both halves (+0.089R pooled, +0.029R after cost) and is smaller than
  what the best of six zero-edge strategies prints by chance (median
  +0.32R in simulation). TRAP and PREDUMP swapped sign between halves;
  SWING's 0/14 streak broke. TRAP and SCALP are largely one detector.
- **High-Conviction room: no edge** over 17 first-look days (gap +0.045R).
- **`/paper`'s headline balance is gross of costs** — it now says so on the
  card. Since 2026-10-23 a net balance runs beside it (`cost_bps` on each
  trade's own stop; flat timeouts pay fees too), anchored on the gross
  balance at its first trade, plus a ledger line compounding the capped log
  gross and net. Quote the net figures to the owner.
- PREPUMP stops reached **29%** (10-14); its 1.5R chase exemption has no
  remaining justification.

**What the owner has been told to do with real money** (keep consistent):
**as of 10-23, pause real-money following** — no strategy is positive after
costs, MOMENTUM included. If they insist, MOMENTUM only at 0.25–0.5% risk
(drawdown scales roughly with risk: p95 ~33% at 1% → ~8–17%), at most 2–3
positions open; never follow every signal (that is the −44% lived path);
skip PREPUMP; ignore the 🥇 badge. Earlier "skip SWING" advice was
withdrawn on 10-19; the 10-19 "MOMENTUM only, small size" was superseded
on 10-23 by the reading above.

**Open offers the owner has not yet accepted — ask before building:**
1. ~~Liquidity split on `/diag`~~ — **built 2026-10-23** ("gas A"). `liq:`
   rows bucket every traded row by recorded `spread_bps` at fixed edges
   (`TIGHT` <2bps, `MID` 2–8, `WIDE` ≥8, `NO_SPREAD` kept separate), chosen
   before any reading so cards pool. Each tier also prints its own measured
   fee+spread in R and the net after it. In the BH-FDR family. A level
   question, not paired — read gross for edge, net for survival, shape
   across tiers, and expect `padj` 1.000 on a 24h card. **First read due:
   `/diag 600`** (the capped log reaches ~25 days back). Context: on 15m–1h
   stops majors can pay *more* cost per R (fixed % fee over a tighter stop),
   so `TIGHT` is not automatically cheaper in R.
2. **Record chase distance on admitted signals** (offered 09-21, 10-04,
   "gas catat chase"): keep `quoted_entry`/`chase_r` before the re-quote
   overwrites `entry_price`. Needed to explain PREPUMP's huge stops.
3. ~~Net-of-cost line on `/paper`~~ — built 2026-10-23 ("gas bikin net paper").
4. ~~Cost lever~~ — read 10-23, **not a lever** (registry
   `tighter-cost-gate`). `/whatif cost` at 0.10 keeps 287 of 485, cost
   0.086 → 0.059R, but gross falls −0.024 → −0.053R and net is unchanged
   (−0.110 → −0.112). The dropped tight-stop trades were the gross-better
   ones (+0.018R gross, 0.125R cost). The loss is spread across stop widths,
   so no gate setting removes it. The owner had also asked how to lift a
   ~50% signal to 60–90% "with learning"; they were told win rate is the
   wrong target (expectancy is), that the old learning layer was moved to
   monitor mode for overfitting noise, and that +0.1–0.2R net is the
   realistic goal — reached, if at all, by finding a gross-positive subset
   in existing data (liquidity split, `evidence` bucket) rather than tuning.

**`/whatif contest` has been read (2026-10-20): the contest decides
nothing.** 56 clean pairs, winner minus displaced candidate **+0.000R**,
se 0.103, eff 9, p 0.998; ahead 11 / tied 30 / behind 15. TRAP>SCALP n=40
−0.012R, MOMENTUM>PREPUMP n=9 −0.000R, SCALP>TRAP n=6 +0.082R. The ~95%
range is ±0.24R. Registry → INCONCLUSIVE, read like the chase gate: not a
lever. Two side results: TRAP-vs-SCALP is in effect a paired 4h-vs-10h
timeout test (same entry/stop/ladder, different timeout) and reads zero;
and the 10-07 tie argument overlooked that timeout difference (see the
lesson). 84 winners were still unresolved — one re-read when they settle,
no more. SWING still has no paired look (one pair).

**`/montecarlo` (2026-10-21) — a sizing tool, not evidence.** Built after
the owner shared a "build trading systems with AI" carousel and asked to
take what was good from it. It deals the ledger's resolution *days* (kept
whole) into 2000 thirty-day paths at `paper_risk_pct`, each trade charged
`round_trip_cost_bps` on its own stop, and prints return and max-drawdown
percentiles, the p95 losing streak, the one lived path, and every ISO week
in the log. Two deliberate departures from the textbook version: days not
trades are the unit, because same-day stops are one move (09-28: ~−15.7%
in a day) and a trade shuffle prints a shallower hole — the shuffle figure
is shown beside it for the gap, like `nom`; and costs are charged, because
`/paper` is gross. The weekly table also removes the owner's choice of
which days to send. It resamples the measured mean, so it says nothing
about whether there is an edge; with a negative mean it shows how fast the
hole grows.

**First reading (2026-10-23, pool 09-29 → 10-22).** All strategies: 498
trades over 24 days, meanR −0.024 gross / **−0.110 net** — the same net
figure the twenty-card pool gave (−0.111), which is the cross-check that
the tool prices cost the way the card does. Lived path at 1% risk: **net
−43.7%, max DD 45.1%**; 30-day median −51.7%, 99% of paths lose. Day vs
trade shuffle differ by only 1.4 points because 09-28, the clustered day,
has already fallen out of the capped log. MOMENTUM: 110 trades over 22
days, **−0.025 gross / −0.098 net** — its earlier +0.089 (cards 09-21 →
10-19) is gone, carried down by W42 −0.400 and W43 −0.296 gross after W41
+0.421. 30-day median −14.4%, max DD p95 33.1% at 1% risk, 90% of paths
lose. Two weeks is a streak and is read as one; it does not show MOMENTUM
loses, but it removes the one positive reading the real-money advice
rested on. The plain arithmetic for the owner: ~21 trades a day at 1%
risk turns −0.11R into roughly −2% a day.
From the same carousel, considered and not built: a post-AI risk gate,
daily-loss limit and kill switch (no orders to stop; the drawdown pause
already exists in config and is off for the reason written there), LLM
agent roles (rule 4), profit factor (the card's avgWin/avgLoss/needs-WR
already carries it) and stale-feed checks (closed bars only; collectors
are staleness-checked in `wolf/market.py`).

**Long replies were silently lost (fixed 2026-10-24).** The owner ran
`/diag 600` and got nothing back: the card passed Telegram's 4096-char
limit, the API answered 400, and `send_raw` only logged it. Every reply and
digest now goes through `telegram.split_message`, cut on line boundaries
at 4000 chars with each piece re-wrapped in `<pre>`. Worth remembering that
the 24h card had been growing one bucket family at a time (`evidence:`,
`conv:`, `liq:`) toward the same wall; a daily digest that quietly stops
arriving would have read as the bot being down.

**First `/diag 600` (2026-10-23, ~09-29 → 10-23, 498 traded, `eff=63`,
`mean_open` 7.82) — the largest effective sample any card has carried.**
Overall gross −0.024, net −0.112 assumed (measured fee+spread 0.060R →
about −0.084). Strategies, all `padj` 1.000: TRAP +0.072 / PREDUMP +0.071
(net +0.012, the only net-positive row) / SCALP +0.011 / MOMENTUM −0.015 /
PREPUMP −0.413 / SWING −0.458 (n=36, wr 25%). Ladder needs WR 48.8%
against ~47.7% achieved. **`liq:` (registry `thin-books-drag-the-result`,
INCONCLUSIVE with a pre-registered replication):** TIGHT +0.032 gross /
−0.026 net, MID −0.011 / −0.071, WIDE −0.170 / −0.236 — monotone, and the
gap sits in gross, not cost (0.058 vs 0.066R). Other shapes, none a
finding: `evidence:` PRIMARY +0.027 vs THIN −0.231; `whale:` WITH +0.185
vs AGAINST −0.111 (SCALP WITH n=59 +0.37 the largest `wxs` cell — a max
over 18 cells); `conv:` PASSED +0.119 vs AI_PICK −0.011 and `ai:` REJECT
+0.115 vs CONFIRM −0.034, so the AI layer still adds nothing.
`conv:UNRANKED` n=60 −0.745 (lowest padj, 0.989) is the known first-look
artifact, not a signal. The paste arrived in two messages, confirming the
split fix is live; the owner first sent the tail of a 24h card by mistake.

**COMBO, pre-registered 2026-10-24 ("oke gas").** The owner asked to merge
the filters that looked good (whale WITH, liquid book, PRIMARY evidence)
into one signal. They were told none is proven, that a combination scored
on the data that chose it flatters itself, and that the parts may be one
effect counted thrice. Built as measurement only: `diagnose._combo_label`
tags COMBO / OTHER, **scored only on signals created after
`COMBO_SINCE` (2026-10-24T00:00Z)** — earlier rows are dropped, not shown —
with `combo:COMBO-OTHER` gap in the FDR family and each side's measured
fee+spread. Until such trades resolve the card prints a one-line
placeholder. Registry `combo-whale-liquid-primary` (**INCONCLUSIVE since 11-20**, see below) holds the success
and kill criteria; read with `/diag 720` around 2026-11-21, not before,
and do not touch the rule or date once readings start. No signal is
filtered; nothing the bot emits changes.

**Dashboard (2026-10-24, "gas repo lama").** `dashboard/` is a Next.js
15 app for Vercel (Root Directory `dashboard`) that reads the bot's FastAPI
on the server — the bot stays on Railway, since Vercel cannot run a 24/7
worker. Pages: Overview (net paper, ledger line, `/montecarlo`, weekly
table) and Sinyal aktif (open book, Lightweight Charts with entry/SL/TP
lines, candles from Binance's public data host in the viewer's browser).
Site-wide basic auth via `DASHBOARD_PASSWORD`; refuses (503) if unset.
Deploy steps live in `dashboard/README.md`. It deliberately shows no COMBO
badge on live signals — that would invite acting before the 11-21 read.
**API now locked:** every endpoint but a bare `/health` needs `X-API-Key`
(reads too — the ledger is private and `/whatif` replays burn rate limit);
with `RAILWAY_PUBLIC_DOMAIN` set and no `API_KEY`, guarded endpoints
refuse with 503 rather than serve everyone. `/health` tells a stranger
only `{status, api_key_set}`. `api_port` falls back to Railway's `PORT`.
New `/montecarlo` endpoint; `/paper` now carries the net `ledger`.
TradingView *MCP* was discussed and not built: an MCP is for an AI reading
charts, and on the signal path it would break rule 4.

**The dashboard push crash-looped the bot (fixed 2026-10-24).** Within
half an hour of `dashboard/` landing, Railway's auto-detected build came up
with no Python in the image and the worker looped on `python: command not
found` — the ledger was safe on the volume, but no signals were recorded
while it lasted (roughly 11:33 → the fix's deploy, WIB). The build is now an
explicit `Dockerfile` (python:3.11-slim + `tzdata`, since slim has no
zoneinfo and the reports run in WIB), selected by `railway.toml`, with a
`.dockerignore` that keeps `dashboard/` and tests out. **Count that outage
as a gap, not as a quiet day**, when its 24h card arrives. Also found: the
GitHub default branch was an old `claude/…` branch, which is what Vercel
first imported; the owner was told to set Vercel's production branch and
the repo default to `main`.

**Dashboard live (2026-10-25)** at `wolf-cryptobot.vercel.app` after two
setup faults, both absorbed: `WOLF_API_URL` pasted without a scheme (the
fetch helper now adds `https://`), and Railway's Root Directory set to
`dashboard` (the real cause of the crash loop above — the build log said
`snapshot-target-unpack/dashboard`, `nodejs_18`). First live screen: net
balance 1,709.25 (−10.78% since 10-23 over 41 trades, gross −8.15% on the
same trades); ledger 10-01 → 10-25 net −45.6% / gross −16.6%, max DD 47.0%;
Monte Carlo 100% of paths lose, p95 DD 70%, meanR −0.031 / −0.117 net.

**Overview redesigned as a trading journal (2026-10-26).** The owner did
not like the first screen and pointed at Edgewonk as the reference. A new
`/journal` endpoint (`wolf/journal.py`) turns the capped log into
journal-shaped numbers: stat tiles (net balance, R per trade gross/net,
win rate against the breakeven rate, profit factor, max DD), a net-and-gross
equity curve, a profit calendar by WIB day with weekly totals, and a
per-strategy table. All net of the assumed round trip, in the same
arithmetic as `/montecarlo`. Two Edgewonk features were deliberately left
out: the "best setup" highlight and the hour/weekday breakdowns. Both are
a max over many cells, which is what the card's FDR exists to discount, and
a calendar of green days invites reading the best day rather than the
total. The page says that in a note. Lightweight Charts needs an explicit
`locale`: the default came from the environment, a malformed tag threw,
and the chart rendered blank.

Edgewonk ideas worth keeping as **measurement** and offered, not built:
recording MAE/MFE per trade (how far against and for each position went
before resolving), which would make exit geometry a paired question rather
than a replay; and a manual-trade journal for the owner's own real-money
trades, separate from the bot's ledger.

**Sinyal aktif explains each entry (2026-10-27).** The owner asked to see
the entry point and why the bot entered there. Each card now has a "Kenapa
masuk di sini" panel: the strategy's idea, entry rule and stop rule in
plain Indonesian (`dashboard/lib/explain.js`, translated by hand from
`wolf/detectors/`, so **when a detector changes, change that file too**),
the recorded `score_parts` as chips sorted by points, and the raw
`reasons`. The chart marks the bar the signal was taken on and, for a
retest entry, the bar it filled. Every panel ends with a line saying it is
the rule's reason and not evidence of an edge. Nothing on the bot changed.

From `rsalianto/tradoor` (reviewed 2026-10-27, AGPL, so ideas only and
no code): its grader counts a bar that touches both a take-profit and the
stop as the stop. Ours infers the order from the bar's colour
(`intrabar_tp_first`, on by default), and **how much of the ledger rests on
that inference has never been measured**. A paired `/whatif intrabar`
(same trades regraded stop-first) was offered and not built. Tradoor also
records best and worst excursion per signal, which is the MAE/MFE offer.

**Intrabar and MAE/MFE built (2026-10-28, "gas intrabar dan MAE").** Both
are measurements; nothing the bot emits or grades changed.
- `/whatif intrabar` (`whatif.compare_intrabar`): the same resolved trades
  replayed twice on 15m bars, bar order inferred (live) vs stop always
  first, paired, with ties printed. Stop-first is a floor, not the truth.
  Each replay is **cut at the signal's own timeout** and valued at the last
  close if still open, because the live tracker never saw later bars.
  Registry `intrabar-order-inference` (OPEN) carries the read criteria,
  written before any read. **First read due now**; the capped log covers
  ~25 days, but `_history` refuses anything over 1000 15m bars (~10 days)
  back, so expect most of the log to be skipped. Read the scored count.
- MFE/MAE: `Signal.mfe_r` / `mae_r`, best and worst excursion in R across
  the live bars through the closing bar, recomputed on every tracker pass
  (open signals show it so far). `None` on rows before 2026-10-28, which
  `/mae` leaves out by name. `/mae [hours]` (`wolf/excursion.py`) prints
  medians per strategy, winners that dipped ≥0.8R and losers that were ≥0.5R
  green. It is descriptive. Exit geometry is already settled as not a lever;
  this card is what a stop/target argument has to be checked against, not a
  reason to reopen one. Useful from about a week of resolved trades.

**Two copies of the bot have been running since about 10-25 (found
2026-10-29).** Seven 24h cards arrived in one paste and fell into two
families that cannot be the same deployment:

| | real (keep) | the copy |
|---|---|---|
| state | `/data/state_data [ok]` | `state_data [EPHEMERAL]`, no volume |
| `max_cost_r` | 0.15 (env) | **0.5, the code default** — env unset |
| AI | CONFIRM/NEUTRAL | ABSTAIN 100%, DeepSeek `HTTP 401: Missing Authentication header` |
| whale / conv | present | whale collector never wrote; no `conv:` |
| card stamp | ~06:55 / 07:30 UTC | 07:00 UTC |

The copy has the Telegram token and almost nothing else, so it is a second
service or project deployed from `main` during the 10-24/25 Railway
troubleshooting without the env vars or the volume. It posts its signals
and cards to the same chat, its ledger is wiped on every redeploy, and with
the cost gate at 0.5 it admits stops the real bot rejects (SCALP 1R 0.64%,
cost 0.31R). It also runs with no whale veto, because it has no whale data.
**Never pool its cards with the real ledger.** Read them as noise, not as
the natural experiment they look like: the state resets, and a whale-veto
comparison needs its own pre-registration. The owner has been asked to find
and delete the extra Railway service. Every card and the startup message
now print an `instance` line (`config.instance_label`: Railway project,
service, environment and commit) so a copy names itself on its first card.

**The owner sees only one Railway service (2026-10-30)**, so the copy is
probably not on Railway at all, or not in that project or environment. The
cards point the same way. The digest fires at boot and then every 24h
(`scheduler._soon`), so a card's time stamp is its process's boot time. The
copy's stamps are 07:00:01–02 UTC every day, so **it has not restarted
since it first came up**, through four days of pushes to `main`. It does not
redeploy from GitHub, so it will never pick up the new `instance` line. No
Telegram token was ever committed (git history checked). Two responses:
- **Detection that does not need the copy's co-operation:** Telegram
  serves `getUpdates` to one poller per token and answers a second with
  409. The poller now records those (`poller.CONFLICT_KEY`, throttled to
  one store write a minute, a WARNING in the log), and the card raises
  `TELEGRAM_TOKEN_SHARED(xN)` plus a plain line saying a second copy is
  polling. A command typed in the chat is answered by whichever copy won
  that poll, which is why the owner may get either card back from `/diag`.
- **The fix offered to the owner:** revoke the token in BotFather and set
  the new one only on the real Railway service. That silences the copy
  wherever it runs, without having to find it first.

**Two replies to one `/diag`, a second apart (10-30 22:21:54/55 UTC).**
Both copies answered the same command: an update stays on Telegram's side
until a poll acknowledges it, so two pollers alternating can both receive
it. **Neither reply carries the `instance` line**, which every build since
`5fb7b2d` (10-29) prints unconditionally, so neither copy runs current code.
Matching scheduled-card stamps to commit times dates both boots:
- the real copy's 07:30:22 stamp is the deploy of `1264a9a` (pushed 10-26
  07:28 UTC), which the owner deployed by hand. Nothing since has reached
  it: not `/whatif intrabar`, not MAE/MFE, not the instance line, not the
  409 flag. **Railway is not auto-deploying `main`.** Suspect the service's
  source branch (an old `claude/…` branch was the repo default until
  10-24) or auto-deploy being off.
- the copy's 07:00:0x stamp is the build of `228f50e` (`/bbtest`, pushed
  10-25 06:47 UTC), so it came up from that push and has not been touched
  since. That points to something deployed from GitHub on 10-25 (another
  Railway environment, project or workspace) rather than a laptop.
The owner was asked to check the active deployment's commit and the Source
branch, and still to revoke the token. MFE/MAE has recorded nothing yet,
because the code is not deployed; its "useful from a week" clock starts at
the deploy.

**Railway reconnected (10-30 ~23:00 UTC).** Auto-deploy had stopped
because the service's GitHub source was disconnected. The owner kept
clicking "Configure GitHub App" in the Connect Repo menu instead of the repo
row underneath it. Once reconnected, the first card read `instance railway
keen-presence/Wolf_cryptobot/production @ 263f170` and **`TELEGRAM_TOKEN_SHARED(x21)`**,
so the second copy is confirmed from the real bot's side: Telegram refused
its poll 21 times within minutes of boot. The copy is not in this Railway
project. The remedy left is the BotFather token revoke. MFE/MAE recording
and `/whatif intrabar` are live from this deploy, so MAE's week runs to
about 11-07. The 23:06 card overlaps the 22:21 card by ~23h, so it is the
same window and is not pooled again.

**`/whatif intrabar` read (10-30 23:42 UTC) → INCONCLUSIVE, not
material.** 63 of 290 resolved signals scored (the rest beyond the 15m
reach). Inferred and stop-first agreed on every trade: changed 0, tied 63,
diff +0.0000R. That is under the pre-registered 0.02R line. Zero in 63
bounds the straddle rate below ~4.8%, so the worst case is about 0.07R per
trade. The ledger does not rest on the bar-order guess at any size worth
acting on. **Correction:** the card and registry had called stop-first a
floor. It is not. Taking the stop side first also skips the breakeven
re-check on the bar that fills TP1, so either column can be higher. The
wording is fixed. The same card showed `TELEGRAM_TOKEN_SHARED(x131)` with
the last 409 at 23:18, about 24 minutes before a card issued after a
redeploy, so the copy may have stopped. Read the flag again after 24h,
when the record ages out of the window.

**`/beta` built (2026-11-02, "gas cek beta") — first read due now.**
The owner asked to learn from `tradermonty/claude-trading-skills` (MIT;
mostly US-equity swing workflows). Its `residual-edge-analyzer` asks the one
question no Wolf card had: how much of the ledger is the market moving under
the positions. `/beta` measures, per resolved trade, BTC's move from
activation to exit (1h bars, interpolated inside the hour), signed toward the
trade and divided by the trade's own stop, clipped at ±3R; regresses gross R
on it with errors clustered by UTC exit day; and prints `meanR = from BTC +
rest`, a WITH/AGAINST count, ETH as the one sensitivity check, and LONG/SHORT
and per-strategy rows (pooled slope, rest tested, `padj`). **A positive slope
is expected by construction** — read `x̄` (did the bot sit on BTC's side) and
the size of `from BTC`, never `rest` as alpha. Criteria are in the registry
(`btc-beta-explains-the-ledger`), written before any read: material if
|from BTC| ≥ 0.05R/trade with the slope's clustered t ≥ 2; ETH must agree;
no outcome changes a gate. Not checked against real candles from here (the
sandbox cannot reach an exchange) — read the `outside BTC history` count on
the first card. Also reviewed and not taken from the same repo: its
backtest sample rule ("5% edge needs 100+ trades" is about t≈0.5 at sd 1R),
the crypto regime score (unvalidated by its own account; as a filter it
would be a strategy change), and the circuit breaker / pre-trade gate, which
belong to the owner's manual journal if that offer is ever taken. The earlier
`Jakeschincariol/trader-skill` (US stocks, order plumbing, no measurement)
was reviewed the same day; nothing taken. So was its sequel
`Jakeschincariol/day-trader-skill` (US-equity opening-range day trading):
its "Time Machine" resamples 5m bars independently, which erases any
path memory, so its 10,000 replays are a random-walk baseline and cannot
contain a setup's edge — the `/bbtest` baseline lesson again — and its
history check (~33 fires) prints no interval. Nothing taken; Wolf's
simulations already carry fixed seeds.

**First `/beta` (2026-11-02) — a 13-day window, not the read.** 231 of
497 trades priced; 266 fell outside the bars because the client's first
answering venue (OKX) serves 300 hourly bars, ~12.5 days — the shrinking-
reach lesson again, caught by the `outside BTC history` line the card was
built to print. Fixed: Binance's data host first (1000 bars, ~41 days),
bar source and reach printed, and a line when the skip count makes the card
a recent window. Window figures: slope +1.06 (t +9.2 clustered, df 12),
R² 0.14; **meanR +0.002 = from BTC +0.047 + rest −0.045** (net rest
−0.132); BTC WITH the trade 118 at **+0.245**, AGAINST 113 at **−0.251**;
ETH agrees (+0.042 / −0.040). SHORT +0.177 is mostly BTC falling (from BTC
+0.115); PREDUMP +0.482 has the largest rest (+0.322) at padj 0.457 —
pattern, not finding. Plain reading for the owner: the bot sits on BTC's
side about half the time, a trade's result swings ~±0.25R with BTC, and
once BTC is taken out what remains is slightly negative before costs.
**Pre-registered read still due: `/beta` again after the deploy**, whole
log, expect `outside BTC history` near 0. Criterion (1) sits at its line
(0.047 vs 0.05) on the window, so do not pre-judge it.

**`/beta` read (2026-11-02, whole log, pre-registered) → MATERIAL.**
497 of 497 trades, 26 days, Binance bars 41.6 days, 0 skipped. Slope +1.29
(t +8.5 clustered, df 25), R² 0.17. **meanR −0.000 = from BTC +0.055 + rest
−0.055; rest net −0.142.** WITH 251 at +0.337 vs AGAINST 246 at −0.344.
ETH agrees (+0.061 / −0.061). Nothing per group at `padj` < 0.05 (LONG
rest −0.180 and PREPUMP −0.463 lowest at 0.106; PREDUMP +0.183 at 0.308).
**What it means:** the bot's flat gross was BTC's drift paying +0.055R a
trade over a remainder that loses; strip the market out and it is worse
(−0.142 net), not better. **The caveat that keeps it from being a lever:**
the WITH rate is 50.5% — the bot does not pick BTC's side, BTC happened to
drift with its book (shorts while BTC fell). That tailwind need not recur.
Owner-facing rule from here: quote the rest beside every pooled meanR, and
read any strategy's sign flip beside its `from BTC` column. Re-read once on
a disjoint log (~4 weeks).

**`/ewtest` built (2026-11-06, "1" = "gas tes EW") — first read due now.**
The owner counts Elliott Waves by hand and asked to add EW to the bot. They
were told a count is subjective and always right in hindsight, so it went in
as an **offline backtest only** (`wolf/ewtest.py`), modelled on `/bbtest` and
reusing its 4h basket and data path. Rules fixed before any read: causal
zigzag at 3×ATR (a pivot usable only from the bar that confirmed it), wave 2
in the 50–61.8% zone, entry on the next open after a close beyond the prior
bar, stop at the wave-2 extreme, target 1.618×W1, 60-bar cap, stop-first on
a straddling bar. Long and short read separately. The baseline keeps each
trade's own stop %, target multiple and time cap and randomises only the
entry moment, so drift and geometry cancel and what is left is timing — the
one thing a count claims. Calibrated on random walks before any real read:
3 of 80 null runs cleared the 97.5% bar (nominal 2.5%). Criteria in the
registry (`elliott-wave2-entry`). Even a pass earns a forward paper read,
never the live path (rule 1). Also reviewed the same week and not built:
a BitPulse 1m dashboard (consensus of ~7 near-50% meters; 1m costs ≈
0.3–0.5R), a NAS100 opening-range video (+982%, no drift baseline), a
commodities room (too few symbols for a sample; PAXG offered as an offline
gold test, declined), `learnharness` (a human tutoring app, not trading).

**`/ichitest` built (2026-11-13, "Learn this and do backtest") — first
read due after deploy.** The owner sent a @thequantbuilder video: Ichimoku
9/26/52 on Nasdaq and gold M15, cloud breakout −289.6R, TK cross −549.9R,
1,000 random versions (same direction, same hour) all lost; one variant beat
97.1% of random with a 50.2R drawdown, and the version that looked best
before 2024 made −6R after it. The video is our max-under-null lesson told
by someone else. Built as an offline backtest in the `/ewtest` pattern on the
same 4h basket: both textbook entries, next-open fill, stop 2×ATR, target
2R, 60-bar cap (the video gives no exits, so these are a stated choice);
baseline matches coin, side, stop, target, cap **and UTC hour**. Four tests,
so the bar is 98.75%, plus net > 0 both before 2024 and from 2024 — the
video's own cut, fixed in advance. Calibrated on random walks: 60 null runs,
mean beats 45.9%, 1 over the bar. Criteria in the registry
(`ichimoku-textbook-entries`). **The read is plain `/ichitest`**, not a
one-coin run. Even a pass earns a forward paper read, never the live path.

**Real-bot card 11-22 02:37 (24h, `@ f2d94b6`) — confirms the deploy.**
n=27 `eff=9`: +0.313 gross / +0.222 net, ci95 [−0.41, +1.03], all `padj`
1.000. A good day, and one card. The new `conv:UNRANKED` line printed as
intended ("outcome-defined, not tested", no `padj`, 30-bucket family).
`liq:` inverted for the day (TIGHT −0.285, WIDE +0.849 on n=5/6). That is
noise against three multi-week reads, not a reversal. `sess:` gap −1.107
(already rejected). History 628 rows. No `TELEGRAM_TOKEN_SHARED` in a 24h
window.

**Dashboard UI redesigned (2026-12-22, `dashboard/` only — Railway bot, signals, and v2 untouched):**
- Restyled `wolf-cryptobot.vercel.app` (Vanilla CSS, zero new npm deps) with an Obsidian Slate terminal layout inspired by Hyperliquid, TradingView, Mercury, and Stripe: `Inter` + `JetBrains Mono` (`tabular-nums`) via `next/font/google`, segmented active-route `Nav` (`dashboard/app/Nav.js`), SVG brand mark + `PAPER ONLY` tag, `BaselineSeries` equity curve anchored at 0%, monthly summary pills on the profit calendar, win-rate vs breakeven meter, split `Per strategi` / Monte Carlo panel with loss-share bar, structured `level-grid` signal & v2 position cards (including optional Jev monitor bar on `/signals`), `Pulse` status dot + breakout proximity bars on `/v2`, and aligned chart palettes while preserving all honesty disclaimers and `Vela™ by LuxAlgo` attribution.

**`/carrytest` built (2026-12-20, from `@ludoonchart` Engine 1 guide — offline only, live bot and v2 untouched):**
- **`wolf/carrytest.py` (`cross-sectional-funding-carry`, `INCONCLUSIVE 2026-12-20`):** tests beta-neutral cross-sectional perpetual funding carry on OKX top-20 `*-USDT-SWAP` (key-less public API, US-host safe; short top 5 funding, long bottom 5, `1/vol` beta-neutralized to BTC, 15% coin cap, `2x`-cost filter on exact daily turnover, strictly causal expanding 95th-pct crash dial). Separates funding PnL vs price PnL (`fundShare >= 50%`), runs `2x` cost (40bps), `drop top-3` coins, worst 30d/months, halves, and 500-draw coin-label permutation null (`beats >= 97.5%`), plus prints Kill Board thresholds. Calibrated 0/60 false passes on correlated nulls (`NULL_IID` 0/30, `mean_beats` 51.8%, `mean_beta` −0.00; `NULL_AR1_THIN` 0/30) and 10/10 on true carry (~3.8s for 500 draws).
- **`/carrytest jev` (`wolf/jev.py` `evaluate_carry`):** optionally audits the rendered `CARRY-TEST` card through TypeSafe Jev (`6` `noul` checks + `ALIVE`/`DEAD`/`INCONCLUSIVE` vs Wolf ground truth).
- **`/carrytest` pre-registered read (`2026-12-20`, `@ d13d099`) → `INCONCLUSIVE` (`cross-sectional-funding-carry`, price-driven):** `2026-09-17..2026-12-18` (`93d, active 16d < 45`), `20/20` coins, `20bps` fee; headline `net +9.90%` (`APR +39%`, `Sharpe +2.36`, `maxDD 2.82%`, `beta −0.01`). `PROVE`: `funding +1.86%`, `price +9.77%`, `fees −1.73%`, **`fundShare 16%`** (bar `>=50%`, Kill Board `<=40%`; net funding was only `+0.13%` over 93d, 84% of gross profit was price luck). `BREAK`: `2x cost (40bps) +0.14%`, `drop top3 (STRK, ANTHROPIC, WLD) −1.24%`, halves `H1 +0.00% / H2 +9.90%`, worst `30d −2.83%` (`2026-11 −0.84%`), `dial 0.5x 21d`, `turnover 0.19/d`, `beats 84.4%` (`med −1.74%`, `p97.5 +20.01%`, bar `>=97.5%`). **Do not build a paper engine or retune on this 93d dataset**; next checks are `/v2` and Jev signal monitor via `/diag`.

**Jev per-signal monitor judge built (2026-12-20, owner chose Opsi 1: "1 aja", monitor-only — live strategy, gates, and v2 untouched):**
- **`JevSignalJudge` (`wolf/jev.py`, `JEV_SIGNAL_MONITOR=true`, active whenever `TYPESAFE_API_KEY` is set):** after all deterministic gates in `Screener.run_cycle()`, builds a compact signal-time-only brief (`build_signal_state`, ~250–350 tok) and asks TypeSafe Jev 5 atomic `noul` checks (`trend_aligned`, `cost_and_rr_clean`, `evidence_strong`, `flow_supportive`, `worth_taking`) + 1 `choice` (`LAYAK` / `RAGU` / `SKIP`). Never vetoes or modifies signals; API errors record `jev_verdict="ERR"` and let the signal through.
- **Display & grading:** Telegram signal cards print `⚖️ Jev: ✅ LAYAK / ⚖️ RAGU / ⛔ SKIP (... · noul ...) — monitor` plus the compact 4-check summary line; startup card shows `⚖️ Jev judge: MONITOR (...)`. `diagnose()` scores `by_jev_verdict` (with measured fee+spread) and `jev:LAYAK-SKIP` (`jev_edge`) inside the shared BH-FDR family (kept empty on historical windows with no Jev labels so old `n_family` is unchanged), plus `JEV_DEGRADED` flag if error rate > 30%.
- **Pre-registered in `wolf/hypotheses.json` (`jev-signal-monitor`, `OPEN`):** read once `eff >= 30` (~150–200 Jev-scored trades split across `LAYAK` and `SKIP`); passes only if `jev:LAYAK-SKIP` `gap_r > 0`, `padj < 0.05`, and `jev:LAYAK` is net-positive after measured costs.

**2026-12-20 reads recorded (`/diag 720` disjoint + `/fundtest` + first `/jev`):**
- **`/diag 720` disjoint read (`2026-12-20 00:41 UTC`, `@ ed9bfac`, `n=568`,
  `eff=104`, `mean_open=5.45` — largest effective sample yet):** overall
  `+0.060` gross / `−0.026` assumed net (`measured 0.066R` → `−0.006`), all 36
  buckets `padj = 1.000`. Note `/beta` (12-13) showed `+0.078R` BTC tailwind
  over the same month. `COMBO-OTHER` `+0.064R` (`se 0.275`, `t +0.23`,
  `padj 1.000`, `COMBO net +0.057`) stays `INCONCLUSIVE` by the strict
  `gap <= 0` kill line, but the gap halved from 11-20 (`+0.123 → +0.064R`) and
  two of three ingredients flipped sign: `whale:WITH` (`−0.004`) finished below
  `AGAINST` (`+0.154`), and `liq:` broke its 3-window monotone shape (`WIDE
  +0.095 > TIGHT +0.079 > MID +0.024`); only `evidence:PRIMARY` (`+0.103` vs
  `THIN −0.042`) stayed positive. `flags: AI_DEGRADED` (`108/568 = 19%`
  `HTTP 402: Insufficient Balance` on DeepSeek) — owner advised **not** to top
  up DeepSeek because monitor-only AI debate has never shown edge and `v2`
  does not use it. Real-money advice stays **PAUSED**.
- **`/fundtest` pre-registered read (`2026-12-20`, `@ ed9bfac`) → `REJECTED`
  (`funding-rate-steady-farm`):** `17/25` coins fetched (`blocked:
  binance,bybit`, `429: hyperliquid` → OKX only as hedge venue). `S steady`:
  `−0.06%/15d` (APR `−1%`), `n=15`, `folds=4/5`, `WR 33%`, halves `−0.02% /
  −0.09%`, `beats 79.6%` (bar `≥97.5%`), stress 40bps `−0.22%/15d`. `P peak`:
  `+0.48%/15d` (APR `+12%`), `n=20`, `folds=5/5`, `WR 40%`, `beats 100.0%`,
  stress 40bps `+0.28%/15d`, **REJECTED** on first half (`−0.02% / +0.81%`)
  plus funding-only caveat (no basis drift, sharp-wick liquidation, or margin
  rebalancing modelled) and PEAK's 6.7% AR(1) calibration false-pass rate.
  `S − P = −0.49%/15d` across 4 common active folds (opposite of guide claim).
- **First live `/jev` run (`2026-12-19`, `jev-1.14.0`, `4935 tok`):** `7/8`
  match, `0` wrong, `1` unsure (`flag warn 0.55`, explained by the
  `AI_DEGRADED` 402 flag), `action: pause (conf 1.00)` agrees with Wolf.

**Built from `@kocer_eth` + `@savipww` guides (2026-12-19, measurement & risk
math only — live strategy and v2 untouched):**
- **`/fundtest` (`wolf/fundtest.py`, registry `funding-rate-steady-farm`,
  OPEN):** offline walk-forward test of hedged Hyperliquid-vs-CEX funding
  farming (`top 25`, 92d, 5 disjoint 15d OOS folds, 24h embargo gap, 20bps
  fee + 40bps stress, zero LLM tokens). Compares Rule S (steady: HL paid ≥80%
  of train hours) vs Rule P (peak: no persistence filter), top 5 equal-weight,
  against a fold-coherent random-book baseline (500 draws, bar ≥97.5% + both
  halves + n≥10 + ≥3 active folds). Pre-read calibration caught and fixed two
  faults before registration: an 8h gap leaked AR(1) boundary noise (`phi=0.90`
  → 5/40 STEADY false passes, `mean_beats` 59.9%), widened to 24h; independent
  per-coin side flips cancelled common HL-vs-CEX venue premiums, switched to a
  fold-coherent side flip per fold. Final calibration (`draws=200`, 15 coins):
  AR(1) `phi=0.90` + drift `0.00012/hr` + venue premium sd `0.00005` (60
  seeds) → STEADY pass **0/60** (`mean_beats` 49.7%, inconclusive 35/60), PEAK
  4/60 (6.7%); iid `phi=0.0` (40 seeds) → STEADY 0/40, PEAK 0/40. **Read due:
  `/fundtest` after deploy.**
- **Fee-inclusive 3x trade plan (`wolf/risk_plan.py`, `config.py`,
  `.env.example`, `/calc`, `TelegramNotifier`):** `LIQ_SAFETY_BUFFER` default
  raised 2.0 → 3.0; `build_plan` sizes on `risk / (stop_dist + cost)`, warns
  when round-trip fees exceed 20% of risk, and prints cost-adjusted break-even
  win rate `(L + c) / (W + L)` when `tp` is present. Display/sizing aid only;
  no signal or gate changed.
- **Anti-hallucination text scorer foundation (`wolf/news/scorer.py`):**
  `score (-2..+2) × relevance × novelty` with verbatim multi-word quote
  verification (missing/short quote zeroes signal & tags `[GUESS]`), version
  stamping (`prompt_hash`, `model_version`, `scored_at`), multi-run sign
  disagreement check (`unclear=True`), `calibration_table`, and
  `breakeven_hit_rate`. **Not wired into `Screener` or `Tracker`** (Rule 1 &
  Rule 4).
- **`/jev` on-demand TypeSafe evaluator (`wolf/jev.py`, `TYPESAFE_API_KEY`):**
  sends the rendered `WOLF-DIAG` digest (default `720h`) to
  `POST /v1/systemone` with 8 atomic `noul` checks + 1 `choice`
  (`real_money_action`), graded side by side against Wolf's deterministic
  ground truth from `diag`. Also supports `/jev ask <pertanyaan>` for a single
  `noul` question from a phone. Uses `requests` only; post-hoc evaluator,
  never touches signals, detectors, gates, or v2.
- **Explicitly NOT built:** kill switch on a paper bot, live LLM news veto,
  the `@savipww` 30-trade scale-up / 180-day backtest standards, and the
  Telegram referral prompt. Telegram signal muting was deferred by the owner
  ("telegram belakangan"). OpenBot was turned off by the owner on 12-18 for
  token cost (final `/openbot` count not yet read).
- **Due next:** both 2026-12-20 reads (`/fundtest` and `/diag 720`) are done;
  open checks are `/v2` (toward 300 closed trades) and an optional final
  `/openbot` tally to close `openbot-llm-challenger`.

**`/holdtest` read (2026-12-13, pre-registered) → REJECTED (no difference
shown).** Spot daily, 2019-07-25 → 2026-12-12 (2,697 days, 10bps a side, no
funding):
- **B (breakout, 418 trades):** Sharpe **+0.95**, CAGR +17.8%, total +235%,
  max DD 27.3%, in market 14%.
- **H (regime hold while BTC > 300d mean):** Sharpe **+1.02**, CAGR +59.4%,
  total +3031%, max DD 68.6%, in market 67%.
- **BTC buy&hold (context only, not tested):** Sharpe +0.66, CAGR +23.7%,
  total +381%, max DD 76.6%.
- **Halves (split 2023-04-03):** first half B +1.49 vs H +1.32; second half
  B **+0.32** vs H **+0.65**.
- **Test:** Sharpe(B) > Sharpe(H) in **39.1%** of 30-day block resamples
  (bar ≥98.75% + both halves for breakout; ≤1.25% + both halves for hold).
- Every point of the pre-read prediction held: no difference shown, H higher
  total and deeper DD, B lower exposure, and B's Sharpe decayed sharply in
  the second half. The breakout does not earn its complexity. **Caveat on H:**
  H's +3031% / Sharpe +1.02 was not tested against a random baseline here,
  carries a 68.6% max DD, and is context only — not a real-money green light.
  Registry `breakout-vs-regime-hold` → REJECTED; `OPENBOT_BRIEF.md` updated.

**`/beta` disjoint replication (2026-12-13, whole log) → REPLICATES 11-02;
closed.** 499 of 499 trades over 26 days (~11-17 → 12-13, completely disjoint
from the 11-02 read), Binance 1000 bars, 0 outside history, 4 clipped at ±3R.
Slope b **+0.75** (se 0.05, t +14.53 clustered, nom +13.45, df 25), **R² 0.27**.
**meanR +0.050 = from BTC +0.078 (x̄ +0.103) + rest −0.028; rest net −0.113.**
WITH 240 trades (+0.529) vs AGAINST 259 (−0.394) — **WITH rate 48.1%** (under
half). ETH agrees identically (b +0.75, t +12.83, R² 0.27, from ETH +0.065,
rest −0.015). Every group `padj` ≥ 0.684 (SHORT +0.196 is +0.148 from BTC;
PREDUMP +0.378 is +0.268 from BTC, rest net +0.041; LONG −0.072, rest net
−0.178). Same story as 11-02 (−0.055 gross / −0.142 net): raw gross looks
positive (+0.050R) only because BTC tailwind paid +0.078R on shorts, while the
bot itself picked BTC's side less than half the time; strip BTC out and the
remainder loses ~−0.11R net. Real-money pause stands. One planned disjoint
re-read complete; `/beta` is closed.

**OpenBot challenger built (2026-11-26, "b aja bro, kita lihat seberapa
gacor").** The owner wants a second project in the OpenBot desktop app
(openbot.run: a Mac workspace running Codex/Claude/Gemini/Grok agents) and a
comparison with this repo. Offered A (agents *write* a bot) or B (the agent
*is* the bot and decides trades); they chose **B, on a new Gemini model**.
They were told the record: every LLM layer measured here added nothing; an
LLM's calls cannot be backtested; a Mac app stops when the Mac sleeps; hand-
relayed calls can be cherry-picked; and the agent must not share Wolf's
Telegram token (the 10-29 copy-bot lesson). Built as a **referee only**,
`wolf/openbot.py`:
- calls arrive by `/ob BTC LONG <SL> <TP> [jam] [alasan]` or
  `POST /openbot/signals` (X-API-Key); **Wolf sets the entry** at the live
  15m price on arrival; refusals (coin outside the ten, wrong-side levels,
  stop outside 0.2–15%, 1–72h, one per coin, five open) are counted by
  reason on the card;
- graded every 15 min on 15m bars opening after the entry: SL first on a
  straddling bar, else TP, else the close at the limit; 20bps on its own
  stop; 1% risk on 10,000; own key `openbot_paper`, never the tracker;
- `/openbot` (and `GET /openbot`) prints the ledger and OpenBot / v2 / old
  bot over the same window (level, not paired — context, not a contest);
- **posts nothing to Telegram by default** (`OPENBOT_NOTIFY=false`; owner,
  11-26: "gausah kirim ke telegram, jalan di openbotnya sendiri"). The agent
  calls `POST /openbot/signals` itself and reads `GET /openbot?format=text`;
  `/ob` and `/openbot` stay as a manual fallback. Both endpoints also take
  **`OPENBOT_API_KEY`**, a scoped key that opens nothing else (not the
  ledger, `/scan` or the replays); the agent is given that, never `API_KEY`. `OPENBOT_ENABLED` default
  true; with nothing open a pass makes no request.
Registry `openbot-llm-challenger` (OPEN): read at 100 closed trades; "gacor"
only if net > 0 and day-level t ≥ 2. Whether OpenBot agents can make HTTP
calls is unknown (openbot.run is unreachable from the sandbox), so `/ob` by
hand is the default path.
- **`OPENBOT_BRIEF.md`** (11-26, owner chose "2"): what the agent is
  given instead of the repo — the experiment's rules and referee API, Wolf's
  lessons in short, and the rejected-ideas table, with no strategy code.
  The owner was told a whole-repo handoff would make it "Wolf v2" rather
  than a challenger and would send the project notes to a third-party model.
  **When a registry entry is settled, update the brief's table too.**

**`/holdtest` built (2026-11-25, "gas tes hold").** This is the question the
1d read pointed at: does the breakout add anything over plain holding while
BTC is above its 300-day mean? Built in `wolf/holdtest.py`.
- The two are not in one unit, so both run as **daily spot portfolios** over
  the same days:
  - **B** is `/trendtest 1d`'s own trades, sized at 1% risk, capped at 100%
    of equity, marked open to open.
  - **H** buys the coins equal-weight on the open after BTC closes above its
    mean, lets them drift, and sells everything on the open after it closes
    below.
  - Both pay 10bps a side; no funding.
- Test: Sharpe(B) − Sharpe(H), paired stationary block bootstrap (30-day
  blocks, 2000 draws). This is the fifth look, so the bar is 98.75% and both
  halves must agree. The mirror (≤1.25%, both halves) reads "hold beats the
  breakout".
- CAGR, max DD, exposure and BTC buy-and-hold are printed as context only.
  `run_trend` now also records `exit_bar` (additive).
- Arithmetic is pinned in tests: H equals the coin less one buy cost; B
  equals the product of (1 + 1%·R − two costs) per trade.
- **Calibration caught a fault in the calibration data itself.** On random
  walks with only 4 points per bar, the trailing stop prints about +0.17R a
  trade: the bars are too narrow, so stops are touched too rarely. That
  biased B (mean share 67%, 3/60 false "adds"). With 32 points per bar the
  bias is gone (+0.04R at 1.3 se): mean share 48%, 0 false "adds", 2 false
  "hold wins" in 60.
- The earlier `/trendtest`, `/lowtftest`, `/addtest` calibrations used
  coarse walks, but each compared against a shift baseline run through the
  same simulator, so the bias cancelled there. It does not cancel against a
  portfolio built another way.
- Prediction, written before the read: no difference shown. H will likely
  show the higher total and the deeper drawdown. Registry
  `breakout-vs-regime-hold`. **Read: `/holdtest` after the deploy.**

**`/trendtest 1d` read (2026-11-25, pre-registered) → REJECTED; the
timeframe question is closed.** Ten coins since 2018-09-09, spot, long only
in BTC's UP regime: n=415, win 43%, **gross +0.374R, cost 0.020R, net
+0.354R** (total +146.7R), 1R 10.61%. Halves +0.536 / +0.172, nine of ten
coins positive. **But the same trades on random days earn +0.194R**, and
the rule beats only 90% against a 98.33% bar. The prediction held exactly.
- Read: most of the +0.354R is being long spot crypto while it rose
  2018–2026, not the breakout. The rule adds ~+0.16R over that, which 90%
  cannot tell from luck.
- The second half is a third of the first: the same decay as 4h.
- The owner was told: a big positive net is not an edge when random entries
  with the same exits earn half of it. Do not follow it with real money on
  this read.
- Built the same day as `/holdtest` (see above): the simpler benchmark the card points at. That is,
  hold BTC (or the basket) whenever BTC is above its 300-day mean, sold
  below. It asks whether the breakout adds anything over the regime alone.
  It would be a new pre-registered test, counted as a fifth look.

**`/trendtest 1d` built (2026-11-25, "gas tes 1D … spot only dan harus
bullish").** The owner asked about a higher timeframe and set the terms
themselves: spot, so long only, and only in a rising market. They were told:
- at 1D cost per trade drops to ~0.02R, but trades last weeks;
- on perpetuals, funding would eat ~0.3R a trade (spot removes that);
- the sample is small;
- even a pass cannot be confirmed forward, at ~1 trade a week;
- this is the fourth clock the rule is read on, so the bar rises to 98.33%.
Built in `wolf/lowtftest.py`:
- a `1d` frame (up to 3,000 daily bars);
- the DOWN side of BTC's regime dropped before any signal is read, so no
  short fires;
- 20bps, no funding;
- the card says SPOT LONG-ONLY and needs 98.33%.
Calibration: 0 of 40 correlated null baskets passed, median n 281, no short
ever taken. Prediction, written before the read: gross at or above 4h, but
too few independent trades to clear the bar. Registry
`v2-rule-daily-spot-long`. A pass is recorded only; no paper run is built and
v2 is not changed. After this read, no more timeframes of this rule.

**`/trendtest 15m` read (2026-11-25) → REJECTED; the v3 question is closed.**
Ten coins since 2025-11-25: n=7911, win 28%, **gross +0.039R, cost 0.309R,
net −0.269R**, median 1R 0.77%, both halves negative, every coin negative,
beats 64%. Cost came in worse than predicted (0.31 vs ~0.20R). Across the
three clocks it is one line — gross +0.131 / +0.093 / +0.039 and cost
~0.05 / 0.12 / 0.31 at 4h / 1h / 15m: the momentum fades as the bar
shortens while the price of trading it rises. **No v3.** The owner was told
4h is where this rule has any chance, and that the answer for scalping in
general is the same cost wall. Do not try other timeframes on this data.

**`/trendtest 1h` read (2026-11-25, pre-registered) → 1h REJECTED.** Ten
coins since 2024-02-29: n=5358, win 34%, **gross +0.093R, cost 0.120R, net
−0.028R** (total −148R), median 1R 1.95%; LONG −0.063 / SHORT +0.008;
both halves negative (−0.022 / −0.033). Beats 92% of the same trades on
random days (median −0.089). The prediction held: cost landed at 0.12R
(predicted ~0.10) and gross shrank rather than grew. The useful part: gross
stays positive and the timing beats random by ~0.06R, so the breakout still
carries momentum on 1h — it is just smaller than what 1h stops pay to trade.
The owner was told this is the cost lesson in one line, and that no v3 is
built on 1h.

**`/trendtest 1h` and `/trendtest 15m` built (2026-11-25, "bikin dulu tes
tf rendah buat v3").** Two questions came first:
- The owner asked to promote v2 by lowering its bar to the 95% it reached.
  They were told no, because moving the line after the read changes the
  verdict and not the evidence; with ~10 offline tests run, a 95% bar would
  give roughly a 40% chance of one false pass (about 22% at 97.5%); and A's
  2024+ half is only +0.026R. Options given: keep real money paused and let
  the paper run speak (recommended), or follow v2 by hand at 0.25% risk as
  the owner's own choice and not as a pass ("gas B" builds those rules, not
  yet taken).
- They then asked about v2 on a low timeframe "for scalping". They were told
  cost in R grows as the stop shrinks (≈0.05R at 4h → ~0.10R at 1h → ~0.20R
  at 15m → ~0.35R at 5m), and that this project's low-timeframe record shows
  no gross edge that could pay it. They agreed to an offline test before any
  v3 paper run.
What was built:
- `wolf/lowtftest.py` calls `trendtest`'s own `btc_regime`, `run_trend` and
  `simulate_trail` unchanged, with the same bar counts on the shorter clock
  (300-bar regime, 20-bar breakout, 2×/3×ATR, 90-bar cap).
- History: 1h ~2.7 years, 15m ~1 year.
- Baseline: the same trades shifted by whole random days, 200 draws.
- Pass rule: 97.5%, n ≥ 100, net > 0, and both halves (split at the median
  trade date) positive. The card prints gross, cost and net side by side,
  and A's 4h line for comparison.
- Calibration: 0 of 30 correlated null baskets passed on each timeframe. A
  full-size 15m run takes about 6 s on synthetic data.
- Plain `/trendtest` is unchanged. Registry: `v2-rule-on-lower-timeframes`
  (OPEN), with the prediction written before any read: 15m fails, 1h most
  likely fails.
- A pass earns a separate v3 paper ledger outside the High-Conviction topic;
  v2 is never changed. **Read: `/trendtest 1h` and `/trendtest 15m` after the
  deploy.**

**`/montecarlo MOMENTUM` (2026-11-25) — a second, near-disjoint read gives
the same number.** Pool 10-29 → 11-24 (the capped log; the 10-23 read
pooled 09-29 → 10-22): 125 trades over 27 days, **−0.016 gross / −0.098
net**, against −0.025 / −0.098 last time. 30-day median −13.7% (gross
−3.4%), 87% of paths lose, max DD p95 32.6%, p95 losing streak 11; lived
path −12.2% net, DD 17.9%. Weeks W44 −0.179, W45 −0.083, W46 +0.117,
W47 −0.288, W48 +0.710 gross (n=10, a part week; do not read it). Two
month-long pools agreeing is still not a test (no FDR, overlap not
discounted), but it is the number the real-money advice hangs on, and it
has not moved: **the pause stands.** Next look at `/diag 720` ~12-20.

**`/sweeptest` read (2026-11-25, pre-registered) → REJECTED.** Ten coins,
1h since 2024-02-29: n=2613, win 29%, **gross −0.009R, net −0.314R**
(total −821.5R), median 1R 0.82%, median target 2.56R; LONG −0.342 /
SHORT −0.298, both halves negative, every coin negative. Beats 27% of the
same trades on random days (needs 97.5%). Gross is zero and the real
figures land almost exactly on the null calibration (win ~30%, target
~2.6R, 1R ~0.9%): the trend filter plus the H1 sweep times nothing, and
cost at H1 stop widths (~0.3R a trade) is the whole loss. The owner was
told the screenshot's plan looks good because 1:5 geometry always does at
a ~30% win rate, and that the next AI-sidebar plan should get the same
answer without a new test. **Do not retune pivot width, stop buffer, EMAs
or the 1R floor on this data.**

**v2 has emitted nothing since it started (11-22 → 11-25), so each pass now
records a pulse (2026-11-25, "gaada sinyal v2 dari hari minggu").** At
~1.3 trades a day a Poisson count makes three empty days ~1–2% likely, but
breakouts cluster in trends, so empty stretches are far commoner than that;
the count alone cannot say. What it cannot do either is tell a quiet market
from the TRAP-shaped fault: a job that never runs, or bars that never
arrive, look identical from the chat. Code read: Candle times are ms
(`from_binance` keeps the open time), the scheduler job and the app wiring
are present, and the forming-bar check needs Binance's data host, which
returns it. Nothing wrong was found, and the sandbox cannot reach an
exchange to replay the four days. So `V2Engine.run` now writes
`last_pass` (time, coins fetched / missing, BTC close vs SMA(300) and the
side it allows, and each coin's % still to go to its own 20-bar level, held
coins marked) — also when the pass is skipped for want of BTC bars. `/v2`
prints it as `mesin` lines and the dashboard's v2 tab as "Status mesin",
flagging a pass older than an hour. Measurement only; `_enter` reads none
of it. **Read 2026-11-25 05:30 UTC (`@ 33b08b4`, PR #45) → the market,
not a fault.** Pass 0.0h old, data 10/10, BTC 59,421.85 against its
300-bar mean 75,853.52 (−21.7%), so shorts only; the five nearest coins
still needed a further 0.86–1.23% fall to close below their 20-bar lows
(AVAX, ETH, BTC, SOL, BNB). v2 is running; it is waiting for a breakdown
after a fall that has already happened. Read the pulse again only if a
later `/v2` shows a stale pass or a `GAGAL` list.

**Vela charts on the v2 tab (2026-11-25, "copy repo LuxAlgo/Vela, terapkan,
paper test di v2").** Vela (`@luxalgo/vela`, Apache-2.0 + a NOTICE that
requires a visible attribution wherever a chart renders) is a TradingView-
style chart library: a WebGL renderer plus ~100 built-in display indicators.
It has no strategy engine of its own; Pine scripts need the separate
`@luxalgo/vela-pinets` addon, which is **AGPL** and was deliberately not
installed. What the owner was told:
- Vela is a way to *look at* indicators, not a source of signals, so there
  is nothing in it to paper-test as such.
- v2's rules are locked for its forward run; adding a Vela indicator to v2's
  entries would be a strategy change and would void the run's 300-trade
  read. A Vela indicator idea goes through an offline `/xxtest` first, like
  every other rule here.
What was built (display only, nothing the bot decides changed):
- `dashboard/app/v2/VelaChart.js`: v2's own rule drawn with Vela's native
  indicators — BTC 4h + SMA(`regime_bars`=300) for the regime, and per open
  position Donchian(`breakout_bars`) + ATR(14, SMA smoothing, matching
  `bbtest._atr_series`), with hlines for entry / current stop / initial stop
  / breakout level and timeline marks on the signal and entry bars. Lengths
  come from the bot's `/v2` `rules`; `wolf/v2.py` now also returns
  `regime_bars`. Vela's donchian band includes the current bar while
  `breakout_side` uses the 20 bars before it, so the caption says "the
  previous candle's band".
- Pinned `@luxalgo/vela@0.10.6` (released 11-11; the package is three weeks
  old and ships several versions a day). The built-in Vela logomark stays
  on and a caption links velacharts.dev — **do not remove both**.
- Checked with `next build` and a Playwright screenshot against a mock `/v2`
  with intercepted synthetic klines (the sandbox cannot reach Binance).
  hline labels were dropped because they pile on the price axis; colours are
  named in the caption instead. `/signals` still uses Lightweight Charts.

**`/sweeptest` built (2026-11-22, "Gue mau lu cek strateginya").** The
owner sent a screenshot from someone else's Threads post. It shows an MT5
terminal with an Opus sidebar planning a BTC short ("Plan #45": sweep of the
H1 high, sell 60,900–61,080, SL 62,050, TP 55,250, about 1:5). What the
owner was told:
- The plan is sound in structure.
- One chart proves nothing, and an LLM's plans cannot be backtested as
  plans. The owner first thought of analysing its #1–#44 history; it is not
  theirs.
- `/sweeptest` (`wolf/sweeptest.py`) tests the mechanical core instead, on
  ~2.7 years of 1h bars for the ten coins:
  - trade only with the D1 (EMA50 and EMA200) and H4 (EMA50) trend;
  - enter on an H1 sweep of the last counter-swing that closes back;
  - stop at the sweep ±0.25 ATR, target the last opposite swing (≥1R),
    5-day cap;
  - compared with the same trades shifted to random days.
- Calibrated: 0 of 30 correlated null baskets cleared 97.5%. Expect cost to
  bite: 1R is ~0.9% at H1, so cost is ~0.2R a trade.
- Registry: `trend-pullback-sweep`. **Read: plain `/sweeptest` after the
  deploy.**

**`/zonetest` read (2026-11-22, `@ de82f72`) → REJECTED.** Coverage
of the naive zone over 21,190 coin-days: high 55%, low 53%, both 31%.
Within ±0.10/0.25/0.50 ADR of the centre: 23/55/83% (high). That is above
the random-walk 42–46%, because daily ranges cluster, and far below the
video's ~88%, which needs a real forecast or look-ahead. **The fade won
66% of trades and lost −0.078R net.** Gross was −0.004R, both halves were
negative, and it beat zones on random days 89% of the time against a
97.5% bar. The owner was told this is the clearest case yet of a high
win rate on a losing trade. The same paste's 24h card confirmed the deploy
`@ de82f72`: n=23 eff=10, +0.150 gross / +0.047 net, nothing separated.

**`/zonetest` built (2026-11-22, "Gas tes zona").** The owner sent a
TikTok (@chebito87) selling an indicator that "predicts the daily high and
low", with a "90% winrate over 4 years". What the owner was told:
- The 90% is **coverage** (the day's extreme fell inside the zone), not a
  trade win rate.
- Its claim of ~88% of days within ±0.25 ADR of a pre-session forecast is
  implausible without look-ahead or repainting. The zones visibly step at
  day boundaries.
- The trade examples are picked.

The formula is unpublished, so `/zonetest` (`wolf/zonetest.py`) tests a
naive stand-in. The zone sits at the open plus the 60-day median
(high−open)/ADR20, with a half-width of 0.25 ADR. The card prints:
- **coverage**, plus the share of days within ±0.10/0.25/0.50 ADR, as a
  yardstick for the video's numbers;
- **the zone fade**: entry at the near edge, stop at the far edge, target
  the open, out at day end.

The fade is graded on 4h bars with the coarse order charged against it, and
it is compared with zones placed on random days of the same coin. On
correlated null baskets, naive coverage within ±0.25 ADR was 42–46%. The
fade won 58% of trades at about −0.21R net, and 0 of 20 null runs cleared
the 97.5% bar. Registry: `daily-zone-fade`. **Read: plain `/zonetest`
after the deploy.**

**`/addtest` read (2026-11-22, `@ 57fb3d1`) → REJECTED as registered.**
2842 paired trades; ADD fired on 53%. Plain: win 36%, +0.079R, worst 1%
−1.12R. ADD: win 38%, **+0.092R**, worst 1% **−1.67R**. Gap +0.013R, t
+1.82 against a bar of t ≥ 2. The added lot alone won 69% at +0.025R. All
three predictions held: win rate up, mean not significantly up, tail deeper
by half. Held but not acted on: against the null calibration (lot about
−0.10R) the real lot ran about +0.1R better, which hints at short-horizon
mean reversion inside breakout trades. That is post hoc and under the bar,
and +0.013R a trade is not worth 50% more tail. The owner was told:
averaging down did what it always does here — a prettier win rate and a
worse worst day — and the Copilot machinery is not adopted.
- Same paste: the 24h card at `@ 57fb3d1` confirms the deploy (n=22 eff=9,
  +0.203 gross / +0.106 net, all `padj` 1.000, `liq:` inverted again on
  n=4/5). `/v2` printed its empty card: started 04:39 UTC, 0 trades,
  balance 10,000.

**The Copilot "math atlas" (2026-11-22, "Pelajari soal ini, dan
terapkan").** The owner sent nine slides and a snapshot of another live
futures bot: $14 equity, +61% in 3 days, 70% win rate at a payoff of ~1.
What the owner was told:
- The snapshot proves nothing. It is 3 days, about $5 of profit, and the
  episodes overlap. Averaging-down systems look smooth until the one event
  that takes everything.
- **ADD + half-gap recovery** (slide 05) is where the win rate comes from.
  It reshapes outcomes and does not create an edge.
- **Kelly on a 4h window** (slide 04) sizes from noise.
- **The "entry lottery" with trauma/preference memory** (slide 06) is the
  same kind of thing as our old learning layer, which fitted noise.
- Slides 07–08 are live-execution plumbing and do not apply to a paper bot.
- **The 7% halt** (slide 09) is good practice for real money, except that its
  restart can lower the reference after a loss.
- **The universe screen** (slide 02: liquidity plus ρ1 > 0 and VR > 1, a
  "moves continue" test) is the one idea that fits what this project found.
- Accepted ("1 + 2") and built, both measurement only:
  - **`/addtest`** (`wolf/addtest.py`): paired, on `/trendtest` A's own
    entries. The first unit is the plain trade unchanged. One lot is added
    at 0.5R adverse and closed on its own at the half-gap target, which is
    the atlas's per-lot recovery. A first version closed both units and was
    corrected before any read. On correlated null baskets the gap is −0.03
    to −0.06R (t −3 to −6), win rate +1–2 points, worst 1% −1.05R → −1.60R:
    on no-edge data averaging down shows as a cost. Registry
    `average-down-half-gap`. **Read: plain `/addtest` after the deploy.**
  - **v2 persistence label** (`v2.persistence`): ρ1 and VR(q=6) over the
    last 180 4h returns, recorded on every v2 entry as PERSIST / NOT. It
    never filters. It shows on the entry message, `/v2` and the dashboard
    (pill and label column). Registry `v2-persistence-label`, read once at
    300 v2 trades; expect it to be underpowered.
- The owner was told not to copy Copilot with real money until it has
  months of record, including a sharp down market.

**v2 built (2026-11-22, "gas paper A") — A runs forward on paper.**
`wolf/v2.py` runs `/trendtest` candidate A unchanged on bars that did not
exist when it was read. It calls `trendtest`'s own `btc_regime`,
`breakout_side` and `walk_trail` (the stepper was factored out of
`simulate_trail` for this), so forward and backtest cannot drift. Details:
- Own ledger in store key `v2_paper`: start **10,000** (the owner asked for
  10,000 over 1,000 before any trade; nothing reads the nominal, every
  measurement is in R), 1% risk, 20bps charged on each trade's own stop.
- Scheduler job `v2` runs every 15 min (`V2_INTERVAL_MIN`). It fetches
  500 4h bars per coin from Binance's data host, falling back to the bot
  client, including the forming bar, whose open is the fill.
- Only the newest closed bar is read for entries, so a signal missed during
  downtime is skipped, never filled late.
- Entries and exits post to the **High-Conviction topic**
  (`route_conviction`), labelled "paper · belum lolos tes".
- While `V2_ENABLED` (default **true**) is on, the AI conviction ranker is
  not built, and `TelegramNotifier.divert_high_conviction=False` keeps TRAP
  off the room. **`conv:` therefore stops gaining rows from the deploy:**
  that is the end of the room, not data.
- `/v2` prints balance, closed trades by side, open positions and
  kill-rule progress.
- **Kill rule** (registry `trend-breakout-forward-paper`): at 300 closed
  trades, a net mean below 0 stops new entries for good. There is **no
  promotion rule**: about 1.3 trades a day cannot confirm +0.08R. Do not
  change the rule while it runs.
- **Vercel "Strategi v2" tab** (`dashboard/app/v2/page.js`) reads
  `GET /v2` (`V2Engine.summary`). It shows the "belum lolos tes" note,
  tiles (balance, net R/trade, win rate, trades n/300), a net and gross
  equity curve, the locked rules, open positions with a 4h chart (entry,
  current trailing stop, signal and entry markers), and recent closed
  trades. Checked with `next build` and a screenshot against a mock API.
- Not built: a `/diag v2` card. The old bot keeps running as the control.

**`/trendtest` read (2026-11-22, `@ f2d94b6`, pre-registered) → both
REJECTED.**
- **A (trend breakout):** n=2842, gross +0.131, **net +0.080**, LONG
  +0.071 / SHORT +0.092, before 2024 +0.135 / 2024+ +0.026, 8 of 10 coins
  positive. Beats **95%** of the shifted null against a 97.5% bar →
  rejected. It is the most consistent offline result the project has
  produced, but the 2024+ half is thin and it shares data and idea with
  the TK pass, so the two are not independent. **Do not retune it on this
  data.**
- **B (relative momentum):** +0.140%/wk, max DD 53%, before 2024 +0.683 /
  2024+ −0.435 %/wk, beats 85% → rejected outright.
- Consequence: **no replacement strategy is built**, the old bot keeps
  running unchanged, and the High-Conviction room stays as it is. Offered
  to the owner and not built: A forward in paper, unchanged, labelled
  "did not pass", with a pre-registered kill rule. It can only catch a
  break (about 1.3 trades a day), not confirm the edge. The manual journal
  was also offered again.

**The owner chose to replace the strategy (2026-11-21/22).** After the
COMBO read the owner asked whether anything worked, was told nothing has a
demonstrated edge (flat gross, about −0.1R net), and asked to rebuild from
scratch. Agreed, with one distinction kept: **the strategy goes, the
measurement stays** (diag, archive, honest baselines, pre-registration).
The owner's own wish list (BTC correlation, "anomaly" coins, candle
patterns, FvG, breakout vs fakeout, EMA, volume profile, many engines
validating each other) was answered with the old bot's record: it already
stacks six detectors and AI, whale, on-chain and learning layers, and none
of the layers added anything measurable. The redesign is layered instead
(market regime → coin selection → entry → exit). It starts with the
plainest version, and **each extra component must win its own paired test
before it stays.** Shorts are allowed. The owner's worry about shorting a
top that keeps rising is handled by allowing shorts only in a BTC down
regime, and only on a breakdown.
- **`/trendtest` built (2026-11-22)** — offline, the `/ichitest` pattern.
  - (A) BTC-regime 20-bar breakout, both directions, 2×ATR stop, 3×ATR
    trail, 90-bar cap.
  - (B) Weekly relative momentum, long top 3 / short bottom 3 by 28-day
    return, which is the "anomaly coins" idea in testable form.
  - TK-cross SHORT stays a comparator, not a candidate: the owner rightly
    objected to a short-only strategy.
  - Calibrated on correlated null baskets (A 1/60, B 3/60 over the 97.5%
    bar). Criteria are in the registry (`trend-and-relative-momentum`).
  - **Read: plain `/trendtest` after the deploy.**
- **Old bot:** the owner said "dimatiin kali ya". They were advised to keep
  it running until a candidate passes and its forward paper run is built,
  because it costs nothing, keeps the COMBO read (~12-20) alive, and gives
  the new era a control. Turning it off is the owner's Railway action;
  nothing in code changes it.
- **Where v2 will appear (owner's choice, 11-22; build only if a candidate
  passes):** the same Telegram chat, in the **High-Conviction topic**
  (`high_conviction_thread_id`). It replaces the AI conviction ranking
  (`wolf/reports/conviction.py`), which has measured no edge and is an LLM
  sitting near the signal path. When v2 goes live:
  - the ranker is switched off, and `conv:` stops gaining rows (read that as
    the end of the room, not as data);
  - TRAP/SCALP "premium" signals (`HIGH_CONVICTION_TYPES` via
    `TelegramNotifier._route_signal`) go back to their normal topics, so the
    room carries v2 only;
  - v2 gets its own paper ledger key, `/v2` and `/diag v2`, a v2-vs-old card
    over the same window, and a "Strategi v2" tab on the Vercel dashboard.
  The old bot keeps running as the control.
- "Good entries to carry over": none of the old entries showed an edge.
  What carries over is the liquidity lesson, the cost lesson and the
  instruments, not any detector.

**COMBO read (2026-11-20 17:48, `/diag 720`, window ~10-21 → 11-20, `@
992d259`) → INCONCLUSIVE, keeps running.** 553 traded, `eff=94`: overall
−0.019 gross / −0.107 net assumed. The archive held every COMBO-eligible row
(`history 595 rows from 10-20`). COMBO n=100 +0.063 gross / **+0.003 net**;
OTHER n=395 −0.059 / −0.126; gap +0.123R, **`padj` 1.000**. Success needed
`padj` < 0.05 and net > 0, rejection needed gap ≤ 0, so neither is met.
Taken ~6h before the nominal 11-21; one day cannot move `padj` from 1.000
to under 0.05, so the outcome cannot depend on it. **COMBO does no better
than its liquid-book part alone:** `liq:TIGHT` printed +0.106 gross / +0.049
net, whale WITH +0.045 and PRIMARY −0.015. That is the "one effect counted
three times" worry, visible on the same card. Next read: `/diag 720` on a
disjoint window, from about 12-20. Rule and date untouched.
- **`conv:UNRANKED` printed `padj 0.046*`**, the first starred row on any
  card. It is the known artifact: its members are signals that resolved
  before the hourly ranking first looked at them, mostly fast stops, so the
  label is chosen by the outcome and will always "survive" a test of whether
  it lost. **Fixed as a measurement fault:** it is still printed, with
  "outcome-defined, not tested", but it is kept out of the BH-FDR family
  (`diagnose.OUTCOME_DEFINED_CONV`). The owner was told not to read it as a
  finding.
- Strategies, all `padj` 1.000: PREDUMP n=64 **+0.402** (net +0.337),
  TRAP −0.046, SCALP −0.055, MOMENTUM n=143 −0.079, PREPUMP −0.153,
  SWING −0.326. `liq:` monotone again (TIGHT +0.106 / MID −0.075 / WIDE
  −0.104); this overlaps the 11-18 read, so it is not a new replication.
- **Seven rows carry no AI verdict, no spread and no score composition**
  (`ai:NO_AI`, `liq:NO_SPREAD` and `evidence:UNRECORDED`, each n=7 at an
  identical +0.719). They are the same seven trades. They were absent from
  the 11-18 card, so they come from either the extra 10-21 → 10-24 edge of
  this window or the last two days. The archive round-trip keeps all three
  fields (checked). The likely sources are the two record paths that never
  set them: the news scanner (`scheduler._post_news`) and the manual
  `POST /signals` API. Not confirmed. Too few to matter; look at them if the
  count grows.
- `TELEGRAM_TOKEN_SHARED(x131)` is still the stale 10-30 record, and stays
  inside 720h windows until ~11-29.

**Third `/diag 600` (2026-11-18 21:06, window ~10-24 → 11-18, `@ 992d259`)
— the clean `liq:` replication.** Disjoint from the first read (09-29 →
10-23). 456 traded, `eff=80` (largest yet), `mean_open` 5.64: **−0.033
gross / −0.121 net assumed** (measured fee+spread 0.066R → about −0.099).
Same shape again. **The archive is live:** `history 560 resolved rows on
record from 2026-10-20 (archive + capped log of 500)`.
- **`liq:` replicated in direction:** TIGHT +0.065 / +0.008 net, MID −0.070
  / −0.135, WIDE −0.092 / −0.171 — WIDE below TIGHT as predicted, monotone
  for the third window running, gap +0.157R (first read +0.202). Still
  `padj` 1.000 and each read is ~0.5 se, so a consistent shape, not a
  finding. Dropping WIDE would leave about −0.074 net: it trims the loss and
  the bot still loses; TIGHT alone is ~breakeven. Registry note's next step
  (a pre-registered spread-gate `/whatif`) **offered, not built**.
- Strategies, all `padj` 1.000: PREDUMP +0.195 (was +0.436 on 11-10),
  TRAP −0.026, SCALP −0.044, MOMENTUM n=123 **−0.083** (still the worst
  large row — pause stands), SWING −0.185, PREPUMP −0.241.
- **COMBO shown, not read** (rule: `/diag 720` ~11-21): 93 vs 360, gap
  +0.139, COMBO net +0.009, padj 1.000.
- `whale:` WITH −0.007 vs AGAINST −0.097 — the gap shrank from ~+0.29 to
  +0.09. `learn:PENALTY` (+0.061) above BOOST (−0.088) again. `ai:` still
  adds nothing (CONFIRM +0.014, NEUTRAL −0.051). `conv:UNRANKED` −0.749 is
  the known artifact. `sess:` gap −0.003 (already rejected). 225 chase drops
  — settled. `TELEGRAM_TOKEN_SHARED(x131)` is the stale 10-30 record still
  inside the window; it ages out after ~11-24.

**`/ichitest` decided (2026-11-16, shift baseline, pre-registered).** TK
cross SHORT n=1729 **net +0.072**, before 2024 +0.025 / 2024+ +0.121,
**beats 99%** of the shifted null (p98.75 +0.070) → **passes** — the first
external rule to clear any offline bar here. TK LONG +0.039, beats 98% but
2024+ −0.015 → fails. Cloud breakout fails both sides (76% / 59%). The
correction doubled the null's width and the short still cleared it. Hold it
at arm's length: just over the line, thin early half, ~1-in-10 chance that
one of the seven offline side-tests run so far passes by luck, funding not
modelled. Its best argument is that both TK sides beat ~98–99%, the shape
of time-series momentum. **The owner was told: not a signal, no real money,
nothing on the live path (rule 1).** Offered, not built: a forward shadow
ledger (TK shorts on the ten coins at each 4h close, separate key, no
Telegram signal) — honest arithmetic says ~0.8 trades/day can only catch a
rule that breaks out of sample, not confirm +0.07R (that needs ~1,000 trades).

**`/ichitest` first read (2026-11-15) — a pass withdrawn before acting on
it; re-read due.** Ten coins, 4h, since 2020-11. TK cross LONG net +0.038
(beats 99%, but the 2024+ half was −0.014 → fail); **TK cross SHORT net
+0.069, both halves positive, beats 100% → passed as registered**; cloud
breakout fails both sides (beats 79% / 57%). Before telling the owner it
passed, the baseline was found to ignore that the coins move together (see
the lesson), which inflates "beats". The decisive baseline is now
`shift_baseline` (whole trade set moved by one random number of days),
calibrated on correlated null baskets. The rule for the re-read was written
into the registry before it: same criteria, shift baseline decides, and the
first pass does not count. Worth holding: both TK sides earned about
+0.1R gross over the baseline, which is what crypto time-series momentum
would look like — and also what a clustered null can print. **Read: plain
`/ichitest` after the deploy.**

**Outcome archive (2026-11-13, "gas arsip").** The owner asked whether the
bot is "learning and collecting data" so the best rule can be picked later.
They were told picking the best of many after the fact is the max-under-null
trap, that the process is pre-register → test → replicate, and that the
data was not actually accumulating: the outcome log is capped
(`max_outcomes`; the live deployment holds ~500 rows, ~25 days) and drops
its oldest rows, so **any window longer than the log silently read only the
survivors** — the 11-21 `/diag 720` COMBO read would have lost its first
days (rule date 10-24). Fixed as a measurement fault: every resolved
outcome is also appended to `signal_outcomes_archive.jsonl` on the same
volume (append-only, one JSON per line, never trimmed; a failed archive
write never blocks the ledger), seeded once from whatever the log still
holds. `Tracker.history()` merges archive + log (log wins on a shared id;
id-less archive rows are dropped rather than risked twice). **Only `/diag`
reads the history**; `/beta`, `/montecarlo`, `/mae`, the journal and the
whatif replays still read the capped log, so their "whole log" readings
stay comparable with earlier ones. The card prints a `history` line with
the row count, earliest date and log size. Rows trimmed before the deploy
are gone for good. **Merged 2026-11-15 (PR #39), ahead of ~11-18** when the
10-24 rows start to leave the log; the first card after the deploy should
print the `history` line.

**Second `/diag 600` (2026-11-10 13:28, window 10-16 → 11-10, `@ 1230684`).**
447 traded, `eff=69`, `mean_open` 6.44: **+0.013 gross / −0.074 net**
(measured fee+spread 0.064R → about −0.051). Same shape as every pool:
flat gross, negative net. Strategies, all `padj` 1.000: PREDUMP n=50
**+0.436** (net +0.370; was +0.071 on the first `/diag 600`), TRAP +0.113,
SCALP −0.011, SWING −0.219, PREPUMP −0.294, **MOMENTUM n=118 −0.152** (net
−0.233) — the one strategy the old real-money advice leaned on is now the
worst large row, so the pause stands. Ladder needs WR 50.5%. Results:
- **`sess:` → REJECTED** (pre-registered rule: read 1 gap ≤ 0).
  `LDN+NY-ASIA+LATE` −0.018R, padj 1.000; ASIA +0.104, LONDON +0.089,
  NEWYORK +0.014, LATE −0.076. The session part of the SMC method does not
  improve the bot's sweeps. Do not read ASIA's top row as a lead.
- **`liq:` shape holds, but this is not the clean replication** — the
  window overlaps the first read by ~7 days. TIGHT +0.103 / +0.046 net,
  MID +0.004 / −0.059, WIDE −0.121 / −0.196; monotone again, TIGHT
  net-positive this time. **Clean disjoint read: `/diag 600` from ~11-18.**
- **COMBO shown, not read** (rule: 11-21): 59 vs 237, gap +0.146,
  padj 1.000.
- `whale:` WITH +0.189 vs AGAINST −0.067 again (first read +0.185 /
  −0.111); `wxs` WITH positive for SCALP, TRAP, PREDUMP. Pattern only.
- `conv:UNRANKED` −0.739 (padj 0.320, lowest) is the known first-look
  artifact. `TELEGRAM_TOKEN_SHARED(x131)` is the 10-30 record still inside
  a 600h window (last 409 at 10-30 23:18); the copy has not polled since.
- 261 chase drops (SCALP 131) over 447 traded — settled, not re-argued.

**`sess:` split built (2026-11-08, "gas tambahin label sesi").** The owner
sent a manual SMC trader's 5m charts and journal (session AMD boxes, sweep →
CHoCH/MSS → OB/IDM retest entry, fixed 2R, 5–10x at ~$10 risk; 5 of 5 wins,
all on 11-07). Told: 5 trades on one day is ~1–2 observations; their own
journal shows cost eating up to 0.36R on a 0.31% stop (ETHFI 1.64R booked
against 2R planned); session labels may be drawn after the fact. Asked
whether the bot already does it: **partly** — TRAP and SCALP are the same
sweep-and-reclaim on 15m, but take it at any hour, without a retest, with a
ladder instead of a single 2R. The session part is testable on existing
data, so `/diag` now splits TRAP+SCALP by the UTC hour of creation (ASIA
00–07, LONDON 07–13, NEWYORK 13–21, LATE 21–24, fixed before any read) and
prints one named contrast, `sess:LDN+NY-ASIA+LATE`, in the FDR family; each
session row carries its measured fee+spread. Registry
`sweep-session-context` (OPEN) holds the criteria: read 1 is `/diag 600`
on the whole capped log now, read 2 on a disjoint log ~4 weeks later, both
needed. **Nothing filters on a session.** Offered for the trader's journal:
planned-vs-booked R, a session column, skipped setups, and analysing its
CSV once it holds 50+ trades.

**Real-bot card 11-08 02:55 (24h, `@ e899519`).** n=8 `eff=4`, +0.338
gross / +0.271 net, ci95 [−0.687, +1.363]; MOMENTUM 4/5 (+0.680). No
`TELEGRAM_TOKEN_SHARED` flag on a current build, so the copy has likely
stopped. `combo:COMBO-OTHER` printed +1.816R at t +4.27 on **two** COMBO
trades — the same two rows as `whale:WITH` and `liq:TIGHT` (identical
+1.700), one event through three labels, `padj` 1.000; the owner was told it
is read on 11-21 and not before. 9 chase drops (MOMENTUM 7) outnumbered the
8 traded — noted, settled, not re-argued. 5 of 8 traded rows `whale:NO_DATA`.
Cards 10-31 → 11-07 not sent; `/diag 720` on 11-21 covers them.

**First `/mae` (2026-11-07, whole log) — descriptive, nothing to act on.**
136 resolved trades with a recorded path (361 earlier rows left out by
name). Medians: MFE 0.96R, MAE 0.74R. Winners (72) dipped a median 0.28R;
only 7 went ≥0.8R against before winning. **Losers (64): 23 (36%) were
≥0.5R green before stopping out**, median MFE 0.29R. By strategy MFE:
SCALP 1.31, PREDUMP 1.11, TRAP 0.99, **MOMENTUM 0.66** (consistent with
late breakout entries; pattern only), SWING 0.48 and PREPUMP 0.58 on n=5.
The owner was told the obvious move (breakeven at +0.5R) also closes
winners that dip, that exit geometry and stop rules are settled as not a
lever, and that this card checks a stop/target argument rather than
starting one. Note for anyone tempted: the settled stop-rule replays did not
cut at the timeout (Broken #3), so a re-test would have to fix that first
and be pre-registered — it is not queued.

**`/ewtest` read (2026-11-06, ten coins, pre-registered) → REJECTED both
sides.** LONG n=543 net −0.037 (random same geometry +0.024), beats 24%;
SHORT n=490 net −0.115 (random −0.066), beats 28%. The wave-2 entry times
the market no better than random with identical stop, target and cap —
slightly worse. LINK +0.295 and LTC +0.217 are the best of ten under a
null, not a lead; years swing 2023 +41.9R / 2024 −56.6R. The rejection
covers this rigid rule set only; the owner was told the wave-2 setup alone
is not an entry signal and EW is context at most. **Do not re-open by
retuning zone, target or timeframe on this data.**

**`/ewtest BTC` (2026-11-06) — one coin, not the read.** LONG n=49 net
+0.127, beats 73% of same-geometry random entries; SHORT n=44 net −0.459,
beats 22%. Both under the 100-trade minimum → INCONCLUSIVE. Win rates of
16–20% are what a 1.618×W1 target implies, so years swing ±15R and the
random p97.5 sits far above the median. **The pre-registered read is the
plain `/ewtest` (ten coins); still due.**

**Notifications stop giving advice (10-31, "gas rapihin semua notif").**
The owner asked why the Telegram balance (2,006.26) differed from the
dashboard (1,755.38). One is gross and the other net, and the trade report
only ever printed the gross one. The same report ended with "PREDUMP: 64% win
over 63 — edge holding — keep taking these", which is gross, untested for
chance, and contradicts the real-money advice. Changed, wording only:
- the trade report leads with the net balance and puts gross beside it;
- `Tracker._lesson` states the record with "before costs, not tested for
  luck — see /diag" and gives no verdict;
- the stats card's expectancy says "before costs", and its veto and
  risk-gate lines lose their "consider veto mode" and "enable *_HARD_BLOCK"
  hints, which asked for strategy changes on daily win-rate gaps;
- `/analyze`'s memory line says "before costs".
No signal, gate or grade changed.

**Real-bot card 10-30 22:21** (on demand; window 10-29 22:21 → 10-30 22:21;
10-28 07:30 → 10-29 22:21 is missing): n=30, +0.173 gross / +0.071 net.
COMBO 5 of 5 (+0.740) is the first COMBO block of any size: five trades,
`padj` 1.000, read on 11-21 and not before. **Real-bot pool, four cards
10-26 → 10-30:** 78 trades, **+0.025R gross, −0.073R net**. The same shape:
flat gross, negative net.

**Real-bot cards 10-26 → 10-28** (06:55, 07:30, 07:30; contiguous and
disjoint; 10-29 not yet sent): 48 trades, **−0.068R gross, −0.163R net**.
The same shape as before, flat gross and negative net. The copy's four
cards (142 trades, +0.133 gross / −0.043 net) are excluded.

**Open, offered, not built:** (a) **stop width has no ceiling outside
TRAP.** `IRYSUSDT` SWING 4h printed **1R = 65.74%** (entry 0.0467, SL
0.0160). Read from the code, not yet checked against candles: SWING's stop
is `min(last.low − 0.3·ATR, entry − 0.8·ATR)`, so a coin in a violent move
inflates ATR and the stop with it. TRAP alone carries `max_risk_pct = 6.0`;
SWING, MOMENTUM and PREPUMP have none (hence PREPUMP's 29%). R-normalised
cards are not distorted by it, but such signals are untradeable by hand.
Offered: a `/diag` count of signals with 1R > 10% and their outcome
(measurement) before any ceiling (strategy change). (b) `NEARUSDT` held
twice in one direction (MOMENTUM 1h + SWING 4h) — the contest is per symbol
per scan, not per open book.

**`/bbtest` (2026-10-25)** — the owner sent a video claiming a refined
Bollinger dip rule turned −7.8R into +52R on BTC 4h over six years. Built as
an offline backtest only (registry `bollinger-dip-rule-from-video`, OPEN,
success criteria written before the read). It runs on Railway because this
sandbox cannot reach any exchange; it pages Binance's public data host for
~6 years of 4h bars and falls back to the bot's last 1000 bars with a
warning on the card. The point of the card is the **shape-matched random
baseline**: BTC's tenfold rise flatters any long rule. The first baseline
drew from every bar and was itself biased (tiny stops → huge R; the rule
"beat" 96% on a random walk); then a synthetic walk built from single jumps
biased stops the other way. Both are now tested against continuous-path
random walks, where the rule lands mid-distribution as it must. **Read
2026-10-26 → REJECTED:** 1,220 trades on 10 majors since 2020-10, +0.030R
net, but the matched random baseline earned +0.148R (p95 +0.292) — the rule
beats only 6% of random long-green-candle entries. 2020–21 alone made
+83R; 2022–26 lost −47R. The video's +52R is the bull market plus fitting to
BTC. The baseline's own +0.148R was noticed and deliberately not chased.

**Next read:** COMBO again with `/diag 720` from about 12-20 (disjoint
window); `/beta` re-read on a disjoint log (~12-01); meanwhile
`/montecarlo MOMENTUM` read 11-25 (−0.098 net again; pause stands) — next
look only with the 12-20 `/diag 720`.
Nothing paired is left queued. The level question keeps
landing card by card; the two open offers below are what would sharpen it.

**Do not**: change any strategy, gate or threshold (rule 1 — the sample is
still landing); re-argue the chase limit; act on a single card or a streak;
pool across the era table.


**The ledger was wrong, and every card built on it inherited that.** A position
that banked TP1 and then timed out was booked as though nothing had been sold —
see the lesson above for why no card could show it. Fixed forward in
`wolf/tracker.py`; the historical rows are re-booked by `wolf/rebank.py`.

**The backfill has been run** (2026-09-21 11:48 UTC, against
`/data/state_data`). 500 outcomes scanned, **36 re-booked, 1 changed status,
`r_delta` −2.303R**. The ledger had been *over*-booking, not under-booking:
the correction is zero at 1.000R for a row that banked TP1 and at 1.375R for
one that banked TP1+TP2, and above those points it marks the row down. So the
rows hit hardest were the runners that went furthest and then timed out —
`HYPEUSDT` was booked +2.387R and is now +1.577R. All 36 were verified against
`Σ(alloc·R) + (1−Σalloc)·x` from outside the tool before the write.

Aggregate impact is small: −0.064R per re-booked row, −0.0046R on an overall
`meanR` across 500. **This corrects an earlier reading in the other
direction** — the 09-18 → 09-21 jump in `avgWin` (+0.76R → +1.04R) was
guessed to be partly a booking artifact; the fix pushes `avgWin` *down*, so
that jump was real and if anything understated. Historical cards had inflated
`avgWin` and therefore a `needs WR` bar that was too low.

**The balance step of that run was wrong, and is fixed** — see the lesson
above. It replayed the outcome log from `PAPER_START_BALANCE` and reported
2,562.58 → 1,162.36, which is not a −55% correction but a re-anchor: the log
is capped at `MAX_OUTCOMES` (the live one held exactly 500 rows of a longer
history). `rebank_outcomes` now patches the balance by a ratio instead, which
needs no history, and `replay_balance` refuses a truncated log by name.
**The balance is repaired** (2026-09-24): `/rebank repair 2562.58 -2.303
confirm` wrote **2,504.24**, which is the figure predicted before the write to
the cent. The exact path (`/rebank repair 2562.58 36`) had produced nothing:
three days at ~25 outcomes/day pushed the oldest rows out of the capped log,
and the rows it needs were among them — the same shrinking-reach shape as the
chase audit, and its window was about a day. The estimate path takes the
report's `r_delta` and needs nothing from the log; `exp(k·r_delta)` matches
the exact product to 0.0258% on the 15 rows the report printed.

**Two account fields were destroyed by the replay and cannot be recovered.**
`peak` was reset to the replayed curve and now reads 2,504.24, so `/paper`
shows **Max DD 0.00%** — flattering: the balance stood at 2,562.58 before the
correction, so the true drawdown is at least 2.3% and the true peak is higher
still. `trades` reads 554, an undercount of the all-time figure. Neither feeds
any card or decision. `peak` corrects itself once the balance clears 2,562.58;
`trades` does not. Read both as starting 2026-09-21.

**Twenty disjoint 24h cards since the booking fix (09-21 → 10-19).** Ten
more arrived in one batch on 10-19 (10-08 → 10-14 contiguous at 05:27,
then 10-17 → 10-19; 10-08 and 10-09 were pasted twice and counted once;
10-15, 10-16 and most of 10-07 were not sent). 450 trades, **−0.027R before
costs, −0.111R after**; 8 positive days of 20. Taking each day as one
observation, the after-cost mean is −0.110R at **t −1.95 on 19 df** —
the closest the level question has come to an answer. Two discounts keep it
short of one: that figure charges the assumed 20bps (measured runs ~13bps,
which gives roughly −0.09R), and the owner chooses which days to send.
Before costs the bot is flat; after them it bleeds slowly.

**The paper balance charges no costs.** `PaperAccount.apply` books
`pnl_pct` and the tracker never subtracts fees or spread, so `/paper` shows
the gross curve. At ~0.08R a trade and ~20 trades a day that is the whole
gap between a flat bot and a losing one; it has to be said whenever the
balance is quoted to the owner.

| | n | first 10 cards | last 10 cards | all 20 | after cost |
|---|---|---|---|---|---|
| MOMENTUM | 94 | +0.076 | +0.101 | +0.089 | +0.029 |
| SCALP | 142 | −0.005 | +0.044 | +0.020 | −0.080 |
| TRAP | 87 | +0.080 | −0.154 | −0.017 | −0.127 |
| PREDUMP | 90 | −0.168 | +0.031 | −0.095 | −0.155 |
| PREPUMP | 16 | −0.244 | −0.563 | −0.384 | −0.414 |
| SWING | 21 | −0.597 | +0.250 | −0.355 | −0.435 |

Every range still spans zero. TRAP and PREDUMP swapped places between the
halves; MOMENTUM is the only strategy positive in both, by a margin no card
can resolve. **The SWING streak ended at 0/14**: it won 3 of its next 6, so
the "skip SWING" advice given to the owner on 10-06/10-07 rested on a run
that the lesson on overlapping streaks already warned about.

**Seventeen first-look `conv:` days:** AI_PICK n=86 +0.068R, PASSED n=252
+0.023R — gap +0.045R; daily gaps positive on 9 of 17, t +0.60. The three
positive days that ended the 10-06 note were followed by gaps of −0.02,
−0.17, +1.21, +0.17, −0.79, +0.95, −0.55, +0.09, −0.12, −1.08. No edge.

**PREPUMP's stops keep widening:** 1R = 16.48% (10-12), 9.42% (10-13) and
**29.44%** (10-14) — a last rung near +88%. Its 1.5R chase exemption stands
on no argument (see below) and the chase distance of admitted signals is
still unrecorded, so whether these are base stops or chase stretch cannot
be told. The only number that matters for real money: at 1% risk a 29% stop
is a position of 3.4% of the account.

**10-17 was the second-worst day of the era** (meanR −0.560, SCALP 1/8,
`padj` 0.677 lowest yet, nothing survives). One `onchain:NEUTRAL` label
appeared on 10-18 — the first on-chain label in weeks; the collector is
still 1–4 of 15, rate limited.

**Contest audit:** read 10-20, +0.000R over 56 clean pairs — see Start here.

**Per-strategy pool, ten disjoint 24h cards since the booking fix**
(09-21 → 10-06, n-weighted; ranges use sd(R)≈1 and ~3.5 overlapping
positions per independent bet, the same discount the cards charge):

| | n | meanR | after cost | ~95% range | days +/− |
|---|---|---|---|---|---|
| MOMENTUM | 44 | +0.076 | +0.016 | −0.48 .. +0.63 | 6/3 |
| TRAP | 51 | +0.080 | −0.030 | −0.43 .. +0.59 | 8/2 |
| SCALP | 68 | −0.005 | −0.105 | −0.45 .. +0.44 | 4/6 |
| PREDUMP | 57 | −0.168 | −0.228 | −0.65 .. +0.32 | 2/8 |
| PREPUMP | 9 | −0.244 | −0.274 | −1.47 .. +0.98 | 2/3 |
| SWING | 15 | −0.597 | −0.677 | −1.54 .. +0.35 | 2/7 |

Every range spans zero. No strategy has shown an edge and none has been
shown to lose. If the means held, SWING would separate in about 40 trades
(~2–3 weeks); PREDUMP in ~460 (~2.5 months); MOMENTUM and TRAP in ~2,000
each, which is the "level questions are unaffordable" lesson in numbers.
TRAP's 8/2 day split is the kind of streak that has collapsed before, and
TRAP and SCALP are largely one detector — pooled together they are +0.031R.

**Contest audit, first read (2026-10-07) — withdrawn the same day.** It
read −0.081R (winner minus displaced candidate) over 122 pairs, p 0.588,
and the registry briefly moved to INCONCLUSIVE. Then the new tie count
showed TRAP>SCALP at 16 ahead / 37 tied / 34 behind — impossible for an
honest grader, since the two detectors share entry, stop and ladder. The
loser had been snapshotted at the bar close while the winner was re-quoted
at the live price, so every pair was biased against the winner (see the
lesson). **Fixed:** losers are re-quoted at the winner's live price by the
same rule (`screener._requote_spec`); a loser that rule would have dropped
is marked unfillable and never graded; the 122 pre-fix pairs are excluded
by name as `legacy` — the replay's ~10-day reach means they cannot be
re-graded. Registry entry back to **OPEN**. The clean sample starts at zero.
*(Clean read 10-20: +0.000R, p 0.998 — INCONCLUSIVE, not a lever.)*

What survives because it never depended on outcomes: **TRAP and SCALP are
largely one detector scored twice** (~100 collisions in three weeks), and
**SWING contested once**, so this audit is not SWING's paired look — a claim
made to the owner on 10-06 that was wrong. Because the bias ran only against
the winner, the withdrawn −0.081R is a floor on the true gap in expectation,
and MOMENTUM's +0.234R over displaced PREPUMP is if anything understated.

**10-05 and 10-06 cards (24h each):** windows 10-04 16:50 → 10-05 16:50 and
→ 10-06 16:50, contiguous and disjoint from 10-04. Both bad: meanR −0.205
(n=15, `eff=5`) and −0.266 (n=20, `eff=6`); wins 5/14 and 7/19 against bars
of ~50–55%; fill 33/20/7 and 35/20/5. All buckets `padj = 1.000`. PREPUMP
printed 1R = **10.37%** — the second card running above 10%.

**Ten disjoint 24h cards since the booking fix:** 244 trades, **−0.056R**
before costs, **−0.135R** after. Worse than the eight-card figure.

**Seven first-look `conv:` days pooled:** AI_PICK n=41 **+0.087R**, PASSED
n=113 **−0.042R** — gap **+0.128R**. Daily gaps −0.61, +0.78, +0.22, −1.03,
+1.03, +0.97, +0.84: the last three positive. Treating each day as one
observation, mean gap +0.315, t +1.01 on 6 df — about a one-in-three
chance of a gap this size from a room with no edge. Not a finding.
*Correction:* earlier pools weighted by graded n; bucket means are over
every traded row (flats included), so pools now weight by traded n. The
five-day gap was −0.041R, not −0.026R; no conclusion moves.

**SWING is 0 of 13, on seven separate days.** The same-day clustering that
discounted it is now mostly gone. Counting only days (no day with a SWING
win), the chance is 2.8% at a 40% true win rate and 4.9% at 35% — before
the post-hoc factor of six strategies scanned, which takes it to roughly
15–30%. Still not a finding at the most cautious count, but the
paired look the 10-04 note asked for is now due.

**The contest audit has never been read.** `wolf/contest_audit.py` has
recorded and graded every displaced `max(score)` candidate since
2026-09-17 — three weeks — and Broken #5 calls it the paired question to
read before any level one. `/whatif contest` was due "once pairs
accumulate (~09-19)" and was never run. It is also SWING's paired look:
SWING's floor of 55 beats every detector but MOMENTUM, so SWING signals
that displaced a candidate are paired against it on the same symbol and
bar. **Next step: run `/whatif contest`.** *(Done 10-07 — see above; it
turned out not to cover SWING.)*

**10-04 card (24h):** n=19 `eff=4`, meanR −0.071, netR −0.130, all 20
buckets `padj = 1.000`. Window 10-03 16:47 → 10-04 16:47, disjoint from
10-03. (The owner re-sent the 10-03 card once in between; it was not
counted twice.) PREDUMP went 0/4 the day after 5/6; `learn:` flipped back
(BOOST +0.321, PENALTY −0.480).

**Five first-look `conv:` days pooled:** AI_PICK n=32 **+0.014R**, PASSED
n=88 **+0.040R** — gap **−0.026R**. Daily gaps −0.61, +0.78, +0.22, −1.03,
+1.03: alternating, centred on zero. This is what a room with no edge looks
like. UNRANKED is 19 of 19 losses since first look began.

**SWING 0 of 11** since 09-27. Still discounted as below, but the
independent count is now plausibly seven or eight; one more week of this
and it earns the paired look.

**PREPUMP printed 1R = 12.57%** (one trade, flat) — the widest stop any
card has shown; the ladder's last rung sits at +37.7%. PREPUMP still
carries `max_chase_r = 1.5`, and the sentence below justifying that ("it
has never emitted a signal, so there is nothing to contaminate") **is no
longer true**: it has traded on at least four cards. How far an admitted
signal was chased is not recorded (the re-quote overwrites `entry_price`
and keeps only `entry_quoted_live`), so whether this 1R is the structural
base stop or the chase stretching it cannot be told. Recording it was
offered to the owner on 09-21 and not taken up.

**Eight disjoint 24h cards since the booking fix:** 209 trades, **−0.025R**
before costs, **−0.102R** after.

**10-03 card (24h):** n=22 `eff=5`, meanR +0.138, netR +0.077, all 19
buckets `padj = 1.000`. Window 10-02 15:05 → 10-03 15:05 (10-01 was not
sent). PREDUMP led (+0.850, wr 83%, n=6); `learn:` flipped once more
(PENALTY +0.473 over BOOST −0.092). No UNRANKED rows this window.

**Four first-look `conv:` days pooled:** AI_PICK n=29 **−0.089R**, PASSED
n=77 **+0.050R** — gap **−0.14R**, from daily gaps of −0.61, +0.78, +0.22,
−1.03. Two each way. If anything the room's picks trail what it passes
over, but nothing here separates from zero.

**SWING is now 0 of 9** since 09-27 (one more stop). Same discounts as
below; still a watch item.

**Seven disjoint 24h cards since the booking fix:** 190 trades, **−0.020R**
before costs, **−0.099R** after. Drifting toward breakeven before costs;
still negative after them.

**09-30 card (24h):** n=25 `eff=5`, meanR +0.092, netR +0.021, all 22
buckets `padj = 1.000`. Window 09-29 14:46 → 09-30 14:46, disjoint from
09-29. Wins 12 of 25 against a 44.0% bar; fill back up to 48/32/28.
`learn:` flipped again (BOOST +0.350 over PENALTY −0.300).

**Three first-look `conv:` days pooled:** AI_PICK n=23 **+0.035R**, PASSED
n=62 **−0.050R** — a gap of +0.085R across readings of −0.61, +0.78 and
+0.22. Still nothing.

**Six disjoint 24h cards since the booking fix:** 168 trades, **−0.041R**
before costs, **−0.122R** after.

**Watch, not finding: SWING has lost 8 of 8 since 09-27** (0/1, 0/2, 0/2,
0/3). `0.5^8` is 0.4%, which overstates it three ways: the streak was found
by scanning six strategies after the fact; three of the eight are one day at
`sd=0.00` and two fell on 09-28 when every strategy lost, so the independent
count is nearer four or five; and SWING won its one trade on 09-24.
Discounted for those it is ordinary. Recorded because Broken #6 calls SWING
the healthiest detector — if the streak survives another week of disjoint
cards it is worth a paired look, not before.

**09-29 card (24h):** n=38 `eff=7`, meanR −0.036, netR −0.113, all 22
buckets `padj = 1.000`. Window 09-28 12:33 → 09-29 12:33, disjoint from the
09-28 card. **Near-total reversal of the day before at strategy level:**
MOMENTUM, the only winner on 09-28 (+0.304), was the worst multi-trade row
(−0.500); SCALP and TRAP, near the bottom on 09-28, were the two winners;
`learn:PENALTY` went from worst to best again. Recorded because the owner
asked the day before whether the bot should learn from each day's best
trade — this card is the answer to that question.

**Second clean `conv:` reading — the opposite sign of the first.** AI_PICK
n=8 wr 87.5% +0.674R against PASSED n=26 −0.107R, the day after AI_PICK
printed −0.743R. **Pooled over both first-look days: AI_PICK n=17 −0.076R,
PASSED n=45 −0.118R — a gap of +0.04R.** The room has added nothing
detectable. UNRANKED is now 14 of 14 losses across the two days: signals
that resolve before the hourly ranking first sees them are fast stop-outs
by construction, which is the exposure asymmetry the first-look rule was
built for, observed directly rather than simulated.

**On-chain went from 2 of 15 to none:** "snapshot 0m old but carries no
symbols". Broken #1, now empty rather than thin.

**Five disjoint 24h cards since the booking fix:** 143 trades, meanR
**−0.064R** before costs, **−0.147R** after.

**09-28 card (24h):** n=39 **`eff=13`** — the largest effective sample a 24h
card has carried — meanR **−0.437**, netR −0.522, t −1.83, ci95 [−0.904,
+0.030]. 25 of 39 stopped out; wins 10 of 37 against a 53.3% bar; rung fill
collapsed to 26/8/5. Every strategy but MOMENTUM (+0.304, n=8) was negative,
and so was every AI, learning and whale label — one bad day seen through
twenty labels, not twenty findings. Lowest `padj` yet (0.502) and still
nothing survives. `max_open=12` at 1% each is ~−15.7% on the paper balance
in one day: correlated positions, not independent bets. MOMENTUM took 13 of
the 15 chase drops — noted, not re-argued (Broken #5, settled).

**First clean `conv:` reading** (first look, deployed 09-27): AI_PICK n=9
wr 11% −0.743R against PASSED n=20 wr 47% −0.133R. The +1.22R of the day
before is gone, as the simulation said it would be; the clean reading does
not show the room adding anything, and on one card cannot show it
subtracting anything either. UNRANKED n=10 at 0% is where fast stop-outs
land — they resolve before any ranking sees them, which is the exposure
asymmetry the first-look rule was built around.

**Four disjoint 24h cards since the booking fix** (09-21, 09-24, 09-27,
09-28; resolution windows do not overlap): 105 trades, n-weighted meanR
**−0.075R**, about **−0.16R** after costs. The owner sends cards on the days
they choose, so these four are not a random sample of days — but the good
day (+0.389) and the bad one (−0.437) are both in it, and together they read
as roughly flat before costs and negative after.

**09-27 card (24h):** n=18 `eff=5`, meanR −0.023, netR −0.117, all 20
buckets `padj = 1.000`. **Rung fill reversed**: 60/36/28 on 09-24 → **50/11/6**.
The three-card rise was described to the owner as the one line improving for
a reason other than luck; three points is not a trend, and it went back the
same way it came. Required WR 51.2% against 50.0% achieved. `conv:` printed
AI_PICK +0.823R vs PASSED −0.398R — discarded, see Broken #4. **TRAP's 1R was
1.54% → cost 0.13R**, now approaching `max_cost_r` the way SCALP did.
On-chain 2 of 15.

**09-24 card (24h):** n=25 `eff=7`, meanR +0.389, netR +0.299, ci95
[−0.408, +1.185], all 16 buckets `padj = 1.000`. Nothing separated. Two lines
worth tracking because they are counts or mechanics, not means: rung fill has
risen card over card (09-18 41/4/4 → 09-21 52/29/15 → 09-24 **60/36/28**),
and `avgLoss` printed **−0.83R**, the first card below −1.00R — timeouts that
banked a rung and then drifted negative now book the rung (`EXPIRED_LOSS=2`),
which is the forward fix showing up, not the market. Required WR 40.9% against
62.5% achieved is the widest margin yet, but it straddles the booking change
(09-18 and earlier over-stated `avgWin`), so the 57.0 → 40.9 slide is not one
quantity measured four times. `evidence:THIN` was empty this window and
PREPUMP did not trade. On-chain named its fault: 5 of 15, rate limited.

**The sample was reset, deliberately.** Two things changed signal composition:
PREPUMP can now emit at all (it could not — see below), and the universe gained
a mover lane. The first is a bug fix, allowed under rule 1 at any time; the
second is a strategy change, made because a detector made reachable is worth
little while the symbols it reads go unscanned.

A third change was made and then withdrawn the same day, which is the part
worth remembering. Both breakout detectors briefly carried a 1.5R chase limit
in place of the global 0.5R. Widening it does not merely admit more trades: the
stop does not move with the re-quote, so the risk unit stretches and the ladder,
rebuilt at the same R multiples, demands a far larger price move for the same
nominal 3R — at 1.5R of chase, 1R goes 5.0% → 11.6% of entry and the last rung
moves from +15% to +35%. Both ratio gates get *weaker* exactly there: nominal
R:R is unchanged, and a bigger 1R passes the cost gate more easily. MOMENTUM is
most of the current sample and would have carried it, so it is back on the
default and the sample stays one population.

The gate itself is still a self-blinding veto, and now a visible one: every
drop is recorded (`chase_drops`) and the diag card reports the count, the split
by strategy, and how far past the quote price had run. **Do not re-argue the
limit from replayed candle shapes — argue it from those drops.** PREPUMP keeps
1.5R because, when this was written, it had never emitted a signal and there
was nothing to contaminate. That premise expired once PREPUMP began trading
(see the 10-04 card); the exemption now stands on no argument at all.

```
/diag 24h 2026-09-18: n=22 eff=4 mean_open=4.44
meanR -0.202  se 0.420  t -0.48 (nom -1.01)  netR -0.281  => INCONCLUSIVE
cost 0.079R assumed / 0.060R measured, spread 22/22
ladder avgWin +0.76R avgLoss -1.00R => needs WR>57.0%, fill 41/4/4
chase 5 dropped (TRAP=2 SCALP=2 PREDUMP=1) median 0.76R max 1.11R
all 20 buckets padj = 1.000
```

Five cards of one era, which is the only thing here worth reading. Every
strategy has changed sign at least once:

| | 09-09 | 09-13 | 09-15 | 09-17 | 09-18 |
|---|---|---|---|---|---|
| MOMENTUM | -0.433 | -1.000 | -0.786 | -0.625 | **+0.900** |
| SCALP | -0.850 | +0.723 | +0.424 | +0.700 | +0.171 |
| PREDUMP | -0.161 | -0.240 | -0.099 | +1.700 | **-1.000** (n=9) |
| TRAP | +0.051 | -1.000 | +0.241 | -0.250 | +0.825 |
| SWING | -0.250 | -1.000 | +0.800 | +0.125 | -1.000 |

**Nothing has separated, and three long-running patterns collapsed at once on
09-18** — see the lesson above. Treat the watch list as vindicated rather than
as a queue of near-findings.

`eff` has been 3-9 throughout while `n` ran 12-40: `mean_open` between 1.9 and
4.9 is doing most of the work, and it is why no single card has ever been able
to speak. Reading any one row of one card alone has been wrong every time it
has been tried.

**Sample target: stop computing one from a single card's effect.** It has been
re-derived three times off successive point estimates (-0.335, -0.092, -0.202)
and each figure was obsolete within days. The effect has no stable estimate to
size against yet.

**PREDUMP's first real sample, and its caveat.** n=9, all `-1.000`, `sd=0.00` —
nine clean stops, no rung filled. It is the largest single-strategy block any
card has shown, and it lands on the strategy Broken #7 flags as the only
directional detector with no market-context gating. But it printed +1.700 the
day before, and at least five of those nine are the same trades as
`learn:PENALTY`. One window, `padj = 1.000`. Do not act; watch whether it
repeats.

**SCALP is approaching its own cost gate.** `1R = 1.48%` gives `cost = 0.14R`
against `max_cost_r = 0.15`. If its stops keep tightening it will start being
rejected by the cost gate rather than by anything about the setup.

**AI recovered on its own.** The DeepSeek read timeouts that reached 21% on
09-17 were gone by 09-18 — no `ABSTAIN`, no `AI_DEGRADED` flag. Nothing was
done to it, which is worth remembering before treating the next spike as a
defect needing a fix.

**The `evidence` bucket is working now.** `THIN` was 0 for three cards, 1, then
3 on 09-18, after `sweep_reclaim` (a gated constant) and `rsi_extreme` came out
of the primary sets on 09-17. Still far too small to report anything, but the
instrument can finally produce a contrast.

**PREPUMP still shows n=0 on every card**, and Broken #5 now explains why: it
fires and loses the `max(score)` contest, surviving only as a
`Confluence [MOMENTUM+PREPUMP]` tag on a MOMENTUM row. The contest audit is the
instrument for that; it is not evidence of a detector fault.

**TRAP is emitting again**, for the first time since 2026-08-20; its absence
was a crashed signature, not strictness (see Lessons). Its frequency was badly
mis-estimated when it came back: a synthetic sweep said ~0.23% of bars, about
1-3 signals a day, and it produced 12 traded plus 4 chase drops in the first
24h. It has since run 2-3 a day. **A sweep over random series is a poor
estimator of how often a gate opens in a real market** — it was out by 5-16x
here, in the direction of understating.

**MOMENTUM's threshold decides nothing, and this is not fixed.** Its gates
guarantee 65 and `vwap_aligned` fires on 100% of bars, so the floor is 85
against a threshold of 80 — lowest score seen 85, median 100, `confluence_level`
always HIGH. Two consequences worth holding: the score carries almost no
information about a MOMENTUM signal, and `screener._best_candidate` picks one
candidate per symbol with `max(score)` across floors of 0 (PREPUMP, PREDUMP),
20 (SCALP), 22 (TRAP), 55 (SWING) and 85 (MOMENTUM) — so MOMENTUM takes a
contested symbol on its floor rather than on the read. Both remedies are
strategy changes; they wait.

**New on the card: the `evidence` bucket.** Splits every strategy into
`PRIMARY` (the signal carried its detector's own `primary_components`) and
`THIN` (it cleared the threshold on context alone), with `UNRECORDED` for rows
written before the composition was persisted — an absence of data, never folded
into THIN. Read it the same way as any other bucket: `padj`, and shape across
rows. It exists because a pooled strategy row can show a 50% win rate made of
one population that always won and one that never did. This is the cheap way to
ask about PREDUMP, because the comparison is paired *inside* a strategy.

## Broken / unfinished

1. **On-chain valuation collector** asks for 15 symbols and returned 2 for
   weeks; on 2026-09-29 it returned **none** ("carries no symbols"). The card
   names the cause (rate limit vs universe drift vs empty) — read it before
   guessing.
2. **Whale veto still hard-blocks**, dropping candidates before
   `record_signal`. Every day it runs, the evidence needed to judge it is
   discarded. The only queued item whose cost grows while it waits.
3. **Windowing uses resolution time** where era hygiene wants creation time.
   **Related, found 2026-10-28:** `compare_stop_rules` and
   `compare_ladder_geometry` replay every bar from the entry to *now*, not to
   the signal's timeout, so they grade stops and targets the live position
   was closed before reaching. Both sides of each comparison see the same
   bars, so the paired gaps stay internally consistent, but the trades they
   grade are not the ledger's trades. The settled readings (exit geometry,
   stop rules) were taken this way. `compare_intrabar` cuts at the timeout
   (`whatif._within_timeout`); the other two do not yet.
4. **High-Conviction room — now recorded, not yet measured.**
   `wolf/reports/conviction.py` arrived via PR #32 and could not be measured:
   the pick lived only in one overwritten key. Since 2026-09-24 picks are
   stamped on the signal and the Trade Report prints the badge (best rank
   ever reached — what the owner was told). **The diag reads something else:
   the first look** (`conviction_first_rank`/`_first_source`, since
   2026-09-27), because "ever picked" credits the room with whatever makes a
   signal live longer — see the lesson. `conv:` = AI_PICK, PASSED,
   SCORE_ORDERED, UNRANKED. **Read AI_PICK against PASSED.** The first
   reading (+1.22R, 09-27) was discarded as the artifact. Registry:
   `conviction-room-picks-unrecorded`.
5. **`_best_candidate` discards the alternative with no record — now being
   measured.** One candidate per symbol survives `max(score)`, and the scores
   compared are not on a common scale: gates guarantee floors of 0 (PREPUMP,
   PREDUMP), 20 (SCALP), 22 (TRAP), 55 (SWING) and 85 (MOMENTUM). So MOMENTUM
   takes a contested symbol partly on how much it pays itself for conditions it
   already required — and it has been negative on four consecutive cards while
   its own chase drops are negative too, so it is not a selection artifact.
   This also explains PREPUMP's n=0 since being fixed: it fires and is then
   relabelled as a `Confluence [MOMENTUM+PREPUMP]` tag on a MOMENTUM row.
   `wolf/contest_audit.py` records the losers and grades them hourly;
   `/whatif contest` pairs each against what the winner actually returned.
   **The first read (2026-10-07) was biased against every winner and is
   withdrawn** — losers were priced at the bar close, winners at the live
   re-quote. Fixed the same day; the 122 pre-fix pairs are excluded as
   `legacy` and the clean sample starts at zero. **Clean read 2026-10-20:
   +0.000R over 56 pairs, p 0.998 — closed as not a lever.** Even the biased read had
   MOMENTUM ahead of displaced PREPUMP (+0.234R, n=16), so the floor-bias
   worry above has no trade behind it.

   *Settled and closed:* the chase limit. On a near-complete sample
   (2026-09-17) drops returned +0.070 against taken +0.055 — gap +0.015R at
   p=0.976 — and the distance split inverted between readings across a range
   now reaching 1.66R. The gate neither protects nor costs; **do not widen it,
   do not tighten it, do not re-argue it**. The 09-13 reading of +0.350R was
   the age-bias artifact it was flagged as.

6. **How much of each score is decided before any confluence is read.**
   Counting only bars past each detector's own gate: SCALP's `sweep` 100% and
   `vwap` 95.0% against `order_block` 0.3%; TRAP's `sweep` 100% and
   `rejection_wick` 86.4% — the gate already demands the reclaim that makes the
   wick dominant — against `divergence` 3.8%; SWING awards 55 of its 80 for
   things it already gated and MOMENTUM 85 of its 80, which is the one case
   where the threshold has stopped deciding anything at all (see Status).
   MOMENTUM's `not_overextended` (5) is dead in practice too — the calmest
   breakout swept printed RSI 77 against a ceiling of 75, median 98. Unlike
   PREDUMP's `atr/price`, none of these is a clean constant, so none can be
   removed with provably identical decisions; the one that could — an FvG probe
   the gate forbade outright — is gone. Do not reweight the rest from the
   sweep; that is the chase-gate mistake. SWING is the healthiest of the six:
   floor 55 against 80, no unreachable component, and its score genuinely
   rejects. The `evidence` bucket covers all six strategies.
7. **PREDUMP shorts into strength and nothing stops it.** It is the only
   directional detector with no market-context gating in effect: exempt from
   the regime filter (`COUNTER_TREND_TYPES`), the bounce guard that covers it
   is monitor-only, and its lone live veto reads four hours of tape rather than
   a trend. Whether this actually costs anything is unmeasured — the claim that
   PREDUMP performs badly has never been checked against a card, and at eff=3
   could not be. The `evidence` bucket is the instrument; do not reweight its
   awards or lift the exemption before it reports, which would repeat the
   chase-gate mistake of moving a gate with no trade behind it.
8. **PREPUMP's band edges are calibrated on synthetic series, not on trades.**
   The RSI ceiling (80), the VWAP premium (3%) and the expansion multiple
   (2.5×) were chosen against replayed candle shapes because the detector had
   never emitted a signal to fit them to. Replay is enough to prove a threshold
   is *reachable*; it says nothing about whether it is *right*. Treat the first
   PREPUMP trades as a check on these three numbers, and note that synthetic
   bases inflate RSI — a very tight coil makes any breakout print RSI in the
   nineties, which real bases do not.

Not yet built, offered and not taken: Deflated Sharpe Ratio (the registry is
its trial counter); splitting `sentiment` from `materiality` in
`wolf/news/signal.py`.

## Practical

```bash
pip install -r requirements-dev.txt
python -m pytest            # 1238 tests, ~15s
```

Entry point `python -m wolf.main` (Procfile worker). Wiring lives only in
`wolf/app.py`; configuration only in `wolf/config.py`, read from env.

| Path | What it holds |
|---|---|
| `wolf/diagnose.py` | the diagnostic card — the project's centre of gravity |
| `wolf/diagnose.py` `sess:` | TRAP+SCALP split by UTC session of creation; one pre-registered London/NY vs Asia/late contrast |
| `wolf/stats.py` | BH-FDR, Student-t, Welch gap with the overlap discount, and pure-Python Deflated Sharpe Ratio (DSR) |
| `wolf/exchange/binance_archive.py` | key-less `data.binance.vision` monthly ZIP archive loader (UM/spot klines + UM funding, disk cache, µs/ms/s normalizer) |
| `wolf/mood.py` | 4-state deterministic BTC 1h market mood monitor (`TRENDING`/`SIDEWAYS`/`CHOPPY`/`CRASH`, 2-bar hysteresis, `/mood`, `/diag` `mood:CALM-STRESS`, monitor only) |
| `wolf/whatif.py` | paired re-scoring: stop rules, ladder geometry, whale policies |
| `wolf/chase_audit.py` | grades what the chase gate dropped (settled: not a lever) |
| `wolf/contest_audit.py` | pairs each displaced candidate against the winner that beat it |
| `wolf/beta.py` | each trade's R split into BTC's move under it and the rest, clustered by day (`/beta [hours]`) |
| `wolf/montecarlo.py` | day-block bootstrap of the ledger, net of cost: the losing run to size against (`/montecarlo [STRATEGY]`) |
| `wolf/bbtest.py` | offline backtest of a Bollinger dip rule from a video, vs a shape-matched random baseline (`/bbtest [COIN]`) |
| `wolf/ichitest.py` | offline Ichimoku TK-cross and cloud-breakout backtest; decisive baseline shifts the whole trade set by random days (keeps cross-coin clustering), fixed 2024 cut (`/ichitest [COIN]`) |
| `wolf/trendtest.py` | offline backtest of the two replacement candidates: BTC-regime trend breakout (shift baseline) and weekly relative momentum (random-book baseline), 2024 cut (`/trendtest`) |
| `wolf/lowtftest.py` | v2's rule bar for bar on 1h / 15m (rejected) and 1d spot long-only vs the same trades on random days (`/trendtest 1h`, `/trendtest 15m`, `/trendtest 1d`) |
| `wolf/holdtest.py` | spot daily portfolios: v2's breakout vs holding the basket while BTC > its 300-day mean, paired block-bootstrap Sharpe (`/holdtest`) |
| `wolf/fundtest.py` | offline walk-forward hedged funding-rate farming test: Hyperliquid vs Bybit/OKX/Binance, 15d→24h gap→15d ×5, steady ≥80% vs peak, fold-coherent random baseline (`/fundtest`) |
| `wolf/carrytest.py` | offline Engine 1 beta-neutral cross-sectional funding carry test (OKX top-20 or Binance Public Data archive): funding vs price PnL, 2× cost, drop top-3, worst months, coin-permutation null, DSR, Kill Board (`/carrytest [binance [bulan]] [jev]`) |
| `wolf/news/scorer.py` | anti-hallucination text scorer foundation (`score × relevance × novelty`, verbatim quote check, version stamp, disagreement check, calibration) — measurement-only, not on signal path |
| `wolf/jev.py` | 🧠 TypeSafe Jev (`POST /v1/systemone`): on-demand `/diag` audit (`/jev [jam]`, `/jev ask <q>`) + monitor-only per-signal judge (`JevSignalJudge`, `JEV_SIGNAL_MONITOR=true`, stamps `LAYAK`/`RAGU`/`SKIP`, graded in `/diag` as `jev:LAYAK-SKIP`, never blocks) |
| `wolf/openbot.py` | 🤖 referee for an outside LLM agent's calls (`/ob`, `POST /openbot/signals`): Wolf sets the entry, grades on 15m, own ledger `openbot_paper`, `/openbot` vs v2 vs old bot |
| `wolf/v2.py` | 🧪 v2: trendtest candidate A run forward on paper (own ledger `v2_paper`, High-Conviction topic, `/v2`, 300-trade kill rule) |
| `wolf/addtest.py` | paired offline test of averaging down (one lot at 0.5R adverse, closed alone at the half-gap target) on `/trendtest` A's entries (`/addtest`) |
| `wolf/zonetest.py` | offline test of naive daily high/low zones: coverage (≠ win rate) and the zone fade vs zones on random days (`/zonetest`) |
| `wolf/sweeptest.py` | offline 1h trend-pullback sweep test (D1/H4 trend, H1 sweep-and-reject, TP opposite swing) vs the same trades on random days (`/sweeptest`) |
| `wolf/ewtest.py` | offline Elliott Wave 2→3 entry backtest vs random entries with the same stop/target/time cap (`/ewtest [COIN]`) |
| `wolf/tracker.py` `history()` | capped outcome log + permanent `signal_outcomes_archive.jsonl`; what `/diag` windows read |
| `wolf/rebank.py` | one-shot re-booking of timeout rows that forgot a banked rung (`/rebank`, `python -m wolf.rebank`) |
| `wolf/screener.py` | the gate order — cheap disqualifiers before expensive ones |
| `wolf/hypotheses.json` | what has been settled, `kind`, `counterparty_thesis`, and cumulative DSR trial count (50 entries, 36 strategy/filter trials) |

Commit messages here explain **why**, in prose, including what was rejected and
what the change costs. Match that. Tests are named as the sentence they prove.
