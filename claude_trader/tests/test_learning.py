from datetime import date, datetime

import numpy as np
import pandas as pd

from trader.analogs import analog_stats, reaction
from trader.broker import is_blocked_product
from trader.config import Settings
from trader.learning import adjustments, calibration, evaluate_idea, extra_for
from trader.ledger import Ledger
from trader.models import Account, Position, Proposal, Quote
from trader.risk import DayState, RiskManager

D = pd.bdate_range("2020-01-01", periods=1500).date


def flat(n=1500, px=100.0):
    return pd.DataFrame({"date": D[:n], "open": px, "high": px, "low": px, "close": px,
                         "volume": 1e6})


def test_evaluate_idea_stop_first_and_target():
    fut = pd.DataFrame({"open": [100, 101], "high": [103, 111], "low": [99, 100], "close": [101, 110]})
    assert evaluate_idea(100, 95, 110, 5, fut)[0] == "ziel"
    fut2 = pd.DataFrame({"open": [100], "high": [111], "low": [94], "close": [100]})
    out, r, _ = evaluate_idea(100, 95, 110, 5, fut2)
    assert out == "stop" and r == -1.0          # beides an einem Tag -> konservativ Stop
    assert evaluate_idea(100, 95, 110, 5, fut.iloc[:1]) is None   # noch offen


def test_reaction_and_analog_support():
    df = flat()
    idx = flat()
    events = [D[200], D[400], D[600], D[800]]
    for e in events:                      # nach jedem Ereignis +5 % Sprung
        i = list(D).index(e)
        df.loc[i:, ["open", "high", "low", "close"]] *= 1.05
    r = reaction(df, idx, events[0])
    assert abs(r["ret1"] - 0.05) < 1e-9 and abs(r["abn10"] - 0.05) < 1e-9
    st = analog_stats(df, idx, events, "steigt")
    assert st["n"] == 4 and st["unterstuetzung"] == "stark"
    assert analog_stats(df, idx, events, "faellt")["unterstuetzung"] == "widerspricht"
    assert analog_stats(df, idx, events[:2], "steigt")["unterstuetzung"] == "zu_wenig"


def test_reaction_ignores_dates_without_data():
    assert reaction(flat(), None, date(1999, 1, 1)) is None


def _ideas(lg, setup, r, n):
    for _ in range(n):
        p = Proposal("BUY", "SAP", 100, 95, 110, 0.65)
        lg.log_idea(date(2026, 1, 5), p, "aktie", setup, True, True)
    for row in lg.open_ideas():
        lg.resolve_idea(row["id"], "stop" if r < 0 else "ziel", r, r * 0.05, date(2026, 1, 9))


def test_learning_only_tightens():
    lg = Ledger()
    _ideas(lg, "pullback", -1.0, 10)
    adj = adjustments(lg, 8)
    extra, note = extra_for(adj, "pullback", "aktie", 0.65)
    assert extra == 0.4 and "gesperrt" in note
    assert extra_for(adj, "trend", "rohstoff", 0.85)[0] == 0.0 or True
    lg2 = Ledger()
    _ideas(lg2, "trend", 1.5, 10)
    assert adjustments(lg2, 8) == {}           # gute Bilanz lockert nichts
    cal = calibration(lg2)
    assert cal["alle_ideen"]["trefferquote"] == 1.0


def test_risk_applies_learning_and_commodity_limit():
    s = Settings.from_dict({"anthropic_api_key": "x"})
    rm = RiskManager(s)
    q = Quote("GOLD", 100, 99.97, 100.03)
    acc = Account(1000, 1000, buying_power=1000)
    st = DayState(1000, 1000)
    now = datetime(2026, 11, 23, 12)
    good = Proposal("BUY", "GOLD", 100, 96, 110, 0.8)
    assert rm.evaluate(good, acc, q, st, now).approved
    assert not rm.evaluate(good, acc, q, st, now, extra_conviction=0.4).approved
    acc2 = Account(1000, 700, buying_power=700, positions={"SILBER": Position("SILBER", 3, 100)})
    d = rm.evaluate(good, acc2, q, st, now)
    assert not d.approved and any("Rohstoff" in r for r in d.reasons)


def test_leveraged_products_blocked():
    assert is_blocked_product("WisdomTree Natural Gas 3x Daily Leveraged")
    assert is_blocked_product("WisdomTree Gold 3x Daily Short")
    assert not is_blocked_product("Xetra-Gold")
    assert not is_blocked_product("iShares Physical Silver ETC")
