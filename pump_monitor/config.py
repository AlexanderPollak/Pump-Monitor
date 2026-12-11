"""Validated settings, with credentials kept outside the source checkout."""

import configparser
import math
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    snmp_host: str
    community: str = field(repr=False)
    sql_host: str
    sql_user: str
    sql_password: str = field(repr=False)
    sql_database: str
    snmp_version: str = "2c"
    snmp_port: int = 161
    device: str = "E1242"
    interval: float = 30
    timeout: int = 5
    retries: int = 1
    sql_port: int = 3306
    state_dir: Path = Path("/var/lib/pump-monitor")
    slope: float = 56.67
    offset: float = 24.32
    max_pending: int = 100000

    @classmethod
    def load(cls, path, secrets=None):
        c = configparser.ConfigParser(interpolation=None)
        with open(path) as stream:
            c.read_file(stream)
        if secrets:
            with open(secrets) as stream:
                c.read_file(stream)
        snmp = c["COMMUNICATION SETTINGS"]
        general = c["GENERAL MONITOR SETTINGS"]
        sql = c["MySQL SPECIFIC SETTINGS"]
        result = cls(
            snmp_host=snmp["SNMP_Host"], community=snmp["SNMP_Community"],
            snmp_version=snmp.get("SNMP_Version", "2c"),
            snmp_port=snmp.getint("SNMP_Port", 161),
            device=snmp.get("SNMP_Device", "E1242"),
            interval=general.getfloat("Cadence", general.getfloat("Cadance", 30)),
            timeout=general.getint("Timeout", 5), retries=snmp.getint("Retries", 1),
            state_dir=Path(general.get("State_Directory", "/var/lib/pump-monitor")),
            slope=general.getfloat("Level_Slope_mm_per_V", 56.67),
            offset=general.getfloat("Level_Offset_mm", 24.32),
            max_pending=general.getint("Max_Pending_Samples", 100000),
            sql_host=sql["SQL_Host"], sql_user=sql["SQL_User"],
            sql_password=sql["SQL_Password"], sql_database=sql["SQL_Database"],
            sql_port=sql.getint("SQL_Port", 3306),
        )
        if not general.getboolean("SQL_Log", True):
            raise ValueError("SQL_Log must be enabled; use --sample for sensor-only diagnostics")
        if result.snmp_version not in ("1", "2c"):
            raise ValueError("SNMP_Version must be 1 or 2c")
        if not 1 <= result.interval <= 300 or not math.isfinite(result.interval):
            raise ValueError("Cadence must be between 1 and 300 seconds")
        if not 1 <= result.timeout <= 10 or not 0 <= result.retries <= 2:
            raise ValueError("Timeout must be 1..10 seconds and Retries 0..2")
        if not all(1 <= port <= 65535 for port in (result.snmp_port, result.sql_port)):
            raise ValueError("Ports must be between 1 and 65535")
        if not all(math.isfinite(v) for v in (result.slope, result.offset)):
            raise ValueError("Calibration must be finite")
        if result.max_pending < 1:
            raise ValueError("Max_Pending_Samples must be positive")
        if not result.state_dir.is_absolute():
            raise ValueError("State_Directory must be absolute")
        # Net-SNMP's config parser treats whitespace and # as delimiters.
        if not result.community or any(x.isspace() or x in '#"\\' for x in result.community):
            raise ValueError("SNMP community must be a nonempty token without whitespace, #, quotes or backslashes")
        if not all((result.snmp_host, result.device, result.sql_host, result.sql_user,
                    result.sql_password, result.sql_database)):
            raise ValueError("Host, device and database credentials must be nonempty")
        return result
