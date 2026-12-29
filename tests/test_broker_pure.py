"""Direct broker contracts, not comparisons against a frozen implementation.

Status JSON hashes retain the established /v1 contract. To regenerate them for
an intentionally reviewed contract change (run from the checkout root)::

    python tests/broker_pure_oracle.py --status-hashes tmp/broker-status-hashes.json
    cp tmp/broker-status-hashes.json tests/broker_status_hashes.json

Review the changed cases before replacing that fixture. The standalone oracle
also captures old-tree/new-tree event and vehicle-state outcomes without keeping
an old implementation in the permanent test suite.
"""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from projects.vehicle_data import broker as broker_module
from projects.vehicle_data.broker import ACTIVE_DRIVE_FAILURE_REASONS, TelemetryBroker
from projects.vehicle_data.helper_events import HelperStatus, validate_helper_status
from projects.vehicle_data.metrics import METRICS
from projects.vehicle_data.models import AcquisitionResult, success
from projects.vehicle_data.vehicle_state import (
    accepts_state_observation, needs_current_authority,
    preservation_authority, qualified_engine_state,
)
from tests.broker_pure_oracle import (
    delivery_rows, encode, fixed_time, make_broker, status_cases, status_hashes,
)
from tests.can_missing_cases import HardwareAcquirer
from tests.test_vehicle_data import FakeClock


class BrokerPureTests(unittest.TestCase):
    def test_status_keeps_copies_serialization_and_clocks_in_original_lock_scope(self):
        with fixed_time():
            broker = make_broker()
            broker._vehicle_state.update(basis="qualified_ccan_0x0fc_engine_speed")
            broker._vehicle_state_observed_monotonic = 99
            broker._cache["battery.voltage"] = broker.acquirer.acquire("passive")
            clock_locks = []
            copy_locks = []
            component_locks = []
            dumps = json.dumps

            def clock():
                clock_locks.append(broker._lock._is_owned())
                return 100.0

            def copy_json(*args, **kwargs):
                copy_locks.append(broker._lock._is_owned())
                return dumps(*args, **kwargs)

            def component_status():
                component_locks.append(broker._lock._is_owned())
                return {"state": "ready"}

            broker.monotonic = clock
            broker.usb_can_monitor = SimpleNamespace(status_snapshot=component_status)
            broker.engine_off_voltage_capture = SimpleNamespace(status_snapshot=component_status)
            broker.display_receiver = SimpleNamespace(status=component_status)
            with mock.patch.object(broker_module.json, "dumps", side_effect=copy_json):
                broker.status_response()
            # Nine broker copies plus AlignmentHistory.summary's JSON copy.
            self.assertEqual(copy_locks, [True] * 10)
            self.assertEqual(clock_locks, [True, True, True, False, False])
            self.assertEqual(component_locks, [False, False, False])

    def test_status_builders_do_not_mutate_snapshot(self):
        from dataclasses import asdict
        from projects.vehicle_data.status_view import build_interface_view, build_vehicle_state

        with fixed_time():
            for label, configure in status_cases():
                with self.subTest(case=label):
                    broker = make_broker()
                    configure(broker)
                    snapshot = broker._status_snapshot()
                    before = encode(asdict(snapshot))
                    build_interface_view(
                        snapshot, auxiliary_drive_enabled=broker.auxiliary_drive_enabled,
                        auxiliary_restoration_latched=broker._auxiliary_drive_restoration_latched,
                    )
                    build_vehicle_state(snapshot, age_ms=1000, ignition_stale=True, rpm_stale=False)
                    self.assertEqual(before, encode(asdict(snapshot)))

    def test_real_status_web_delivery_bytes_match_baseline(self):
        # Captured independently by running delivery_rows against bc94da0, then
        # re-pinned after the reviewed removal of the dtc_jobs_require_local_one_use_arm
        # web flag (the only difference across all 425 delivery cases), and again
        # on 2026-10-10 for the added radar_service_enabled web flag: with that
        # one key dropped the corpus still hashes to the previous f91ba5d9... digest.
        # 2026-11-19: the additive status.fuel_floor key re-pinned it; with that one key
        # dropped the corpus still hashes to the previous 27c8d3e7... digest. The key carries
        # gal_per_point, so a FUEL_RATE_CLUSTER_FACTOR change re-pins this and the status hashes.
        # Adapter lifecycle additions have their own contracts; retain every
        # byte of the original corpus rather than re-pinning this digest.
        legacy = [row for row in delivery_rows() if not row[0].startswith("adapter/")]
        self.assertEqual(len(legacy), 425)
        data = (encode(legacy) + "\n").encode()
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "df7b73bca6a42ef60aedcbc6fa492859a6c61d62ea86743d192000de7d061b4c",
        )

    def test_status_byte_baseline(self):
        expected = json.loads(Path(__file__).with_name("broker_status_hashes.json").read_text())
        self.assertEqual(
            expected, status_hashes(),
            "Status bytes changed; see this module's docstring for the reviewed regeneration command.",
        )


class HelperStatusContractTests(unittest.TestCase):
    def validate(self, bus, event):
        return validate_helper_status(event, bus=bus, failure_reasons=ACTIVE_DRIVE_FAILURE_REASONS)

    def reject(self, bus, event, message):
        with self.assertRaises(ValueError) as caught:
            self.validate(bus, event)
        self.assertEqual(str(caught.exception), message)

    def test_missing_state_is_inferred_only_for_ccan(self):
        for event_type, reason, mode, restored, state in (
            ("failure", "helper_failed", "listen_only", None, "failure"),
            ("final", "engine_not_running", "listen_only", True, "idle"),
            ("final", "restoration_failed", "armed_diagnostic", False, "restoration_failed"),
        ):
            with self.subTest(event_type=event_type, reason=reason):
                event = dict(type=event_type, reason=reason, detail="test", interface_mode=mode, restored=restored)
                self.assertEqual(self.validate("c-can", event), HelperStatus(state, reason, "test", mode))
                self.reject("b-can", event, "B-CAN auxiliary state must be a string")

    def test_restoration_failure_requires_false_only_for_ccan(self):
        event = dict(type="final", state="idle", reason="restoration_failed", detail="test", restored=True)
        self.reject("c-can", event, "restoration failure must carry restored=false")
        self.assertEqual(
            self.validate("b-can", event),
            HelperStatus("idle", "restoration_failed", "test", "listen_only"),
        )

    def test_unverified_armed_final_is_rejected_only_by_ccan(self):
        event = dict(type="final", state="idle", reason="helper_failed", detail="test", interface_mode="armed_diagnostic")
        self.reject("c-can", event, "unverified final cannot claim armed ownership")
        self.assertEqual(
            self.validate("b-can", event),
            HelperStatus("idle", "helper_failed", "test", "armed_diagnostic"),
        )

    def test_final_error_order_is_bus_specific(self):
        event = dict(type="final", state="idle", reason="invalid", detail="test", restored="invalid")
        self.reject("c-can", event, "active-drive final restored must be boolean or null")
        self.reject("b-can", event, "B-CAN auxiliary failure reason is not allowlisted")

    def test_both_buses_accept_verified_restoration_outcomes(self):
        for bus in ("c-can", "b-can"):
            for restored, state, reason, mode in (
                (True, "idle", "engine_not_running", "listen_only"),
                (False, "restoration_failed", "restoration_failed", "armed_diagnostic"),
            ):
                with self.subTest(bus=bus, restored=restored):
                    event = dict(type="final", restored=restored, state=state, reason=reason, detail="test", interface_mode=mode)
                    self.assertEqual(self.validate(bus, event), HelperStatus(state, reason, "test", mode))

    def test_restored_final_mode_errors_remain_bus_specific(self):
        event = dict(type="final", state="idle", reason="engine_not_running", detail="test", restored=True, interface_mode="armed_diagnostic")
        self.reject("c-can", event, "restored final must report listen_only mode")
        self.reject("b-can", event, "restored B-CAN final must report listen_only")


class PassiveVoltageStateTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.source = HardwareAcquirer()
        self.quiet = self.source.result
        self.broker = TelemetryBroker(acquirer=self.source, monotonic=self.clock)

    def read_bcan(self):
        self.source.result = success(
            metric="battery.voltage", unit="V", value=12.48, source="bcan.broadcast.0x46c",
            bus="b-can", acquisition="passive", quality="verified", observed_monotonic=self.clock(),
        )
        sample = self.broker.acquire("battery.voltage", "passive")
        self.assertTrue(sample.available)
        self.assertEqual(self.broker.metric_response("battery.voltage")["value"], 12.48)
        retained = self.broker.last_readings.get("battery.voltage")
        self.assertEqual((retained["source"], retained["value"]), ("bcan.broadcast.0x46c", 12.48))
        self.assertEqual(retained["observed_at"], sample.observed_at.isoformat())
        status = self.broker.status_response()
        self.assertNotIn("battery.voltage", status["last_acquisition_errors"])
        return status["vehicle_state"]

    def test_b_only_activity_clears_error_and_sleep_retains_original_reading(self):
        self.broker.acquire("battery.voltage", "passive")
        self.assertEqual(self.broker.metric_response("battery.voltage")["reason"], "bus_asleep")
        self.clock.value += 2
        state = self.read_bcan()
        self.assertEqual((state["state"], state["running"], state["basis"]),
                         ("awake", None, "passive_bus_activity"))
        retained = self.broker.last_readings.get("battery.voltage")
        self.clock.value += METRICS["battery.voltage"].stale_after_seconds + 1
        self.source.result = self.quiet
        self.broker.acquire("battery.voltage", "passive")
        self.assertEqual(self.broker.status_response()["vehicle_state"]["state"], "asleep")
        cached = self.broker.metric_response("battery.voltage")
        self.assertTrue(cached["stale"])
        self.assertEqual(cached["last_acquisition_error"]["reason"], "bus_asleep")
        self.assertEqual(self.broker.last_readings.get("battery.voltage"), retained)

    def flag_silent_ccan(self):
        roles = self.source.hardware["role_interfaces"]["roles"]
        for index in range(14):
            self.clock.value += 10
            for role, count in (("c-can", 0), ("b-can", 20 * index), ("can-ch", 1000 * index)):
                roles[role]["actual"]["rx_packets"] = count
            self.broker.acquire("battery.voltage", "passive")
        self.clock.value += 2
        self.assertEqual(self.broker.status_response()["vehicle_state"]["basis"],
                         "passive_can_ch_activity_c_can_silent")

    def test_b_only_voltage_does_not_hide_ccan_receive_silence(self):
        self.flag_silent_ccan()
        state = self.read_bcan()
        self.assertEqual((state["state"], state["running"], state["basis"]),
                         ("awake", None, "passive_can_ch_activity_c_can_silent"))

    def test_b_only_voltage_never_replaces_fresh_ignition_or_rpm(self):
        self.flag_silent_ccan()
        for name, value, basis in (("vehicle.ignition_on", True, "ccan_0x2ef_ignition_gate"),
                                   ("engine.rpm", 750, "qualified_ccan_0x0fc_engine_speed")):
            with self.subTest(metric=name):
                metric = METRICS[name]
                source = metric.sources[0]
                observation = self.broker.publish_observation(
                    name, value=value, unit=metric.unit, source=source.name,
                    quality=source.quality, bus=source.bus,
                )
                self.assertTrue(observation.available)
                self.clock.value += 2
                state = self.read_bcan()
                self.assertEqual(state["basis"], basis)
                self.assertEqual(state["age_ms"], 2000)


class VehicleStateContractTests(unittest.TestCase):
    def test_qualified_rpm_threshold_and_source(self):
        for value, state, running in ((0, "ignition_on", False), (399, "ignition_on", False), (400, "running", True)):
            with self.subTest(value=value):
                result = AcquisitionResult(metric="engine.rpm", available=True, unit="rpm", value=value, source="ccan.broadcast.0x0fc")
                self.assertEqual(qualified_engine_state(result), {
                    "state": state, "running": running, "confidence": "verified",
                    "basis": "qualified_ccan_0x0fc_engine_speed",
                    "detail": f"qualified passive 0x0FC engine speed is {value} rpm",
                })
        for source, value in (("other", 750), ("ccan.broadcast.0x0fc", True), ("ccan.broadcast.0x0fc", "750")):
            with self.subTest(source=source, value=value):
                result = AcquisitionResult(metric="engine.rpm", available=True, unit="rpm", value=value, source=source)
                self.assertIsNone(qualified_engine_state(result))

    def test_fresh_authority_precedence_and_solicited_voltage_exclusion(self):
        voltage = AcquisitionResult(metric="battery.voltage", available=True, unit="V", value=14)
        ignition = AcquisitionResult(metric="vehicle.ignition_on", available=True, unit="bool", value=True)
        for result, basis, expected in (
            (voltage, "qualified_ccan_0x0fc_engine_speed", ("engine.rpm", True)),
            (voltage, "ccan_0x2ef_ignition_gate", ("vehicle.ignition_on", True)),
            (voltage, "passive_bus_activity", ("", False)),
            (ignition, "qualified_ccan_0x0fc_engine_speed", ("engine.rpm", True)),
            (ignition, "passive_bus_activity", ("engine.rpm", False)),
        ):
            with self.subTest(metric=result.metric, basis=basis):
                self.assertTrue(accepts_state_observation(result))
                self.assertTrue(needs_current_authority(result))
                self.assertEqual(preservation_authority(result, basis), expected)
        self.assertFalse(accepts_state_observation(AcquisitionResult(
            metric="battery.voltage", available=True, unit="V", value=14,
            acquisition="physical_read_data_by_identifier",
        )))
