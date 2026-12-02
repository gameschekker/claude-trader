import sys
import types
from types import SimpleNamespace

# ib_async ist im Test nicht nötig: schlanke Attrappe für Contract/Stock
if "ib_async" not in sys.modules:
    _m = types.ModuleType("ib_async")
    _m.Contract = lambda **kw: SimpleNamespace(symbol="", **kw)
    _m.Stock = lambda sym, exch, cur: SimpleNamespace(symbol=sym, exchange=exch, currency=cur)
    sys.modules["ib_async"] = _m

from trader.broker import IBBroker
from trader.config import Settings
from trader.engine import initial_capital


class FakeIB:
    """Liefert nur an den angegebenen Börsen einen Treffer."""

    def __init__(self, listed: dict[str, str]):
        self.listed = listed  # ISIN -> Börse
        self.calls = []

    def reqContractDetails(self, c):
        self.calls.append((getattr(c, "secId", c.symbol), c.exchange))
        if self.listed.get(getattr(c, "secId", None)) == c.exchange:
            return [SimpleNamespace(longName="ISHARES PHYSICAL SILVER ETC",
                                    contract=SimpleNamespace(symbol="PPFD", exchange=c.exchange))]
        return []


def test_commodity_falls_back_to_other_euro_exchange():
    b = IBBroker(Settings())
    b.ib = FakeIB({"IE00B4NCWG09": "SBF"})
    c = b._contract("SILBER")
    assert c is not None and c.exchange == "SBF"
    assert b.ib.calls[0][1] == Settings().exchange  # Xetra zuerst


def test_commodity_unknown_everywhere_is_skipped():
    b = IBBroker(Settings())
    b.ib = FakeIB({})
    assert b._contract("PLATIN") is None


def test_initial_capital_replaces_zero():
    assert initial_capital(None, 1000.0) == 1000.0
    assert initial_capital(0.0, 1000.0) == 1000.0
    assert initial_capital(800.0, 1000.0) == 800.0


def test_startup_data_check_reports_missing():
    from trader.main import check_data
    import pandas as pd
    broker = SimpleNamespace(daily_bars=lambda s, d: pd.DataFrame({"close": [1.0]}) if s != "BAD" else None)
    assert check_data(broker, ["SAP", "BAD"]) == ["BAD"]
