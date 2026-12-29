"""The broker's battery alert worker, its helper launch and its place in snapshot ingestion."""

import argparse
import fcntl
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from projects.battery import voltage_alerts
from projects.battery.voltage_alerts import DeliveryError, load_state
from projects.vehicle_data import voltage_notifier
from projects.vehicle_data.early_warning import EarlyWarningEvaluator
from projects.vehicle_data.historian import TelemetryHistorian
from projects.vehicle_data.insights import TelemetryInsights
from projects.vehicle_data.metrics import METRICS
from projects.vehicle_data.voltage_notifier import PassiveVoltageNotifier, send_to_battery_topic
from tests.passive_voltage_support import ASLEEP, AWAKE, RUNNING, assessment, at, snapshot


def until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


class NotifierCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "battery" / "mon_state.json"
        self.now = at(-60)
        self.uptime = 0.0
        self.sent, self.lines, self.failures = [], [], []

    def send(self, text):
        if self.failures:
            raise self.failures.pop()
        self.sent.append(text)

    def notifier(self, send=None, retry_seconds=0.01):
        made = PassiveVoltageNotifier(
            send=send or self.send, state_path=self.state, retry_seconds=retry_seconds,
            clock=lambda: self.now, monotonic=lambda: self.uptime, log=self.lines.append,
        )
        self.addCleanup(made.close)
        return made

    def feed(self, notifier, *steps):
        for captured, volts, observed, state in steps:
            self.now = at(captured)
            notifier.observe(
                snapshot(captured, volts, observed, state), {"assessments": [assessment(observed)]}, at(captured),
            )

    def idle(self, notifier):
        until(lambda: notifier._pending is None)

    LOW = ((1, 11.9, 0.5, AWAKE), (6, 11.8, 5.5, AWAKE))
    GOOD = ((20, 12.6, 19, AWAKE), (25, 12.7, 24, AWAKE))


class WorkerTests(NotifierCase):
    def test_low_then_recovery_push_once_each(self):
        notifier = self.notifier()
        self.feed(notifier, *self.LOW)
        self.idle(notifier)
        self.feed(notifier, (11, 11.8, 10, AWAKE), *self.GOOD)
        until(lambda: len(self.sent) == 2)
        self.assertIn("LOW: 11.80 V", self.sent[0])
        self.assertIn("recovered: 12.70 V", self.sent[1])

    def test_failed_push_is_retried_and_logged_once(self):
        self.failures = [DeliveryError("secret detail")] * 4
        notifier = self.notifier()
        self.feed(notifier, *self.LOW)
        self.idle(notifier)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.lines, ["not delivered; retrying every minute", "low alert delivered"])

    def test_failed_save_repeats_only_the_save(self):
        notifier, real, attempts = self.notifier(), voltage_alerts.atomic_json, []

        def flaky(*args, **kwargs):
            attempts.append(1)
            if len(attempts) < 4:
                raise OSError("disk full")
            real(*args, **kwargs)

        with mock.patch.object(voltage_alerts, "atomic_json", flaky):
            self.feed(notifier, *self.LOW)
            self.idle(notifier)
        self.assertEqual((len(self.sent), len(attempts)), (1, 4))
        self.assertTrue(load_state(self.state).low)
        self.assertEqual(self.lines, ["delivered, but its state was not saved; retrying the save only"])

    def test_undelivered_low_is_dropped_by_a_confirmed_recovery(self):
        failed = threading.Event()

        def send(text):
            if "LOW" in text and not failed.is_set():
                failed.set()
                raise DeliveryError("offline")
            self.sent.append(text)

        notifier = self.notifier(send, retry_seconds=0.3)
        self.feed(notifier, *self.LOW)
        self.assertTrue(failed.wait(5))
        self.feed(notifier, *self.GOOD)
        self.idle(notifier)
        self.assertEqual(self.sent, [])

    def test_undelivered_low_expires_after_twelve_hours(self):
        self.failures = [DeliveryError("offline")] * 10_000
        notifier = self.notifier()
        self.feed(notifier, *self.LOW)
        until(lambda: self.lines)
        self.uptime = voltage_notifier.KEEP_SECONDS
        self.idle(notifier)
        self.assertEqual(self.lines[-1], "gave up after 12 hours without delivery")
        self.feed(notifier, (43210, 11.9, 43209, AWAKE), (43215, 11.8, 43214, AWAKE))
        until(lambda: len(self.lines) >= 3)
        self.assertEqual(self.lines[2], "not delivered; retrying every minute")

    def test_busy_alert_lock_delays_but_keeps_the_alert(self):
        self.state.parent.mkdir()
        descriptor = os.open(self.state.parent, os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        notifier = self.notifier()
        self.feed(notifier, *self.LOW)
        time.sleep(0.05)
        self.assertEqual(self.sent, [])
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        until(lambda: self.sent)

    def test_slow_push_never_blocks_snapshots_and_close_is_bounded(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def send(text):
            entered.set()
            release.wait(10)
            self.sent.append(text)

        notifier = self.notifier(send)
        self.feed(notifier, *self.LOW)
        self.assertTrue(entered.wait(5))
        started = time.monotonic()
        self.feed(notifier, (11, 11.8, 10, AWAKE), (16, 11.8, 15, AWAKE))
        notifier.close(timeout=0.05)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.lines, ["stopped with an alert not confirmed as delivered"])
        release.set()
        until(lambda: self.state.exists())

    def test_only_enabled_advisory_delivery_builds_a_notifier(self):
        self.assertIsNone(PassiveVoltageNotifier.from_args(argparse.Namespace(enable_advisory_notifications=False)))
        built = PassiveVoltageNotifier.from_args(argparse.Namespace(enable_advisory_notifications=True))
        self.assertIsNone(built._thread)


class HelperTests(unittest.TestCase):
    """The real shell launch with a scratch settings file and a recording helper."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings, self.helper, self.record = (self.root / name for name in ("settings", "helper", "record"))
        self.install('printf "%s\\n" "$@" "$NTFY_TOPIC_VAR=${!NTFY_TOPIC_VAR}" "$NTFY_SECRETS_FILE" "${OUTSIDE:-clean}"')

    def install(self, body):
        self.helper.write_text(f"#!/bin/bash\n{{ {body}; }} > {self.record}\n")
        self.helper.chmod(self.helper.stat().st_mode | stat.S_IXUSR)

    def push(self, **options):
        send_to_battery_topic("@low $(touch x) \"q\"", settings=self.settings, helper=self.helper, **options)

    def test_topic_comes_only_from_the_settings_file(self):
        self.settings.write_text("echo noise; echo noise >&2\nNTFY_VOLTAGE_URL=https://ntfy.invalid/t\nfalse\n")
        with mock.patch.dict(os.environ, {"OUTSIDE": "leaked", "NTFY_URL": "https://ntfy.invalid/other"}):
            self.push()
        self.assertEqual(self.record.read_text().splitlines(), [
            "Van battery", "@low $(touch x) \"q\"", "NTFY_VOLTAGE_URL=https://ntfy.invalid/t", "/dev/null", "clean",
        ])

    def test_missing_topic_or_an_override_fails_before_the_helper(self):
        for text in (None, "", "NTFY_MESSAGE_URL=https://ntfy.invalid/fallback\n",
                     "NTFY_VOLTAGE_URL=https://ntfy.invalid/t\nNTFY_URL=https://ntfy.invalid/other\n"):
            with self.subTest(text=text):
                if text is not None:
                    self.settings.write_text(text)
                with self.assertRaisesRegex(DeliveryError, "^the ntfy helper failed$"):
                    self.push()
                self.assertFalse(self.record.exists())

    def test_helper_failure_and_absence_are_delivery_errors(self):
        self.settings.write_text("NTFY_VOLTAGE_URL=https://ntfy.invalid/t\n")
        self.install("echo https://ntfy.invalid/t >&2; exit 1")
        with self.assertRaisesRegex(DeliveryError, "^the ntfy helper failed$"):
            self.push()
        self.helper.unlink()
        with self.assertRaises(DeliveryError):
            self.push()

    def test_timeout_kills_the_helpers_children_too(self):
        self.settings.write_text("NTFY_VOLTAGE_URL=https://ntfy.invalid/t\n")
        self.install("sleep 30 & echo $!; wait")
        with self.assertRaisesRegex(DeliveryError, "timed out"):
            self.push(timeout_seconds=1.0)
        child = int(self.record.read_text())

        def gone():
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return True
            return False

        until(gone)


class IngestionTests(NotifierCase):
    """Real historian and parked rule; only the push is replaced."""

    def insights(self, notifier):
        historian = TelemetryHistorian(self.root / "history.sqlite3")
        made = TelemetryInsights(
            historian, warning_evaluator=EarlyWarningEvaluator(historian), voltage_notifier=notifier,
            dtc_cache_path=self.root / "dtcs.json",
        )
        self.addCleanup(made.close)
        return made

    def ingest(self, insights, captured, volts, observed, state, key=None):
        self.now = at(captured)
        source = METRICS["engine.rpm"].sources[0]
        rpm = {"engine.rpm": {
            "metric": "engine.rpm", "available": True, "unit": "rpm", "value": 800, "source": source.name,
            "bus": source.bus, "acquisition": "passive", "interface_mode": "listen_only", "quality": source.quality,
            "observed_at": at(captured).isoformat(), "age_ms": 0, "stale": False,
        }} if state is RUNNING else None
        return insights.ingest_snapshot(
            snapshot(captured, volts, observed, state, metrics=rpm), captured_at=at(captured), ingest_key=key or str(captured),
        )

    def test_short_wake_is_pushed_from_stored_snapshots(self):
        notifier = self.notifier()
        insights = self.insights(notifier)
        for captured in (3.5, 8.8, 14):
            result = self.ingest(insights, captured, 11.9, 0, ASLEEP)
            self.assertTrue(result.advisory_checkpoint_complete, result.advisory_checkpoint_error)
        until(lambda: self.sent)
        self.assertIn("LOW: 11.90 V", self.sent[0])

    def test_reading_settling_after_a_drive_is_not_pushed(self):
        notifier = self.notifier()
        insights = self.insights(notifier)
        for captured in (0, 5, 10):
            self.ingest(insights, captured, 14.0, captured, RUNNING)
        for captured in (16, 21, 26):
            self.ingest(insights, captured, 11.9, captured, AWAKE)
        self.assertIsNone(notifier._pending)
        self.assertEqual(self.sent, [])
        for captured in (46, 51):
            self.ingest(insights, captured, 11.9, captured, AWAKE)
        until(lambda: self.sent)

    def test_notifier_failure_leaves_ingestion_and_other_warnings_complete(self):
        notifier = mock.Mock()
        notifier.observe.side_effect = RuntimeError("private")
        insights = self.insights(notifier)
        with mock.patch.object(voltage_notifier, "_journal") as journal:
            result = self.ingest(insights, 5, 11.0, 4, AWAKE)
        self.assertTrue(result.advisory_checkpoint_complete)
        journal.assert_called_once_with("snapshot skipped (RuntimeError)")

    def test_duplicate_snapshots_are_not_offered(self):
        notifier = mock.Mock()
        insights = self.insights(notifier)
        for _ in range(2):
            self.ingest(insights, 5, 11.0, 4, AWAKE, key="same")
        notifier.observe.assert_called_once()

    def test_advisory_storage_failure_does_not_hide_the_low_battery(self):
        notifier = self.notifier()
        insights = self.insights(notifier)
        with mock.patch.object(insights.infrastructure_evaluator, "evaluate", side_effect=RuntimeError("db")):
            for captured in (1, 6):
                self.ingest(insights, captured, 11.9, captured, AWAKE)
        until(lambda: self.sent)


if __name__ == "__main__":
    unittest.main()
