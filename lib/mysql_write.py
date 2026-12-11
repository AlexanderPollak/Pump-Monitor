"""Durable local queue and idempotent delivery to the existing MySQL table."""

import json
import sqlite3
from datetime import datetime, timezone


class QueueFull(Exception):
    pass


class Queue:
    def __init__(self, path, capacity):
        self.capacity = capacity
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS pending (ts INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        self.db.commit()

    def add(self, timestamp, reading):
        if self.count() >= self.capacity:
            raise QueueFull("Local queue is full; preserving undelivered readings")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO pending VALUES (?, ?)",
                            (timestamp, json.dumps(reading.values())))

    def batch(self, limit=500):
        return [(ts, json.loads(payload)) for ts, payload in
                self.db.execute("SELECT ts, payload FROM pending ORDER BY ts LIMIT ?", (limit,))]

    def acknowledge(self, rows):
        with self.db:
            self.db.executemany("DELETE FROM pending WHERE ts = ?", ((ts,) for ts, _ in rows))

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]

    def close(self):
        self.db.close()


class Database:
    def __init__(self, settings):
        self.settings = settings
        self.connection = None

    def close(self):
        if self.connection is not None:
            try:
                self.connection.close()
            except Exception:
                pass
            finally:
                self.connection = None

    def write(self, rows):
        import pymysql

        s = self.settings
        try:
            if self.connection is None:
                self.connection = pymysql.connect(
                    host=s.sql_host, port=s.sql_port, user=s.sql_user,
                    password=s.sql_password, database=s.sql_database,
                    connect_timeout=s.timeout, read_timeout=s.timeout,
                    write_timeout=s.timeout, charset="utf8mb4", autocommit=False,
                )
            with self.connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO pump_data "
                    "(ts,water_level,temperature,pump1_status,pump2_status,pump3_status,system_status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE ts=ts",
                    [(datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None), *values)
                     for ts, values in rows],
                )
            self.connection.commit()
        except Exception:
            # Reconnect on the next poll. Leave the local batch untouched, even
            # if a lost commit reply makes the server's outcome uncertain.
            self.close()
            raise


def deliver(queue, database):
    rows = queue.batch()
    if not rows:
        return None
    database.write(rows)
    queue.acknowledge(rows)
    return rows[-1][0]
