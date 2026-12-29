"""Low-battery alert policy and state, shared by voltage_mon and the telemetry broker.

Both producers decide, send and save under one flock on the state file's directory, so they never
push the same event twice.  It is separate from voltage_mon's run lock: a slow push must not stop
a voltage reading.  Only a delivered push is saved.  A crash between the push and the save can
repeat that push; it cannot lose one.  This module has no CAN, broker or network access.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
import fcntl
import json
import os
from pathlib import Path
import time
from typing import Callable, Iterator

from lib.reports import atomic_json

STATE_PATH = Path(__file__).resolve().parents[2] / "tmp" / "battery" / "mon_state.json"
WARN_V = 12.0  # Alert below this resting voltage.
HYST_V = 0.3  # It must rise this far above WARN_V to count as recovered.
REALERT_AFTER = timedelta(hours=12)  # While still low, repeat at most this often.
LOCK_POLL_SECONDS = 0.25


class DeliveryError(RuntimeError):
    """The push did not go out.  The text is always fixed: no URL, no helper output."""


class AlertBusy(RuntimeError):
    """The other producer still holds the alert lock."""


class StateNotSaved(RuntimeError):
    """The state write failed, possibly after a delivered push."""


class AlertKind(str, Enum):
    LOW = "low"
    RECOVERED = "recovered"


@dataclass(frozen=True)
class VoltageReading:
    volts: float
    observed_at: datetime  # Aware; orders readings from the two producers.


@dataclass(frozen=True)
class AlertState:
    low: bool = False
    last_alert: datetime | None = None  # Naive local time, the file's original format.
    last_observation: datetime | None = None  # Absent in files older than the broker's alerts.

    def payload(self) -> dict[str, object]:
        return {
            "low": self.low,
            "last_alert": self.last_alert.isoformat() if self.last_alert else None,
            "last_observation": self.last_observation.isoformat() if self.last_observation else None,
        }


@dataclass(frozen=True)
class Decision:
    state: AlertState
    notify: bool


def classify(volts: float) -> AlertKind | None:
    """Between the two limits a reading is neither low nor recovered."""
    if volts < WARN_V:
        return AlertKind.LOW
    return AlertKind.RECOVERED if volts >= WARN_V + HYST_V else None


def _local(moment: datetime) -> datetime:
    return moment.astimezone().replace(tzinfo=None)


def decide(state: AlertState, reading: VoltageReading, now: datetime) -> Decision:
    """What one reading does to the shared state, and whether it is worth a push."""
    kind = classify(reading.volts)
    # A marker ahead of the clock is a clock step, not a newer reading; it must not mute alerts.
    outdated = (
        state.last_observation is not None and reading.observed_at < state.last_observation <= now
    )
    if kind is None or outdated:
        return Decision(state, False)
    if kind is AlertKind.RECOVERED:
        return Decision(AlertState(last_observation=reading.observed_at), state.low)
    due = state.last_alert is None or abs(_local(now) - state.last_alert) > REALERT_AFTER
    if state.low and not due:
        return Decision(replace(state, last_observation=reading.observed_at), False)
    return Decision(AlertState(True, _local(now), reading.observed_at), True)


def alert_text(reading: VoltageReading) -> str:
    """The push body, stamped with when the voltage was seen, not when the push went out."""
    if classify(reading.volts) is AlertKind.LOW:
        body = f"Van battery LOW: {reading.volts:.2f} V (below {WARN_V} V). Charge soon."
    else:
        body = f"Van battery recovered: {reading.volts:.2f} V."
    return f"{_local(reading.observed_at):%Y-%m-%d %H:%M}  {body}"


def _moment(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def load_state(path: Path) -> AlertState:
    """A missing or damaged file starts over: one repeated push at worst."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        return AlertState()
    alerted, observed = _moment(payload.get("last_alert")), _moment(payload.get("last_observation"))
    return AlertState(
        low=payload.get("low") is True,
        last_alert=_local(alerted) if alerted and alerted.tzinfo else alerted,
        last_observation=observed if observed and observed.tzinfo else None,
    )


class VoltageAlerts:
    """One producer's view of the shared alert state.  Not thread-safe; use one per thread."""

    def __init__(
        self, send: Callable[[str], None], *, state_path: str | Path = STATE_PATH,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._send = send  # Raises DeliveryError unless the push went out.
        self._path = Path(state_path)
        self._clock = clock
        self._unsaved: AlertState | None = None  # Delivered, but the write failed.

    def process(
        self, reading: VoltageReading, *, wait_seconds: float = 0.0,
        record: bool = False, may_send: bool = True,
    ) -> bool:
        """Push and save if this reading calls for it; True when a push went out.

        ``record`` also saves the time of a reading that needs no push, so that an older pending
        alert from the other producer is dropped.  Without it an unchanged reading takes no lock
        and writes nothing.  ``may_send=False`` leaves a due push for a later reading.  After
        ``StateNotSaved``, calling again retries the save and does not repeat the push.
        """
        if not record and self._unsaved is None and not self._decide(reading)[1].notify:
            return False
        with self._locked(wait_seconds):
            state, decision = self._decide(reading)
            if decision.notify:
                if not may_send:
                    return False
                self._send(alert_text(reading))
            if decision.notify or (record and decision.state != state):
                self._unsaved = decision.state
            if self._unsaved is not None:
                self._save(self._unsaved)
                self._unsaved = None
            return decision.notify

    def _decide(self, reading: VoltageReading) -> tuple[AlertState, Decision]:
        state = load_state(self._path)
        if self._unsaved is not None:
            newest, delivered = state.last_observation, self._unsaved.last_observation
            if newest is not None and delivered is not None and newest >= delivered:
                self._unsaved = None  # The other producer has saved something newer.
            else:
                state = self._unsaved
        return state, decide(state, reading, self._clock())

    def _save(self, state: AlertState) -> None:
        try:
            atomic_json(self._path, state.payload(), prefix=f".{self._path.name}.", fsync=True)
        except OSError:
            raise StateNotSaved("alert state could not be saved") from None

    @contextmanager
    def _locked(self, wait_seconds: float) -> Iterator[None]:
        # The directory is the lock file: it outlives each atomic replacement of the state in it.
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            deadline = time.monotonic() + wait_seconds
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise AlertBusy("the alert lock is held") from None
                    time.sleep(LOCK_POLL_SECONDS)
            yield
        finally:
            os.close(descriptor)
