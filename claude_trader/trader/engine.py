"""Hauptablauf: drei Analyse-Zyklen pro Handelstag, dazwischen hält der
Broker die Stops. Reihenfolge je Zyklus:
  Depot abgleichen -> Schutzgrenzen prüfen -> Zeitstopps -> Claude fragen
  -> jeden Vorschlag durch den Risiko-Manager -> ausführen -> protokollieren."""
from __future__ import annotations

import json
import logging
import time as _time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from . import learning
from .analogs import analog_stats, parse_dates
from .analyst import ClaudeAnalyst
from .broker import INDEX_PROXY, Broker
from .config import Settings
from .fees import FeeModel
from .ledger import Ledger
from .models import Proposal
from .notifier import Notifier
from .risk import DayState, RiskManager
from .signals import rank_candidates, snapshot

log = logging.getLogger("engine")

# Xetra-Handelsfeiertage (bitte jährlich mit dem Kalender der Deutschen Börse abgleichen)
XETRA_HOLIDAYS = {
    "2026-01-01", "2026-04-03", "2026-04-06", "2026-05-01", "2026-12-24", "2026-12-25",
    "2026-12-31", "2027-01-01", "2027-03-26", "2027-03-29", "2027-12-24", "2027-12-31",
}


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in XETRA_HOLIDAYS



def initial_capital(stored: float | None, equity: float) -> float:
    """Startkapital für "Ergebnis gesamt". Ein gespeicherter Wert von 0 oder
    weniger stammt von einem noch leeren Konto und wird neu gesetzt."""
    if stored is None or stored <= 0:
        return equity
    return stored

class Engine:
    def __init__(self, settings: Settings, broker: Broker, analyst: ClaudeAnalyst,
                 ledger: Ledger, notifier: Notifier | None = None):
        self.s = settings
        self.broker = broker
        self.analyst = analyst
        self.ledger = ledger
        self.fees = FeeModel.from_settings(settings)
        self.risk = RiskManager(settings, self.fees)
        self.notifier = notifier or Notifier(settings)
        self.notifier.on_trading_switch = self.set_trading
        self.notifier.on_flatten = self.flatten
        self.tz = ZoneInfo(settings.timezone)
        self._bars_day: date | None = None
        self._bars: dict = {}
        self._hist: dict = {}
        self._snaps: dict = {}
        self.market_view = ""
        self.status = "Start"

    # ------------------------------------------------------------ controls
    def set_trading(self, on: bool) -> None:
        self.s.trading_enabled = on
        self.ledger.set("trading_enabled", on)
        self.notifier.event("Claude Trader", f"Handel {'aktiviert' if on else 'deaktiviert'}")

    def flatten(self) -> None:
        acc = self.broker.account()
        for sym, pos in acc.positions.items():
            q = self.broker.quote(sym)
            self._exit(sym, pos.qty, q.bid or q.last, "manuell: Alles verkaufen")
        self.set_trading(False)

    # --------------------------------------------------------------- state
    def _day_state(self, equity: float, today: date) -> DayState:
        st = self.ledger.get("day", {})
        hwm = max(self.ledger.get("hwm", equity), equity)
        if st.get("date") != today.isoformat():
            st = {"date": today.isoformat(), "start": equity, "trades": 0}
        self.ledger.set("hwm", hwm)
        halted = self.ledger.get("halted", "")
        ds = DayState(st["start"], hwm, st["trades"], bool(halted), halted or "")
        self.ledger.set("day", st)
        return ds

    def _save_day(self, ds: DayState, today: date) -> None:
        self.ledger.set("day", {"date": today.isoformat(), "start": ds.day_start_equity,
                                "trades": ds.trades_today})
        if ds.halted:
            self.ledger.set("halted", ds.halt_reason)

    # ----------------------------------------------------------- reconcile
    def reconcile(self, account) -> None:
        """Positionen, die der Broker per Stop/Ziel geschlossen hat, verbuchen."""
        for t in self.ledger.open_trades():
            if t["symbol"] not in account.positions:
                f = self.broker.last_exit_fill(t["symbol"])
                px = f.price if f else t["entry"]
                fee = f.commission if f else self.fees.commission(t["qty"] * px)
                pnl = self.ledger.close_trade(t["symbol"], px, fee, "Stop/Ziel beim Broker")
                self.notifier.event("Position geschlossen",
                                    f"{t['symbol']} zu {px:.2f} € – Ergebnis {pnl:+.2f} €")

    def _exit(self, symbol: str, qty: int, limit: float, why: str) -> None:
        fill = self.broker.sell(symbol, qty, limit * 0.998)
        if fill:
            pnl = self.ledger.close_trade(symbol, fill.price, fill.commission, why)
            self.notifier.event("Verkauf", f"{symbol}: {qty} Stk. zu {fill.price:.2f} € "
                                           f"({why}) – Ergebnis {pnl if pnl is not None else 0:+.2f} €")
        else:
            row = next((t for t in self.ledger.open_trades() if t["symbol"] == symbol), None)
            if row and hasattr(self.broker, "protect"):
                self.broker.protect(symbol, qty, row["stop"])
            self.notifier.event("Verkauf fehlgeschlagen", f"{symbol}: Stop neu gesetzt")

    # -------------------------------------------------------------- context
    def _refresh_bars(self, today: date) -> None:
        if self._bars_day == today:
            return
        self._bars = {}
        self._hist = {}   # Langzeit-Historie täglich neu laden
        for sym in self.s.tradable + [INDEX_PROXY]:
            df = self.broker.daily_bars(sym)
            if df is not None:
                self._bars[sym] = df
        self._bars_day = today

    # ------------------------------------------------------------- events
    def _history(self, sym: str):
        if sym not in self._hist:
            self._hist[sym] = self.broker.history(sym, self.s.analog_years)
        return self._hist[sym]

    def scan_events(self, today: date) -> int:
        """Einmal täglich: aktuelle Ereignisse + historische Analogien messen."""
        if not self.s.event_scan_enabled or self.ledger.get("event_scan_day") == today.isoformat():
            return 0
        if self.ledger.api_cost(today) >= self.s.api_budget_usd_per_day:
            return 0
        self.ledger.set("event_scan_day", today.isoformat())
        idx = self._bars.get(INDEX_PROXY)
        ctx = {"dax_etf": snapshot(INDEX_PROXY, idx).to_dict() if idx is not None and len(idx) >= 60 else None}
        scan = self.analyst.scan_events(self.s.tradable, ctx)
        self.ledger.log_api(self.s.review_model, scan.tokens_in, scan.tokens_out, scan.searches,
                            scan.cost_usd, "events", today)
        idx_hist = self._history(INDEX_PROXY)
        n = 0
        for ev in scan.events:
            dates = [d for d in parse_dates(ev["analogs"]) if d < today]
            for sym in ev["symbols"]:
                hist = self._history(sym)
                if hist is None or "date" not in hist:
                    continue
                st = analog_stats(hist, idx_hist, dates, ev["hypothesis"], self.s.analog_min_n)
                base = float(self._bars[sym]["close"].iloc[-1]) if sym in self._bars else None
                self.ledger.log_event(today, ev["event"], ev["type"], sym, ev["hypothesis"],
                                      [d.isoformat() for d in dates], st, base)
                n += 1
        return n

    def _event_context(self, today: date) -> list[dict]:
        out = []
        for row in self.ledger.events_for(today):
            st = json.loads(row["stats"])
            moved = None
            df = self._bars.get(row["symbol"])
            if df is not None and row["base_price"]:
                moved = round(float(df["close"].iloc[-1] / row["base_price"] - 1), 4)
            out.append({
                "ereignis": row["event"], "art": row["type"], "symbol": row["symbol"],
                "erwartung": row["hypothesis"], "unterstuetzung": st.get("unterstuetzung"),
                "n_faelle": st.get("n"), "trefferquote_richtung": st.get("trefferquote_richtung"),
                "mittel_ret5": st.get("mittel_ret5"), "mittel_ret10": st.get("mittel_ret10"),
                "mittel_abn10": st.get("mittel_abn10"), "bewegung_seit_ereignis": moved,
                "faelle": st.get("faelle", [])[:8],
            })
        return out

    def _analog_support(self, sym: str, today: date) -> str:
        rank = {"stark": 3, "schwach": 2, "uneinheitlich": 1, "zu_wenig": 0, "widerspricht": -1}
        best = "keine"
        for row in self.ledger.events_for(today):
            if row["symbol"] != sym or row["hypothesis"] != "steigt":
                continue
            sup = json.loads(row["stats"]).get("unterstuetzung", "zu_wenig")
            if best == "keine" or rank.get(sup, 0) > rank.get(best, 0):
                best = sup
        return best

    def _live_price(self, sym: str) -> float | None:
        """Aktueller (ggf. verzögerter) Kurs, damit Claude das Limit daran ausrichtet."""
        try:
            q = self.broker.quote(sym)
            return round(q.last, 2) if q and q.last else None
        except Exception as e:
            log.warning("Kurs %s nicht verfügbar: %s", sym, e)
            return None

    def build_context(self, account, today: date) -> dict:
        self._refresh_bars(today)
        index_df = self._bars.get(INDEX_PROXY)
        stock_bars = {k: v for k, v in self._bars.items() if k != INDEX_PROXY}
        cands = rank_candidates(stock_bars, index_df, top_n=8,
                                min_turnover=self.s.min_avg_turnover_eur)
        events = self._event_context(today)
        # Ereignis-getriebene Kandidaten mit historischer Unterstützung ergänzen
        have = {c.symbol for c in cands}
        for e in events:
            sym = e["symbol"]
            if (e["erwartung"] == "steigt" and e["unterstuetzung"] in ("stark", "schwach")
                    and sym not in have and sym in stock_bars and len(stock_bars[sym]) >= 60):
                snap = snapshot(sym, stock_bars[sym], 0.0)
                if snap:
                    if snap.setup == "none":
                        snap.setup = "ereignis"
                    cands.append(snap)
                    have.add(sym)
        self._snaps = {c.symbol: c for c in cands}
        live = {c.symbol: self._live_price(c.symbol) for c in cands}
        idx = snapshot(INDEX_PROXY, index_df) if index_df is not None else None
        open_rows = {t["symbol"]: t for t in self.ledger.open_trades()}
        positions = []
        for sym, p in account.positions.items():
            t = open_rows.get(sym)
            positions.append({
                "symbol": sym, "qty": p.qty, "avg_price": round(p.avg_price, 2),
                "price": p.market_price, "pnl_pct": round((p.market_price or p.avg_price) / p.avg_price - 1, 4),
                "stop": t["stop"] if t else None, "target": t["target"] if t else None,
                "opened": t["opened"] if t else None, "reason": t["reason"] if t else None,
                "kennzahlen": snapshot(sym, stock_bars[sym]).to_dict() if sym in stock_bars and len(stock_bars[sym]) >= 60 else None,
            })
        cap = self.risk.capital(account)
        ex_value = cap * self.s.max_position_pct
        return {
            "konto": {"depotwert_eur": round(account.equity, 2), "cash_eur": round(account.cash_available, 2),
                      "max_positionswert_eur": round(ex_value, 2),
                      "max_verlust_je_trade_eur": round(cap * self.s.risk_per_trade_pct, 2),
                      "kosten_hin_und_zurueck_bei_max_position_eur": round(self.fees.round_trip(ex_value), 2),
                      "freie_plaetze": self.s.max_positions - len(account.positions)},
            "markt_dax_etf": idx.to_dict() if idx else None,
            "offene_positionen": positions,
            "kandidaten": [{**c.to_dict(), "klasse": self.s.asset_class(c.symbol),
                            "kurs_aktuell": live.get(c.symbol)} for c in cands],
            "ereignis_analogien": events,
            "eigene_bilanz": self.ledger.stats(),
            "kalibrierung": learning.calibration(self.ledger),
            "verschaerfungen": [v[1] for v in learning.adjustments(
                self.ledger, self.s.learning_min_samples).values()],
            "letzte_trades": self.ledger.recent_trades(8),
            "lektionen": self.ledger.lessons(),
        }

    # ------------------------------------------------------------------ cycle
    def run_cycle(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(self.tz)
        today = now.date()
        self.s.trading_enabled = self.ledger.get("trading_enabled", self.s.trading_enabled)
        acc = self.broker.account()
        self.reconcile(acc)
        acc = self.broker.account()
        ds = self._day_state(acc.equity, today)
        was_halted = ds.halted
        self.risk.update_guards(acc, ds)
        if ds.halted and not was_halted:
            self.notifier.event("⚠️ Bot gestoppt", ds.halt_reason + " – nur noch Verkäufe.")

        # Zeitstopp: Swing-Trades nicht ewig halten
        for t in self.ledger.open_trades():
            held = np.busday_count(date.fromisoformat(t["opened"]), today)
            if held >= self.s.max_holding_days and t["symbol"] in acc.positions:
                q = self.broker.quote(t["symbol"])
                self._exit(t["symbol"], acc.positions[t["symbol"]].qty, q.bid or q.last,
                           f"Zeitstopp nach {held} Tagen")
        acc = self.broker.account()

        summary = {"proposals": 0, "orders": 0, "skipped": ""}
        spent = self.ledger.api_cost(today)
        if spent >= self.s.api_budget_usd_per_day:
            summary["skipped"] = f"API-Tagesbudget erreicht ({spent:.2f} $)"
        elif not self.s.trading_enabled and not acc.positions:
            summary["skipped"] = "Handel deaktiviert"
        elif ds.halted and not acc.positions:
            summary["skipped"] = "Bot gestoppt"

        self._refresh_bars(today)
        learning.resolve_ideas(self.ledger, self._bars, today)
        learning.resolve_events(self.ledger, self._bars, today)
        if not summary["skipped"]:
            try:
                self.scan_events(today)
            except Exception:
                log.exception("Ereignis-Scan fehlgeschlagen – weiter ohne Analogien")
            ctx = self.build_context(acc, today)
            if not ctx["kandidaten"] and not ctx["offene_positionen"]:
                summary["skipped"] = "keine Kandidaten"
            else:
                res = self.analyst.analyze(ctx)
                self.ledger.log_api(self.s.model, res.tokens_in, res.tokens_out, res.searches,
                                    res.cost_usd, "cycle", today)
                self.market_view = res.market_view or res.error
                summary["proposals"] = len(res.proposals)
                summary["orders"] = self._execute(res.proposals, acc, ds, now)
        self._save_day(ds, today)
        self.status = summary["skipped"] or f"Zyklus {now:%H:%M}: {summary['orders']} Order(s)"
        self.publish(today)
        return summary

    def _execute(self, proposals: list[Proposal], acc, ds: DayState, now: datetime) -> int:
        orders = 0
        adj = learning.adjustments(self.ledger, self.s.learning_min_samples)
        # Verkäufe zuerst – das macht Cash und Plätze frei
        for p in sorted(proposals, key=lambda p: p.action != "SELL"):
            if p.action == "HOLD":
                log.info("beobachtet %s (Überzeugung %.2f): %s", p.symbol, p.conviction or 0,
                         (p.reason or "")[:200])
                continue
            quote = self.broker.quote(p.symbol)
            turnover = None
            if p.symbol in self._bars:
                df = self._bars[p.symbol]
                turnover = float((df["close"] * df["volume"]).iloc[-20:].mean())
            setup = self._snaps[p.symbol].setup if p.symbol in self._snaps else "unbekannt"
            klass = self.s.asset_class(p.symbol)
            analog = self._analog_support(p.symbol, now.date())
            extra, note = (0.0, "")
            if p.action == "BUY":
                extra, note = learning.extra_for(adj, setup, klass, p.conviction, analog)
            d = self.risk.evaluate(p, acc, quote, ds, now, turnover, extra, note)
            self.ledger.log_decision(p.symbol, p.action, d.approved, d.reasons, p.__dict__)
            if not d.approved:
                log.info("abgelehnt %s %s: %s", p.action, p.symbol, "; ".join(d.reasons))
                if p.action == "BUY":
                    self.ledger.log_idea(now.date(), p, klass, setup, False, False, analog)
                continue
            o = d.order
            if o.side == "SELL":
                self._exit(o.symbol, o.qty, o.limit, f"Claude: {p.reason[:80]}")
                orders += 1
            else:
                fill = self.broker.buy_bracket(o)
                self.ledger.log_idea(now.date(), p, klass, setup, True, bool(fill), analog)
                if fill:
                    self.ledger.open_trade(o.symbol, fill.qty, fill.price, fill.commission,
                                           self.fees.commission(fill.qty * fill.price) * 2,
                                           o.stop, o.target, p.reason, now.date(),
                                           setup, klass, p.conviction)
                    ds.trades_today += 1
                    orders += 1
                    self.notifier.event(
                        "Kauf", f"{o.symbol}: {fill.qty} Stk. zu {fill.price:.2f} € | Stop {o.stop} | "
                                f"Ziel {o.target}\n{p.reason[:160]}")
            acc = self.broker.account()
        return orders

    # ---------------------------------------------------------------- misc
    def publish(self, today: date) -> None:
        acc = self.broker.account()
        st = self.ledger.stats()
        day = self.ledger.get("day", {})
        start_capital = initial_capital(self.ledger.get("start_capital"), acc.equity)
        self.ledger.set("start_capital", start_capital)
        self.notifier.publish_state({
            "equity": round(acc.equity, 2), "cash": round(acc.cash_available, 2),
            "day_pnl": round(acc.equity - day.get("start", acc.equity), 2),
            "total_pnl": round(acc.equity - start_capital, 2),
            "fees_total": st["fees_eur"], "api_cost_today": round(self.ledger.api_cost(today), 3),
            "positions": len(acc.positions), "status": self.status[:250],
            "market_view": (self.market_view or "–")[:250],
        }, attrs={
            "positions": {"liste": [p.__dict__ for p in acc.positions.values()]},
            "total_pnl": st, "market_view": {"text": self.market_view},
        }, trading=self.s.trading_enabled)

    def end_of_day(self, now: datetime) -> None:
        acc = self.broker.account()
        self.ledger.log_equity(acc.equity, acc.cash_available, now)
        n_ideas = len(self.ledger.resolved_ideas())
        if now.weekday() == 4 and (self.ledger.stats()["closed_trades"] >= 3 or n_ideas >= 5):
            text, usd = self.analyst.lesson(
                {**self.ledger.stats(), "kalibrierung": learning.calibration(self.ledger)},
                self.ledger.recent_trades(15))
            self.ledger.log_api(self.s.review_model, 0, 0, 0, usd, "lesson", now.date())
            if text:
                self.ledger.add_lesson(text)
                self.notifier.event("Wochenrückblick", text)
        self.publish(now.date())

    def _run_slot(self, t: str, now: datetime) -> None:
        """Einen Termin ausführen. Bei Verbindungsabbruch einmal neu verbinden und wiederholen."""
        for attempt in (1, 2):
            try:
                if hasattr(self.broker, "ensure_connected"):
                    self.broker.ensure_connected()
                if t == "17:40":
                    self.end_of_day(now)
                else:
                    log.info("Zyklus %s: %s", t, self.run_cycle(now))
                return
            except (ConnectionError, OSError, TimeoutError) as e:
                if attempt == 2 or not hasattr(self.broker, "reconnect"):
                    raise
                log.warning("Verbindung verloren (%s) – verbinde neu und wiederhole", e)
                self.broker.reconnect()

    def loop(self) -> None:
        done: set[str] = set()
        while True:
            now = datetime.now(self.tz)
            key_day = now.date().isoformat()
            if is_trading_day(now.date()):
                for t in self.s.cycle_times + ["17:40"]:
                    key = f"{key_day} {t}"
                    h, m = map(int, t.split(":"))
                    due = now.replace(hour=h, minute=m, second=0, microsecond=0)
                    if key not in done and due <= now < due + timedelta(minutes=30):
                        done.add(key)
                        try:
                            self._run_slot(t, now)
                        except Exception as e:
                            log.exception("Zyklus fehlgeschlagen")
                            self.status = f"Fehler: {e}"[:250]
                            self.notifier.event("Claude Trader Fehler", str(e)[:200])
            done = {k for k in done if k.startswith(key_day)}
            _time.sleep(30)
