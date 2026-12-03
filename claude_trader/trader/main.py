import logging
import sys

from .analyst import ClaudeAnalyst
from .broker import INDEX_PROXY, IBBroker
from .config import Settings
from .engine import Engine
from .ledger import Ledger
from .notifier import Notifier


def check_data(broker, symbols: list[str]) -> list[str]:
    """Beim Start prüfen, ob für alle Werte Tageskurse ankommen."""
    missing = []
    for sym in symbols:
        try:
            df = broker.daily_bars(sym, "1 M")
        except Exception as e:
            logging.warning("Kursdaten %s: %s", sym, e)
            df = None
        if df is None or df.empty:
            missing.append(sym)
    ok = len(symbols) - len(missing)
    logging.info("Kursdaten-Check: %d von %d Werten ok%s", ok, len(symbols),
                 f", fehlend: {missing}" if missing else "")
    return missing


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = Settings.load()
    if not s.anthropic_api_key:
        logging.error("anthropic_api_key fehlt in der Add-on-Konfiguration")
        sys.exit(1)
    if s.mode == "live":
        logging.warning("LIVE-MODUS – es wird echtes Geld gehandelt")
    broker = IBBroker(s)
    broker.connect()
    s.universe = broker.valid_symbols(s.universe)
    ok = set(broker.valid_symbols(list(s.commodities))) if s.commodities_enabled else set()
    s.commodities = {k: v for k, v in s.commodities.items() if k in ok}
    check_data(broker, s.tradable + [INDEX_PROXY])
    notifier = Notifier(s)
    engine = Engine(s, broker, ClaudeAnalyst(s), Ledger(s.db_path), notifier)
    notifier.start()
    engine.publish(__import__("datetime").date.today())
    engine.loop()


if __name__ == "__main__":
    main()
