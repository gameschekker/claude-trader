"""Claude als Analyst. Bekommt Kennzahlen, Depot, eigene Erfolgsbilanz und
recherchiert per Websuche (Nachrichten, Ad-hoc-Meldungen, Termine, Makro).
Liefert nur Vorschläge im JSON-Format – ausgeführt wird erst nach dem
Risiko-Check."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime

from .config import Settings
from .models import Proposal

log = logging.getLogger(__name__)


def search_errors(content) -> list[str]:
    """Fehlercodes der Websuche aus der Antwort (z. B. max_uses_exceeded, too_many_requests)."""
    out = []
    for b in content or []:
        if getattr(b, "type", "") != "web_search_tool_result":
            continue
        c = getattr(b, "content", None)
        if isinstance(c, dict):
            code = c.get("error_code") if c.get("type") == "web_search_tool_result_error" else None
        else:
            code = getattr(c, "error_code", None) if getattr(c, "type", "") == "web_search_tool_result_error" else None
        if code:
            out.append(str(code))
    return out


def log_search(kind: str, searches: int, errors: list[str]) -> None:
    if errors:
        log.warning("Websuche %s: %d Suche(n), Fehler: %s", kind, searches, ", ".join(errors))
    else:
        log.info("Websuche %s: %d Suche(n), keine Fehler", kind, searches)

SYSTEM = """Du bist der Analyst eines kleinen, vollautomatischen Aktien-Swing-Trading-Systems \
für einen Privatanleger in Deutschland (Konto in EUR, Handelsplatz Xetra).

Feste Rahmenbedingungen (werden zusätzlich im Code erzwungen, du kannst sie nicht ändern):
- Nur Käufe aus der vorgegebenen Kandidatenliste (DAX-Aktien und Rohstoff-ETCs: GOLD, SILBER,
  PLATIN, BRENT – ungehebelt) und Verkäufe bestehender Positionen. Max. eine Rohstoff-Position.
- Keine Leerverkäufe, kein Hebel, keine Derivate. Maximalverlust = eingesetztes Kapital.
- Jede Order kostet mind. ca. 1,45 € plus Spread. Kleine Bewegungen lohnen sich nicht.
- Haltedauer 1 bis 10 Handelstage. Jeder Kauf braucht Einstieg (Limit), Stop und Kursziel.
- Kauf nur, wenn Chance/Risiko >= 1,5 und der Stop technisch sinnvoll ist (Richtwert: 2x ATR).
- Das Limit ("entry") muss nahe "kurs_aktuell" liegen (höchstens 1 % Abweichung), sonst lehnt der
  Code die Order ab. Die Kennzahlen beruhen auf Schlusskursen, "kurs_aktuell" ist der jetzige Kurs.
  Richte Stop und Ziel ebenfalls am aktuellen Kurs aus.

Deine Aufgabe:
1. Recherchiere mit der Websuche gezielt, was für die Kandidaten und offenen Positionen JETZT \
relevant ist: Unternehmensnachrichten, Ad-hoc-Meldungen, Quartalszahlen-Termine in den nächsten \
10 Tagen, Analystenänderungen, Branchen- und Makrothemen (EZB, Fed, US-Inflationsdaten, Zölle, \
Konjunkturdaten). Nutze die Suchen sparsam und gezielt.
2. Bewerte nüchtern. "Nichts tun" ist oft die beste Entscheidung. Erfinde keine Fakten; wenn \
du etwas nicht findest, sag das.
3. Lerne aus deiner eigenen Bilanz: "kalibrierung" zeigt, wie gut deine bisherigen Ideen \
tatsächlich waren (nach Überzeugung, Setup, Anlageklasse, mit/ohne Analogien). Wenn hohe \
Überzeugung bei dir bisher nicht treffsicherer war, vergib sie sparsamer. "verschaerfungen" \
sind Hürden, die der Code wegen schwacher Ergebnisse automatisch erhöht hat.
4. "ereignis_analogien" enthält aktuelle Ereignisse und die GEMESSENE Kursreaktion betroffener \
Werte bei vergleichbaren Ereignissen in der Vergangenheit (Rendite nach 1/5/10 Tagen, relativ \
zum DAX). Nutze das als zusätzlichen Hinweis, nicht als Gewissheit: Prüfe, ob die Reaktion \
diesmal schon eingepreist ist ("bewegung_seit_ereignis") und ob die Lage wirklich vergleichbar \
ist. "widerspricht" heißt: Die Geschichte spricht gegen die naheliegende Erwartung.

Antworte am Ende mit GENAU EINEM JSON-Objekt in einem ```json-Block:
{
  "market_view": "1-3 Sätze zur Lage",
  "proposals": [
    {"action": "BUY|SELL|HOLD", "symbol": "SAP", "entry": 0.0, "stop": 0.0, "target": 0.0,
     "conviction": 0.0, "horizon_days": 5, "reason": "kurze Begründung auf Deutsch",
     "sources": ["url"]}
  ]
}
conviction ist 0..1 (unter 0,6 wird nicht gehandelt). Für offene Positionen gib HOLD oder SELL an."""


EVENT_SYSTEM = """Du bist Ereignis-Analyst für ein Trading-System (DAX-Aktien und Rohstoff-ETCs \
GOLD, SILBER, PLATIN, BRENT auf Xetra). Suche mit der Websuche nach den wichtigsten aktuellen \
Ereignissen der letzten 1–3 Tage weltweit, die Kurse dieser Werte in den nächsten Tagen \
bewegen könnten: Geldpolitik, Konjunkturdaten, Geopolitik/Konflikte, Zölle/Handel, \
Rohstoffangebot (OPEC, Förderausfälle), Unternehmensmeldungen, Branchennachrichten, Regulierung.

Für jedes Ereignis: Nenne 3 bis 8 historische Ereignisse, die in Art und Umfeld wirklich \
vergleichbar sind, mit dem genauen Datum (Tag, an dem die Nachricht erstmals bekannt wurde). \
Nur reale, überprüfbare Ereignisse; bei Unsicherheit über ein Datum prüfe es per Suche oder \
lass es weg. Die Kursreaktionen misst das System selbst – nenne keine Kursveränderungen.

Antworte mit GENAU EINEM ```json-Block:
{"events": [
  {"event": "Kurzbeschreibung", "type": "Kategorie, z.B. Zinssenkung EZB",
   "date": "YYYY-MM-DD", "symbols": ["SAP", "GOLD"], "hypothesis": "steigt|faellt",
   "why": "1 Satz Wirkungskette", "analogs": [{"date": "YYYY-MM-DD", "what": "..."}],
   "sources": ["url"]}
]}
Höchstens 5 Ereignisse, nur Symbole aus der gelieferten Liste."""


@dataclass
class EventScan:
    events: list[dict] = field(default_factory=list)
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    searches: int = 0
    error: str = ""


def parse_events(text: str, allowed: set[str]) -> list[dict]:
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.S)
    if not blocks:
        return []
    try:
        data = json.loads(blocks[-1])
    except json.JSONDecodeError:
        return []
    out = []
    for e in (data.get("events") or [])[:5]:
        syms = [str(x).upper() for x in e.get("symbols") or [] if str(x).upper() in allowed]
        if not syms or not e.get("analogs"):
            continue
        hyp = str(e.get("hypothesis", "")).lower().replace("ä", "ae")
        out.append({
            "event": str(e.get("event", ""))[:300], "type": str(e.get("type", ""))[:80],
            "date": str(e.get("date", ""))[:10], "symbols": syms,
            "hypothesis": hyp if hyp in ("steigt", "faellt") else "",
            "why": str(e.get("why", ""))[:300], "analogs": e.get("analogs")[:8],
            "sources": [str(u) for u in (e.get("sources") or [])][:5],
        })
    return out


@dataclass
class AnalysisResult:
    market_view: str = ""
    proposals: list[Proposal] = field(default_factory=list)
    raw_text: str = ""
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    searches: int = 0
    error: str = ""
    search_errors: list[str] = field(default_factory=list)


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_response(text: str) -> tuple[str, list[Proposal]]:
    """Robust: letzten ```json-Block nehmen, sonst letztes {...}-Objekt."""
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.S)
    candidate = blocks[-1] if blocks else None
    if candidate is None:
        start = text.rfind('{"market_view"')
        candidate = text[start:] if start >= 0 else None
    if not candidate:
        return "", []
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        return "", []
    props = []
    for p in data.get("proposals", []) or []:
        action = str(p.get("action", "HOLD")).upper()
        sym = str(p.get("symbol", "")).upper().strip()
        if action not in ("BUY", "SELL", "HOLD") or not sym:
            continue
        props.append(Proposal(
            action=action, symbol=sym, entry=_num(p.get("entry")), stop=_num(p.get("stop")),
            target=_num(p.get("target")),
            conviction=max(0.0, min(1.0, _num(p.get("conviction")) or 0.0)),
            horizon_days=int(_num(p.get("horizon_days")) or 5),
            reason=str(p.get("reason", ""))[:500],
            sources=[str(u) for u in (p.get("sources") or [])][:5],
        ))
    return str(data.get("market_view", ""))[:600], props


class ClaudeAnalyst:
    def __init__(self, settings: Settings, client=None):
        self.s = settings
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic  # erst hier, damit Tests ohne SDK laufen
            self._client = anthropic.Anthropic(api_key=self.s.anthropic_api_key)
        return self._client

    def _cost(self, usage, model: str | None = None) -> tuple[int, int, int, float]:
        tin = getattr(usage, "input_tokens", 0) or 0
        tin += getattr(usage, "cache_read_input_tokens", 0) or 0
        tin += getattr(usage, "cache_creation_input_tokens", 0) or 0
        tout = getattr(usage, "output_tokens", 0) or 0
        stu = getattr(usage, "server_tool_use", None)
        searches = (getattr(stu, "web_search_requests", 0) or 0) if stu else 0
        if model and model == self.s.review_model:
            p_in, p_out = self.s.review_price_in_per_mtok, self.s.review_price_out_per_mtok
        else:
            p_in, p_out = self.s.price_in_per_mtok, self.s.price_out_per_mtok
        usd = (tin * p_in + tout * p_out) / 1e6
        usd += searches * self.s.price_web_search_per_1k / 1000
        return tin, tout, searches, round(usd, 4)

    def analyze(self, context: dict, model: str | None = None) -> AnalysisResult:
        user = (
            f"Zeitpunkt: {datetime.now():%A, %d.%m.%Y %H:%M} (Europe/Berlin)\n\n"
            "Daten (JSON):\n" + json.dumps(context, ensure_ascii=False, default=str)
        )
        try:
            resp = self.client.messages.create(
                model=model or self.s.model,
                max_tokens=4000,
                system=SYSTEM,
                tools=[{"type": "web_search_20260318", "name": "web_search",
                        "max_uses": self.s.web_search_max_uses}],
                messages=[{"role": "user", "content": user}],
            )
        except Exception as e:  # Netz/API-Fehler -> diese Runde nichts Neues kaufen
            return AnalysisResult(error=f"{type(e).__name__}: {e}")
        text = "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        tin, tout, searches, usd = self._cost(resp.usage)
        errs = search_errors(resp.content)
        log_search("Analyse", searches, errs)
        view, props = parse_response(text)
        return AnalysisResult(view, props, text, usd, tin, tout, searches,
                              "" if props or view else "Antwort nicht lesbar", errs)

    def scan_events(self, symbols: list[str], context: dict | None = None) -> EventScan:
        user = (f"Heute: {datetime.now():%d.%m.%Y}. Erlaubte Symbole: {', '.join(symbols)}\n"
                + json.dumps(context or {}, ensure_ascii=False, default=str))
        try:
            resp = self.client.messages.create(
                model=self.s.review_model, max_tokens=4000, system=EVENT_SYSTEM,
                tools=[{"type": "web_search_20260318", "name": "web_search",
                        "max_uses": self.s.event_search_max_uses}],
                messages=[{"role": "user", "content": user}],
            )
        except Exception as e:
            return EventScan(error=f"{type(e).__name__}: {e}")
        text = "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        tin, tout, searches, usd = self._cost(resp.usage, self.s.review_model)
        log_search("Ereignis-Scan", searches, search_errors(resp.content))
        return EventScan(parse_events(text, set(symbols)), usd, tin, tout, searches)

    def lesson(self, stats: dict, trades: list[dict]) -> tuple[str, float]:
        """Wöchentliche Selbstkritik -> eine kurze Lektion für künftige Prompts."""
        prompt = (
            "Hier ist die Bilanz deines Trading-Systems und die letzten Trades. Formuliere EINE "
            "konkrete, überprüfbare Lektion (max. 2 Sätze, Deutsch), die die Ergebnisse nach "
            "Kosten verbessern würde. Keine Ratschläge, Risiko-Grenzen zu lockern.\n"
            + json.dumps({"stats": stats, "trades": trades}, ensure_ascii=False, default=str)
        )
        try:
            resp = self.client.messages.create(
                model=self.s.review_model, max_tokens=300,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception:
            return "", 0.0
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        return text, self._cost(resp.usage)[3]
