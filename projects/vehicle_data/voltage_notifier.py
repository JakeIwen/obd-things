"""Push low and recovered 12 V alerts from passive readings, to voltage_mon's topic.

``observe`` runs on the broker's history thread and only queues.  One worker thread takes the
shared alert lock, pushes and saves, so a slow network never delays recording.  The queue is one
event in memory: a broker restart loses an undelivered alert until the next low reading.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Callable, cast

from lib.timeutil import utc_now
from projects.battery.voltage_alerts import (
    STATE_PATH, AlertBusy, DeliveryError, StateNotSaved, VoltageAlerts, VoltageReading, classify,
)
from projects.vehicle_data.passive_voltage import PARKED_RULE, PassiveVoltageDetector

HELPER = Path("/home/pi/scripts/ntfy_send.sh")
SETTINGS = Path("/home/pi/secrets/.bash_variables")
TITLE = "Van battery"
HELPER_TIMEOUT_SECONDS = 18.0  # The helper's own curl limit is 15 s.
RETRY_SECONDS = 60.0
KEEP_SECONDS = 12 * 3600.0
STOP_JOIN_SECONDS = 10.0  # Inside the unit's 40 s stop limit, after the 10 s collector stop.
# The shell reads the topic, so this process never holds it.  ntfy_send.sh falls back to another
# topic when its variable is empty, and NTFY_URL overrides it; both must fail here instead.
HELPER_SHELL = """
settings=$1 helper=$2; shift 2
. "$settings" >/dev/null 2>&1
[[ -n ${NTFY_VOLTAGE_URL:-} && -z ${NTFY_URL:-} ]] || exit 3
unset BASH_ENV
export NTFY_VOLTAGE_URL NTFY_TOPIC_VAR=NTFY_VOLTAGE_URL NTFY_SECRETS_FILE=/dev/null
exec "$helper" "$@"
"""


def send_to_battery_topic(
    message: str, *, settings: Path = SETTINGS, helper: Path = HELPER,
    timeout_seconds: float = HELPER_TIMEOUT_SECONDS,
) -> None:
    """Run the installed ntfy helper once; raise a fixed DeliveryError unless it succeeded."""
    try:
        child = subprocess.Popen(
            ["/bin/bash", "--noprofile", "--norc", "-c", HELPER_SHELL, "battery-alert",
             str(settings), str(helper), TITLE, message],
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/home/pi"}, cwd="/",
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        raise DeliveryError("the ntfy helper could not start") from None
    with child:
        try:
            status = child.wait(timeout_seconds)
        except subprocess.TimeoutExpired:
            # The whole group: a surviving curl could still deliver what is about to be retried.
            os.killpg(child.pid, signal.SIGKILL)
            raise DeliveryError("the ntfy helper timed out") from None
    if status != 0:
        raise DeliveryError("the ntfy helper failed")


def _journal(line: str) -> None:
    try:
        print(f"{utc_now()} battery alert: {line}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


@dataclass(frozen=True)
class _Pending:
    reading: VoltageReading
    expires: float


class PassiveVoltageNotifier:
    def __init__(
        self, *, send: Callable[[str], None] = send_to_battery_topic,
        state_path: str | Path = STATE_PATH, retry_seconds: float = RETRY_SECONDS,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        monotonic: Callable[[], float] = time.monotonic, log: Callable[[str], None] = _journal,
    ) -> None:
        self._detector = PassiveVoltageDetector(clock())
        self._alerts = VoltageAlerts(send, state_path=state_path, clock=clock)
        self._retry_seconds = retry_seconds
        self._monotonic = monotonic
        self._log = log
        self._changed = threading.Condition()
        self._pending: _Pending | None = None
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._last_failure: tuple[object, str] | None = None  # Worker thread only.

    @classmethod
    def from_args(cls, args) -> PassiveVoltageNotifier | None:
        """Only the live broker with advisory delivery on may push."""
        return cls() if args.enable_advisory_notifications else None

    def observe(
        self, snapshot: Mapping[str, object], warnings: Mapping[str, object], captured_at: datetime,
    ) -> None:
        """Take one newly stored snapshot and the vehicle warnings evaluated from it."""
        assessments = cast(tuple[Mapping[str, object], ...] | list[Mapping[str, object]],
                           warnings.get("assessments", ()))
        assessment = next((item for item in assessments if item.get("rule") == PARKED_RULE), {})
        reading = self._detector.observe(snapshot, assessment, captured_at)
        if reading is None:
            return
        with self._changed:
            if self._stopping:
                return
            # The newest confirmed reading replaces a waiting one, whether it repeats or reverses it.
            self._pending = _Pending(reading, self._monotonic() + KEEP_SECONDS)
            if self._thread is None:
                thread = threading.Thread(target=self._run, name="van-telemetry-battery-alert", daemon=True)
                thread.start()
                self._thread = thread
            self._changed.notify_all()

    def close(self, timeout: float = STOP_JOIN_SECONDS) -> None:
        """Wait briefly for the worker. A systemd stop can interrupt the helper too."""
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        if self._pending is not None:
            self._log("stopped with an alert not confirmed as delivered")

    def _run(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._stopping or self._pending is not None)
                if self._stopping:
                    return
                pending = cast(_Pending, self._pending)  # wait_for held the lock through this read.
            finished = self._attempt(pending)
            with self._changed:
                if finished and self._pending is pending:
                    self._pending = None
                if not finished and self._changed.wait_for(lambda: self._stopping, self._retry_seconds):
                    return

    def _attempt(self, pending: _Pending) -> bool:
        """One try; False asks for another after the retry delay."""
        kind = classify(pending.reading.volts)
        if self._monotonic() >= pending.expires:
            self._last_failure = None  # The next outage needs its own first failure in the journal.
            self._log("gave up after 12 hours without delivery")
            return True
        try:
            sent = self._alerts.process(pending.reading)
        except AlertBusy:
            return False
        except DeliveryError:
            failure = "not delivered; retrying every minute"
        except StateNotSaved:
            failure = "delivered, but its state was not saved; retrying the save only"
        except Exception:
            failure = "could not be processed; retrying every minute"
        else:
            if sent:
                self._log(f"{kind.value} alert delivered")
            self._last_failure = None
            return True
        if self._last_failure != (kind, failure):
            self._last_failure = (kind, failure)
            self._log(failure)
        return False


def observe_safely(
    notifier: PassiveVoltageNotifier | None, snapshot: Mapping[str, object],
    warnings: Mapping[str, object], captured_at: datetime,
) -> None:
    """Never let the battery alert interrupt the broker's recording or its other warnings."""
    if notifier is None:
        return
    try:
        notifier.observe(snapshot, warnings, captured_at)
    except Exception as exc:
        _journal(f"snapshot skipped ({type(exc).__name__})")
