"""Unit tests for wolf.squeezetest offline backtest."""

from __future__ import annotations

from wolf.models import Candle
from wolf.squeezetest import (
    BAR_5M_MS,
    _CausalMultiTFSMA,
    is_pullback_up,
    render_report,
    run_backtest,
    simulate_symbol,
    summarize,
)


def _make_series(closes: list[float], *, start_ms: int = 0) -> list[Candle]:
    out: list[Candle] = []
    for i, c in enumerate(closes):
        out.append(
            Candle(
                time=start_ms + i * BAR_5M_MS,
                open=c,
                high=c * 1.002,
                low=c * 0.998,
                close=c,
                volume=1000.0,
            )
        )
    return out


def test_causal_multitf_sma_waits_for_closed_htf_bars():
    mtf = _CausalMultiTFSMA(period=2)
    # Need 2 closed 1h bars (24 x 5m bars) before 1h SMA is ready; on the 25th
    # bar (bucket 2 starts) the 2nd 1h close is pushed.
    states = [mtf.step(c) for c in _make_series([100.0] * 24)]
    assert all(s is None for s in states)
    s25 = mtf.step(_make_series([100.0], start_ms=24 * BAR_5M_MS)[0])
    assert s25 is not None
    assert s25 == (False, False, False, False)


def test_pullback_up_helper():
    assert is_pullback_up((False, False, True, True)) is True
    assert is_pullback_up((True, True, True, True)) is False
    assert is_pullback_up(None) is False


def test_simulate_symbol_funding_filter_and_cost():
    # Build a synthetic series with a gentle uptrend then a short dip so
    # 15m/1h SMA stay below price while 5m/10m SMA sit above price.
    closes = [100.0] * 24 + [105.0] * 12 + [104.0, 103.5, 103.0, 103.2, 103.4, 103.6]
    # Add post-entry rally hitting +4% (2R on 2% stop).
    closes += [104.0 + i * 0.6 for i in range(1, 20)]
    candles = _make_series(closes)

    # Without crowded-short funding gate: Variant A should be able to fire.
    trades_a = simulate_symbol(
        "TESTUSDT",
        candles,
        funding=[(0, 0.0001)],  # positive funding
        variant="SMA100_ONLY",
        require_crowded_short=False,
        sma_period=2,
        stop_pct=2.0,
        target_r=2.0,
        max_hold_bars=20,
        cost_bps=20.0,
    )
    # With negative funding required, positive funding blocks all entries.
    trades_b_blocked = simulate_symbol(
        "TESTUSDT",
        candles,
        funding=[(0, 0.0001)],
        variant="SMA100_CROWDED_SHORT",
        require_crowded_short=True,
        funding_max=-0.0005,
        sma_period=2,
        stop_pct=2.0,
        target_r=2.0,
        max_hold_bars=20,
        cost_bps=20.0,
    )
    assert trades_b_blocked == []

    # Negative funding strictly before signal enables Variant B identically.
    trades_b_open = simulate_symbol(
        "TESTUSDT",
        candles,
        funding=[(0, -0.0010)],
        variant="SMA100_CROWDED_SHORT",
        require_crowded_short=True,
        funding_max=-0.0005,
        sma_period=2,
        stop_pct=2.0,
        target_r=2.0,
        max_hold_bars=20,
        cost_bps=20.0,
    )
    assert len(trades_b_open) == len(trades_a)
    for ta, tb in zip(trades_a, trades_b_open):
        assert ta.cost_r == 0.1  # 20bps / 2.0% stop = 0.10R
        assert ta.net_r == ta.gross_r - ta.cost_r
        assert tb.funding_at_entry == -0.0010


def test_stop_first_tie_breaking():
    closes = [100.0] * 24 + [105.0] * 12 + [104.0, 103.5, 103.0]
    candles = _make_series(closes)
    # Next bar after signal straddles both stop (-2%) and target (+4%).
    t_next = len(candles) * BAR_5M_MS
    candles.append(Candle(time=t_next, open=103.0, high=110.0, low=99.0, close=108.0, volume=1000.0))
    candles.append(Candle(time=t_next + BAR_5M_MS, open=108.0, high=109.0, low=107.0, close=108.0, volume=1000.0))
    trades = simulate_symbol(
        "STRADDLE",
        candles,
        sma_period=2,
        stop_pct=2.0,
        target_r=2.0,
        max_hold_bars=5,
        cost_bps=20.0,
    )
    for tr in trades:
        if tr.entry_time == t_next:
            assert tr.exit_reason == "STOP"
            assert tr.gross_r == -1.0


def test_render_report_and_run_backtest_empty():
    summaries = run_backtest({})
    assert len(summaries) == 2
    txt = render_report(
        summaries,
        months=6,
        symbols=[],
        stop_pct=2.0,
        target_r=2.0,
        cost_bps=20.0,
        funding_max=-0.0005,
    )
    assert "SMA100_ONLY" in txt
    assert "SMA100_CROWDED_SHORT" in txt
    assert summarize("EMPTY", []).trades == 0
