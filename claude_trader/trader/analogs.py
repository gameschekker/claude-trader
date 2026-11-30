"""Historische Analogien – Claude nennt, der Code misst.

Claude erkennt aktuelle Ereignisse (z. B. "EZB senkt überraschend",
"Ölangebotsschock", "Gewinnwarnung eines Branchenriesen", "neue US-Zölle")
und nennt vergleichbare Ereignisse aus der Vergangenheit mit Datum.
Dieses Modul prüft dann mit echten Kursdaten, wie die betroffenen Werte
damals reagiert haben – absolut und relativ zum DAX. Nur diese gemessenen
Zahlen fließen in die Entscheidung, nicht Claudes Erinnerung daran.

Grenzen: kleine Fallzahlen, andere Marktphasen, und vieles ist beim
nächsten Zyklus schon eingepreist. Darum zählt die Analogie nur als
zusätzlicher Hinweis und wird selbst laufend auf Treffsicherheit geprüft.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

HORIZONS = (1, 5, 10)


def _dated(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["_d"] = pd.to_datetime(out["date"]).dt.date
    return out.reset_index(drop=True)


def reaction(df: pd.DataFrame, idx: pd.DataFrame | None, event_day: date) -> dict | None:
    """Rendite vom letzten Schluss VOR dem Ereignis bis k Handelstage danach."""
    d = _dated(df)
    before = d.index[d["_d"] < event_day]
    after = d.index[d["_d"] >= event_day]
    if len(before) == 0 or len(after) < max(HORIZONS):
        return None
    base_i, first_i = before[-1], after[0]
    # Lücken (Daten fehlen um das Datum herum) nicht als Fall werten
    if (d.loc[first_i, "_d"] - d.loc[base_i, "_d"]).days > 7:
        return None
    base = d.loc[base_i, "close"]
    out = {"datum": event_day.isoformat()}
    idx_d = _dated(idx) if idx is not None else None
    for k in HORIZONS:
        px = d.loc[first_i + k - 1, "close"]
        r = float(px / base - 1)
        out[f"ret{k}"] = round(r, 4)
        if idx_d is not None:
            ib = idx_d.index[idx_d["_d"] < event_day]
            ia = idx_d.index[idx_d["_d"] >= event_day]
            if len(ib) and len(ia) >= k:
                ir = float(idx_d.loc[ia[0] + k - 1, "close"] / idx_d.loc[ib[-1], "close"] - 1)
                out[f"abn{k}"] = round(r - ir, 4)
    return out


def analog_stats(df, idx, dates: list[date], hypothesis: str = "", min_n: int = 3) -> dict:
    cases = [c for c in (reaction(df, idx, d) for d in dates) if c]
    st = {"n": len(cases), "faelle": cases}
    if not cases:
        st["unterstuetzung"] = "zu_wenig"
        return st
    key = "abn10" if all("abn10" in c for c in cases) else "ret10"
    for k in HORIZONS:
        vals = [c[f"ret{k}"] for c in cases]
        st[f"mittel_ret{k}"] = round(float(np.mean(vals)), 4)
        st[f"median_ret{k}"] = round(float(np.median(vals)), 4)
    vals = np.array([c[key] for c in cases])
    st[f"mittel_{key}"] = round(float(vals.mean()), 4)
    hyp = hypothesis.lower()
    sign = 1 if hyp == "steigt" else -1 if hyp == "faellt" else (1 if vals.mean() >= 0 else -1)
    hit = float((np.sign(vals) == sign).mean())
    st["trefferquote_richtung"] = round(hit, 3)
    if len(cases) < min_n:
        st["unterstuetzung"] = "zu_wenig"
    elif hit >= 0.7 and abs(vals.mean()) >= 0.02 and np.sign(vals.mean()) == sign:
        st["unterstuetzung"] = "stark"
    elif hit >= 0.55 and np.sign(vals.mean()) == sign:
        st["unterstuetzung"] = "schwach"
    elif hit <= 0.4:
        st["unterstuetzung"] = "widerspricht"
    else:
        st["unterstuetzung"] = "uneinheitlich"
    return st


def parse_dates(items) -> list[date]:
    out = []
    for it in items or []:
        raw = it.get("date") if isinstance(it, dict) else it
        try:
            out.append(date.fromisoformat(str(raw)[:10]))
        except ValueError:
            continue
    return sorted(set(out))
