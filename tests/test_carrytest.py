"""Tests for wolf/carrytest.py, /carrytest, and /carrytest jev."""

from __future__ import annotations

import math
import random
from types import SimpleNamespace

from wolf import carrytest as ct
from wolf import jev
from wolf.config import Settings
from wolf.notify.commands import CommandRouter


def _synthetic_basket(
    *,
    n_coins: int = 16,
    n_days: int = 110,
    cross_spread: float = 0.0012,
    price_vol: float = 0.02,
    seed: int = 7,
) -> dict:
    rng = random.Random(seed)
    start_ms = 1_700_000_000_000 - (1_700_000_000_000 % ct.DAY_MS)
    coins = [ct.BTC_INST] + [f"ALT{i}-USDT-SWAP" for i in range(1, n_coins)]
    btc_shocks = [rng.gauss(0.0, price_vol) for _ in range(n_days)]

    out = {}
    for idx, c in enumerate(coins):
        px = 100.0
        candles = []
        beta = 1.0 if idx == 0 else rng.uniform(0.8, 1.4)
        for d in range(n_days):
            if idx == 0:
                ret = btc_shocks[d]
            else:
                idio = rng.gauss(0.0, price_vol * 0.25)
                ret = beta * 0.8 * btc_shocks[d] + idio
            px *= max(1.0 + ret, 0.2)
            candles.append((start_ms + d * ct.DAY_MS, px))

        coin_mean = cross_spread * (2.0 * idx / max(n_coins - 1, 1) - 1.0)
        funding = []
        for s in range(n_days * 3):
            rate = coin_mean + rng.gauss(0.0, 0.00015)
            funding.append((start_ms + s * (ct.DAY_MS // 3), rate))
        out[c] = {"candles": candles, "funding": funding}
    return {
        "meta": {"venue": "okx", "universe_count": n_coins, "fetched_coins": n_coins, "rate_limited": False},
        "coins": out,
    }


def test_beta_neutral_weights_respect_coin_cap_and_unit_gross():
    shorts = ["A", "B", "C", "D", "E"]
    longs = ["F", "G", "H", "I", "J"]
    vols = {c: 0.02 + 0.005 * i for i, c in enumerate(shorts + longs)}
    betas = {c: (1.5 if c in shorts else 0.75) for c in shorts + longs}
    w = ct._build_beta_neutral_weights(shorts, longs, vols, betas, max_weight=0.15)
    assert all(w[c] < 0 for c in shorts)
    assert all(w[c] > 0 for c in longs)
    assert max(abs(v) for v in w.values()) <= 0.15 + 1e-9
    assert sum(abs(v) for v in w.values()) <= 1.0 + 1e-9
    net_beta = sum(w[c] * betas[c] for c in w)
    assert abs(net_beta) < 0.25


def test_evaluate_marks_true_cross_sectional_carry_alive_with_funding_dominant():
    data = _synthetic_basket(cross_spread=0.0014, price_vol=0.015, seed=11)
    rep = ct.evaluate(data, draws=60, seed=42)
    assert rep["error"] == ""
    assert rep["verdict"] == "ALIVE"
    assert rep["main"]["funding_pnl_pct"] > 0
    assert rep["main"]["funding_share"] >= 0.50
    assert rep["stress_2x"]["total_net_pct"] > 0
    assert rep["drop_top3"]["total_net_pct"] > 0
    assert rep["baseline"]["beats_pct"] >= 97.5
    assert abs(rep["main"]["realized_beta"]) < 0.35

    card = ct.render(rep)
    assert "CARRY-TEST" in card
    assert "verdict  ALIVE" in card
    assert "PROVE    funding" in card
    assert "BREAK    2x cost" in card
    assert "killbrd" in card


def test_evaluate_rejects_price_driven_profit_when_funding_is_zero():
    # Give high-ranked coins falling prices (so shorting them profits from PRICE,
    # not funding) while funding itself barely clears the cost filter.
    data = _synthetic_basket(cross_spread=0.0, price_vol=0.005, seed=99)
    rng = random.Random(123)
    start_ms = data["coins"][ct.BTC_INST]["candles"][0][0]
    n_days = len(data["coins"][ct.BTC_INST]["candles"])
    for idx, (coin, payload) in enumerate(sorted(data["coins"].items())):
        if coin == ct.BTC_INST:
            continue
        is_high = idx >= 11
        # Mild funding spread (clears cost filter) overwhelmed by strong price drift
        drift = -0.008 if is_high else 0.008
        px = 100.0
        candles = []
        for d in range(n_days):
            px *= 1.0 + drift + rng.gauss(0.0, 0.004)
            candles.append((start_ms + d * ct.DAY_MS, px))
        payload["candles"] = candles
        payload["funding"] = [
            (start_ms + s * (ct.DAY_MS // 3), 0.0003 if is_high else -0.0003)
            for s in range(n_days * 3)
        ]
    rep = ct.evaluate(data, draws=40, seed=42)
    assert rep["verdict"] == "DEAD"
    assert rep["main"]["price_pnl_pct"] > rep["main"]["funding_pnl_pct"]
    assert any("funding share" in r for r in rep["fail_reasons"])


def test_evaluate_returns_inconclusive_when_too_few_coins():
    data = _synthetic_basket(n_coins=10, n_days=100, cross_spread=0.0015, seed=3)
    rep = ct.evaluate(data, draws=30, seed=42)
    assert rep["verdict"] == "INCONCLUSIVE"
    assert any("coins" in r for r in rep["fail_reasons"])


def test_okx_fetchers_parse_payloads_and_stop_cleanly_on_rate_limit():
    class _Resp:
        def __init__(self, code, body):
            self.status_code = code
            self._body = body

        def json(self):
            return self._body

    class _Sess:
        def __init__(self, responses):
            self._responses = list(responses)

        def get(self, url, params=None, timeout=None, headers=None):
            return self._responses.pop(0)

    # Universe ranking keeps BTC-USDT-SWAP and sorts by 24h notional.
    sess = _Sess([
        _Resp(200, {
            "data": [
                {"instId": "ETH-USDT-SWAP", "last": "3000", "volCcy24h": "1000"},
                {"instId": "BTC-USDT-SWAP", "last": "90000", "volCcy24h": "200"},
                {"instId": "SOL-USD-SWAP", "last": "200", "volCcy24h": "999999"},  # non-USDT ignored
            ]
        })
    ])
    picks, blocked = ct.fetch_okx_universe(sess, top_n=2)
    assert not blocked
    assert picks == ["BTC-USDT-SWAP", "ETH-USDT-SWAP"]

    # Rate limit returns blocked=True immediately.
    sess_rl = _Sess([_Resp(429, {"msg": "Too Many Requests"})])
    rows, blk = ct.fetch_okx_funding(sess_rl, "BTC-USDT-SWAP", 0, 10_000)
    assert rows == [] and blk is True


def test_carrytest_command_and_jev_audit_route_cleanly(monkeypatch):
    data = _synthetic_basket(cross_spread=0.0014, price_vol=0.015, seed=11)
    rep = ct.evaluate(data, draws=30, seed=42)
    monkeypatch.setattr(ct, "backtest", lambda **kw: rep)

    class _FakeResp:
        status_code = 200
        text = ""

        def json(self):
            return {
                "model": "jev-1.16.0",
                "answers": {
                    "net_positive": {"type": "noul", "noul": 0.95},
                    "funding_drives_profit": {"type": "noul", "noul": 0.92},
                    "survives_2x_cost": {"type": "noul", "noul": 0.91},
                    "survives_drop_top3": {"type": "noul", "noul": 0.89},
                    "both_halves_positive": {"type": "noul", "noul": 0.94},
                    "beats_random_null": {"type": "noul", "noul": 0.96},
                    "carry_verdict": {"type": "choice", "choice": "ALIVE", "confidence": 0.93},
                },
                "usage": {"input_tokens": 380},
            }

    class _FakeSess:
        def post(self, *a, **kw):
            return _FakeResp()

    orig_eval = jev.evaluate_carry
    monkeypatch.setattr(
        jev,
        "evaluate_carry",
        lambda r, txt, **kw: orig_eval(r, txt, session=_FakeSess(), **kw),
    )

    app = SimpleNamespace(settings=Settings(typesafe_api_key="ts_key"))
    router = CommandRouter(app)

    plain = router.handle("/carrytest")
    assert plain.startswith("<pre>CARRY-TEST")
    assert "JEV CARRY AUDIT" not in plain

    with_jev = router.handle("/carrytest jev")
    assert "CARRY-TEST" in with_jev
    assert "JEV CARRY AUDIT" in with_jev
    assert "6/6 cocok" in with_jev
    assert "Jev: ALIVE (conf 0.93) | Wolf: ALIVE" in with_jev

    bad = router.handle("/carrytest foo")
    assert "Pakai:" in bad

    app_nokey = SimpleNamespace(settings=Settings(typesafe_api_key=""))
    nokey_out = CommandRouter(app_nokey).handle("/carrytest jev")
    assert "CARRY-TEST" in nokey_out
    assert "TYPESAFE_API_KEY" in nokey_out
