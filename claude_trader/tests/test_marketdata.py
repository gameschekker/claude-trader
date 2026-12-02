from datetime import date
from types import SimpleNamespace

import pandas as pd

from trader.marketdata import YahooData, duration_to_start, normalize


def _raw(n=5, start="2026-11-20"):
    idx = pd.date_range(start, periods=n, freq="B", tz="Europe/Berlin")
    return pd.DataFrame({"Open": 10.0, "High": 11.0, "Low": 9.0, "Close": 10.5,
                         "Volume": 1000, "Dividends": 0.0}, index=idx)


class FakeYF:
    def __init__(self, listed: dict[str, str]):
        self.listed = listed  # Yahoo-Symbol -> Währung
        self.asked = []

    def Ticker(self, sym):
        self.asked.append(sym)
        cur = self.listed.get(sym)
        return SimpleNamespace(
            history=lambda **kw: _raw() if cur else pd.DataFrame(),
            history_metadata={"currency": cur} if cur else {},
            fast_info=SimpleNamespace(last_price=12.34 if cur else None),
        )


def test_duration_to_start():
    assert duration_to_start("9 M", date(2026, 12, 1)) <= date(2026, 3, 1)
    assert duration_to_start("15 Y", date(2026, 12, 1)).year == 2011


def test_normalize_matches_ib_format():
    df = normalize(_raw())
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert isinstance(df["date"].iloc[0], date) and len(df) == 5
    assert normalize(pd.DataFrame()) is None


def test_dax_stock_uses_xetra_symbol():
    yf = FakeYF({"SAP.DE": "EUR"})
    d = YahooData(yf=yf, pause=0)
    c = SimpleNamespace(symbol="SAP", localSymbol="SAP", exchange="IBIS", primaryExchange="IBIS")
    df = d.bars("SAP", "9 M", c)
    assert df is not None and yf.asked == ["SAP.DE"]
    assert d.last_price("SAP") == 12.34


def test_commodity_falls_back_and_rejects_wrong_currency():
    yf = FakeYF({"SSLN.MI": "USD", "SSLN.DE": "EUR"})
    d = YahooData(yf=yf, pause=0)
    c = SimpleNamespace(symbol="PPFD", localSymbol="SSLN", exchange="BVME.ETF", primaryExchange="SBF")
    df = d.bars("SILBER", "9 M", c, "IE00B4NCWG09")
    assert df is not None
    assert d._symbols["SILBER"] == "SSLN.DE"


def test_override_wins_and_nothing_found_returns_none():
    yf = FakeYF({"XYZ.MI": "EUR"})
    d = YahooData(overrides={"BRENT": "XYZ.MI"}, yf=yf, pause=0)
    assert d.bars("BRENT", "9 M") is not None and yf.asked[0] == "XYZ.MI"
    assert YahooData(yf=FakeYF({}), pause=0).bars("FOO", "9 M") is None
