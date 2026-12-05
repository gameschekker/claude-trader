# Claude Trader – Version 0.2 (Papierhandel)

Zwei Home-Assistant-Add-ons für den Raspberry Pi 5:

| Add-on | Aufgabe |
|---|---|
| **IB Gateway** | Hält die Verbindung zu Interactive Brokers (Login automatisch, 2FA per IBKR-Mobile-App) |
| **Claude Trader** | Der eigentliche Bot: Kennzahlen, Claude-Analyse mit Websuche, Risiko-Prüfung, Orders, Journal, MQTT nach Home Assistant |

## So entscheidet der Bot

1. **Vorauswahl im Code:** Aus den DAX-40-Werten werden Aktien mit intaktem Aufwärtstrend herausgefiltert (Trend, Rücksetzer, Ausbruch, relative Stärke, Liquidität). Daraus entstehen max. 8 Kandidaten mit Stop- und Zielhinweis (2×/3× ATR).
2. **Claude recherchiert und schlägt vor:** Kandidaten, offene Positionen, eigene Bilanz und Lektionen gehen an Claude. Claude sucht im Web nach Nachrichten, Ad-hoc-Meldungen, Zahlenterminen und Makro-Themen und liefert Kauf-/Verkaufsvorschläge als JSON. Das passiert dreimal pro Handelstag: 09:20, 12:30 und 16:45 Uhr.
3. **Der Risiko-Manager entscheidet.** Kein Vorschlag wird ohne diese Prüfung ausgeführt:
   - nur Käufe aus dem Universum und Verkäufe vorhandener Stücke, **keine Leerverkäufe**
   - **kein Hebel:** Käufe werden blockiert, wenn das Konto Margin-Kaufkraft hat (live)
   - max. 3 Positionen, je max. 35 % des Kapitals, mind. 250 € (sonst fressen die Mindestgebühren den Gewinn)
   - Verlust bis zum Stop **inkl. Gebühren** max. 2 % des Kapitals
   - Nettogewinn bis zum Ziel muss ≥ 3× die Kosten für Kauf und Verkauf sein; Chance/Risiko ≥ 1,5
   - Tagesverlust ≥ 3 % → keine neuen Käufe an diesem Tag
   - Drawdown ≥ 15 % vom Höchststand → Bot stoppt dauerhaft, nur noch Verkäufe
   - Zeitstopp nach 10 Handelstagen, keine neuen Käufe nach 17:00
4. **Ausführung als Bracket-Order:** Limit-Kauf mit Stop-Loss und Kursziel, die beim Broker liegen. Auch wenn der Pi ausfällt, bleibt die Absicherung bestehen.
5. **Journal:** Jede Entscheidung, Gebühr und jeder API-Cent landet in SQLite.

## Neu in 0.2

**Rohstoffe:** Neben dem DAX 40 handelt der Bot Rohstoff-ETCs, die er über die ISIN findet. Gesucht wird zuerst auf Xetra; führt IBKR ein ETC dort nicht, nimmt der Bot die erste Euro-Notierung an Borsa Italiana, Euronext Paris, Euronext Amsterdam oder gettex:

| Kürzel | Produkt | ISIN |
|---|---|---|
| GOLD | Xetra-Gold (physisch) | DE000A0S9GB0 |
| SILBER | iShares Physical Silver | IE00B4NCWG09 |
| PLATIN | iShares Physical Platinum | IE00B4LHWP62 |
| BRENT | WisdomTree Brent Crude Oil (Futures-basiert, USD-Basis) | JE00B78CGV99 |

- Es ist höchstens **eine** Rohstoff-Position gleichzeitig erlaubt.
- Produkte mit „Leveraged“, „Short“, „3x“ usw. im Namen werden beim Start gesperrt, auch wenn sie jemand in die Liste einträgt.
- ETCs sind Schuldverschreibungen. Bei Edelmetallen ist das Risiko durch die physische Hinterlegung gering, beim Öl-ETC durch Sicherheiten abgefedert.

**Selbstlernen:**
- Jede Kaufidee, auch eine abgelehnte, wird mit Einstieg, Stop und Ziel gespeichert. Danach misst der Bot an echten Kursen, was zuerst eingetreten wäre.
- Daraus entsteht eine **Kalibrierung**: Trefferquote und durchschnittliches Ergebnis (in Vielfachen des Risikos bis zum Stop) nach Überzeugung, Setup, Anlageklasse und Analogie-Unterstützung. Claude sieht diese Tabelle in jedem Zyklus.
- Ist eine Gruppe nach mindestens 8 Fällen im Schnitt negativ, erhöht der Code automatisch die nötige Überzeugung. Bei deutlich negativem Ergebnis sperrt er die Gruppe. **Gelockert wird nie.**
- Gezählt werden nur die jüngsten 150 Ideen, weil auch abgelehnte Ideen weiter ausgewertet werden. Eine Sperre hebt sich deshalb von selbst wieder auf, wenn sich die Lage bessert.
- Freitags formuliert Claude aus Bilanz und Kalibrierung eine Lektion für die kommenden Analysen.

**Historische Analogien (einmal täglich im ersten Zyklus):**
1. Claude sucht die wichtigsten aktuellen Weltereignisse, z. B. Geldpolitik, Konflikte, Zölle, OPEC-Entscheidungen oder Unternehmensmeldungen. Zu jedem nennt Claude 3–8 vergleichbare historische Ereignisse mit Datum.
2. Der Code lädt 15 Jahre Kurshistorie und **misst**, wie die betroffenen Werte damals nach 1, 5 und 10 Tagen reagiert haben, auch im Vergleich zum DAX. Das Ergebnis wird eingestuft: stark, schwach, uneinheitlich, widerspricht oder zu wenige Fälle.
3. Claude erhält die gemessenen Zahlen und dazu, wie weit sich der Kurs seit dem Ereignis schon bewegt hat. Werte mit starker Unterstützung kommen auch dann auf die Kandidatenliste, wenn sie den Trendfilter nicht bestehen.
4. Nach 10 Handelstagen prüft der Bot, ob die Prognose gestimmt hat. Diese Trefferquote fließt wieder in die Kalibrierung ein, so lernt das System auch, wie viel die Analogien taugen.

**Gewinne bleiben im Topf:** Die Positionsgröße richtet sich nach dem aktuellen Depotwert. Der Bot kann nichts auszahlen. Mit `capital_limit_eur` kannst du das eingesetzte Kapital deckeln.

## In Home Assistant

Unter dem Gerät **„Claude Trader“** erscheinen automatisch:
- Sensoren: Depotwert, Cash, Ergebnis heute/gesamt, Gebühren gesamt, Claude-Kosten heute, offene Positionen, Status, Marktsicht
- der Schalter **„Handel aktiv“** (Not-Aus)
- der Knopf **„Alles verkaufen“**

Ereignisse wie Kauf, Verkauf, Stopp oder Fehler werden auf `claude_trader/event` gesendet. Daraus wird per Automation eine Push-Nachricht aufs iPhone.

## Einrichtung

1. **IBKR-Konto** (Interactive Brokers Ireland) eröffnen: IBKR Pro, **Cash-Konto** (nicht Margin), Preismodell **Tiered**. Die IBKR-Mobile-App für die 2FA einrichten.
   Tipp: Lege im Kundenportal einen **zweiten Benutzernamen** für das Gateway an. IBKR erlaubt pro Benutzer nur eine Sitzung, sonst wirft dich jeder Login in der App aus dem Gateway.
2. **Anthropic-API-Schlüssel** in der Claude Console erstellen und dort zusätzlich ein monatliches Ausgabelimit setzen.
3. **Add-ons installieren:** Diesen Ordner als GitHub-Repository hochladen und in HA unter *Einstellungen → Add-ons → Add-on-Store → ⋮ → Repositories* hinzufügen. Alternativ die beiden Ordner per Samba oder SSH nach `/addons/` kopieren.
4. **IB Gateway** konfigurieren (Papierkonto-Zugang, `trading_mode: paper`) und starten. Dann die 2FA in der App bestätigen.
5. **Claude Trader** konfigurieren und starten: API-Schlüssel eintragen, `mode: paper` lassen. `ib_host` ist der Hostname des Gateway-Add-ons, er steht auf dessen Info-Seite (lokal installiert: `local-ib-gateway`).
6. **Mindestens 6–8 Wochen Papierhandel.** Erst auf `live` umstellen, wenn das Ergebnis nach Gebühren *und* Claude-Kosten über einem einfachen DAX-ETF liegt.

## Bekannte Grenzen von v0.1

- **Kursdaten kommen von Yahoo Finance** (kostenlos, Tageskurse und verzögerte Kurse). IBKR liefert historische Kurse für Xetra & Co. nur mit kostenpflichtigem Marktdaten-Abo (ab 500 USD Kontostand). IBKR dient nur noch zum Handeln. Mit Abo kann man `data_source: ibkr` einstellen. Für Swing-Trading reicht das, für echtes Daytrading nicht.
- Das „Lernen“ ist ein Gedächtnis aus gemessenen Ergebnissen, das Claude in jedem Zyklus mitbekommt. Das Modell selbst wird nicht neu trainiert.
- Analogien beruhen auf kleinen Fallzahlen und werden nur als Zusatzhinweis genutzt.
- Ein Backtest der Claude-Entscheidungen ist nicht aussagekräftig, weil Claude die Vergangenheit „kennt“. Die echte Prüfung ist der Papierhandel.
- Der Feiertagskalender ist bis 2027 eingetragen (`engine.py`) und sollte jährlich geprüft werden.
- Die Token-Preise (Stand Dez. 2026: Sonnet 5.5 2 $/10 $, Haiku 5.5 0,10 $/0,50 $ je 1 Mio. Tokens) bitte gelegentlich mit der Anthropic-Preisliste abgleichen. Der Ereignis-Scan läuft mit Haiku, die Analyse mit Sonnet.

## Tests

```
cd claude_trader && python -m pytest -q tests
```
27 Tests: Gebühren, alle Risiko-Regeln, Rohstoff-Limit, Sperre gehebelter Produkte, Signale, Journal, Ideen-Auswertung, Lernregeln (nur Verschärfung), Analogie-Messung, Antwort-Parser, API-Kosten und eine 120-Tage-Simulation mit Offline-Depot.
