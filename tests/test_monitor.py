import configparser
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

# Match the original script layout used by lib/main.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from config import Settings
from moxa_com import Moxa, Reading, SensorError, parse_response
from mysql_write import Database, Queue, QueueFull, deliver
from control import Monitor, health


def settings(**overrides):
    return replace(Settings("192.0.2.1", "private", "db.example", "writer", "secret", "pmdata"), **overrides)


def test_config_text():
    config = configparser.ConfigParser(interpolation=None)
    config.read(Path(__file__).resolve().parents[1] / 'etc/pm.cfg')
    general = config['GENERAL MONITOR SETTINGS']
    general['Cadence'] = general.pop('Cadance', general.get('Cadence', '30'))
    config['COMMUNICATION SETTINGS']['SNMP_Community'] = 'private'
    config['MySQL SPECIFIC SETTINGS']['SQL_Password'] = '50%secret'
    stream = io.StringIO()
    config.write(stream)
    return stream.getvalue()


def response(voltage='"5.576"'):
    return '\n'.join(['"E1242"', '0', '0', '0', '0', '1', '0', '1', '0', '1', '0', voltage])


class SensorTests(unittest.TestCase):
    def test_existing_calibration_units_and_channel_mapping(self):
        value = parse_response(response(), settings())
        self.assertAlmostEqual(value.water_level, 34.031192)
        self.assertEqual(value.values()[1:], (0.0, 'False', 'True', 'False', 'True'))

    def test_invalid_or_partial_samples_are_rejected(self):
        for value in ('nan', 'inf', '-1', '10.1', 'No Such Instance'):
            with self.subTest(value=value), self.assertRaises(SensorError):
                parse_response(response(value), settings())
        good = response().splitlines()
        for index, value in ((0, 'wrong model'), (1, '1'), (5, '2'), (9, '0'), (10, '1')):
            bad = good.copy(); bad[index] = value
            with self.subTest(index=index), self.assertRaises(SensorError):
                parse_response('\n'.join(bad), settings())
        with self.assertRaises(SensorError):
            parse_response('\n'.join(good[:-1]), settings())

    @patch('moxa_com.subprocess.run')
    def test_bounded_request_honors_version_without_credentials_in_argv(self, run):
        def fake(command, **kwargs):
            self.assertNotIn('private', command)
            self.assertIn('2c', command)
            self.assertEqual(kwargs['timeout'], 12)
            config = Path(kwargs['env']['SNMPCONFPATH']) / 'snmp.conf'
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(config.read_text(), 'defCommunity private\n')
            return subprocess.CompletedProcess(command, 0, response(), '')
        run.side_effect = fake
        self.assertTrue(Moxa(settings()).read().fault)

    @patch('moxa_com.subprocess.run', side_effect=subprocess.TimeoutExpired('snmpget', 12))
    def test_timeout_is_recoverable(self, _):
        with self.assertRaises(SensorError):
            Moxa(settings()).read()


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'queue.sqlite3'
        self.queue = Queue(self.path, 10)
        self.addCleanup(lambda: self.queue.close())
        self.reading = Reading(34.0, False, True, False, False)

    def test_database_outage_survives_process_restart_and_replays_original_times(self):
        self.queue.add(100, self.reading)
        self.queue.add(130, self.reading)
        db = Mock(); db.write.side_effect = OSError('offline')
        with self.assertRaises(OSError):
            deliver(self.queue, db)
        self.queue.close()
        self.queue = Queue(self.path, 10)
        self.assertEqual([row[0] for row in self.queue.batch()], [100, 130])
        db.write.side_effect = None
        self.assertEqual(deliver(self.queue, db), 130)
        self.assertEqual(self.queue.count(), 0)

    def test_duplicate_sample_and_full_queue_do_not_overwrite_data(self):
        self.queue.add(100, self.reading)
        self.queue.add(100, Reading(999, True, True, True, True))
        self.assertEqual(self.queue.batch()[0][1][0], 34)
        self.queue.capacity = 1
        with self.assertRaises(QueueFull):
            self.queue.add(130, self.reading)
        self.assertEqual(self.queue.count(), 1)

    def test_sensor_failure_never_reuses_previous_reading_and_recovers(self):
        config = settings(state_dir=Path(self.directory.name))
        sensor = Mock(); sensor.read.side_effect = [self.reading, SensorError('offline'), self.reading]
        db = Mock()
        monitor = Monitor(config, sensor, self.queue, db)
        with patch('control.time.time', return_value=100):
            monitor.poll()
        with patch('control.time.time', return_value=130):
            monitor.poll()
        self.assertEqual(db.write.call_count, 1)
        self.assertEqual(monitor.status['last_sample'], 100)
        self.assertEqual(health(config.state_dir / 'status.json', now=130)[0], 2)
        with patch('control.time.time', return_value=160):
            monitor.poll()
        self.assertEqual(db.write.call_count, 2)
        self.assertEqual(health(config.state_dir / 'status.json', now=160)[0], 0)

    def test_database_failure_leaves_visible_pending_data_and_recovers(self):
        config = settings(state_dir=Path(self.directory.name))
        sensor = Mock(); sensor.read.return_value = self.reading
        db = Mock(); db.write.side_effect = OSError('secret must not appear')
        monitor = Monitor(config, sensor, self.queue, db)
        with self.assertLogs('control') as logs:
            monitor.poll()
        self.assertNotIn('secret', '\n'.join(logs.output))
        self.assertEqual(self.queue.count(), 1)
        self.assertEqual(health(config.state_dir / 'status.json')[0], 2)
        db.write.side_effect = None
        monitor.poll()
        self.assertEqual(self.queue.count(), 0)
        self.assertEqual(health(config.state_dir / 'status.json')[0], 0)


class DatabaseTests(unittest.TestCase):
    def test_uncertain_commit_is_retried_with_duplicate_safe_sql(self):
        pymysql = Mock()
        first, second = Mock(), Mock()
        for connection in (first, second):
            connection.cursor.return_value.__enter__ = Mock(return_value=Mock())
            connection.cursor.return_value.__exit__ = Mock(return_value=False)
        first.commit.side_effect = OSError('lost commit reply')
        pymysql.connect.side_effect = [first, second]
        db = Database(settings())
        rows = [(0, Reading(34, False, False, False, False).values())]
        with patch.dict('sys.modules', pymysql=pymysql):
            with self.assertRaises(OSError):
                db.write(rows)
            self.assertIsNone(db.connection)
            db.write(rows)
        self.assertEqual(pymysql.connect.call_count, 2)
        sql, values = second.cursor.return_value.__enter__.return_value.executemany.call_args.args
        self.assertIn('ON DUPLICATE KEY UPDATE ts=ts', sql)
        self.assertEqual(str(values[0][0]), '1970-01-01 00:00:00')
        self.assertEqual(pymysql.connect.call_args.kwargs['read_timeout'], 5)
        self.assertEqual(pymysql.connect.call_args.kwargs['write_timeout'], 5)


class ConfigHealthTests(unittest.TestCase):
    def test_single_config_percent_password_and_legacy_cadence(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'pm.cfg'
            text = test_config_text()
            config.write_text(text.replace('cadence', 'cadance'))
            result = Settings.load(config)
            self.assertEqual(result.interval, 30)
            self.assertEqual(result.community, 'private')
            self.assertEqual(result.sql_password, '50%secret')
            self.assertNotIn('50%secret', repr(result))
            self.assertNotIn('private', repr(result))
            config.write_text(text.replace('cadence = 30', 'cadence = 0'))
            with self.assertRaises(ValueError):
                Settings.load(config)

    def test_cli_reads_only_pm_cfg_in_its_checkout_from_another_directory(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / 'Pump-Monitor'
            shutil.copytree(source / 'lib', checkout / 'lib',
                            ignore=shutil.ignore_patterns('__pycache__'))
            (checkout / 'etc').mkdir()
            (checkout / 'etc/pm.cfg').write_text(test_config_text())
            result = subprocess.run(
                [sys.executable, str(checkout / 'lib/main.py'), '--check-config'],
                cwd=directory, text=True, capture_output=True,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'), timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'Configuration valid')

    def test_health_rejects_stale_missing_future_and_backlogged_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            self.assertEqual(health(path)[0], 2)
            good = dict(heartbeat=200, last_sample=190, last_delivery=190, pending=0, errors=[])
            for changes in ({}, {'last_sample': 1}, {'last_delivery': None},
                            {'heartbeat': 300}, {'pending': 1}, {'errors': ['offline']}):
                path.write_text(json.dumps(dict(good, **changes)))
                self.assertEqual(health(path, now=200)[0], 2 if changes else 0)


if __name__ == '__main__':
    unittest.main()
