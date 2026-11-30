"""Kostenmodell. Wird vor jedem Trade gerechnet und nach jedem Fill mit den
tatsächlichen IB-Kommissionen abgeglichen (siehe ledger.fee_drift)."""
from __future__ import annotations

from dataclasses import dataclass

from .config import Settings


@dataclass(frozen=True)
class FeeModel:
    commission_pct: float = 0.0005
    commission_min: float = 1.25
    commission_max: float = 29.0
    third_party_pct: float = 0.0001
    third_party_min: float = 0.20
    slippage_pct: float = 0.0010

    @classmethod
    def from_settings(cls, s: Settings) -> "FeeModel":
        return cls(
            s.commission_pct, s.commission_min_eur, s.commission_max_eur,
            s.third_party_pct, s.third_party_min_eur, s.slippage_pct,
        )

    def commission(self, value: float) -> float:
        """Broker-Kommission + Börsen-/Clearinggebühren für eine Order."""
        if value <= 0:
            return 0.0
        c = min(max(value * self.commission_pct, self.commission_min), self.commission_max)
        tp = max(value * self.third_party_pct, self.third_party_min)
        return round(c + tp, 4)

    def one_way(self, value: float) -> float:
        """Kommission + geschätzte Slippage für eine Seite."""
        return self.commission(value) + value * self.slippage_pct

    def round_trip(self, value: float) -> float:
        return self.one_way(value) * 2

    def round_trip_pct(self, value: float) -> float:
        return self.round_trip(value) / value if value > 0 else float("inf")
