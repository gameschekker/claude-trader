"""Broker-Anbindung. `IBBroker` spricht über ib_async mit dem IB Gateway
(Add-on daneben). `SimBroker` ist ein simples Offline-Depot für Tests.

Wichtig: Jeder Kauf geht als Bracket-Order raus – Stop-Loss und Kursziel
liegen beim Broker. Fällt der Pi aus, bleibt die Absicherung bestehen."""
from __future__ import annotations

import logging
import time as _time
from dataclasses import dataclass
from datetime import date

import pandas as pd

from .config import BLOCKED_NAME_WORDS, COMMODITY_FALLBACK_EXCHANGES
from .fees import FeeModel
from .models import Account, Order, Position, Quote

log = logging.getLogger("broker")

INDEX_PROXY = "EXS1"  # iShares Core DAX ETF auf Xetra als Markt-Referenz


@dataclass
class Fill:
    symbol: str
    side: str
    qty: int
    price: float
    commission: float


class Broker:
    def connect(self) -> None: ...
    def account(self) -> Account: ...
    def daily_bars(self, symbol: str) -> pd.DataFrame | None: ...
    def quote(self, symbol: str) -> Quote | None: ...
    def buy_bracket(self, order: Order) -> Fill | None: ...
    def sell(self, symbol: str, qty: int, limit: float) -> Fill | None: ...
    def last_exit_fill(self, symbol: str) -> Fill | None: ...
    def valid_symbols(self, symbols: list[str]) -> list[str]: return symbols
    def history(self, symbol: str, years: int = 15) -> pd.DataFrame | None:
        return self.daily_bars(symbol)


def is_blocked_product(name: str) -> bool:
    """Gehebelte oder Short-Produkte erkennen (Sicherheitsnetz zusätzlich zur Whitelist)."""
    n = f" {name.upper()} "
    return any(w in n for w in BLOCKED_NAME_WORDS)


# --------------------------------------------------------------------------
class IBBroker(Broker):
    def __init__(self, settings):
        self.s = settings
        self.ib = None
        self._contracts: dict = {}
        self.data = None
        if settings.data_source == "yahoo":
            from .marketdata import YahooData
            self.data = YahooData(settings.currency, settings.yahoo_symbols)

    def connect(self) -> None:
        from ib_async import IB
        self.ib = IB()
        self.ib.connect(self.s.ib_host, self.s.ib_port, clientId=self.s.ib_client_id, timeout=20)
        self.ib.reqMarketDataType(self.s.market_data_type)
        log.info("Verbunden mit IB Gateway %s:%s (%s)", self.s.ib_host, self.s.ib_port, self.s.mode)

    def reconnect(self) -> None:
        """Tote Verbindung (z. B. nach dem nächtlichen Gateway-Neustart) neu aufbauen."""
        try:
            if self.ib is not None:
                self.ib.disconnect()
        except Exception:
            pass
        self.ib = None
        _time.sleep(5)
        self.connect()

    def ensure_connected(self) -> None:
        if self.ib is None or not self.ib.isConnected():
            self.connect()

    def _contract(self, symbol: str):
        if symbol not in self._contracts:
            from ib_async import Contract, Stock
            isin = self.s.commodities.get(symbol)
            if isin:  # Rohstoff-ETC: über die ISIN suchen, zuerst Xetra, dann andere Euro-Börsen
                details = []
                for exch in (self.s.exchange, *COMMODITY_FALLBACK_EXCHANGES):
                    c = Contract(secType="STK", secIdType="ISIN", secId=isin,
                                 exchange=exch, currency=self.s.currency)
                    details = self.ib.reqContractDetails(c)
                    if details:
                        if exch != self.s.exchange:
                            log.info("%s nicht an %s gelistet, nutze %s", symbol, self.s.exchange, exch)
                        break
            else:
                details = self.ib.reqContractDetails(Stock(symbol, self.s.exchange, self.s.currency))
            if not details:
                self._contracts[symbol] = None
            elif is_blocked_product(details[0].longName or ""):
                log.error("%s gesperrt (Hebel/Short-Produkt): %s", symbol, details[0].longName)
                self._contracts[symbol] = None
            else:
                self._contracts[symbol] = details[0].contract
                log.info("%s -> %s (%s)", symbol, details[0].longName, details[0].contract.symbol)
        return self._contracts[symbol]

    def valid_symbols(self, symbols):
        ok = [s for s in symbols if self._contract(s) is not None]
        missing = sorted(set(symbols) - set(ok))
        if missing:
            log.warning("Unbekannte Symbole übersprungen: %s", missing)
        return ok

    def account(self) -> Account:
        vals = {}
        for v in self.ib.accountSummary():
            if v.currency in (self.s.currency, "BASE", ""):
                try:
                    vals.setdefault(v.tag, float(v.value))
                except ValueError:
                    pass
        positions = {}
        for p in self.ib.portfolio():
            if p.position > 0:
                positions[p.contract.symbol] = Position(
                    p.contract.symbol, int(p.position), float(p.averageCost),
                    market_price=float(p.marketPrice),
                )
        cash = min(vals.get("AvailableFunds", 0.0),
                   vals.get("SettledCash", vals.get("TotalCashValue", 0.0)))
        return Account(
            equity=vals.get("NetLiquidation", 0.0),
            cash_available=cash,
            buying_power=vals.get("BuyingPower"),
            positions=positions,
        )

    def history(self, symbol: str, years: int = 15) -> pd.DataFrame | None:
        return self.daily_bars(symbol, duration=f"{years} Y")

    def daily_bars(self, symbol: str, duration: str = "9 M") -> pd.DataFrame | None:
        c = self._contract(symbol)
        if c is None:
            return None
        if self.data is not None:   # Tageskurse von Yahoo, IBKR nur zum Handeln
            return self.data.bars(symbol, duration, c, self.s.commodities.get(symbol))
        from ib_async import util
        bars = self.ib.reqHistoricalData(
            c, endDateTime="", durationStr=duration, barSizeSetting="1 day",
            whatToShow="TRADES", useRTH=True, formatDate=1,
        )
        self.ib.sleep(0.5)  # Pacing-Regeln von IB einhalten
        df = util.df(bars)
        return None if df is None or df.empty else df[["date", "open", "high", "low", "close", "volume"]]

    def quote(self, symbol: str) -> Quote | None:
        c = self._contract(symbol)
        if c is None:
            return None
        nz = lambda x: x if x and x == x and x > 0 else None
        try:
            [t] = self.ib.reqTickers(c)
            last, bid, ask = t.marketPrice(), nz(t.bid), nz(t.ask)
            if last != last or last <= 0:  # NaN
                last = t.close
        except Exception as e:
            log.warning("IB-Kurs %s: %s", symbol, e)
            last, bid, ask = None, None, None
        if not last or last != last or last <= 0:
            # ohne Marktdaten-Abo liefert IBKR oft nichts -> Yahoo (verzögert)
            last = self.data.last_price(symbol) if self.data is not None else None
            if last is None and self.data is not None:
                df = self.data.bars(symbol, "5 D", c, self.s.commodities.get(symbol))
                last = float(df["close"].iloc[-1]) if df is not None else None
            if not last:
                return None
        return Quote(symbol, float(last), bid, ask)

    def buy_bracket(self, order: Order) -> Fill | None:
        c = self._contract(order.symbol)
        br = self.ib.bracketOrder("BUY", order.qty, order.limit, order.target, order.stop)
        br.parent.tif = "DAY"
        br.takeProfit.tif = br.stopLoss.tif = "GTC"
        trades = [self.ib.placeOrder(c, o) for o in br]
        parent = trades[0]
        deadline = _time.time() + 15 * 60     # max. 15 Min. auf Ausführung warten
        while _time.time() < deadline and not parent.isDone():
            self.ib.sleep(5)
        if parent.orderStatus.status != "Filled":
            for t in trades:
                if not t.isDone():
                    self.ib.cancelOrder(t.order)
            log.info("Kauf %s nicht ausgeführt – storniert", order.symbol)
            return None
        comm = sum((f.commissionReport.commission or 0) for f in parent.fills)
        return Fill(order.symbol, "BUY", int(parent.orderStatus.filled),
                    float(parent.orderStatus.avgFillPrice), float(comm))

    def _cancel_open_orders(self, symbol: str) -> None:
        for t in self.ib.openTrades():
            if t.contract.symbol == symbol:
                self.ib.cancelOrder(t.order)
        self.ib.sleep(2)

    def sell(self, symbol: str, qty: int, limit: float) -> Fill | None:
        from ib_async import LimitOrder
        self._cancel_open_orders(symbol)     # Stop/Ziel weg, sonst Doppelverkauf
        c = self._contract(symbol)
        t = self.ib.placeOrder(c, LimitOrder("SELL", qty, round(limit, 2), tif="DAY"))
        deadline = _time.time() + 10 * 60
        while _time.time() < deadline and not t.isDone():
            self.ib.sleep(5)
        if t.orderStatus.status != "Filled":
            log.error("Verkauf %s nicht ausgeführt – Stop wird neu gesetzt", symbol)
            self.ib.cancelOrder(t.order)
            return None
        comm = sum((f.commissionReport.commission or 0) for f in t.fills)
        return Fill(symbol, "SELL", qty, float(t.orderStatus.avgFillPrice), float(comm))

    def protect(self, symbol: str, qty: int, stop: float) -> None:
        """Neuen Stop setzen, falls ein Verkauf scheiterte."""
        from ib_async import StopOrder
        self.ib.placeOrder(self._contract(symbol), StopOrder("SELL", qty, round(stop, 2), tif="GTC"))

    def last_exit_fill(self, symbol: str) -> Fill | None:
        sells = [f for f in self.ib.fills()
                 if f.contract.symbol == symbol and f.execution.side in ("SLD", "SELL")]
        if not sells:
            return None
        qty = sum(f.execution.shares for f in sells)
        px = sum(f.execution.shares * f.execution.price for f in sells) / qty
        comm = sum((f.commissionReport.commission or 0) for f in sells)
        return Fill(symbol, "SELL", int(qty), float(px), float(comm))


# --------------------------------------------------------------------------
class SimBroker(Broker):
    """Offline-Depot über historischen Balken. Kauf zum Limit, wenn der
    nächste Tagesbalken es erreicht; Stop/Ziel werden mit Tief/Hoch geprüft
    (Stop zuerst – konservativ)."""

    def __init__(self, bars: dict[str, pd.DataFrame], cash: float = 1000.0, fees: FeeModel | None = None):
        self.bars = bars
        self.cash = cash
        self.fees = fees or FeeModel()
        self.i = 60
        self.pos: dict[str, Position] = {}
        self.exits: dict[str, Fill] = {}

    def today(self) -> date:
        return date(2026, 1, 1)

    def _row(self, symbol, i=None):
        return self.bars[symbol].iloc[self.i if i is None else i]

    def account(self) -> Account:
        for s, p in self.pos.items():
            p.market_price = float(self._row(s)["close"])
        eq = self.cash + sum(p.value for p in self.pos.values())
        return Account(eq, self.cash, buying_power=self.cash, positions=dict(self.pos))

    def daily_bars(self, symbol):
        if symbol not in self.bars:
            return None
        return self.bars[symbol].iloc[: self.i + 1].reset_index(drop=True)

    def quote(self, symbol):
        if symbol not in self.bars:
            return None
        c = float(self._row(symbol)["close"])
        return Quote(symbol, c, round(c * 0.9997, 4), round(c * 1.0003, 4))

    def buy_bracket(self, order: Order):
        value = order.qty * order.limit
        comm = self.fees.commission(value)
        if value + comm > self.cash:
            return None
        self.cash -= value + comm
        self.pos[order.symbol] = Position(order.symbol, order.qty, order.limit,
                                          stop=order.stop, target=order.target)
        return Fill(order.symbol, "BUY", order.qty, order.limit, comm)

    def sell(self, symbol, qty, limit):
        p = self.pos.pop(symbol, None)
        if not p:
            return None
        comm = self.fees.commission(qty * limit)
        self.cash += qty * limit - comm
        f = Fill(symbol, "SELL", qty, limit, comm)
        self.exits[symbol] = f
        return f

    def advance(self) -> None:
        """Einen Handelstag weiter; Broker-seitige Stops/Ziele auslösen."""
        self.i += 1
        for s, p in list(self.pos.items()):
            row = self._row(s)
            if p.stop and row["low"] <= p.stop:
                self.sell(s, p.qty, min(p.stop, float(row["open"])))
            elif p.target and row["high"] >= p.target:
                self.sell(s, p.qty, max(p.target, float(row["open"])))

    def last_exit_fill(self, symbol):
        return self.exits.get(symbol)
