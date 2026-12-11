"""Bounded, read-only SNMP GETs; numeric OIDs need no installed MIB compiler."""

import math
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class SensorError(Exception):
    pass


@dataclass(frozen=True)
class Reading:
    water_level: float  # cm; existing Grafana/database convention
    pump1: bool
    pump2: bool
    pump3: bool
    fault: bool

    def values(self):
        # Temperature has no connected sensor. Preserve the legacy 0.0 field.
        return (self.water_level, 0.0, str(self.pump1), str(self.pump2),
                str(self.pump3), str(self.fault))


BASE = ".1.3.6.1.4.1.8691.10.1242.10"
# Moxa channel numbers are zero-based, SNMP table indexes start at one.
# DI0 = system fault; DI1/2/3 = pump active. AI1 = water level (0–10 V).
OIDS = (
    ".1.3.6.1.2.1.1.1.0",
    *(f"{BASE}.1.1.3.{i}" for i in range(1, 5)),  # DI modes
    *(f"{BASE}.1.1.4.{i}" for i in range(1, 5)),  # DI states
    f"{BASE}.4.1.2.2",  # AI1 enabled
    f"{BASE}.4.1.3.2",  # AI1 mode
    f"{BASE}.4.1.7.2",  # AI1 scaled voltage
)


def parse_response(output, settings):
    values = [line.strip().strip('"') for line in output.splitlines()]
    if len(values) != len(OIDS) or values[0] != settings.device:
        raise SensorError("Incomplete response or unexpected Moxa device")
    if values[1:5] != ["0"] * 4:
        raise SensorError("Pump digital inputs must be in DI mode")
    if any(v not in ("0", "1") for v in values[5:9]):
        raise SensorError("Invalid digital input status")
    if values[9:11] != ["1", "0"]:
        raise SensorError("Water-level input AI1 must be enabled in 0–10 V mode")
    try:
        voltage = float(values[11])
    except ValueError as exc:
        raise SensorError("Invalid analog input") from exc
    if not math.isfinite(voltage) or not 0 <= voltage <= 10:
        raise SensorError("Water-level voltage outside 0–10 V")
    fault, pump1, pump2, pump3 = (v == "1" for v in values[5:9])
    level = (voltage * settings.slope + settings.offset) / 10.0
    return Reading(level, pump1, pump2, pump3, fault)


class Moxa:
    def __init__(self, settings):
        self.settings = settings

    def read(self):
        s = self.settings
        # Keep the community out of process arguments, logs and the checkout.
        with tempfile.TemporaryDirectory(prefix="pump-snmp-") as directory:
            config = Path(directory) / "snmp.conf"
            config.write_text(f"defCommunity {s.community}\n")
            config.chmod(0o600)
            env = dict(os.environ, SNMPCONFPATH=directory, MIBS="", LC_ALL="C")
            command = ["/usr/bin/snmpget", "-v", s.snmp_version, "-t", str(s.timeout),
                       "-r", str(s.retries), "-Oqv", "-m", "",
                       f"udp:{s.snmp_host}:{s.snmp_port}", *OIDS]
            try:
                result = subprocess.run(command, env=env, capture_output=True, text=True,
                                        timeout=s.timeout * (s.retries + 1) + 2, check=False)
            except subprocess.TimeoutExpired as exc:
                raise SensorError("SNMP request timed out") from exc
            if result.returncode:
                # Tool output may echo configuration; never put it in the journal.
                raise SensorError(f"SNMP request failed (exit {result.returncode})")
            return parse_response(result.stdout, s)
