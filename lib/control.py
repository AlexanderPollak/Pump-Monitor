"""Monitoring loop, health reporting, shutdown and systemd watchdog."""

import fcntl
import json
import logging
import os
import socket
import threading
import time

from moxa_com import Moxa, SensorError
from mysql_write import Database, Queue, QueueFull, deliver

LOG = logging.getLogger(__name__)


def notify(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(message.encode(), address)


def save_status(path, status):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(status) + "\n")
    temporary.replace(path)


def health(path, max_age=120, now=None):
    now = time.time() if now is None else now
    try:
        status = json.loads(path.read_text())
        problems = []
        for key in ("heartbeat", "last_sample", "last_delivery"):
            value = status.get(key)
            if not isinstance(value, (int, float)) or not 0 <= now - value <= max_age:
                problems.append(f"{key} is missing or stale")
        if status.get("errors"):
            problems.extend(status["errors"])
        if status.get("pending", 0):
            problems.append(f"{status['pending']} readings pending")
        return (2, "; ".join(problems)) if problems else (0, "fresh sensor and database readings; queue empty")
    except (OSError, ValueError, TypeError, AttributeError):
        return 2, "health status unavailable"


class Monitor:
    def __init__(self, settings, sensor, queue, database):
        self.settings, self.sensor, self.queue, self.database = settings, sensor, queue, database
        self.status = {"last_sample": None, "last_delivery": None}

    def poll(self):
        errors = []
        try:
            reading = self.sensor.read()
            timestamp = int(time.time())
            self.queue.add(timestamp, reading)
            self.status["last_sample"] = timestamp
            LOG.info("Water level %.3f cm; pumps=%s/%s/%s; fault=%s",
                     reading.water_level, reading.pump1, reading.pump2, reading.pump3, reading.fault)
        except (SensorError, QueueFull) as exc:
            errors.append(str(exc))
            LOG.warning("%s", exc)
        try:
            delivered = deliver(self.queue, self.database)
            if delivered is not None:
                self.status["last_delivery"] = delivered
        except Exception as exc:
            # Driver messages can contain SQL values or credentials. Record the
            # exception type only; the queue remains available after restarts.
            error = f"Database delivery failed ({type(exc).__name__})"
            errors.append(error)
            LOG.warning("%s; queued readings will be retried", error)
        self.status.update(heartbeat=time.time(), pending=self.queue.count(), errors=errors)
        save_status(self.settings.state_dir / "status.json", self.status)
        notify("WATCHDOG=1")


def run(settings, stop=None):
    stop = stop or threading.Event()
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    with (settings.state_dir / "monitor.lock").open("a") as lock:
        # Prevent two collectors from writing the same timestamp stream.
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        queue = Queue(settings.state_dir / "queue.sqlite3", settings.max_pending)
        database = Database(settings)
        monitor = Monitor(settings, Moxa(settings), queue, database)
        try:
            save_status(settings.state_dir / "status.json", dict(
                monitor.status, heartbeat=time.time(), pending=queue.count(),
                errors=["Awaiting fresh readings after startup"],
            ))
            notify("READY=1")
            LOG.info("Pump monitor started; cadence %.1fs", settings.interval)
            while not stop.is_set():
                started = time.monotonic()
                monitor.poll()
                remaining = max(0, settings.interval - (time.monotonic() - started))
                # Keep the watchdog fed while waiting at long cadences. A hung
                # read or write still misses the watchdog deadline.
                deadline = time.monotonic() + remaining
                while not stop.is_set() and time.monotonic() < deadline:
                    stop.wait(min(10, max(0, deadline - time.monotonic())))
                    notify("WATCHDOG=1")
        finally:
            database.close()
            queue.close()
            LOG.info("Pump monitor stopped")
