"""Der Risiko-Manager: die einzige Stelle, die eine Order freigeben kann.

Prinzip: Claude schlägt vor, dieser Code entscheidet. Alle Grenzen sind
deterministisch und getestet. Verkäufe zum Schließen bestehender Positionen
werden nie blockiert – Risiko reduzieren ist immer erlaubt.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, time

from .config import Settings
from .fees import FeeModel
from .models import Account, Decision, Order, Proposal, Quote


@dataclass
class DayState:
    day_start_equity: float
    high_water_mark: float
    trades_today: int = 0
    halted: bool = False            # Drawdown-Stopp: nur noch Verkäufe
    halt_reason: str = ""
    notes: list[str] = field(default_factory=list)


def _parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


class RiskManager:
    def __init__(self, settings: Settings, fees: FeeModel | None = None):
        self.s = settings
        self.fees = fees or FeeModel.from_settings(settings)

    # ------------------------------------------------------------------ util
    def capital(self, account: Account) -> float:
        """Einsetzbares Kapital. Gewinne bleiben drin (thesauriert)."""
        if self.s.capital_limit_eur and self.s.capital_limit_eur > 0:
            return min(account.equity, self.s.capital_limit_eur)
        return account.equity

    def update_guards(self, account: Account, day: DayState) -> DayState:
        """Tagesverlust- und Drawdown-Grenzen prüfen. Aufruf in jedem Zyklus."""
        day.high_water_mark = max(day.high_water_mark, account.equity)
        dd = 1 - account.equity / day.high_water_mark if day.high_water_mark else 0
        if dd >= self.s.max_drawdown_pct and not day.halted:
            day.halted = True
            day.halt_reason = (
                f"Drawdown {dd:.1%} >= {self.s.max_drawdown_pct:.0%} vom Höchststand"
            )
        return day

    def daily_loss_hit(self, account: Account, day: DayState) -> bool:
        if day.day_start_equity <= 0:
            return False
        change = account.equity / day.day_start_equity - 1
        return change <= -self.s.daily_loss_limit_pct

    # -------------------------------------------------------------- evaluate
    def evaluate(
        self,
        p: Proposal,
        account: Account,
        quote: Quote | None,
        day: DayState,
        now: datetime,
        avg_turnover: float | None = None,
        extra_conviction: float = 0.0,
        learning_note: str = "",
    ) -> Decision:
        """extra_conviction: aus der Lernschleife – nur Verschärfung, nie Lockerung."""
        if p.action == "SELL":
            return self._evaluate_sell(p, account, quote)
        if p.action != "BUY":
            return Decision(False, reasons=["keine Aktion"])
        return self._evaluate_buy(p, account, quote, day, now, avg_turnover,
                                  max(0.0, extra_conviction), learning_note)

    def _evaluate_sell(self, p: Proposal, account: Account, quote: Quote | None) -> Decision:
        pos = account.positions.get(p.symbol)
        if not pos or pos.qty <= 0:
            # Verhindert Leerverkäufe: nur verkaufen, was im Depot liegt.
            return Decision(False, reasons=[f"{p.symbol}: keine Position – Leerverkauf verboten"])
        px = p.entry or (quote.bid if quote and quote.bid else quote.last if quote else pos.avg_price)
        order = Order(p.symbol, "SELL", pos.qty, round(px, 2), reason=p.reason)
        return Decision(True, order, ["Positionsschließung"], self.fees.one_way(pos.qty * px))

    def _evaluate_buy(self, p, account, quote, day, now, avg_turnover,
                      extra_conviction=0.0, learning_note="") -> Decision:
        s, r = self.s, []

        # --- globale Sperren
        if not s.trading_enabled:
            r.append("Handel per Schalter deaktiviert")
        if day.halted:
            r.append(f"Bot gestoppt: {day.halt_reason}")
        if self.daily_loss_hit(account, day):
            r.append(f"Tagesverlustgrenze {s.daily_loss_limit_pct:.0%} erreicht")
        if account.leverage_available and s.mode == "live":
            r.append("Konto hat Margin/Hebel – nur Cash-Konto erlaubt")
        if day.trades_today >= s.max_trades_per_day:
            r.append("max. Trades pro Tag erreicht")
        if now.time() >= _parse_hhmm(s.no_new_entries_after):
            r.append("zu spät für neue Positionen")
        if p.symbol in account.positions and account.positions[p.symbol].qty > 0:
            r.append("Position existiert bereits (kein Nachkaufen)")
        if len([x for x in account.positions.values() if x.qty > 0]) >= s.max_positions:
            r.append(f"max. {s.max_positions} Positionen")
        if p.symbol not in s.tradable:
            r.append("Symbol nicht im erlaubten Universum")
        if s.asset_class(p.symbol) == "rohstoff":
            n_comm = len([x for x in account.positions.values()
                          if x.qty > 0 and s.asset_class(x.symbol) == "rohstoff"])
            if n_comm >= s.max_commodity_positions:
                r.append(f"max. {s.max_commodity_positions} Rohstoff-Position(en)")
        need = s.min_conviction + extra_conviction
        if p.conviction < need:
            note = f" ({learning_note})" if learning_note else ""
            r.append(f"Überzeugung {p.conviction:.2f} < {need:.2f}{note}")

        # --- Marktdaten
        if quote is None or not quote.last or quote.last <= 0:
            r.append("kein Kurs")
            return Decision(False, reasons=r)
        if quote.last < s.min_price_eur:
            r.append("Kurs unter Mindestpreis")
        if quote.spread_pct > 0.005:
            r.append(f"Spread {quote.spread_pct:.2%} zu groß")
        if avg_turnover is not None and avg_turnover < s.min_avg_turnover_eur:
            r.append("zu illiquide")

        entry = p.entry or quote.ask or quote.last
        if abs(entry / quote.last - 1) > 0.015:
            r.append("Limit weicht >1,5 % vom Kurs ab")
        if not p.stop or p.stop >= entry:
            r.append("Stop fehlt oder liegt über dem Einstieg")
            return Decision(False, reasons=r)
        if not p.target or p.target <= entry:
            r.append("Kursziel fehlt oder liegt unter dem Einstieg")
            return Decision(False, reasons=r)

        stop_dist = entry - p.stop
        stop_pct = stop_dist / entry
        if stop_pct > s.max_stop_distance_pct:
            r.append(f"Stop zu weit ({stop_pct:.1%})")
        if stop_pct < s.min_stop_distance_pct:
            r.append(f"Stop zu eng ({stop_pct:.1%}) – würde vom Rauschen ausgelöst")
        rr = (p.target - entry) / stop_dist
        if rr < s.min_reward_risk - 1e-6:
            r.append(f"Chance/Risiko {rr:.2f} < {s.min_reward_risk}")

        # --- Positionsgröße
        cap = self.capital(account)
        cash = account.cash_available - s.cash_reserve_eur
        max_value = min(cap * s.max_position_pct, cash)
        risk_budget = cap * s.risk_per_trade_pct
        qty = int(math.floor(max_value / (entry * (1 + s.slippage_pct)))) if max_value > 0 else 0
        # So weit verkleinern, bis Verlust am Stop inkl. aller Kosten ins Budget passt
        while qty > 0:
            value = qty * entry
            loss_at_stop = qty * stop_dist + self.fees.round_trip(value)
            cash_needed = value + self.fees.one_way(value)
            if loss_at_stop <= risk_budget and cash_needed <= cash:
                break
            qty -= 1
        value = qty * entry
        if qty <= 0 or value < s.min_order_eur:
            r.append(
                f"Positionsgröße {value:.0f} € unter Minimum {s.min_order_eur:.0f} € "
                "(Risikobudget/Cash reicht nicht)"
            )
            return Decision(False, reasons=r)

        # --- Lohnt sich der Trade nach Kosten?
        costs = self.fees.round_trip(value)
        gain = qty * (p.target - entry) - costs
        if gain < s.min_edge_multiple * costs:
            r.append(
                f"erwarteter Nettogewinn {gain:.2f} € < {s.min_edge_multiple}× Kosten "
                f"({costs:.2f} €)"
            )

        if r:
            return Decision(False, reasons=r, est_costs=costs)
        order = Order(p.symbol, "BUY", qty, round(entry, 2), round(p.stop, 2),
                      round(p.target, 2), p.reason)
        return Decision(True, order, [f"freigegeben: {qty} Stk., Kosten ~{costs:.2f} €"], costs)
