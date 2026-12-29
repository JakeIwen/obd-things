"""Decide from stored broker snapshots when a passive 12 V reading is low or has recovered.

Pure rules over one snapshot at a time: no clock, file, CAN or network access.  One low reading is
not enough, because a starter crank dips the battery the same way.  A second low reading, or the
bus going quiet while the low one is still the latest, tells a resting battery from a crank.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import TypeGuard

from lib.timeutil import finite_number
from projects.battery.voltage_alerts import AlertKind, VoltageReading, classify
from projects.vehicle_data.can_availability import vehicle_hardware_unavailable
from projects.vehicle_data.engine_off_voltage import ALLOWED_PASSIVE_SOURCES

PARKED_RULE = "battery_voltage_low_parked"
SETTLED_STATES = frozenset(("normal", "warning", "recovering"))
SANE_VOLTS = (6.0, 18.0)
MAX_VOLTAGE_AGE = timedelta(seconds=30)
MAX_CLOCK_LEAD = timedelta(seconds=1)  # The snapshot is read just after its capture time.
MAX_VEHICLE_AGE_MS = 5_000
CONFIRM_WINDOW = timedelta(seconds=30)
ASLEEP_CONFIRM_MS = 12_000
ASLEEP = ("asleep", "passive_bus_silence")
# C-CAN is deaf here, so a running engine would look the same: never evidence of recovery.
C_CAN_DEAF = ("awake", "passive_can_ch_activity_c_can_silent")
READABLE_STATES = frozenset((
    ASLEEP, C_CAN_DEAF, ("awake", "passive_bus_activity"), ("parked", "ccan_0x2ef_ignition_gate"),
))


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _moment(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment.astimezone(timezone.utc) if moment is not None and moment.tzinfo else None


def _within(value: object, low: float, high: float) -> TypeGuard[float]:
    return isinstance(value, (int, float)) and low <= value <= high and finite_number(value)


def _engine_evidence(vehicle: Mapping[str, object], assessment: Mapping[str, object]) -> bool:
    """Ignition on, running, still settling after a drive, or adapters that could not have told."""
    return (
        vehicle.get("running") is True
        or vehicle.get("state") in ("running", "ignition_on")
        or vehicle_hardware_unavailable(vehicle)
        or assessment.get("state") == "not_applicable"
    )


def _qualified(voltage: Mapping[str, object]) -> bool:
    return (
        voltage.get("available") is True
        and voltage.get("stale") is False
        and voltage.get("unit") == "V"
        and voltage.get("quality") == "verified"
        and voltage.get("acquisition") in ("passive", "passive_broadcast")
        and voltage.get("interface_mode") in (None, "listen_only")
        and (voltage.get("bus"), voltage.get("source")) in ALLOWED_PASSIVE_SOURCES
    )


class PassiveVoltageDetector:
    def __init__(self, started_at: datetime) -> None:
        self._barred_through = started_at  # Readings up to here can never alert.
        self._last_capture = started_at
        self._candidate: VoltageReading | None = None
        self._reported_at: datetime | None = None

    def observe(
        self, snapshot: Mapping[str, object], assessment: Mapping[str, object], captured_at: datetime,
    ) -> VoltageReading | None:
        """Return a reading once, when it confirms a low or recovered battery.

        ``assessment`` is the parked battery rule's result for the same snapshot; its settling
        gate covers the time after a drive.  Late or missing evidence only restarts the count, so
        one slow snapshot cannot hide a low reading that is still the latest.
        """
        if captured_at < self._last_capture:  # The clock was set back: start over.
            self._barred_through, self._candidate = captured_at, None
        self._last_capture = captured_at
        metrics = _mapping(snapshot.get("metrics"))
        voltage = _mapping(metrics.get("battery.voltage"))
        vehicle = _mapping(_mapping(snapshot.get("status")).get("vehicle_state"))
        observed_at = _moment(voltage.get("observed_at"))
        self._bar_engine_activity(metrics, captured_at)
        if _engine_evidence(vehicle, assessment):
            self._barred_through = max(self._barred_through, captured_at, observed_at or captured_at)
        if self._candidate is not None and self._candidate.observed_at <= self._barred_through:
            self._candidate = None  # Engine activity since the first reading breaks the pair.
        state = (vehicle.get("state"), vehicle.get("basis"))
        volts, age_ms = voltage.get("value"), voltage.get("age_ms")
        if (
            not _within(volts, *SANE_VOLTS)
            or not _within(age_ms, 0, MAX_VOLTAGE_AGE.total_seconds() * 1000)
            or observed_at is None
            or observed_at <= self._barred_through
            or not -MAX_CLOCK_LEAD <= captured_at - observed_at <= MAX_VOLTAGE_AGE
            or not _qualified(voltage)
            or state not in READABLE_STATES
            or not _within(vehicle.get("age_ms"), 0, MAX_VEHICLE_AGE_MS)
            or assessment.get("state") not in SETTLED_STATES
            or _moment(_mapping(assessment.get("current")).get("observed_at")) != observed_at
        ):
            self._candidate = None
            return None
        return self._confirm(VoltageReading(float(volts), observed_at), state, age_ms)

    def _bar_engine_activity(self, metrics: Mapping[str, object], captured_at: datetime) -> None:
        """Cached ignition or RPM frames count even when no snapshot caught the state itself."""
        ignition = _mapping(metrics.get("vehicle.ignition_on"))
        rpm = _mapping(metrics.get("engine.rpm"))
        for metric, seen in ((ignition, ignition.get("value") is True), (rpm, finite_number(rpm.get("value")))):
            moment = _moment(metric.get("observed_at"))
            if seen and moment is not None and moment <= captured_at + MAX_CLOCK_LEAD:
                self._barred_through = max(self._barred_through, moment)

    def _confirm(
        self, reading: VoltageReading, state: tuple[object, object], age_ms: float,
    ) -> VoltageReading | None:
        kind, previous = classify(reading.volts), self._candidate
        if kind is None or (kind is AlertKind.RECOVERED and state == C_CAN_DEAF):
            self._candidate = None
            return None
        self._candidate = reading
        if previous is None or classify(previous.volts) is not kind:
            return None
        elapsed = reading.observed_at - previous.observed_at
        confirmed = timedelta(0) < elapsed <= CONFIRM_WINDOW or (
            not elapsed and kind is AlertKind.LOW and state == ASLEEP and age_ms >= ASLEEP_CONFIRM_MS
        )
        if not confirmed or reading.observed_at == self._reported_at:
            return None
        self._reported_at = reading.observed_at
        return reading
