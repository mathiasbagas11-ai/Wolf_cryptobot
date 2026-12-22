"""Telegram command router.

Maps an incoming ``/command`` text to a reply string using the live
:class:`~wolf.app.Application` components. Pure text-in / text-out so it is
trivially unit-testable; the network side (long-polling) lives in
:mod:`wolf.notify.poller`.

Commands:
    /analyze <SYM>  technical read on one coin (bare /btc works too)
    /stats          aggregate win-rate / PnL
    /paper          paper-trading balance, return, drawdown
    /montecarlo     the bad run to size against, net of costs
    /learning       per-strategy edge + blacklist
    /active         open (pending/active) signals
    /help           this list
"""

from __future__ import annotations

import logging

from wolf.analyze import normalize_symbol
from wolf.risk_plan import build_plan, render_plan
from wolf.textfmt import DIVIDER, esc, fmt_price

log = logging.getLogger("wolf.commands")

_HELP = (
    "🐺 <b>Wolf — Commands</b>\n" + DIVIDER + "\n"
    "<code>/analyze BTC</code> — analyse a coin\n"
    "<code>/calc BTC 500</code> — position size &amp; leverage for your balance\n"
    "<code>/stats</code> — win-rate &amp; PnL\n"
    "<code>/paper</code> — paper balance &amp; return\n"
    "<code>/bbtest</code> — backtest the Bollinger dip rule from the video "
    "(~1 min; add a coin, e.g. <code>/bbtest BTC</code>)\n"
    "<code>/ewtest</code> — backtest an Elliott Wave 2→3 entry against random entries "
    "(~1 min; add a coin, e.g. <code>/ewtest ETH</code>)\n"
    "<code>/ichitest</code> — backtest Ichimoku TK cross &amp; cloud breakout against random entries "
    "(~1 min; add a coin, e.g. <code>/ichitest BTC</code>)\n"
    "<code>/ob BTC LONG &lt;SL&gt; &lt;TP&gt; [jam] [alasan]</code> — 🤖 catat call agent OpenBot (entry = harga pasar sekarang)\n"
    "<code>/openbot</code> — 🤖 hasil agent OpenBot vs v2 vs bot lama\n"
    "<code>/v2</code> — 🧪 strategi v2 (tren, paper, belum lolos tes): saldo, posisi, hasil\n"
    "<code>/sweeptest</code> — tes strategi Threads: ikut tren, short/long di sweep H1, TP swing (~3 min)\n"
    "<code>/zonetest</code> — tes zona high/low harian ala video: coverage vs win rate, dan fade-nya (~2 min)\n"
    "<code>/addtest</code> — tes: averaging down (ADD + exit setengah gap) vs polos di entry yang sama (~2 min)\n"
    "<code>/trendtest</code> — backtest the two candidates for a new strategy "
    "(trend breakout, weekly relative momentum) against random baselines (~2 min); "
    "<code>/trendtest 1h</code> / <code>/trendtest 15m</code> — aturan v2 di TF rendah (calon v3, ~3–5 min); "
    "<code>/trendtest 1d</code> — aturan v2 di 1D, spot, long only saat BTC naik (~1 min)\n"
    "<code>/holdtest</code> — spot: breakout v2 vs cuma pegang koin selama BTC di atas rata-rata 300 hari (~2 min)\n"
    "<code>/fundtest</code> — tes walk-forward funding-rate farming Hyperliquid vs CEX (~1–2 min, offline)\n"
    "<code>/carrytest [binance [bulan]] [jev]</code> — tes Engine 1 beta-neutral funding carry (default OKX; tambah <code>binance</code> untuk arsip multi-tahun data.binance.vision, <code>jev</code> biar divonis Jev)\n"
    "<code>/dsr &lt;sharpe&gt; &lt;hari&gt; [N]</code> — cek Deflated Sharpe Ratio vs jumlah percobaan (default N dari /tested)\n"
    "<code>/mood</code> — 🌡 mood market BTC 1h saat ini (TRENDING/SIDEWAYS/CHOPPY/CRASH, monitor only)\n"
    "<code>/jev [jam]</code> — 🧠 minta Jev (TypeSafe) audit kartu /diag vs kode Wolf (default 720j); "
    "<code>/jev ask &lt;pertanyaan&gt;</code> — tanya 1 pertanyaan Ya/Tidak ke Jev\n"
    "<code>/montecarlo</code> — how deep the losing run could get, net of costs "
    "(add a strategy, e.g. <code>/montecarlo MOMENTUM</code>)\n"
    "<code>/mae</code> — how far trades went for and against them before closing "
    "(add hours, e.g. <code>/mae 168</code>)\n"
    "<code>/beta</code> — how much of each trade's R was BTC moving under it "
    "(add hours, e.g. <code>/beta 168</code>)\n"
    "<code>/learning</code> — strategy edge &amp; blacklist\n"
    "<code>/active</code> — open signals\n"
    "<code>/rank</code> — AI ranking of the live signals, best first\n"
    "<code>/diag</code> — diagnostic digest now (add hours, e.g. <code>/diag 48</code>)\n"
    "<code>/whatif</code> — re-grade past signals under each stop rule\n"
    "<code>/whatif cost</code> — what each max_cost_r would have kept\n"
    "<code>/whatif ladder</code> — re-cut the TP ladder on the same trades\n"
    "<code>/whatif whale</code> — what each whale-veto policy would have kept\n"
    "<code>/whatif chase</code> — what the chase gate threw away, replayed\n"
    "<code>/whatif contest</code> — did the winner beat the candidate it displaced\n"
    "<code>/whatif intrabar</code> — how much of the ledger rests on guessing bar order\n"
    "<code>/ai</code> — is the debate layer actually answering?\n"
    "<code>/tested</code> — what has already been tried, and what settled it\n"
    "<code>/rebank</code> — re-book timeouts that forgot a banked rung "
    "(dry run; <code>/rebank confirm</code> writes)\n"
    "<code>/rebank repair &lt;balance&gt; &lt;rows&gt;</code> — undo a balance "
    "replayed over a truncated log\n"
    "<code>/help</code> — this message"
)


class CommandRouter:
    def __init__(self, app) -> None:
        self._app = app

    def handle(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        parts = text.split()
        cmd = parts[0].lstrip("/").lower().split("@", 1)[0]  # strip @botname suffix
        arg = " ".join(parts[1:]).strip()

        if cmd in ("start", "help"):
            return _HELP
        if cmd == "analyze":
            if getattr(self._app, "analyze", None) is None:
                return "⚠️ Analysis unavailable."
            return self._app.analyze.analyze(arg)
        if cmd == "calc":
            return self._calc(arg)
        if cmd == "stats":
            return self._stats()
        if cmd == "paper":
            return self._paper()
        if cmd == "bbtest":
            return self._bbtest(arg)
        if cmd == "ewtest":
            return self._ewtest(arg)
        if cmd == "ichitest":
            return self._ichitest(arg)
        if cmd == "v2":
            return self._v2()
        if cmd == "ob":
            return self._ob(arg)
        if cmd == "openbot":
            return self._openbot()
        if cmd == "sweeptest":
            return self._sweeptest()
        if cmd == "zonetest":
            return self._zonetest()
        if cmd == "addtest":
            return self._addtest()
        if cmd == "trendtest":
            return self._lowtftest(arg) if arg else self._trendtest()
        if cmd == "holdtest":
            return self._holdtest()
        if cmd == "fundtest":
            return self._fundtest()
        if cmd == "carrytest":
            return self._carrytest(arg)
        if cmd == "dsr":
            return self._dsr(arg)
        if cmd == "mood":
            return self._mood()
        if cmd in ("mae", "mfe", "excursion"):
            return self._excursion(arg)
        if cmd == "beta":
            return self._beta(arg)
        if cmd in ("montecarlo", "mc"):
            return self._montecarlo(arg)
        if cmd == "learning":
            return self._learning()
        if cmd == "active":
            return self._active()
        if cmd == "rank":
            return self._rank()
        if cmd == "whatif":
            return self._whatif(arg)
        if cmd == "ai":
            return self._ai()
        if cmd == "diag":
            return self._diag(arg)
        if cmd == "jev":
            return self._jev(arg)
        if cmd in ("tested", "hypotheses"):
            return self._tested()
        if cmd == "rebank":
            return self._rebank(arg)
        if getattr(self._app, "analyze", None) is not None and not arg and cmd.isalnum():
            return self._app.analyze.analyze(cmd)  # bare ticker shortcut
        return "❓ Unknown command. Try <code>/help</code>."

    def _ai(self) -> str:
        """Ask the arbiter for one verdict and report what came back.

        Whether the layer works is otherwise only visible in the next day's
        digest, because a broken one abstains rather than failing — so a fix
        applied now cannot be confirmed until the abstentions it caused have
        aged out of the window. One live call answers it immediately.
        """
        from wolf.app import ai_status

        try:
            st = ai_status(self._app, probe=True)
        except Exception:
            log.exception("AI probe failed")
            return "⚠️ AI probe failed — see logs."
        if not st.get("enabled"):
            return "🤖 <b>AI debate</b>: OFF (<code>AI_DEBATE_ENABLED</code> is false)"
        if st.get("available"):
            lines = ["🤖 <b>AI debate</b>: OK — the arbiter returned a verdict."]
            degraded = st.get("degraded_roles") or []
            if degraded:
                lines.append(f"Weak roles: {esc(', '.join(degraded))}")
            # A role named without its fault sends the reader back to the logs
            # to find out which of four unrelated problems it was.
            for role, why in (st.get("silent_reasons") or {}).items():
                lines.append(f"<code>{esc(role)}: {esc(why)}</code>")
            return "\n".join(lines)
        return (
            "🤖 <b>AI debate</b>: ENABLED but not answering\n"
            f"<code>{esc(st.get('reason') or 'unknown')}</code>"
        )

    def _mean_open(self) -> float:
        """Mean concurrent positions, for charging an unpaired comparison.

        The chase drops were never open positions and have no concurrency of
        their own, so the honest discount is whatever the live book was
        carrying while they were being dropped. Falls back to 1.0 — no
        discount — rather than to a guess, because overstating overlap would
        flatter nothing and understating it would manufacture confidence.
        """
        try:
            from wolf.diagnose import diagnose

            diag = diagnose(self._app.tracker, window_hours=168)
            return float(diag.get("concurrency", {}).get("mean_open") or 1.0) or 1.0
        except Exception:
            log.debug("Could not read mean_open for the chase audit", exc_info=True)
            return 1.0

    def _whatif(self, arg: str) -> str:
        """Re-score resolved signals under a rule that was not the one in force.

        ``/whatif cost`` prices the max_cost_r gate, which needs only the stop
        distance already on each record. Bare ``/whatif`` compares the
        stop-advance rules and ``/whatif ladder`` re-cuts the target geometry;
        both have to refetch the candles behind every signal — slow, one
        request each, hence a command and not part of the daily card.
        """
        from wolf.whatif import (
            compare_cost_gates, compare_ladder_geometry, compare_stop_rules,
            render, render_cost_gates, render_ladder,
        )

        try:
            if arg.lower().startswith("contest"):
                # The one comparison in the pipeline that is genuinely paired:
                # winner and loser are the same symbol on the same bar, so the
                # market move cancels and it can resolve on a fraction of the
                # sample a level question needs.
                from wolf.contest_audit import audit_contests, render as render_contest

                report = audit_contests(self._app.tracker, overlap=self._mean_open())
                return "<pre>" + esc(render_contest(report)) + "</pre>"
            if arg.lower().startswith("chase"):
                # The one gate whose output was invisible until its drops were
                # recorded: they never reach record_signal, so nothing on the
                # daily card counts them. Replaying them is the only way the
                # limit gets argued from trades instead of from candle shapes.
                from wolf.chase_audit import grade_chase_drops, render as render_chase

                overlap = self._mean_open()
                report = grade_chase_drops(
                    self._app.tracker, ladder=self._app.settings.ladder, overlap=overlap
                )
                return "<pre>" + esc(render_chase(report)) + "</pre>"
            if arg.lower().startswith("intrabar"):
                # Paired: the same trades graded with the bar order inferred
                # and with the stop always first, so the gap is exactly how
                # much of the ledger rests on that guess.
                from wolf.whatif import compare_intrabar, render_intrabar

                return "<pre>" + esc(render_intrabar(compare_intrabar(self._app.tracker))) + "</pre>"
            if arg.lower().startswith("ladder"):
                return (
                    "<pre>"
                    + esc(render_ladder(compare_ladder_geometry(self._app.tracker)))
                    + "</pre>"
                )
            if arg.lower().startswith("whale"):
                from wolf.whatif import render_whale, whale_report

                # An unwindowed card pools every era the bot has ever run, and
                # the cost gate changed which trades exist at all. Accepts an
                # hour count so one era can be read on its own.
                rest = arg.split(maxsplit=1)[1].strip() if len(arg.split()) > 1 else ""
                try:
                    hours = float(rest) if rest else 0.0
                except ValueError:
                    return "⚠️ Usage: <code>/whatif whale</code> or <code>/whatif whale 48</code>"
                return "<pre>" + esc(render_whale(whale_report(
                    self._app.tracker,
                    round_trip_bps=self._app.settings.round_trip_cost_bps,
                    window_hours=hours,
                ))) + "</pre>"
            if arg.lower().startswith("cost"):
                report = compare_cost_gates(
                    self._app.tracker,
                    round_trip_bps=self._app.settings.round_trip_cost_bps,
                )
                return f"<pre>{esc(render_cost_gates(report))}</pre>"
            report = compare_stop_rules(self._app.tracker)
        except Exception:
            log.exception("What-if comparison failed")
            return "⚠️ What-if failed — see logs."
        return f"<pre>{esc(render(report))}</pre>"

    def _diag(self, arg: str) -> str:
        """The digest the daily report sends, on demand."""
        from wolf.app import ai_status
        from wolf.diagnose import diagnose, render_digest

        try:
            hours = float(arg) if arg else 24.0
        except ValueError:
            return "⚠️ Usage: <code>/diag</code> or <code>/diag 48</code>"
        try:
            digest = render_digest(diagnose(
                self._app.tracker,
                window_hours=hours,
                round_trip_bps=self._app.settings.round_trip_cost_bps,
                taker_fee_bps=self._app.settings.taker_fee_bps,
                max_cost_r=self._app.settings.max_cost_r,
                tp1_banks_win=self._app.settings.tracker.tp1_banks_win,
                state_dir=self._app.settings.state_dir,
                ai_available=ai_status(self._app)["available"],
            ))
        except Exception:
            log.exception("Diagnostics digest failed")
            return "⚠️ Diagnostics failed — see logs."
        return f"<pre>{esc(digest)}</pre>"

    def _jev(self, arg: str) -> str:
        """On-demand TypeSafe Jev evaluator over the diagnostic card (see wolf.jev)."""
        from wolf.app import ai_status
        from wolf.diagnose import diagnose, render_digest
        from wolf.jev import (
            DEFAULT_WINDOW_HOURS,
            JevError,
            ask_diag,
            evaluate_diag,
            render_ask,
            render_eval,
        )

        settings = self._app.settings
        api_key = getattr(settings, "typesafe_api_key", "")
        if not (api_key or "").strip():
            return (
                "⚠️ <code>TYPESAFE_API_KEY</code> belum diset. "
                "Ambil API key dari TypeSafe console, tambahin di Railway Variables, "
                "lalu ketik <code>/jev</code> atau <code>/jev ask &lt;pertanyaan&gt;</code>."
            )

        raw_arg = (arg or "").strip()
        is_ask = raw_arg.lower() == "ask" or raw_arg.lower().startswith("ask ")
        hours = DEFAULT_WINDOW_HOURS
        question = ""
        if is_ask:
            question = raw_arg[3:].strip()
            if not question:
                return "⚠️ Pakai: <code>/jev ask apakah biaya bikin bot rugi?</code>"
        elif raw_arg:
            try:
                hours = float(raw_arg)
            except ValueError:
                return (
                    "⚠️ Pakai: <code>/jev</code>, <code>/jev 720</code>, "
                    "atau <code>/jev ask &lt;pertanyaan&gt;</code>"
                )

        try:
            diag = diagnose(
                self._app.tracker,
                window_hours=hours,
                round_trip_bps=settings.round_trip_cost_bps,
                taker_fee_bps=settings.taker_fee_bps,
                max_cost_r=settings.max_cost_r,
                tp1_banks_win=settings.tracker.tp1_banks_win,
                state_dir=settings.state_dir,
                ai_available=ai_status(self._app)["available"],
            )
            digest = render_digest(diag)
        except Exception:
            log.exception("Diagnostics build failed for /jev")
            return "⚠️ Gagal bikin kartu diagnostik — see logs."

        model = getattr(settings, "typesafe_model", "jev-latest")
        base_url = getattr(settings, "typesafe_base_url", "https://api.typesafe.ai")
        try:
            if is_ask:
                rep = ask_diag(question, digest, hours, api_key=api_key, model=model, base_url=base_url)
                return f"<pre>{esc(render_ask(rep))}</pre>"
            rep = evaluate_diag(diag, digest, api_key=api_key, model=model, base_url=base_url)
            return f"<pre>{esc(render_eval(rep))}</pre>"
        except JevError as exc:
            return f"⚠️ Jev error: <code>{esc(str(exc))}</code>"
        except Exception:
            log.exception("Jev evaluation failed")
            return "⚠️ Jev gagal — see logs."

    def _rebank(self, arg: str) -> str:
        """Re-book timeout outcomes that banked a rung, from the chat.

        The only command here that writes. Every other one reads, so the
        router has never had to care about a typo; this one does, and the
        guard is the shape of the argument rather than a flag: a bare
        ``/rebank`` reports what would move and ``confirm`` is the one word
        that writes. A short flag would be a keystroke away from a rewritten
        ledger on a phone keyboard.

        It runs against the live state directory, which is the reason it
        exists as a command at all: the same job started from a laptop reads
        whatever ``STATE_DIR`` resolves to there, finds nothing, and reports a
        clean ledger. The path is printed so that cannot pass unnoticed.
        """
        from wolf.rebank import rebank_outcomes, render

        arg = (arg or "").strip().lower()
        if arg.startswith("repair"):
            return self._rebank_repair(arg[len("repair"):].split())
        if arg and arg != "confirm":
            return (
                "⚠️ Usage: <code>/rebank</code> (dry run) or "
                "<code>/rebank confirm</code> (writes)"
            )
        try:
            report = rebank_outcomes(
                self._app.store,
                self._app.settings.tracker,
                start_balance=self._app.settings.paper_start_balance,
                risk_pct=self._app.settings.paper_risk_pct,
                dry_run=arg != "confirm",
            )
        except Exception:
            log.exception("Rebank failed")
            return "⚠️ Rebank failed — see logs."

        out = f"<pre>{esc(render(report))}</pre>"
        if report["dry_run"] and report["rebooked"]:
            out += "\n<code>/rebank confirm</code> to write."
        elif not report["dry_run"] and report["rebooked"]:
            # The balance moved, so the two commands that quote it are now
            # showing a figure from before the correction.
            out += "\nRe-read <code>/paper</code> and <code>/diag</code> — both quoted a PnL for a position size those trades did not have."
        return out

    def _rebank_repair(self, parts: list[str]) -> str:
        """Undo a balance the backfill replayed over a truncated outcome log.

        Reached from a chat because the alternative is a CLI on a machine the
        owner may not be near, and the figures it needs are in the backfill's
        own report, which is in the chat already. Both are required rather
        than defaulted: the balance to correct from is only knowable from that
        report, and the row count is the assertion that the rows are still on
        disk.
        """
        from wolf.rebank import render_repair, repair_balance, repair_balance_from_delta

        usage = (
            "⚠️ Usage: <code>/rebank repair &lt;balance-before&gt; &lt;rows or r_delta&gt;</code>\n"
            "Both figures come from the backfill's own report:\n"
            "<code>/rebank repair 2562.58 36</code> — exact, while the rows survive\n"
            "<code>/rebank repair 2562.58 -2.303</code> — estimate, once they have rotated out\n"
            "Add <code>confirm</code> to write."
        )
        confirm = bool(parts) and parts[-1].lower() == "confirm"
        if confirm:
            parts = parts[:-1]
        if len(parts) != 2:
            return usage
        # A whole number is the row count the report printed; anything else is
        # its r_delta. The two cannot be confused: a count is a positive
        # integer and an r_delta is a signed decimal — "36" versus "-2.303".
        try:
            before = float(parts[0].replace(",", ""))
            second = parts[1]
            count = int(second) if second.isdigit() else None
            r_delta = None if count is not None else float(second.rstrip("r"))
        except ValueError:
            return usage
        if before <= 0 or (count is not None and count <= 0):
            return usage
        try:
            if count is not None:
                report = repair_balance(
                    self._app.store, before, count=count,
                    settings=self._app.settings.tracker,
                    start_balance=self._app.settings.paper_start_balance,
                    risk_pct=self._app.settings.paper_risk_pct,
                    dry_run=not confirm,
                )
            else:
                report = repair_balance_from_delta(
                    self._app.store, before, r_delta,
                    start_balance=self._app.settings.paper_start_balance,
                    risk_pct=self._app.settings.paper_risk_pct,
                    dry_run=not confirm,
                )
        except Exception:
            log.exception("Rebank repair failed")
            return "⚠️ Repair failed — see logs."

        out = f"<pre>{esc(render_repair(report))}</pre>"
        if report.get("error"):
            # The exact path has nothing left to read. Say what to do instead
            # rather than leaving a refusal with no way forward.
            return out + (
                "\nThe corrected rows have rotated out. Use the r_delta from the "
                "backfill's report instead, e.g. "
                f"<code>/rebank repair {parts[0]} -2.303</code>"
            )
        if report["dry_run"]:
            out += (f"\n<code>/rebank repair {parts[0]} {parts[1]} confirm</code> "
                    f"to write.")
        else:
            out += "\nRe-read <code>/paper</code>."
        return out

    def _tested(self) -> str:
        """The register of questions already settled.

        Reachable from Telegram because that is where the idea gets proposed
        again. A registry only ever pays off at the moment somebody is about to
        re-run a test, and at that moment nobody is going to open the repo.
        """
        from wolf.hypotheses import RegistryError, load, render

        try:
            return f"<pre>{esc(render(load()))}</pre>"
        except RegistryError as exc:
            # Named rather than swallowed: a registry that renders as empty
            # reads as "nothing has been tried", which is the one wrong answer
            # this command can give.
            log.warning("Hypothesis registry unreadable: %s", exc)
            return f"⚠️ Hypothesis registry unreadable — {esc(str(exc))}"

    def _calc(self, arg: str) -> str:
        parts = arg.split()
        if not parts:
            return "⚠️ Usage: <code>/calc BTC 500</code> (coin + your balance in USD)"
        analyze = getattr(self._app, "analyze", None)
        if analyze is None:
            return "⚠️ Sizing unavailable."
        symbol = normalize_symbol(parts[0])
        acct = getattr(self._app, "account", None)
        default_bal = acct.balance if acct is not None else 1000.0
        try:
            balance = float(parts[1]) if len(parts) > 1 else default_bal
        except ValueError:
            return "⚠️ Balance must be a number, e.g. <code>/calc BTC 500</code>"
        if balance <= 0:
            return "⚠️ Balance must be positive."

        cand = analyze.latest_setup(symbol)
        if cand is None:
            return f"➖ No active setup on <b>{esc(symbol)}</b> to size right now."
        risk = self._app.settings.risk
        plan = build_plan(
            cand.entry_price, cand.sl, cand.direction == "LONG", balance,
            self._app.settings.paper_risk_pct,
            max_leverage=risk.max_leverage,
            mmr=risk.maintenance_margin_rate,
            buffer=risk.liq_safety_buffer,
            round_trip_bps=getattr(self._app.settings, "round_trip_cost_bps", 0.0),
            tp=cand.tp,
        )
        if plan is None:
            return f"⚠️ Could not size <b>{esc(symbol)}</b> (bad geometry)."
        emoji = "🟢" if cand.direction == "LONG" else "🔴"
        head = (
            f"{emoji} <b>{esc(symbol)} {esc(cand.direction)}</b> · {esc(cand.strategy)}\n"
            f"Entry <code>{fmt_price(cand.entry_price)}</code> · "
            f"SL <code>{fmt_price(cand.sl)}</code> · TP <code>{fmt_price(cand.tp)}</code>\n{DIVIDER}\n"
        )
        return head + render_plan(plan, balance, fmt_price)

    # ── builders ─────────────────────────────────────────────────────────
    def _stats(self) -> str:
        s = self._app.tracker.stats()
        return (
            f"📊 <b>STATS</b>\n{DIVIDER}\n"
            f"✅ {s.get('wins', 0)} / 🛑 {s.get('losses', 0)} · WR {s.get('win_rate', 0)}%\n"
            f"💰 Avg PnL {s.get('avg_pnl_pct', 0):+.2f}% · 🔵 Active {s.get('active', 0)} "
            f"· Graded {s.get('total_graded', 0)}"
        )

    def _paper(self) -> str:
        acct = getattr(self._app, "account", None)
        if acct is None:
            return "Paper trading is disabled."
        p = acct.summary()
        lines = [
            f"🏦 <b>PAPER ACCOUNT</b>\n{DIVIDER}",
            f"Balance <b>{p['balance']:,.2f}</b> USD ({p['return_pct']:+.2f}%) "
            f"— <i>gross, no fees charged</i>",
            f"Peak {p['peak']:,.2f} · Max DD {p['max_drawdown_pct']:.2f}%",
            f"Trades {p['trades']} · Realized {p['realized']:+.2f} USD",
        ]
        if "net_balance" in p:
            lines.append(
                f"💸 Net of {p['net_cost_bps']:g}bps: <b>{p['net_balance']:,.2f}</b> USD "
                f"({p['net_return_pct']:+.2f}%) since {p['net_since']}, "
                f"{p['net_trades']} trades — gross {p['gross_return_since_pct']:+.2f}% "
                f"over the same trades"
            )
        else:
            lines.append("💸 Net balance starts on the next resolved trade.")
        try:
            from wolf.montecarlo import ledger_path

            led = ledger_path(
                self._app.tracker.outcomes(),
                risk_pct=self._app.settings.paper_risk_pct,
                round_trip_bps=self._app.settings.round_trip_cost_bps,
            )
        except Exception:
            log.debug("Ledger path for /paper failed", exc_info=True)
            led = None
        if led:
            lines.append(
                f"📒 Ledger {led['first_day']} → {led['last_day']}, {led['trades']} trades: "
                f"gross {led['gross_pct']:+.1f}% · <b>net {led['net_pct']:+.1f}%</b> "
                f"(max DD {led['net_max_dd']:.1f}%)"
            )
        return "\n".join(lines)

    def _bbtest(self, arg: str) -> str:
        """Backtest the Bollinger dip rule from the owner's video (see wolf.bbtest)."""
        from wolf.bbtest import DEFAULT_SYMBOLS, backtest, render

        symbols = DEFAULT_SYMBOLS
        if arg:
            sym = arg.split()[0].upper()
            symbols = (sym if sym.endswith("USDT") else f"{sym}USDT",)
        try:
            report = backtest(symbols, client=getattr(self._app, "client", None),
                              cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Bollinger backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(render(report))}</pre>"

    def _ewtest(self, arg: str) -> str:
        """Backtest the Elliott Wave 2→3 entry offline (see wolf.ewtest)."""
        from wolf import ewtest

        symbols = ewtest.DEFAULT_SYMBOLS
        if arg:
            sym = arg.split()[0].upper()
            symbols = (sym if sym.endswith("USDT") else f"{sym}USDT",)
        try:
            report = ewtest.backtest(symbols, client=getattr(self._app, "client", None),
                                     cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Elliott Wave backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(ewtest.render(report))}</pre>"

    def _ichitest(self, arg: str) -> str:
        """Backtest the two textbook Ichimoku entries offline (see wolf.ichitest)."""
        from wolf import ichitest

        symbols = ichitest.DEFAULT_SYMBOLS
        if arg:
            sym = arg.split()[0].upper()
            symbols = (sym if sym.endswith("USDT") else f"{sym}USDT",)
        try:
            report = ichitest.backtest(symbols, client=getattr(self._app, "client", None),
                                       cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Ichimoku backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(ichitest.render(report))}</pre>"

    def _ob(self, arg: str) -> str:
        """Record one OpenBot agent call (see wolf.openbot)."""
        ledger = getattr(self._app, "openbot", None)
        if ledger is None:
            return "OpenBot is off (OPENBOT_ENABLED=false)."
        from wolf.openbot import parse_command
        try:
            kw = parse_command(arg)
        except ValueError as exc:
            return f"⚠️ {esc(str(exc))}"
        try:
            out = ledger.submit(source="telegram", **kw)
        except Exception:
            log.exception("openbot submit failed")
            return "⚠️ OpenBot call failed — see logs."
        if out.get("refused"):
            return f"❌ Ditolak ({esc(out['refused'])}): {esc(out['detail'])}"
        return (f"✅ Tercatat {esc(out['symbol'])} {'LONG' if out['long'] else 'SHORT'} "
                f"entry {out['entry']:g} · SL {out['risk_pct']:.2f}% · {out['rr']:.2f}R")

    def _openbot(self) -> str:
        ledger = getattr(self._app, "openbot", None)
        if ledger is None:
            return "OpenBot is off (OPENBOT_ENABLED=false)."
        try:
            return f"<pre>{esc(ledger.card())}</pre>"
        except Exception:
            log.exception("openbot card failed")
            return "⚠️ OpenBot card failed — see logs."

    def _v2(self) -> str:
        """The v2 forward paper run's card (see wolf.v2)."""
        engine = getattr(self._app, "v2", None)
        if engine is None:
            return "v2 is off (V2_ENABLED=false)."
        try:
            return f"<pre>{esc(engine.card())}</pre>"
        except Exception:
            log.exception("v2 card failed")
            return "⚠️ v2 card failed — see logs."

    def _sweeptest(self) -> str:
        """Trend-pullback sweep from a Threads screenshot (see wolf.sweeptest)."""
        from wolf import sweeptest

        try:
            report = sweeptest.backtest(client=getattr(self._app, "client", None),
                                        cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Sweep backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(sweeptest.render(report))}</pre>"

    def _zonetest(self) -> str:
        """Naive daily zones: coverage and the zone fade (see wolf.zonetest)."""
        from wolf import zonetest

        try:
            report = zonetest.backtest(client=getattr(self._app, "client", None),
                                       cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Zone backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(zonetest.render(report))}</pre>"

    def _addtest(self) -> str:
        """Paired test of averaging down on the trend entries (see wolf.addtest)."""
        from wolf import addtest

        try:
            report = addtest.backtest(client=getattr(self._app, "client", None),
                                      cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("ADD backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(addtest.render(report))}</pre>"

    def _holdtest(self) -> str:
        """v2's daily breakout vs holding while BTC is above its mean (see wolf.holdtest)."""
        from wolf import holdtest

        try:
            report = holdtest.backtest(client=getattr(self._app, "client", None))
        except Exception:
            log.exception("Hold backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(holdtest.render(report))}</pre>"

    def _fundtest(self) -> str:
        """Offline walk-forward funding-rate farming test (see wolf.fundtest)."""
        from wolf import fundtest

        try:
            report = fundtest.backtest()
        except Exception:
            log.exception("Funding backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(fundtest.render(report))}</pre>"

    def _carrytest(self, arg: str = "") -> str:
        """Offline Engine 1 beta-neutral carry backtest (+ optional Binance archive / Jev audit)."""
        from pathlib import Path
        from wolf import carrytest

        tokens = [t.lower() for t in (arg or "").split() if t.strip()]
        source = "okx"
        months = 24
        use_jev = False
        usage = "⚠️ Pakai: <code>/carrytest</code>, <code>/carrytest jev</code>, atau <code>/carrytest binance [bulan] [jev]</code>"

        idx = 0
        if idx < len(tokens) and tokens[idx] == "binance":
            source = "binance"
            idx += 1
            if idx < len(tokens) and tokens[idx].isdigit():
                months = max(6, min(60, int(tokens[idx])))
                idx += 1
        if idx < len(tokens) and tokens[idx] == "jev":
            use_jev = True
            idx += 1
        if idx != len(tokens):
            return usage

        settings = getattr(self._app, "settings", None)
        cache_dir = None
        if source == "binance":
            state_dir = getattr(settings, "state_dir", "") if settings is not None else ""
            if state_dir:
                cache_dir = Path(state_dir) / "binance_archive"

        try:
            if source == "binance":
                report = carrytest.backtest(source="binance", months=months, cache_dir=cache_dir)
            else:
                report = carrytest.backtest()
        except Exception:
            log.exception("Carry backtest failed")
            return "⚠️ Carry backtest failed — see logs."

        card = carrytest.render(report)
        if not use_jev or report.get("error"):
            return f"<pre>{esc(card)}</pre>"

        from wolf.jev import JevError, evaluate_carry, render_carry_eval

        api_key = getattr(settings, "typesafe_api_key", "")
        if not (api_key or "").strip():
            return (
                f"<pre>{esc(card)}</pre>\n"
                "⚠️ <code>TYPESAFE_API_KEY</code> belum diset untuk audit Jev."
            )
        model = getattr(settings, "typesafe_model", "jev-latest")
        base_url = getattr(settings, "typesafe_base_url", "https://api.typesafe.ai")
        try:
            jrep = evaluate_carry(report, card, api_key=api_key, model=model, base_url=base_url)
            audit = render_carry_eval(jrep)
        except JevError as exc:
            return f"<pre>{esc(card)}</pre>\n⚠️ Jev gagal audit: {esc(str(exc))}"
        except Exception:
            log.exception("Jev carry audit failed")
            return f"<pre>{esc(card)}</pre>\n⚠️ Jev gagal audit — see logs."
        return f"<pre>{esc(card)}\n\n{esc(audit)}</pre>"

    def _dsr(self, arg: str = "") -> str:
        """Check whether an annualized Sharpe survives Deflated Sharpe Ratio."""
        import math
        from wolf.hypotheses import RegistryError, strategy_trial_count
        from wolf.stats import deflated_sharpe_from_stats

        usage = (
            "⚠️ Pakai: <code>/dsr &lt;sharpe_tahunan&gt; &lt;hari&gt; [N_percobaan]</code>\n"
            "Contoh: <code>/dsr 2.0 365</code> (N default diambil dari <code>/tested</code>)"
        )
        parts = (arg or "").split()
        if len(parts) not in (2, 3):
            return usage
        try:
            sharpe_ann = float(parts[0])
            days = int(parts[1])
            n_trials = int(parts[2]) if len(parts) == 3 else None
        except ValueError:
            return usage
        if not math.isfinite(sharpe_ann) or days < 3 or (n_trials is not None and n_trials < 1):
            return usage

        source_txt = "manual"
        if n_trials is None:
            try:
                n_trials = strategy_trial_count()
                source_txt = "registry /tested"
            except RegistryError as exc:
                return f"⚠️ Registry tidak terbaca: {esc(str(exc))}"

        sr_daily = sharpe_ann / math.sqrt(365.0)
        res = deflated_sharpe_from_stats(
            sr_daily, days, n_trials, periods_per_year=365.0
        )
        if not res["valid"]:
            return "⚠️ Input tidak valid untuk perhitungan DSR."

        verdict = "PASS" if res["passes_95"] else "FAIL"
        t_mark = "OK" if res["passes_t3"] else "LOW"
        lines = [
            f"DSR CHECK | {verdict} (bar >=95%)",
            f"input    Sharpe {sharpe_ann:+.2f}/th · {days} hari · N={n_trials} ({source_txt})",
            f"luck bar min SR* {res['sr0_annual']:+.2f}/th (ekspektasi max dari noise murni)",
            f"t-stat   {res['t_stat']:+.2f} [{t_mark}] (bar >=3.0 untuk edge baru)",
            f"DSR      {res['dsr'] * 100:.1f}% (z={res['z_score']:+.2f})",
            "note     Asumsi return harian mendekati normal (skew=0, kurt=3).",
        ]
        return f"<pre>{esc(chr(10).join(lines))}</pre>"

    def _mood(self) -> str:
        """Current BTC 1h 4-state market mood reading (monitor only)."""
        from wolf.mood import render_mood

        provider = getattr(self._app, "mood_provider", None)
        if provider is None:
            return "⚠️ Mood monitor belum aktif."
        try:
            reading = provider.read(force=True)
            switches = provider.switches()
            sym = getattr(getattr(getattr(self._app, "settings", None), "risk", None), "regime_symbol", "BTCUSDT")
        except Exception:
            log.exception("Mood read failed")
            return "⚠️ Gagal membaca mood market — see logs."
        return f"<pre>{esc(render_mood(reading, switches, symbol=sym))}</pre>"

    def _lowtftest(self, arg: str) -> str:
        """v2's rule bar for bar on 1h or 15m, offline (see wolf.lowtftest)."""
        from wolf import lowtftest

        tf = (arg or "").strip().lower()
        if tf not in lowtftest.FRAMES:
            return f"Pakai <code>/trendtest 1h</code>, <code>/trendtest 15m</code> atau <code>/trendtest 1d</code> (bukan {esc(tf)})."
        try:
            report = lowtftest.backtest(tf, client=getattr(self._app, "client", None),
                                        cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Low-timeframe backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(lowtftest.render(report))}</pre>"

    def _trendtest(self) -> str:
        """Backtest the two new-strategy candidates offline (see wolf.trendtest).

        Always the whole basket: relative momentum ranks coins against each
        other, so a one-coin run has nothing to rank.
        """
        from wolf import trendtest

        try:
            report = trendtest.backtest(client=getattr(self._app, "client", None),
                                        cost_bps=self._app.settings.round_trip_cost_bps)
        except Exception:
            log.exception("Trend backtest failed")
            return "⚠️ Backtest failed — see logs."
        return f"<pre>{esc(trendtest.render(report))}</pre>"

    def _excursion(self, arg: str) -> str:
        """Best and worst point of each resolved trade's path, in R."""
        from wolf.excursion import excursions, render

        try:
            hours = float(arg) if arg else 0.0
        except ValueError:
            return "⚠️ Usage: <code>/mae</code> or <code>/mae 168</code>"
        try:
            report = excursions(self._app.tracker.outcomes(), window_hours=hours)
        except Exception:
            log.exception("Excursion card failed")
            return "⚠️ MAE card failed — see logs."
        return f"<pre>{esc(render(report))}</pre>"

    def _beta(self, arg: str) -> str:
        """Split each trade's R into BTC's move under it and the rest."""
        from wolf.beta import beta_report, render

        try:
            hours = float(arg) if arg else 0.0
        except ValueError:
            return "⚠️ Usage: <code>/beta</code> or <code>/beta 168</code>"
        try:
            report = beta_report(
                self._app.tracker.outcomes(), self._app.tracker._client,
                round_trip_bps=self._app.settings.round_trip_cost_bps,
                window_hours=hours,
            )
        except Exception:
            log.exception("Beta card failed")
            return "⚠️ Beta card failed — see logs."
        return f"<pre>{esc(render(report))}</pre>"

    def _montecarlo(self, arg: str) -> str:
        """Deal the ledger's days again to show the bad run before it arrives."""
        from wolf.montecarlo import render, simulate

        settings = self._app.settings
        try:
            report = simulate(
                self._app.tracker.outcomes(),
                risk_pct=settings.paper_risk_pct,
                round_trip_bps=settings.round_trip_cost_bps,
                strategy=arg.split()[0] if arg else None,
            )
        except Exception:
            log.exception("Monte Carlo failed")
            return "⚠️ Monte Carlo failed — see logs."
        return f"<pre>{esc(render(report))}</pre>"

    def _learning(self) -> str:
        learning = getattr(self._app, "learning", None)
        if learning is None:
            return "Learning is disabled."
        snap = learning.snapshot()
        lines = [f"🧠 <b>LEARNING</b>\n{DIVIDER}"]
        strat = snap.get("strategies", {})
        if not strat:
            lines.append("No history yet.")
        for name, b in sorted(strat.items(), key=lambda kv: -kv[1]["win_rate"]):
            lines.append(f"• {esc(name)} {b['win_rate']:.0f}% ({b['trades']} trades, {b['avg_r']:+.2f}R)")
        if snap.get("blacklist"):
            lines.append(f"⛔ Blacklist: {esc(', '.join(snap['blacklist']))}")
        return "\n".join(lines)

    def _rank(self) -> str:
        """The conviction ranking on demand, answered in the room asked from.

        Returned as text rather than posted to the High-Conviction topic: the
        scheduled job owns that room, and a reply that lands somewhere the
        asker is not looking reads as no reply at all. Forced, so asking twice
        answers twice — and deliberately not remembered, because this reply is
        not what is on that board and must not suppress the next post to it.
        """
        ranker = getattr(self._app, "conviction", None)
        if ranker is None:
            return ("⚠️ Conviction ranking is off. Set "
                    "<code>CONVICTION_RANKING_ENABLED=true</code> to enable it.")
        card = ranker.build(force=True, remember=False)
        if not card:
            return ("Nothing to rank right now — too few live signals, or none "
                    "the AI would take.")
        return card

    def _active(self) -> str:
        signals = self._app.tracker.active_signals()
        if not signals:
            return "No open signals."
        lines = [f"🔵 <b>OPEN SIGNALS ({len(signals)})</b>\n{DIVIDER}"]
        for s in signals[:20]:
            lines.append(f"• {esc(s.symbol)} {esc(s.direction)} · {esc(s.strategy)} · {esc(s.status)}")
        return "\n".join(lines)
