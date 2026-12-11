"""Compatibility entry point; use python3 -m pump_monitor for new installations."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pump_monitor.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
