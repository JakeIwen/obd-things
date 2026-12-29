"""Which passive snapshots confirm a low or recovered battery (synthetic, dated like real wakes)."""

import unittest

from projects.vehicle_data.passive_voltage import PARKED_RULE, PassiveVoltageDetector
from projects.vehicle_data.warning_engine.rules import DEFAULT_EVALUATION_RULES
from tests.passive_voltage_support import (
    ASLEEP, AWAKE, DEAF, IGNITION, MISSING, RUNNING, assessment, at, snapshot,
)


class DetectorCase(unittest.TestCase):
    def setUp(self):
        self.detector = PassiveVoltageDetector(at(-60))

    def see(self, captured, volts, observed, state=AWAKE, *, rule="normal", **fields):
        reading = self.detector.observe(
            snapshot(captured, volts, observed, state, **fields), assessment(observed, rule), at(captured),
        )
        return None if reading is None else reading.volts

    def assert_quiet(self, *steps):
        for step in steps:
            with self.subTest(step=step):
                self.assertIsNone(self.see(*step))


class ConfirmationTests(DetectorCase):
    def test_the_rule_whose_gate_is_reused_exists(self):
        self.assertIn(PARKED_RULE, {rule.key for rule in DEFAULT_EVALUATION_RULES})

    def test_short_wake_alerts_from_the_last_low_reading_once_asleep(self):
        """The 2026-12-29 wake at 0.4 V less: awake at :30 and :34, then :38 held while asleep."""
        self.assert_quiet((30.5, 12.1, 30, AWAKE), (38.5, 11.8, 38, ASLEEP), (46.8, 11.8, 38, ASLEEP))
        self.assertEqual(self.see(52, 11.8, 38, ASLEEP), 11.8)
        self.assert_quiet((57, 11.8, 38, ASLEEP), (62, 11.8, 38, ASLEEP), (67.5, 11.8, 38, ASLEEP))

    def test_the_recorded_wake_itself_is_neither_low_nor_recovered(self):
        self.assert_quiet((31, 12.3, 30, AWAKE), (35, 12.2, 34, AWAKE))
        self.assert_quiet(*((38 + age, 12.2, 38, ASLEEP) for age in (3.5, 8.8, 14, 19, 24, 29.5)))

    def test_two_low_readings_alert_on_either_bus(self):
        self.assertIsNone(self.see(1, 11.9, 0.5))
        self.assertEqual(self.see(6, 11.8, 5.5, bus="b-can"), 11.8)

    def test_two_low_readings_must_be_close_and_consecutive(self):
        self.assert_quiet((1, 11.9, 0.5), (32, 11.9, 31), (37, 12.1, 36), (42, 11.9, 41))

    def test_recovery_needs_two_good_readings_even_when_asleep(self):
        self.assert_quiet((1, 12.3, 0.5, ASLEEP), (15, 12.3, 0.5, ASLEEP), (20, 12.2, 19))
        self.assertIsNone(self.see(25, 12.3, 24))
        self.assertEqual(self.see(30, 12.4, 29), 12.4)

    def test_deaf_c_can_can_show_low_but_never_recovery(self):
        for seconds in (1, 6, 11):
            self.assertIsNone(self.see(seconds, 14.0, seconds, DEAF, bus="b-can"))
        self.assertIsNone(self.see(16, 11.9, 16, DEAF, bus="b-can"))
        self.assertEqual(self.see(21, 11.9, 21, DEAF, bus="b-can"), 11.9)


class DisqualificationTests(DetectorCase):
    def test_engine_evidence_between_low_readings_discards_the_first_for_good(self):
        for state, rule in ((RUNNING, "normal"), (IGNITION, "normal"), (MISSING, "normal"), (AWAKE, "not_applicable")):
            with self.subTest(state=state, rule=rule):
                self.detector = PassiveVoltageDetector(at(-60))
                self.assertIsNone(self.see(1, 11.0, 0.5))
                self.assertIsNone(self.see(6, 11.0, 5.5, state, rule=rule))
                self.assert_quiet((11, 11.0, 5.5, ASLEEP), (19, 11.0, 5.5, ASLEEP), (24, 11.0, 5.5, ASLEEP))
                self.assertIsNone(self.see(30, 11.9, 29))
                self.assertEqual(self.see(35, 11.9, 34), 11.9)

    def test_ignition_seen_only_in_the_cache_also_discards_the_reading(self):
        ignition = {"vehicle.ignition_on": {"value": True, "observed_at": at(3).isoformat()}}
        rpm = {"engine.rpm": {"value": 0, "observed_at": at(3).isoformat()}}
        for metrics in (ignition, rpm):
            with self.subTest(metrics=metrics):
                self.detector = PassiveVoltageDetector(at(-60))
                self.assertIsNone(self.see(1, 11.0, 0.5))
                for captured in (13, 18, 23):
                    self.assertIsNone(self.see(captured, 11.0, 0.5, ASLEEP, metrics=metrics))

    def test_engine_activity_cached_between_two_fresh_readings_breaks_the_pair(self):
        for name, value in (("vehicle.ignition_on", True), ("engine.rpm", 0)):
            for volts in (11.9, 12.4):
                with self.subTest(metric=name, volts=volts):
                    self.detector = PassiveVoltageDetector(at(-60))
                    metrics = {name: {"value": value, "observed_at": at(3).isoformat()}}
                    self.assertIsNone(self.see(1, volts, 0.5))
                    self.assertIsNone(self.see(6, volts, 5.5, metrics=metrics))
                    self.assertEqual(self.see(11, volts, 10.5, metrics=metrics), volts)

    def test_cached_ignition_that_is_off_or_older_than_the_pair_keeps_it(self):
        for value, seconds in ((False, 3), (True, 0)):
            with self.subTest(value=value, seconds=seconds):
                self.detector = PassiveVoltageDetector(at(-60))
                metrics = {"vehicle.ignition_on": {"value": value, "observed_at": at(seconds).isoformat()}}
                self.assertIsNone(self.see(1, 11.9, 0.5))
                self.assertEqual(self.see(6, 11.9, 5.5, metrics=metrics), 11.9)

    def test_one_late_or_missing_snapshot_only_delays_the_alert(self):
        self.assertIsNone(self.see(3.5, 11.8, 0, ASLEEP))
        self.assertIsNone(self.see(8.8, 11.8, 0, ASLEEP, vehicle_age_ms=5_001))
        self.assertIsNone(self.see(14, 11.8, 0, ASLEEP))
        self.assertEqual(self.see(19, 11.8, 0, ASLEEP), 11.8)

        self.detector = PassiveVoltageDetector(at(-60))
        self.assertIsNone(self.see(3.5, 11.8, 0, ASLEEP))
        self.assertIsNone(self.see(8.8, 11.8, 0, ASLEEP, rule="unavailable"))
        self.assertIsNone(self.see(14, 11.8, 0, ASLEEP))
        self.assertEqual(self.see(19, 11.8, 0, ASLEEP), 11.8)

    def test_unqualified_readings_never_count(self):
        cases = (
            {"acquisition": "wake_assisted"}, {"acquisition": "physical_read_data_by_identifier"},
            {"interface_mode": "armed_diagnostic"}, {"quality": "candidate"}, {"unit": "mV"}, {"stale": True},
            {"available": False}, {"source": "cluster.did.1004"}, {"value": 5.9}, {"value": 18.1}, {"value": True},
            {"value": float("nan")}, {"age_ms": None}, {"age_ms": 30_001}, {"observed_at": "2026-12-29T19:46:00"},
            {"vehicle_age_ms": None},
        )
        for fields in cases:
            with self.subTest(fields=fields):
                self.detector = PassiveVoltageDetector(at(-60))
                for seconds in (1, 6, 11):
                    volts = fields.get("value", 11.0)
                    rest = {key: value for key, value in fields.items() if key != "value"}
                    self.assertIsNone(self.see(seconds, volts, seconds, **rest))

    def test_other_vehicle_states_and_mismatched_assessments_never_count(self):
        for state in (("unknown", None, "stale_ccan_0x2ef_ignition_gate"), ("awake", None, "wrong_rate_rx_activity")):
            for seconds in (1, 6):
                self.assertIsNone(self.see(seconds, 11.0, seconds, state))
        for seconds in (11, 16):
            taken = snapshot(seconds, 11.0, seconds)
            self.assertIsNone(self.detector.observe(taken, assessment(seconds - 1), at(seconds)))
            self.assertIsNone(self.detector.observe({}, {}, at(seconds)))

    def test_readings_from_before_startup_or_a_clock_step_are_ignored(self):
        self.detector = PassiveVoltageDetector(at(0))
        self.assert_quiet((3, 11.0, -1, ASLEEP), (12, 11.0, -1, ASLEEP), (17, 11.0, -1, ASLEEP))
        self.assertIsNone(self.see(100, 11.0, 99))
        self.assertIsNone(self.see(50, 11.0, 49))
        self.assertIsNone(self.see(55, 11.0, 54))
        self.assertEqual(self.see(60, 11.0, 59), 11.0)


if __name__ == "__main__":
    unittest.main()
