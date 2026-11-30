"""Die Lernschleife.

1. Jede Kaufidee von Claude – ausgeführt oder abgelehnt – wird mit Einstieg,
   Stop und Ziel gespeichert und später gegen die echten Kurse ausgewertet:
   Was wäre zuerst erreicht worden, Stop oder Ziel? Das liefert viel mehr
   Lerndaten als die wenigen echten Trades, und es zeigt auch, ob die
   Filter zu streng oder zu locker sind.
2. Daraus entsteht eine Kalibrierung: Wie treffsicher ist Claude bei hoher
   vs. niedriger Überzeugung, bei welchem Setup, bei Aktien vs. Rohstoffen,
   mit vs. ohne historische Analogien? Diese Tabelle sieht Claude in jedem
   Zyklus.
3. Wo die Bilanz nach genügend Fällen schlecht ist, verschärft der Code
   automatisch die Hürde (höhere Mindest-Überzeugung bis hin zur Sperre).
   Lockern kann die Lernschleife nie – die festen Grenzen bleiben.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

import pandas as pd

from .ledger import Ledger


def _bars_after(df: pd.DataFrame, day: date) -> pd.DataFrame:
    d = pd.to_datetime(df["date"]).dt.date
    return df[d > day]


def evaluate_idea(entry, stop, target, horizon, future: pd.DataFrame):
    """Gibt (outcome, r_multiple, ret) zurück oder None, wenn noch offen.
    Stop wird vor dem Ziel geprüft (konservativ, falls beides an einem Tag)."""
    if not entry or not stop or not target or stop >= entry:
        return "ungueltig", 0.0, 0.0
    risk = entry - stop
    for n, (_, row) in enumerate(future.iterrows(), start=1):
        if row["low"] <= stop:
            exit_px, outcome = min(stop, row["open"]), "stop"
        elif row["high"] >= target:
            exit_px, outcome = max(target, row["open"]), "ziel"
        elif n >= horizon:
            exit_px, outcome = row["close"], "zeit"
        else:
            continue
        return outcome, round((exit_px - entry) / risk, 3), round(exit_px / entry - 1, 5)
    return None


def resolve_ideas(ledger: Ledger, bars: dict[str, pd.DataFrame], today: date) -> int:
    done = 0
    for idea in ledger.open_ideas():
        df = bars.get(idea["symbol"])
        if df is None or "date" not in df:
            continue
        res = evaluate_idea(idea["entry"], idea["stop"], idea["target"], idea["horizon"] or 5,
                            _bars_after(df, date.fromisoformat(idea["day"])))
        if res:
            ledger.resolve_idea(idea["id"], *res, today)
            done += 1
    return done


def resolve_events(ledger: Ledger, bars: dict[str, pd.DataFrame], today: date) -> int:
    """Hat die Analogie-Prognose gestimmt? Nach 10 Handelstagen nachmessen."""
    done = 0
    for ev in ledger.open_events():
        df = bars.get(ev["symbol"])
        if df is None or "date" not in df or not ev["base_price"]:
            continue
        fut = _bars_after(df, date.fromisoformat(ev["day"]))
        if len(fut) < 10:
            continue
        ret10 = float(fut["close"].iloc[9] / ev["base_price"] - 1)
        hyp = (ev["hypothesis"] or "").lower()
        hit = None if hyp not in ("steigt", "faellt") else (ret10 > 0) == (hyp == "steigt")
        ledger.resolve_event(ev["id"], round(ret10, 5), hit)
        done += 1
    return done


def _conv_bucket(c: float) -> str:
    if c < 0.6:
        return "<0.6"
    return "0.6-0.7" if c < 0.7 else "0.7-0.8" if c < 0.8 else ">=0.8"


def _summ(rows) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    rs = [r["r_multiple"] for r in rows]
    return {"n": n, "trefferquote": round(sum(1 for x in rs if x > 0) / n, 3),
            "avg_R": round(sum(rs) / n, 3)}


def calibration(ledger: Ledger, window: int = 150) -> dict:
    """window: nur die jüngsten Ideen zählen, damit sich das System an neue
    Marktphasen anpasst und eine Sperre auch wieder aufgehoben werden kann
    (abgelehnte Ideen werden weiter ausgewertet)."""
    rows = [r for r in ledger.resolved_ideas() if r["outcome"] != "ungueltig"][-window:]
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        groups[f"ueberzeugung:{_conv_bucket(r['conviction'] or 0)}"].append(r)
        groups[f"setup:{r['setup'] or 'unbekannt'}"].append(r)
        groups[f"klasse:{r['asset_class'] or 'aktie'}"].append(r)
        groups[f"analogie:{r['analog_support'] or 'keine'}"].append(r)
        groups["ausgefuehrt" if r["executed"] else
               ("freigegeben_nicht_gefuellt" if r["approved"] else "abgelehnt")].append(r)
    ev = ledger.db.execute("SELECT hit FROM events WHERE hit IS NOT NULL").fetchall()
    return {
        "alle_ideen": _summ(rows),
        "gruppen": {k: _summ(v) for k, v in sorted(groups.items())},
        "analogie_prognosen": {"n": len(ev),
                               "trefferquote": round(sum(e["hit"] for e in ev) / len(ev), 3) if ev else None},
        "hinweis": "R = Gewinn/Verlust in Vielfachen des Risikos bis zum Stop, vor Gebühren.",
    }


def adjustments(ledger: Ledger, min_samples: int = 8) -> dict[str, tuple[float, str]]:
    """Gruppe -> (zusätzlich nötige Überzeugung, Begründung). Nur Verschärfungen."""
    cal = calibration(ledger)["gruppen"]
    out = {}
    for key, st in cal.items():
        if not key.split(":")[0] in ("ueberzeugung", "setup", "klasse", "analogie"):
            continue
        if st.get("n", 0) < min_samples:
            continue
        if st["avg_R"] < -0.3:
            out[key] = (0.4, f"gesperrt: {key} avg R {st['avg_R']} bei n={st['n']}")
        elif st["avg_R"] < 0:
            out[key] = (0.1, f"verschärft: {key} avg R {st['avg_R']} bei n={st['n']}")
    return out


def extra_for(adj: dict, setup: str, asset_class: str, conviction: float,
              analog: str = "keine") -> tuple[float, str]:
    keys = [f"setup:{setup}", f"klasse:{asset_class}",
            f"ueberzeugung:{_conv_bucket(conviction)}", f"analogie:{analog}"]
    hits = [adj[k] for k in keys if k in adj]
    if not hits:
        return 0.0, ""
    best = max(hits, key=lambda x: x[0])
    return best
