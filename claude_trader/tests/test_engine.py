from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd

from trader.analyst import AnalysisResult, ClaudeAnalyst, parse_response
from trader.broker import INDEX_PROXY, SimBroker
from trader.config import Settings
from trader.engine import Engine
from trader.ledger import Ledger
from trader.models import Proposal


DATES = pd.bdate_range("2025-06-02", periods=400).date


def bars(seed, drift, n=200, start=50.0):
    rng = np.random.default_rng(seed)
    c = start * np.cumprod(1 + drift + rng.normal(0, 0.015, n))
    o = c * (1 + rng.normal(0, 0.003, n))
    return pd.DataFrame({"date": DATES[:n], "open": o, "high": np.maximum(o, c) * 1.008,
                         "low": np.minimum(o, c) * 0.992, "close": c,
                         "volume": rng.integers(200_000, 400_000, n)})


class FakeAnalyst:
    """Kauft blind den besten Kandidaten zu den Hinweis-Stops – testet nur die Mechanik."""
    def __init__(self):
        self.calls = 0

    def analyze(self, ctx):
        self.calls += 1
        props = [Proposal("BUY", c["symbol"], c["close"], c["hint_stop"], c["hint_target"], 0.8)
                 for c in ctx["kandidaten"][:2]]
        # ab und zu einen unsinnigen Leerverkauf vorschlagen
        props.append(Proposal("SELL", "ZZZ", 10, conviction=0.9))
        return AnalysisResult("test", props, cost_usd=0.01)

    def lesson(self, *a):
        return "", 0.0

    def scan_events(self, symbols, ctx=None):
        from trader.analyst import EventScan
        self.scans = getattr(self, "scans", 0) + 1
        return EventScan([{"event": "Test", "type": "t", "date": "", "symbols": [symbols[0]],
                           "hypothesis": "steigt", "why": "", "sources": [],
                           "analogs": [{"date": str(DATES[70])}, {"date": str(DATES[90])},
                                       {"date": str(DATES[110])}]}], cost_usd=0.02)


def test_simulation_respects_all_limits():
    syms = ["SAP", "SIE", "ALV", "BAS", "DTE", "RWE"]
    data = {s: bars(i, 0.001 * (i % 3 - 0.5)) for i, s in enumerate(syms)}
    data[INDEX_PROXY] = bars(99, 0.0005)
    s = Settings.from_dict({"anthropic_api_key": "x", "universe": syms, "mqtt_enabled": False,
                            "min_avg_turnover_eur": 0})
    broker = SimBroker(data, cash=1000)
    lg = Ledger()
    eng = Engine(s, broker, FakeAnalyst(), lg)
    min_cash = 1e9
    for _ in range(120):
        t = datetime.combine(DATES[broker.i], datetime.min.time()).replace(hour=9, minute=20)
        eng._bars_day = None
        eng.run_cycle(t)
        acc = broker.account()
        min_cash = min(min_cash, acc.cash_available)
        assert len(acc.positions) <= s.max_positions
        for p in acc.positions.values():
            assert p.qty > 0                                  # nie short
            assert p.qty * p.avg_price <= acc.equity * s.max_position_pct + 1 or lg.get("hwm") > 1000
        broker.advance()
    assert min_cash >= 0
    # Lernschleife hat Ideen ausgewertet und Ereignisse gespeichert
    assert len(lg.resolved_ideas()) > 10
    assert lg.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"] > 0
    assert eng.analyst.scans <= 120          # max. ein Scan pro Tag
    st = lg.stats()
    assert st["closed_trades"] > 0
    # jede Leerverkaufs-Idee wurde abgelehnt
    rows = lg.db.execute("SELECT approved FROM decisions WHERE symbol='ZZZ'").fetchall()
    assert rows and all(r["approved"] == 0 for r in rows)
    # Gebühren sind im Ergebnis enthalten
    assert st["fees_eur"] > 0


def test_budget_stops_claude_calls():
    syms = ["SAP"]
    data = {"SAP": bars(1, 0.002), INDEX_PROXY: bars(2, 0.0)}
    s = Settings.from_dict({"anthropic_api_key": "x", "universe": syms, "mqtt_enabled": False,
                            "api_budget_usd_per_day": 0.0})
    fa = FakeAnalyst()
    eng = Engine(s, SimBroker(data), fa, Ledger())
    out = eng.run_cycle(datetime(2026, 1, 5, 9, 20))
    assert fa.calls == 0 and "budget" in out["skipped"].lower()


def test_parse_response_handles_text_and_junk():
    text = 'Ich habe recherchiert...\n```json\n{"market_view":"ruhig","proposals":[' \
           '{"action":"buy","symbol":"sap","entry":"100","stop":96,"target":110,"conviction":1.4},' \
           '{"action":"SHORT","symbol":"X"}]}\n```'
    view, props = parse_response(text)
    assert view == "ruhig" and len(props) == 1
    assert props[0].symbol == "SAP" and props[0].entry == 100 and props[0].conviction == 1.0
    assert parse_response("kein json") == ("", [])


def test_analyst_cost_and_tool_config():
    captured = {}

    class Msgs:
        def create(self, **kw):
            captured.update(kw)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text='```json\n{"market_view":"x","proposals":[]}\n```')],
                usage=SimpleNamespace(input_tokens=20_000, output_tokens=1_000,
                                      server_tool_use=SimpleNamespace(web_search_requests=3)))

    a = ClaudeAnalyst(Settings.from_dict({"anthropic_api_key": "x"}),
                      client=SimpleNamespace(messages=Msgs()))
    r = a.analyze({"kandidaten": []})
    assert captured["tools"][0]["type"] == "web_search_20260318"
    assert abs(r.cost_usd - (0.04 + 0.01 + 0.03)) < 1e-9   # Sonnet 5.5: 2 $/10 $
    a.scan_events(["SAP"])
    assert captured["model"] == a.s.review_model                # Ereignis-Scan mit Haiku
    _, _, _, usd = a._cost(SimpleNamespace(input_tokens=20_000, output_tokens=1_000), a.s.review_model)
    assert abs(usd - (0.002 + 0.0005)) < 1e-9


def test_cycle_reconnects_once_after_socket_disconnect():
    calls = {"reconnect": 0, "run": 0}

    class B:
        def ensure_connected(self):
            pass

        def reconnect(self):
            calls["reconnect"] += 1

    class E(Engine):
        def __init__(self):
            self.broker = B()

        def run_cycle(self, now=None):
            calls["run"] += 1
            if calls["run"] == 1:
                raise ConnectionError("Socket disconnect")
            return {}

    E()._run_slot("09:20", datetime(2026, 12, 4, 9, 20))
    assert calls == {"reconnect": 1, "run": 2}


def test_search_errors_are_detected():
    from trader.analyst import search_errors
    content = [
        SimpleNamespace(type="text", text="x"),
        SimpleNamespace(type="web_search_tool_result", content=[{"type": "web_search_result"}]),
        SimpleNamespace(type="web_search_tool_result",
                        content=SimpleNamespace(type="web_search_tool_result_error", error_code="max_uses_exceeded")),
        SimpleNamespace(type="web_search_tool_result",
                        content={"type": "web_search_tool_result_error", "error_code": "too_many_requests"}),
    ]
    assert search_errors(content) == ["max_uses_exceeded", "too_many_requests"]
