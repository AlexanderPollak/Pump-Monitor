import argparse
import json
import logging
import signal
import threading
from dataclasses import asdict
from pathlib import Path

from .config import Settings
from .sensor import Moxa
from .service import health, run


def main():
    parser = argparse.ArgumentParser(description="Read-only Moxa groundwater pump monitor")
    parser.add_argument("--config", default="/etc/pump-monitor/pm.cfg")
    parser.add_argument("--secrets", default="/etc/pump-monitor/credentials.ini")
    parser.add_argument("--sample", action="store_true", help="read sensor once without writing data")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/pump-monitor"))
    parser.add_argument("--max-age", type=float, default=120)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.health:
        code, message = health(args.state_dir / "status.json", args.max_age)
        print(("OK: " if code == 0 else "CRITICAL: ") + message)
        return code
    try:
        settings = Settings.load(args.config, args.secrets)
    except Exception as exc:
        # ConfigParser errors can include the source line and its secret value.
        logging.error("Invalid configuration (%s); check settings and credential files", type(exc).__name__)
        return 2
    if args.check_config:
        print("Configuration valid")
        return 0
    if args.sample:
        try:
            print(json.dumps(asdict(Moxa(settings).read())))
            return 0
        except Exception as exc:
            logging.error("Sensor read failed (%s)", type(exc).__name__)
            return 1
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    try:
        run(settings, stop)
        return 0
    except Exception as exc:
        logging.error("Monitor stopped unexpectedly (%s)", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
