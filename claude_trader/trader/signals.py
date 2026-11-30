"""Quantitative Vorauswahl. Claude bekommt nicht 40 Aktien roh, sondern eine
kurze, nachvollziehbare Liste mit Kennzahlen – das spart API-Kosten und
zwingt die Entscheidungen auf eine messbare Grundlage."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd


@dataclass
class Snapshot:
    symbol: str
    close: float
    sma20: float
    sma50: float
    rsi14: float
    atr14: float
    atr_pct: float
    ret5: float
    ret20: float
    rel_strength20: float       # Rendite 20T minus Index-Rendite 20T
    vol_ratio: float            # Volumen heute / Ø 20T
    avg_turnover20: float       # Ø Tagesumsatz in EUR
    breakout20: bool
    setup: str                  # "trend", "pullback", "none"
    score: float
    hint_stop: float
    hint_target: float

    def to_dict(self) -> dict:
        d = asdict(self)
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in d.items()}


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def snapshot(symbol: str, df: pd.DataFrame, index_ret20: float = 0.0) -> Snapshot | None:
    """df: Tagesbalken mit Spalten open, high, low, close, volume (aufsteigend)."""
    if df is None or len(df) < 60:
        return None
    c = df["close"]
    sma20, sma50 = c.rolling(20).mean().iloc[-1], c.rolling(50).mean().iloc[-1]
    r = rsi(c).iloc[-1]
    a = atr(df).iloc[-1]
    close = float(c.iloc[-1])
    ret5 = close / c.iloc[-6] - 1
    ret20 = close / c.iloc[-21] - 1
    vol_ratio = df["volume"].iloc[-1] / max(df["volume"].iloc[-21:-1].mean(), 1)
    turnover = float((df["close"] * df["volume"]).iloc[-20:].mean())
    breakout = close >= df["high"].iloc[-21:-1].max()

    trend_up = close > sma50 and sma20 > sma50
    if trend_up and (breakout or ret5 > 0) and r < 75:
        setup = "trend"
    elif trend_up and r < 40:
        setup = "pullback"
    else:
        setup = "none"

    rel = ret20 - index_ret20
    score = 0.0
    if setup != "none":
        score = (
            1.0
            + 4 * rel
            + (0.5 if breakout else 0)
            + 0.3 * min(vol_ratio, 3)
            - 2 * max(a / close - 0.04, 0)  # sehr volatile Werte abwerten
        )
    return Snapshot(
        symbol, close, float(sma20), float(sma50), float(r), float(a), float(a / close),
        float(ret5), float(ret20), float(rel), float(vol_ratio), turnover, bool(breakout),
        setup, float(score), round(float(close - 2 * a), 2), round(float(close + 3 * a), 2),
    )


def rank_candidates(
    bars: dict[str, pd.DataFrame],
    index_df: pd.DataFrame | None = None,
    top_n: int = 8,
    min_turnover: float = 0.0,
) -> list[Snapshot]:
    index_ret20 = 0.0
    if index_df is not None and len(index_df) > 21:
        index_ret20 = float(index_df["close"].iloc[-1] / index_df["close"].iloc[-21] - 1)
    snaps = [snapshot(sym, df, index_ret20) for sym, df in bars.items()]
    snaps = [s for s in snaps if s and s.setup != "none" and s.avg_turnover20 >= min_turnover]
    return sorted(snaps, key=lambda s: s.score, reverse=True)[:top_n]
