"""The alert policy, state file and lock shared by voltage_mon and the broker."""

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from projects.battery import voltage_alerts, voltage_mon
from projects.battery.voltage_alerts import (
    AlertBusy, DeliveryError, StateNotSaved, VoltageAlerts, VoltageReading, load_state,
)

START = datetime(2026, 12, 29, 19, 46, 30, tzinfo=timezone.utc)


class SharedStateCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / "battery" / "mon_state.json"
        self.now = START
        self.sent = []

    def producer(self, send=None):
        return VoltageAlerts(send or self.sent.append, state_path=self.state, clock=lambda: self.now)

    def at(self, volts, seconds=0.0):
        """A reading seen ``seconds`` after START, with the clock moved there."""
        moment = START + timedelta(seconds=seconds)
        self.now = max(self.now, moment)
        return VoltageReading(volts, moment)

    def seed(self, **payload):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(payload))

    def hold_lock(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.state.parent, os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return descriptor


class PolicyTests(SharedStateCase):
    def test_low_repeats_after_twelve_hours_and_recovers_once(self):
        alerts = self.producer()
        hour = 3600
        steps = (
            (12.0, 0, False), (11.99, 1, True), (11.9, 2, False), (12.2, 3, False), (11.9, 4, False),
            (11.8, 12 * hour, False), (11.8, 12 * hour + 2, True), (12.29, 13 * hour, False),
            (12.3, 14 * hour, True), (12.6, 15 * hour, False), (11.9, 16 * hour, True),
        )
        for volts, seconds, pushed in steps:
            with self.subTest(volts=volts, seconds=seconds):
                self.assertIs(alerts.process(self.at(volts, seconds)), pushed)
        self.assertIn("LOW: 11.99 V (below 12.0 V). Charge soon.", self.sent[0])
        self.assertIn("recovered: 12.30 V.", self.sent[2])

    def test_message_carries_the_time_the_voltage_was_seen(self):
        reading = self.at(11.9)
        self.now += timedelta(hours=5)
        self.producer().process(reading)
        self.assertTrue(self.sent[0].startswith(f"{START.astimezone():%Y-%m-%d %H:%M}  "))

    def test_the_two_producers_never_push_the_same_event(self):
        broker, monitor = self.producer(), self.producer()
        self.assertTrue(broker.process(self.at(11.9)))
        self.assertFalse(monitor.process(self.at(11.8, 5), record=True))
        self.assertTrue(monitor.process(self.at(12.5, 10), record=True))
        self.assertFalse(broker.process(self.at(12.5, 11)))

    def test_state_written_before_the_shared_format_still_counts(self):
        self.seed(low=True, last_alert=(START - timedelta(hours=1)).astimezone().replace(tzinfo=None).isoformat())
        self.assertFalse(self.producer().process(self.at(11.8)))
        self.assertTrue(self.producer().process(self.at(12.4, 1)))

    def test_damaged_state_starts_over(self):
        for text in ("", "[]", "{", '{"low": "yes", "last_alert": 7, "last_observation": "x"}'):
            with self.subTest(text=text):
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_text(text)
                self.assertTrue(self.producer().process(self.at(11.9)))

    def test_unchanged_readings_write_nothing_and_take_no_lock(self):
        alerts = self.producer()
        alerts.process(self.at(11.9))
        before = self.state.stat()
        self.hold_lock()
        for seconds in range(1, 5):
            self.assertFalse(alerts.process(self.at(11.8, seconds)))
        self.assertEqual((before.st_ino, before.st_mtime_ns), (self.state.stat().st_ino, self.state.stat().st_mtime_ns))


class OrderingTests(SharedStateCase):
    def test_older_pending_low_is_dropped_after_a_newer_good_monitor_reading(self):
        pending = self.at(11.9)
        self.assertFalse(self.producer().process(self.at(12.3, 60), record=True))
        self.assertFalse(self.producer().process(pending))
        self.assertEqual(self.sent, [])

    def test_good_reading_without_connectivity_still_orders_but_sends_nothing(self):
        pending = self.at(11.9)
        self.producer().process(self.at(12.5, 60), record=True, may_send=False)
        self.assertFalse(self.producer().process(pending))
        self.seed(low=True, last_alert=None)
        before = self.state.read_text()
        self.assertFalse(self.producer().process(self.at(12.5, 70), record=True, may_send=False))
        self.assertEqual(self.state.read_text(), before)

    def test_older_recovery_is_dropped_after_a_newer_low(self):
        broker, monitor = self.producer(), self.producer()
        broker.process(self.at(11.9))
        recovery = self.at(12.4, 10)
        monitor.process(self.at(11.8, 20), record=True)
        self.assertFalse(broker.process(recovery))
        self.assertTrue(load_state(self.state).low)

    def test_marker_ahead_of_the_clock_does_not_mute_alerts(self):
        self.seed(low=False, last_alert=None, last_observation=(START + timedelta(days=2)).isoformat())
        self.assertTrue(self.producer().process(self.at(11.9)))


class FailureTests(SharedStateCase):
    def test_failed_push_leaves_the_alert_due(self):
        failing = mock.Mock(side_effect=DeliveryError("no"))
        with self.assertRaises(DeliveryError):
            self.producer(failing).process(self.at(11.9), record=True)
        self.assertFalse(self.state.exists())
        self.assertTrue(self.producer().process(self.at(11.9)))

    def test_failed_save_retries_the_save_without_a_second_push(self):
        alerts, low = self.producer(), self.at(11.9)
        with mock.patch.object(voltage_alerts, "atomic_json", side_effect=OSError("disk full")):
            for _ in range(3):
                with self.assertRaises(StateNotSaved):
                    alerts.process(low)
        self.assertFalse(alerts.process(low))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(load_state(self.state).low)

    def test_recovery_after_an_unsaved_low_is_still_pushed(self):
        alerts = self.producer()
        with mock.patch.object(voltage_alerts, "atomic_json", side_effect=OSError):
            with self.assertRaises(StateNotSaved):
                alerts.process(self.at(11.9))
        self.assertTrue(alerts.process(self.at(12.5, 10)))
        self.assertFalse(load_state(self.state).low)

    def test_unsaved_state_yields_to_a_newer_saved_one(self):
        alerts = self.producer()
        with mock.patch.object(voltage_alerts, "atomic_json", side_effect=OSError):
            with self.assertRaises(StateNotSaved):
                alerts.process(self.at(11.9))
        self.producer().process(self.at(12.6, 30), record=True)
        saved = self.state.read_text()
        self.assertFalse(alerts.process(self.at(11.9)))
        self.assertEqual(self.state.read_text(), saved)

    def test_held_lock_is_busy_and_released_lock_is_waited_for(self):
        descriptor = self.hold_lock()
        with self.assertRaises(AlertBusy):
            self.producer().process(self.at(11.9))
        release = mock.Mock(side_effect=lambda _seconds: fcntl.flock(descriptor, fcntl.LOCK_UN))
        with mock.patch.object(voltage_alerts.time, "sleep", release):
            self.assertTrue(self.producer().process(self.at(11.9), wait_seconds=5))
        release.assert_called_once()


class MonitorTests(SharedStateCase):
    """The CLI on the shared state, with only curl replaced."""

    URL = "https://ntfy.invalid/private-topic"

    def setUp(self):
        super().setUp()
        self.curl = mock.Mock(return_value=mock.Mock(returncode=0))
        self.lines = []
        self.enterContext(mock.patch.multiple(
            voltage_mon, STATE=self.state, NTFY_VOLTAGE_URL=self.URL, log=self.lines.append,
        ))
        self.enterContext(mock.patch.object(voltage_mon.subprocess, "run", self.curl))
        self.start = datetime.now(timezone.utc) - timedelta(minutes=5)

    def test_push_and_state_match_the_brokers(self):
        voltage_mon.maybe_alert(11.8, self.start)
        argv = self.curl.call_args.args[0]
        self.assertEqual((argv[0], argv[-1]), ("curl", self.URL))
        self.assertIn("Van battery LOW: 11.80 V (below 12.0 V). Charge soon.", argv[-2])
        self.assertTrue(load_state(self.state).low)
        voltage_mon.maybe_alert(11.7, self.start + timedelta(minutes=1))
        self.curl.assert_called_once()

    def test_any_curl_failure_keeps_the_alert_due_and_logs_no_url(self):
        failures = (
            mock.Mock(returncode=22), subprocess.TimeoutExpired(["curl", self.URL], 12),
            FileNotFoundError(2, "missing", self.URL),
        )
        for failure in failures:
            self.curl.side_effect = [failure]
            voltage_mon.maybe_alert(11.8, self.start)
            self.assertFalse(self.state.exists())
        self.assertNotIn("private-topic", "\n".join(self.lines))
        self.curl.side_effect = None
        voltage_mon.maybe_alert(11.8, self.start)
        self.assertTrue(load_state(self.state).low)

    def test_expired_lock_wait_sends_nothing(self):
        self.hold_lock()
        with mock.patch.object(voltage_mon, "ALERT_LOCK_WAIT_SECONDS", 0):
            voltage_mon.maybe_alert(11.8, self.start)
        self.curl.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_longest_run_fits_the_wrappers_limit(self):
        status, connectivity, acquisition = 10, 6, 30
        total = status + connectivity + acquisition + voltage_mon.ALERT_LOCK_WAIT_SECONDS + voltage_mon.PUSH_SECONDS + 2
        wrapper = Path(voltage_mon.__file__).with_suffix(".sh").read_text()
        self.assertLess(total, int(wrapper.split("/usr/bin/timeout ")[1].split()[0]))


if __name__ == "__main__":
    unittest.main()
