# Pump Monitor

Read-only telemetry for the Leineck groundwater pump system. The collector reads
a Moxa E1242 over SNMP and sends water level and pump status to the existing
`pmdata.pump_data` MySQL table for Grafana. It never writes Moxa outputs or controls
pumps. Deployment and systemd configuration live in
[leineck-util](https://github.com/AlexanderPollak/leineck-util/tree/main/server-admin/ansible).

## Inputs and data compatibility

- DI0: system fault; DI1, DI2, DI3: pumps 1, 2, 3 active. High input is `True`.
- AI1: water-level voltage, enabled in 0–10 V mode.
- Calibration: `level_mm = 56.67 * voltage + 24.32`; MySQL stores centimetres.
- Temperature remains `0.0` because no temperature sensor is connected.
- Status strings remain `True`/`False`, preserving the existing Grafana dashboard.
- Timestamps are UTC sample times in the existing second-resolution `ts` key.

The device identity, DI modes/states, AI enable/mode and voltage are checked in
one SNMP GET. Failed or incomplete reads never produce a fabricated or stale
sample. Numeric OIDs come from `etc/moxa-e1242-v1.2.mib`, retained as a reference.
Both SNMP v1 and v2c are supported; production uses v2c. No MIB compiler or NumPy
is required. The existing PLC program, calibration document, vendor firmware and
Grafana dashboard are retained in `documents/` and `etc/`.

## Reliability

The foreground process runs directly under systemd as `pump-monitor`. It starts
at boot, restarts on exit, and uses a watchdog for hangs. All network operations
have timeouts. SIGTERM shuts it down cleanly, and an exclusive state-directory
lock prevents duplicate collectors. Configuration errors exit with failure.

Each valid reading is first committed to a durable SQLite queue. MySQL failure
leaves it queued for a later poll; reconnects happen automatically. Original UTC
sample times survive restarts. A lost commit reply can be retried safely because
a duplicate timestamp does not overwrite the existing MySQL row. No schema
migration or deletion of historical data is performed. `etc/pm-data.sql` is an
optional non-destructive schema for a new installation only.

The default queue holds 100,000 samples (about 34 days at 30-second cadence).
When full, it retains older undelivered samples and reports unhealthy; new samples
cannot be saved until delivery resumes. Sensor outages cannot be recovered.
Unexpected local disk/queue errors terminate the process for systemd to restart.
`status.json` records recent sample/delivery times, backlog and errors, without
secrets. A health check fails on stale data, delivery errors or queued readings.

## Installation and updates

Use the [Pump Control VM guide](https://github.com/AlexanderPollak/leineck-util/blob/main/server-admin/documentation/PUMP-CTL.md).
The playbook deploys a full Git commit to `/opt/pump-monitor/releases/<commit>`;
`/opt/pump-monitor/current` selects the release. Code is root-owned. The service
writes only its state directory and private temporary files. Ubuntu packages
provide Python 3, PyMySQL, cryptography and Net-SNMP; no mutable pip environment
or manually detached screen session is used.

Configuration: `/etc/pump-monitor/pm.cfg` (see `etc/pm.cfg` for non-secret settings).
Credentials: `/etc/pump-monitor/credentials.ini`, root:pump-monitor, mode 0640
(see `etc/credentials.ini.example`). The loader disables interpolation, so percent
characters in passwords work. Legacy `Cadance` spelling is accepted. Credentials
must not be committed. Old Git history still contains legacy credentials and
requires a coordinated rotation if those values are in use.

## Diagnostics

Run from the installed release:

```
python3 lib/main.py --check-config
python3 lib/main.py --sample       # sensor read only, no database writes
python3 lib/main.py --health       # 0 = healthy; 2 = stale/error/backlog
journalctl -u pump-monitor -n 50 --no-pager
systemctl status pump-monitor
```

`--config` and `--secrets` override the file paths. `--health` needs no credentials;
use `--state-dir` and `--max-age` to override its defaults (120 seconds).
`lib/main.py` is the application entry point. `Pump-Monitor.sh` invokes it and
works from any directory. Production startup uses the same entry point through
the Ansible-managed systemd unit.

## Source layout

Application code stays in the original `lib/` directory:

- `main.py`: command-line entry point and shutdown handling.
- `control.py`: polling loop, health reporting and systemd notifications.
- `moxa_com.py`: Moxa input acquisition and validation.
- `mysql_write.py`: database delivery and the durable pending-sample queue.
- `config.py`: configuration loading and validation.

## Development

Python 3.10+:

```
python3 -m unittest discover -s tests -v
```

Tests use standard-library fakes, require no sensor or live database, and cover
channel mapping, calibration, invalid readings, timeouts, outage recovery,
durable replay, uncertain commits, capacity, credential handling and health.
For manual sensor/database development install `snmp` and `python3-pymysql`, or
install the Python development requirements in `etc/pm-pip-req.txt` with an
appropriate virtual environment. GitHub Actions runs tests on Python 3.12.

API references: [PyMySQL connection timeouts](https://pymysql.readthedocs.io/en/latest/modules/connections.html)
and [Net-SNMP configuration search](https://www.net-snmp.org/docs/man/snmp_config.html).
