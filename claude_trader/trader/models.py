from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass
class Position:
    symbol: str
    qty: int
    avg_price: float
    opened: date | None = None
    stop: float | None = None
    target: float | None = None
    market_price: float | None = None

    @property
    def value(self) -> float:
        return self.qty * (self.market_price or self.avg_price)


@dataclass
class Account:
    equity: float               # Net Liquidation (Cash + Positionen)
    cash_available: float       # sofort einsetzbares, abgerechnetes Geld
    # Kaufkraft laut Broker. Bei einem Cash-Konto ~= Cash. Liegt sie deutlich
    # darüber, ist Margin (Hebel) aktiv -> der Bot verweigert Käufe.
    buying_power: float | None = None
    positions: dict[str, Position] = field(default_factory=dict)

    @property
    def leverage_available(self) -> bool:
        if self.buying_power is None:
            return False
        return self.buying_power > max(self.cash_available, 0) * 1.05 + 1


@dataclass
class Quote:
    symbol: str
    last: float
    bid: float | None = None
    ask: float | None = None
    time: datetime | None = None

    @property
    def spread_pct(self) -> float:
        if self.bid and self.ask and self.ask > self.bid > 0:
            return (self.ask - self.bid) / ((self.ask + self.bid) / 2)
        return 0.0


@dataclass
class Proposal:
    """Was Claude vorschlägt. Wird vom RiskManager geprüft, nie direkt ausgeführt."""
    action: str                 # "BUY" | "SELL" | "HOLD"
    symbol: str
    entry: float | None = None  # Limitpreis
    stop: float | None = None
    target: float | None = None
    conviction: float = 0.0     # 0..1
    horizon_days: int = 5
    reason: str = ""
    sources: list[str] = field(default_factory=list)


@dataclass
class Order:
    symbol: str
    side: str                   # "BUY" | "SELL"
    qty: int
    limit: float
    stop: float | None = None
    target: float | None = None
    reason: str = ""


@dataclass
class Decision:
    approved: bool
    order: Order | None = None
    reasons: list[str] = field(default_factory=list)
    est_costs: float = 0.0
