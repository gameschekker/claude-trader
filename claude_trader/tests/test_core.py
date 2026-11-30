from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from trader.config import Settings
from trader.fees import FeeModel
from trader.ledger import Ledger
from trader.models import Account, Position, Proposal, Quote
from trader.risk import DayState, RiskManager
from trader.signals import rank_candidates, snapshot

NOON = datetime(2026, 11, 23, 12, 0)


def S(**kw):
    return Settings.from_dict({"anthropic_api_key": "x", **kw})


def acct(equity=1000, cash=1000, positions=None, bp=None):
    return Account(equity, cash, buying_power=bp if bp is not None else cash,
                   positions=positions or {})


def day(eq=1000):
    return DayState(day_start_equity=eq, high_water_mark=eq)


def good(**kw):
    base = dict(action="BUY", symbol="SAP", entry=100.0, stop=96.0, target=110.0, conviction=0.8)
    base.update(kw)
    return Proposal(**base)


Q = Quote("SAP", 100.0, 99.95, 100.05)


# ------------------------------------------------------------------- fees
def test_fee_minimum_and_percent():
    f = FeeModel()
    assert f.commission(300) == pytest.approx(1.25 + 0.20)
    assert f.commission(10_000) == pytest.approx(5.0 + 1.0)
    assert f.commission(200_000) == pytest.approx(29.0 + 20.0)


def test_small_orders_are_expensive():
    f = FeeModel()
    assert f.round_trip_pct(250) > 0.01      # >1 % Kosten hin+zurück
    assert f.round_trip_pct(1000) < 0.006


# ------------------------------------------------------------------- risk
def test_approves_good_trade_and_sizes_within_limits():
    rm = RiskManager(S())
    d = rm.evaluate(good(), acct(), Q, day(), NOON)
    assert d.approved, d.reasons
    o = d.order
    assert o.qty * o.limit <= 1000 * 0.35
    # Verlust am Stop inkl. Kosten <= 2 % vom Kapital
    assert o.qty * (o.limit - o.stop) + rm.fees.round_trip(o.qty * o.limit) <= 20.0 + 1e-9


def test_no_short_selling():
    d = RiskManager(S()).evaluate(Proposal("SELL", "SAP"), acct(), Q, day(), NOON)
    assert not d.approved and "Leerverkauf" in d.reasons[0]


def test_sell_existing_always_allowed_even_when_halted():
    pos = {"SAP": Position("SAP", 3, 100)}
    st = day(); st.halted = True
    d = RiskManager(S(trading_enabled=False)).evaluate(
        Proposal("SELL", "SAP"), acct(positions=pos), Q, st, NOON)
    assert d.approved and d.order.qty == 3


def test_rejects_when_margin_available_in_live():
    d = RiskManager(S(mode="live")).evaluate(good(), acct(bp=4000), Q, day(), NOON)
    assert not d.approved and any("Hebel" in r for r in d.reasons)


def test_rejects_if_costs_eat_the_edge():
    d = RiskManager(S()).evaluate(good(target=101.6, stop=99.0), acct(), Q, day(), NOON)
    assert not d.approved


def test_rejects_too_small_position():
    # 300 € Konto -> max 105 € Position < 250 € Minimum
    d = RiskManager(S()).evaluate(good(), acct(300, 300), Q, day(300), NOON)
    assert not d.approved and any("Minimum" in r for r in d.reasons)


def test_daily_loss_limit():
    d = RiskManager(S()).evaluate(good(), acct(960, 960), Q, day(1000), NOON)
    assert not d.approved and any("Tagesverlust" in r for r in d.reasons)


def test_drawdown_halts_bot():
    rm = RiskManager(S())
    st = DayState(day_start_equity=850, high_water_mark=1000)
    rm.update_guards(acct(840, 840), st)
    assert st.halted


def test_no_cash_no_trade():
    pos = {"SAP": Position("SAP", 1, 100)}
    d = RiskManager(S()).evaluate(good(symbol="SIE"), acct(1000, 10, pos), Quote("SIE", 100, 99.95, 100.05),
                                  day(), NOON)
    assert not d.approved


def test_profits_are_reinvested_capital_grows():
    rm = RiskManager(S())
    small = rm.evaluate(good(), acct(1000, 1000), Q, day(1000), NOON).order.qty
    big = rm.evaluate(good(), acct(2000, 2000), Q, day(2000), NOON).order.qty
    assert big > small


def test_capital_limit_respected():
    rm = RiskManager(S(capital_limit_eur=1000))
    q = rm.evaluate(good(), acct(5000, 5000), Q, day(5000), NOON).order.qty
    assert q * 100 <= 350


def test_late_entries_blocked():
    d = RiskManager(S()).evaluate(good(), acct(), Q, day(), datetime(2026, 11, 23, 17, 10))
    assert not d.approved


# ---------------------------------------------------------------- signals
def _trend_df(n=120, drift=0.002, seed=1):
    rng = np.random.default_rng(seed)
    c = 100 * np.cumprod(1 + drift + rng.normal(0, 0.01, n))
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": rng.integers(80_000, 120_000, n)})


def test_snapshot_detects_uptrend():
    s = snapshot("SAP", _trend_df())
    assert s.setup in ("trend", "pullback") and s.hint_stop < s.close < s.hint_target


def test_rank_filters_downtrend():
    ranked = rank_candidates({"UP": _trend_df(), "DOWN": _trend_df(drift=-0.004, seed=2)})
    assert [s.symbol for s in ranked] == ["UP"]


# ----------------------------------------------------------------- ledger
def test_ledger_roundtrip_and_stats():
    lg = Ledger()
    lg.open_trade("SAP", 3, 100, 1.45, 1.45, 96, 110, "test")
    pnl = lg.close_trade("SAP", 110, 1.48, "target")
    assert pnl == pytest.approx(30 - 2.93)
    st = lg.stats()
    assert st["closed_trades"] == 1 and st["win_rate"] == 1.0
    lg.log_api("m", 1000, 200, 2, 0.05, "cycle")
    assert lg.api_cost() == pytest.approx(0.05)
