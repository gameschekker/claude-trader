"""Journal in SQLite: jede Entscheidung, jeder Trade, jede Gebühr, jeder
API-Cent. Daraus entsteht die Erfolgsbilanz, die Claude in jedem Zyklus sieht
(Lernen im Betrieb) und die du im Dashboard siehst."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY, ts TEXT, symbol TEXT, action TEXT, approved INTEGER,
  reasons TEXT, proposal TEXT);
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY, symbol TEXT, qty INTEGER, entry REAL, exit REAL,
  fees REAL DEFAULT 0, est_fees REAL DEFAULT 0, pnl REAL, opened TEXT, closed TEXT,
  stop REAL, target REAL, reason TEXT, exit_reason TEXT,
  setup TEXT, asset_class TEXT, conviction REAL);
CREATE TABLE IF NOT EXISTS equity(ts TEXT PRIMARY KEY, equity REAL, cash REAL);
CREATE TABLE IF NOT EXISTS api_usage(
  id INTEGER PRIMARY KEY, ts TEXT, day TEXT, model TEXT, tokens_in INTEGER,
  tokens_out INTEGER, searches INTEGER, usd REAL, purpose TEXT);
CREATE TABLE IF NOT EXISTS lessons(id INTEGER PRIMARY KEY, ts TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ideas(
  id INTEGER PRIMARY KEY, day TEXT, symbol TEXT, asset_class TEXT, setup TEXT,
  entry REAL, stop REAL, target REAL, conviction REAL, horizon INTEGER,
  approved INTEGER, executed INTEGER DEFAULT 0, analog_support TEXT,
  outcome TEXT, r_multiple REAL, ret REAL, resolved_day TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, day TEXT, event TEXT, type TEXT, symbol TEXT,
  hypothesis TEXT, analog_dates TEXT, stats TEXT, base_price REAL,
  realized_ret10 REAL, hit INTEGER);
"""


class Ledger:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---------------------------------------------------------------- kv
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(value)))
        self.db.commit()

    # ----------------------------------------------------------- writes
    def log_decision(self, symbol, action, approved, reasons, proposal: dict) -> None:
        self.db.execute(
            "INSERT INTO decisions(ts,symbol,action,approved,reasons,proposal) VALUES(?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), symbol, action, int(approved),
             "; ".join(reasons), json.dumps(proposal, ensure_ascii=False)),
        )
        self.db.commit()

    def open_trade(self, symbol, qty, entry, fees, est_fees, stop, target, reason, opened=None,
                   setup=None, asset_class=None, conviction=None) -> int:
        cur = self.db.execute(
            "INSERT INTO trades(symbol,qty,entry,fees,est_fees,opened,stop,target,reason,"
            "setup,asset_class,conviction) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, qty, entry, fees, est_fees, (opened or date.today()).isoformat(),
             stop, target, reason, setup, asset_class, conviction),
        )
        self.db.commit()
        return cur.lastrowid

    def close_trade(self, symbol, exit_price, fees, exit_reason, closed=None) -> float | None:
        row = self.db.execute(
            "SELECT * FROM trades WHERE symbol=? AND closed IS NULL ORDER BY id DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        if not row:
            return None
        total_fees = row["fees"] + fees
        pnl = row["qty"] * (exit_price - row["entry"]) - total_fees
        self.db.execute(
            "UPDATE trades SET exit=?, fees=?, pnl=?, closed=?, exit_reason=? WHERE id=?",
            (exit_price, total_fees, pnl, (closed or date.today()).isoformat(), exit_reason, row["id"]),
        )
        self.db.commit()
        return pnl

    def open_trades(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM trades WHERE closed IS NULL").fetchall()

    def log_equity(self, equity: float, cash: float, ts: datetime | None = None) -> None:
        self.db.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?)",
                        ((ts or datetime.now()).isoformat(timespec="minutes"), equity, cash))
        self.db.commit()

    def log_api(self, model, tokens_in, tokens_out, searches, usd, purpose, day: date | None = None):
        self.db.execute(
            "INSERT INTO api_usage(ts,day,model,tokens_in,tokens_out,searches,usd,purpose)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), (day or date.today()).isoformat(),
             model, tokens_in, tokens_out, searches, usd, purpose),
        )
        self.db.commit()

    def add_lesson(self, text: str, keep: int = 12) -> None:
        self.db.execute("INSERT INTO lessons(ts,text) VALUES(?,?)",
                        (datetime.now().isoformat(timespec="seconds"), text[:600]))
        self.db.execute(
            "DELETE FROM lessons WHERE id NOT IN (SELECT id FROM lessons ORDER BY id DESC LIMIT ?)",
            (keep,),
        )
        self.db.commit()

    # ------------------------------------------------------- ideas/events
    def log_idea(self, day: date, p, asset_class: str, setup: str, approved: bool,
                 executed: bool, analog_support: str = "") -> None:
        self.db.execute(
            "INSERT INTO ideas(day,symbol,asset_class,setup,entry,stop,target,conviction,horizon,"
            "approved,executed,analog_support) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (day.isoformat(), p.symbol, asset_class, setup, p.entry, p.stop, p.target,
             p.conviction, p.horizon_days, int(approved), int(executed), analog_support),
        )
        self.db.commit()

    def open_ideas(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM ideas WHERE outcome IS NULL").fetchall()

    def resolve_idea(self, idea_id: int, outcome: str, r_multiple: float, ret: float, day: date):
        self.db.execute("UPDATE ideas SET outcome=?, r_multiple=?, ret=?, resolved_day=? WHERE id=?",
                        (outcome, r_multiple, ret, day.isoformat(), idea_id))
        self.db.commit()

    def resolved_ideas(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM ideas WHERE outcome IS NOT NULL ORDER BY id").fetchall()

    def log_event(self, day: date, event: str, etype: str, symbol: str, hypothesis: str,
                  analog_dates: list, stats: dict, base_price: float | None) -> None:
        self.db.execute(
            "INSERT INTO events(day,event,type,symbol,hypothesis,analog_dates,stats,base_price)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (day.isoformat(), event[:300], etype[:80], symbol, hypothesis,
             json.dumps(analog_dates), json.dumps(stats), base_price),
        )
        self.db.commit()

    def events_for(self, day: date) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM events WHERE day=?", (day.isoformat(),)).fetchall()

    def open_events(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM events WHERE realized_ret10 IS NULL").fetchall()

    def resolve_event(self, event_id: int, ret10: float, hit: bool | None) -> None:
        self.db.execute("UPDATE events SET realized_ret10=?, hit=? WHERE id=?",
                        (ret10, None if hit is None else int(hit), event_id))
        self.db.commit()

    # ------------------------------------------------------------ reads
    def api_cost(self, day: date | None = None) -> float:
        q = "SELECT COALESCE(SUM(usd),0) s FROM api_usage"
        if day:
            return self.db.execute(q + " WHERE day=?", (day.isoformat(),)).fetchone()["s"]
        return self.db.execute(q).fetchone()["s"]

    def lessons(self) -> list[str]:
        return [r["text"] for r in self.db.execute("SELECT text FROM lessons ORDER BY id")]

    def stats(self) -> dict:
        rows = self.db.execute("SELECT * FROM trades WHERE closed IS NOT NULL").fetchall()
        n = len(rows)
        wins = [r["pnl"] for r in rows if r["pnl"] > 0]
        losses = [r["pnl"] for r in rows if r["pnl"] <= 0]
        fees = sum(r["fees"] for r in rows)
        est = sum(r["est_fees"] for r in rows)
        return {
            "closed_trades": n,
            "win_rate": round(len(wins) / n, 3) if n else None,
            "net_pnl_eur": round(sum(r["pnl"] for r in rows), 2),
            "fees_eur": round(fees, 2),
            "fee_drift_eur": round(fees - est, 2),   # tatsächlich vs. geschätzt
            "avg_win_eur": round(sum(wins) / len(wins), 2) if wins else None,
            "avg_loss_eur": round(sum(losses) / len(losses), 2) if losses else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) else None,
            "api_cost_usd": round(self.api_cost(), 2),
        }

    def recent_trades(self, n: int = 10) -> list[dict]:
        rows = self.db.execute(
            "SELECT symbol,qty,entry,exit,pnl,fees,opened,closed,reason,exit_reason FROM trades"
            " WHERE closed IS NOT NULL ORDER BY id DESC LIMIT ?", (n,),
        ).fetchall()
        return [dict(r) for r in rows]
