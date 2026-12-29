#!/usr/bin/env python3
"""Allowlisted vehicle telemetry broker and passive collection daemon."""

from __future__ import annotations

import json
import logging
import math
import os
import pathlib
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from lib import can_operation_state, diagnostic_safety
from lib.vehicle_can_roles import B_CAN_ROLE, CAN_BUS_ROLES, C_CAN_ROLE
from projects.vehicle_data import barometric_pressure as baro
from projects.vehicle_data.broker_cli import (
    DEFAULT_DTC_CACHE, DEFAULT_HISTORY_DB, DEFAULT_SOCKET, build_parser,
)
from projects.vehicle_data.armed_at_startup import ArmedRole, assess_startup_roles
from projects.vehicle_data.drive_helper_launch import HELPER_CWD, helper_command, helper_environment
from projects.vehicle_data.drive_dtc_control import (
    DriveDtcControl, drive_dtc_arguments, grant_helper_ready,
)
from projects.vehicle_data.engine_off_voltage import EngineOffVoltageCapture
from projects.vehicle_data.helper_events import validate_helper_status
from projects.vehicle_data.helper_hold import (
    HELD_BLOCKED_REASON,
    HoldRefusal,
    blocked_reason_after_stop,
)
from projects.vehicle_data.helper_hold_control import HelperHoldControl, StopWhenAny, claimed_run
from projects.vehicle_data.helper_startup_grant import (
    READY_EVENT_TYPE,
    StartupGrant,
    cancelled_before_grant_final,
    pregrant_event_problem,
    ready_event_problem,
)
from projects.vehicle_data import history_recent, history_series
from projects.vehicle_data.dtc_ignore import FILE_NAME as DTC_IGNORE_FILE, DtcIgnoreStore
from projects.vehicle_data.maintenance import MaintenanceStore
from projects.vehicle_data.fuel_economy import METRIC as FUEL_RATE_METRIC
from projects.vehicle_data.fuel_floor_contract import FILE_NAME as FUEL_FLOOR_FILE
from projects.vehicle_data.fuel_floor_store import FuelFloorStore
from projects.vehicle_data.last_readings import LastReadings
from projects.vehicle_data.radar_alignment import (
    AlignmentHistory, LIVE_POLLING_COMMISSIONED, METRICS as RADAR_METRICS,
)
from projects.vehicle_data.radar_service_control import RadarServiceControl
from projects.vehicle_data.metrics import METRICS, MetricDefinition
from projects.vehicle_data.display_contract import DISPLAY_SOURCES, display_results
from projects.vehicle_data.bcan_companion import METRICS as BCAN_COMPANION_METRICS, METRICS_BY_FRAME
from projects.vehicle_data.receive_watch import ReceiveSilenceWatch
from projects.vehicle_data.can_availability import CanAvailability
from projects.vehicle_data.usb_recovery_contract import ACTIVE_DRIVE, AUXILIARY_DRIVE, OWNED_INHIBITS
from projects.vehicle_data.usb_recovery_model import BrokerGates
from projects.vehicle_data.wake_state import wake_state_conflicts
from projects.vehicle_data import scan_tool_pause_control
from projects.vehicle_data.vehicle_state import (
    accepts_state_observation, initial_vehicle_state, needs_current_authority, passive_vehicle_state,
    preservation_authority, qualified_engine_state,
)
from projects.vehicle_data.status_view import (
    StatusSnapshot, build_interface_view, build_status, build_vehicle_state,
)
from projects.vehicle_data.models import (
    AcquisitionResult,
    ScalarValue,
    failure,
    success,
)

ACTIVE_DRIVE_HELPER = "projects.vehicle_data.active_drive"
BCAN_AUXILIARY_HELPER = "projects.vehicle_data.bcan_auxiliary"
MAX_ACTIVE_EVENT_BYTES = 64 * 1024
SUPPLEMENTAL_REFRESH_INTERVAL_SECONDS = 60.0
ACTIVE_DRIVE_RESTORATION_INHIBIT = OWNED_INHIBITS[ACTIVE_DRIVE]
AUXILIARY_DRIVE_RESTORATION_INHIBIT = OWNED_INHIBITS[AUXILIARY_DRIVE]
AUXILIARY_ODOMETER_METRIC = "vehicle.odometer"
ACTIVE_DRIVE_SOURCES = frozenset(
    {
        "ccan.broadcast.0x0fc",
        "ccan.broadcast.0x100",
        "ccan.broadcast.0x101",
        "ccan.broadcast.0x1f7",
        "ccan.broadcast.0x2ed",
        "ccan.broadcast.0x2ef",
        "ccan.broadcast.0x417",
        "ccan.broadcast.0x41a",
        "ccan.broadcast.0x41b",
        "ccan.broadcast.0x41d",
        # read_broadcast_snapshot derives the gear from 0x1F7, and the helper
        # reuses that snapshot; without this every drive latched restoration
        # failure on the first moving gear sample (2026-09-24).
        "derived.ccan_0x1f7_shaft_ratio",
        # Cluster display frames decoded by the same snapshot (2026-09-27).
        *DISPLAY_SOURCES,
        "pcm.did.01a1",
        "pcm.did.06da",
        "pcm.did.069f",
        "pcm.did.2185",
        baro.SOURCE.name,
        "rf_hub.did.31d0",
        "rf_hub.did.31d1",
        "rf_hub.did.31d2",
        "rf_hub.did.31d3",
        "ics.did.2001",
        "radar_acc.did.0845",
    }
)
ACTIVE_DRIVE_OPTIONAL_METRICS = frozenset(
    {"engine.crankshaft_torque", "engine.vvt_oil_temperature",
     "engine.oil_life_remaining", baro.DEFINITION.name, *RADAR_METRICS}
)
DERIVED_POWER_METRIC = "engine.crankshaft_power"
DERIVED_POWER_SOURCE = "derived.pcm_06da_x_ccan_0x0fc"
DERIVED_POWER_INPUT_MAX_SKEW_SECONDS = 1.5
LBFT_RPM_PER_HORSEPOWER = 5252.113122
TRANSMISSION_OIL_TEMPERATURE_METRIC = "transmission.oil_temperature"
MAX_TRANSMISSION_TEMPERATURE_DELTA_F = 18.0
TRANSMISSION_TEMPERATURE_DELTA_WINDOW_SECONDS = 1.0
MAX_RECENT_DATA_QUALITY_EVENTS = 32
USB_REMOVAL_EVENT_KINDS = frozenset(
    (
        "usb_parent_hub_removed",
        "usb_can_adapter_removed",
        "usb_can_netdev_removed",
    )
)
USB_NONREMOVAL_EVENT_KINDS = frozenset(
    (
        "usb_parent_hub_added",
        "usb_can_adapter_added",
        "usb_can_netdev_added",
        "usb_can_recovered",
    )
)
ACTIVE_DRIVE_FAILURE_REASONS = frozenset(
    {
        "adapter_unhealthy",
        "bus_asleep",
        "can_busy",
        "engine_not_running",
        "helper_failed",
        "helper_protocol_error",
        "helper_start_failed",
        "inhibited",
        "malformed_response",
        "response_rejected",
        "response_timeout",
        "restoration_failed",
        "session_required",
        "wrong_bus",
    }
)
# Helper outcomes that keep a helper off for the rest of the engine-running
# epoch even when it restored listen-only.
RELAUNCH_BLOCKING_REASONS = frozenset(
    {
        "malformed_response",
        "response_rejected",
        "response_timeout",
        "session_required",
    }
)
# Broker attributes holding each helper's relaunch-blocking reason and detail.
_BLOCKED_ATTRIBUTES = {
    "active_drive": ("_active_drive_blocked_reason", "_active_drive_blocked_detail"),
    "auxiliary_drive": ("_auxiliary_drive_blocked_reason", "_auxiliary_drive_blocked_detail"),
}


class ActiveDriveSupervisor:
    """Supervise the termination-safe active-drive owner subprocess.

    The helper must emit an event within ``event_silence_timeout_seconds`` and
    finish cleanup within ``shutdown_timeout_seconds``.  Both limits measure
    the helper, not the host: when this supervisor's own loop did not run for
    ``stall_detection_seconds`` or more (the whole Pi stalled, as on
    2026-09-28 when a 10 s stall latched a restoration inhibit mid-drive), that
    time is credited to both deadlines, up to ``stall_tolerance_seconds`` per
    silence window.  A helper that goes quiet while this loop keeps running
    gets no credit, and a longer stall still fails closed.
    """

    def __init__(
        self,
        *,
        channel: str,
        event_handler,
        expected_usb_serial: str,
        expected_dev_id: int,
        popen_factory=subprocess.Popen,
        shutdown_timeout_seconds: float = 10.0,
        event_silence_timeout_seconds: float = 10.0,
        queue_poll_seconds: float = 0.1,
        helper_module: str = ACTIVE_DRIVE_HELPER,
        drive_dtc=None,
        enable_barometric_pressure=False,
        stall_tolerance_seconds: float = 30.0,
        stall_detection_seconds: float = 1.0,
        monotonic=time.monotonic,
    ):
        self.channel = channel
        self.event_handler = event_handler
        self.popen_factory = popen_factory
        self.shutdown_timeout_seconds = shutdown_timeout_seconds
        self.event_silence_timeout_seconds = event_silence_timeout_seconds
        self.queue_poll_seconds = queue_poll_seconds
        self.stall_tolerance_seconds = stall_tolerance_seconds
        self.stall_detection_seconds = stall_detection_seconds
        self._monotonic = monotonic
        self.tolerated_stalls = 0
        self.tolerated_stall_seconds = 0.0
        self.expected_usb_serial = expected_usb_serial
        self.expected_dev_id = expected_dev_id
        self.helper_module = helper_module
        self.drive_dtc = drive_dtc
        self.enable_barometric_pressure = enable_barometric_pressure
        if (
            not isinstance(self.expected_usb_serial, str)
            or not self.expected_usb_serial
        ):
            raise ValueError("active-drive USB serial is required")
        if (
            not isinstance(self.expected_dev_id, int)
            or isinstance(self.expected_dev_id, bool)
            or self.expected_dev_id < 0
        ):
            raise ValueError("active-drive dev_id must be a non-negative integer")
        if (
            self.shutdown_timeout_seconds <= 0
            or self.event_silence_timeout_seconds <= 0
            or self.queue_poll_seconds <= 0
        ):
            raise ValueError("active-drive supervisor timeouts must be positive")
        if self.stall_tolerance_seconds < 0 or self.stall_detection_seconds <= 0:
            raise ValueError(
                "active-drive stall tolerance must not be negative and stall "
                "detection must be positive"
            )
        self._lock = threading.Lock()
        self._process = None
        self._launch = None
        self.last_grant: StartupGrant | None = None

    def _note_stall(self, stalled: float, credit: float) -> None:
        """Count a tolerated stall and leave one line in the service journal."""

        self.tolerated_stalls += 1
        self.tolerated_stall_seconds += credit
        try:
            print(
                f"{datetime.now(timezone.utc).isoformat()} "
                f"{self.helper_module.rpartition('.')[2]} supervisor on {self.channel}: "
                f"this process did not run for {stalled:.1f} s; credited {credit:.1f} s "
                "to the helper's silence and cleanup limits",
                file=sys.stderr,
                flush=True,
            )
        except Exception:
            pass

    def stop(self) -> None:
        with self._lock:
            process = self._process
            launch = self._launch
        if launch is not None:
            # Before the terminate: once cancelled, no startup grant can follow.
            launch.cancel()
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except (OSError, ProcessLookupError):
                pass

    def _terminate_bounded(self, process) -> str:
        """Best-effort child termination that never drops the process handle."""
        details = []
        try:
            running = process.poll() is None
        except Exception as exc:
            running = True
            details.append(f"poll failed: {type(exc).__name__}: {exc}")
        if running:
            try:
                process.terminate()
            except (OSError, ProcessLookupError) as exc:
                details.append(
                    f"terminate failed: {type(exc).__name__}: {exc}"
                )
        try:
            process.wait(timeout=self.shutdown_timeout_seconds)
        except subprocess.TimeoutExpired:
            details.append("graceful termination timed out; child was killed")
            try:
                process.kill()
            except (OSError, ProcessLookupError) as exc:
                details.append(f"kill failed: {type(exc).__name__}: {exc}")
            try:
                process.wait(timeout=self.shutdown_timeout_seconds)
            except Exception as exc:
                details.append(
                    f"post-kill wait failed: {type(exc).__name__}: {exc}"
                )
        except Exception as exc:
            details.append(f"wait failed: {type(exc).__name__}: {exc}")
            try:
                process.kill()
            except (OSError, ProcessLookupError):
                pass
            try:
                process.wait(timeout=self.shutdown_timeout_seconds)
            except Exception:
                pass
        return "; ".join(details)

    @staticmethod
    def _unverified_restoration(detail: str) -> dict[str, object]:
        return {
            "type": "final",
            "state": "restoration_failed",
            "reason": "restoration_failed",
            "detail": detail,
            "interface_mode": "armed_diagnostic",
            "restored": False,
        }

    def _start_helper(self, command: list[str], stop_event: threading.Event):
        """Launch the helper behind a startup grant: (grant, process, early final).

        The grant is registered under the lock before ``Popen`` so ``stop()`` can
        cancel a launch whose process does not exist yet, and a cancelled launch
        is never spawned.
        """
        if stop_event.is_set():
            return None, None, cancelled_before_grant_final(
                "cancelled before the helper was launched"
            )
        try:
            grant = StartupGrant()
            self.last_grant = grant
        except OSError as exc:
            return None, None, {
                "type": "final",
                "state": "idle",
                "interface_mode": "unknown",
                "reason": "helper_start_failed",
                "detail": f"could not create the helper startup grant pipe: {exc}",
                "restored": None,
            }
        process = None
        try:
            with self._lock:
                self._launch = grant
            if stop_event.is_set() or grant.cancelled:
                return None, None, cancelled_before_grant_final(
                    "cancelled before the helper was launched"
                )
            process = self.popen_factory(
                [*command, *grant.launch_arguments()],
                stdout=subprocess.PIPE,
                text=True,
                bufsize=1,
                cwd=HELPER_CWD,
                pass_fds=(grant.child_fd,),
                env=helper_environment(enable_barometric_pressure=(
                    self.helper_module == ACTIVE_DRIVE_HELPER and self.enable_barometric_pressure
                )),
            )
        except Exception as exc:
            return None, None, {
                "type": "final",
                "state": "idle",
                "interface_mode": "unknown",
                "reason": "helper_start_failed",
                "detail": f"could not start active-drive helper: {exc}",
                "restored": None,
            }
        finally:
            grant.release_read_end()
            if process is None:
                grant.close()
                with self._lock:
                    if self._launch is grant:
                        self._launch = None
        with self._lock:
            self._process = process
        return grant, process, None

    def run(self, stop_event: threading.Event) -> dict[str, object]:
        command = [
            *helper_command(self.helper_module),
            "--channel",
            self.channel,
            "--expected-parent-pid",
            str(os.getpid()),
            "--expected-usb-serial",
            self.expected_usb_serial,
            "--expected-dev-id",
            hex(self.expected_dev_id),
        ]
        if self.helper_module == ACTIVE_DRIVE_HELPER:
            command.extend(["--enable-oil-life", *drive_dtc_arguments(self.drive_dtc)])
        grant, process, early_final = self._start_helper(command, stop_event)
        if early_final is not None:
            return early_final

        def cancel_requested() -> bool:
            return stop_event.is_set() or grant.cancelled

        cancel_acted = False
        ready_seen = False
        if cancel_requested() and process.poll() is None:
            cancel_acted = True
            try:
                process.terminate()
            except (OSError, ProcessLookupError):
                pass
        final_event = None
        protocol_error = None
        supervisor_error = None
        return_code = None
        output_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        reader_thread = None

        def read_output() -> None:
            try:
                if process.stdout is None:
                    output_queue.put(
                        (
                            "error",
                            RuntimeError(
                                "active-drive helper stdout pipe is unavailable"
                            ),
                        )
                    )
                    return
                for line in process.stdout:
                    output_queue.put(("line", line))
            except Exception as exc:
                output_queue.put(("error", exc))
            finally:
                output_queue.put(("eof", None))

        try:
            reader_thread = threading.Thread(
                target=read_output,
                name="van-telemetry-active-drive-output",
                daemon=True,
            )
            reader_thread.start()
            last_event_at = self._monotonic()
            previous_tick = last_event_at
            stall_budget = self.stall_tolerance_seconds
            termination_started_at = None
            eof_seen = False
            while True:
                now = self._monotonic()
                # A host stall freezes this loop and the helper alike, so time in
                # which this loop did not run is neither helper silence nor slow
                # cleanup.  Both deadlines move by it, within the budget of the
                # current silence window.
                stalled = now - previous_tick - self.queue_poll_seconds
                previous_tick = now
                if stalled >= self.stall_detection_seconds and stall_budget > 0:
                    credit = min(stalled, stall_budget)
                    stall_budget -= credit
                    last_event_at += credit
                    if termination_started_at is not None:
                        termination_started_at += credit
                    self._note_stall(stalled, credit)
                if cancel_requested() and termination_started_at is None:
                    termination_started_at = now
                    try:
                        if process.poll() is None:
                            cancel_acted = True
                            process.terminate()
                    except (OSError, ProcessLookupError):
                        pass
                if (
                    termination_started_at is None
                    and now - last_event_at
                    > self.event_silence_timeout_seconds
                ):
                    protocol_error = (
                        "active-drive helper exceeded the bounded event-silence "
                        "interval"
                    )
                    termination_started_at = now
                    try:
                        if process.poll() is None:
                            process.terminate()
                    except (OSError, ProcessLookupError):
                        pass
                if (
                    termination_started_at is not None
                    and now - termination_started_at
                    > self.shutdown_timeout_seconds
                    and process.poll() is None
                ):
                    protocol_error = protocol_error or (
                        "active-drive helper did not finish bounded cleanup "
                        "after termination"
                    )
                    try:
                        process.kill()
                    except (OSError, ProcessLookupError):
                        pass
                    break
                try:
                    item_type, item = output_queue.get(
                        timeout=self.queue_poll_seconds
                    )
                except queue.Empty:
                    if eof_seen and process.poll() is not None:
                        break
                    continue
                if item_type == "error":
                    error = item
                    supervisor_error = (
                        "active-drive output reader failed: "
                        f"{type(error).__name__}: {error}"
                    )
                    if termination_started_at is None:
                        termination_started_at = self._monotonic()
                        try:
                            if process.poll() is None:
                                process.terminate()
                        except (OSError, ProcessLookupError):
                            pass
                    continue
                if item_type == "eof":
                    eof_seen = True
                    if process.poll() is not None:
                        break
                    if termination_started_at is None:
                        termination_started_at = self._monotonic()
                        if cancel_requested():
                            # Our own cancel raced the loop-top check: the
                            # close is the cancelled child, not a protocol fault.
                            cancel_acted = True
                            try:
                                process.terminate()
                            except (OSError, ProcessLookupError):
                                pass
                        elif final_event is None:
                            protocol_error = (
                                "active-drive helper closed stdout without a "
                                "final restoration event"
                            )
                            try:
                                process.terminate()
                            except (OSError, ProcessLookupError):
                                pass
                    continue
                line = item
                if not isinstance(line, str):
                    protocol_error = (
                        "active-drive helper emitted non-text output"
                    )
                elif protocol_error is None and supervisor_error is None:
                    last_event_at = self._monotonic()
                    stall_budget = self.stall_tolerance_seconds
                    if len(line.encode("utf-8", errors="replace")) > MAX_ACTIVE_EVENT_BYTES:
                        protocol_error = "active-drive helper event exceeded size limit"
                    else:
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            protocol_error = (
                                "active-drive helper emitted invalid JSON"
                            )
                        else:
                            if not isinstance(event, dict):
                                protocol_error = (
                                    "active-drive helper event is not an object"
                                )
                            elif event.get("type") == READY_EVENT_TYPE:
                                protocol_error = (
                                    "active-drive helper repeated its ready event"
                                    if ready_seen or final_event is not None
                                    or grant.grant_attempted
                                    else ready_event_problem(event, process.pid)
                                )
                                if protocol_error is None:
                                    ready_seen = True
                                    grant_helper_ready(self.drive_dtc, grant, event, cancel_requested)
                            elif (
                                not grant.grant_attempted
                                and pregrant_event_problem(event)
                            ):
                                protocol_error = pregrant_event_problem(event)
                            elif event.get("type") == "final":
                                if final_event is not None:
                                    protocol_error = (
                                        "active-drive helper emitted more than one "
                                        "final restoration event"
                                    )
                                else:
                                    # The broker applies this returned event once,
                                    # after supervision has completed. Streaming it
                                    # here would duplicate status/cache/inhibit side
                                    # effects in _run_active_drive_if_ready().
                                    final_event = event
                            else:
                                try:
                                    self.event_handler(event)
                                except Exception as exc:
                                    protocol_error = (
                                        "active-drive event rejected: "
                                        f"{type(exc).__name__}: {exc}"
                                    )
                if (
                    (protocol_error or supervisor_error)
                    and termination_started_at is None
                ):
                    termination_started_at = self._monotonic()
                    try:
                        if process.poll() is None:
                            process.terminate()
                    except (OSError, ProcessLookupError):
                        pass
            try:
                return_code = process.wait(
                    timeout=self.shutdown_timeout_seconds
                )
            except Exception as exc:
                if not isinstance(exc, subprocess.TimeoutExpired):
                    supervisor_error = (
                        "active-drive helper wait failed: "
                        f"{type(exc).__name__}: {exc}"
                    )
                else:
                    protocol_error = protocol_error or (
                        "active-drive helper remained alive after bounded "
                        "supervision shutdown"
                    )
                cleanup_detail = self._terminate_bounded(process)
                if cleanup_detail:
                    existing = supervisor_error or protocol_error or ""
                    if supervisor_error:
                        supervisor_error = f"{existing}; {cleanup_detail}"
                    else:
                        protocol_error = f"{existing}; {cleanup_detail}"
        except Exception as exc:
            supervisor_error = (
                "active-drive supervision failed: "
                f"{type(exc).__name__}: {exc}"
            )
            cleanup_detail = self._terminate_bounded(process)
            if cleanup_detail:
                supervisor_error = f"{supervisor_error}; {cleanup_detail}"
        finally:
            if reader_thread is not None:
                reader_thread.join(timeout=self.queue_poll_seconds)
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except Exception:
                    pass
            try:
                process_exited = process.poll() is not None
            except Exception:
                process_exited = False
            grant.close()
            with self._lock:
                if self._launch is grant:
                    self._launch = None
                if self._process is process and process_exited:
                    self._process = None
        if supervisor_error:
            return self._unverified_restoration(
                f"{supervisor_error}; the parent could not verify the "
                "helper's final listen-only restoration"
            )
        if protocol_error:
            return self._unverified_restoration(
                f"{protocol_error}; the parent could not verify the "
                "helper's final listen-only restoration"
            )
        if final_event is not None:
            return final_event
        # stop() cancels the grant before it terminates, so grant.cancelled also
        # covers a child that stop() itself ended before this loop noticed.
        if (
            (cancel_acted or grant.cancelled)
            and not grant.grant_attempted
            and return_code is not None
        ):
            return cancelled_before_grant_final(
                "cancelled before CAN startup grant; the helper was terminated "
                f"and reaped (status {return_code})"
            )
        return self._unverified_restoration(
            (
                "active-drive helper exited without a final restoration event "
                f"(status {return_code}); listen-only restoration is unverified"
            )
        )


class AuxiliaryDriveSupervisor(ActiveDriveSupervisor):
    """Supervise the fixed B-CAN auxiliary helper with the same pipe contract."""

    def __init__(self, **kwargs):
        super().__init__(
            helper_module=BCAN_AUXILIARY_HELPER,
            **kwargs,
        )


@dataclass
class _Inflight:
    event: threading.Event = field(default_factory=threading.Event)
    result: AcquisitionResult | None = None


class TelemetryBroker:
    """Thread-safe cache and serialized acquisition scheduler.

    All public GET-style methods are cache-only. Only :meth:`acquire` can invoke
    a telemetry source, and its metric/mode inputs are allowlisted.
    """

    def __init__(
        self,
        *,
        acquirer=None,
        definitions: dict[str, MetricDefinition] | None = None,
        monotonic=time.monotonic,
        collector_interval_seconds: float = 1.0,
        acquisition_wait_seconds: float = 20.0,
        passive_powertrain_reader=None,
        display_receiver=None,
        active_drive_supervisor=None,
        active_drive_enabled: bool = False,
        auxiliary_drive_supervisor=None,
        auxiliary_drive_enabled: bool = False,
        interface_reconciler=None,
        insights=None,
        history_interval_seconds: float = 5.0,
        usb_can_monitor=None,
        engine_off_voltage_capture=None,
        maintenance_store=None,
        dtc_ignore_store=None,
        radar_history=None,
        last_readings=None,
        drive_dtc=None,
        fuel_floor_store=None,
        usb_drop_recovery=None,
        scan_tool_pause=None,
    ):
        if acquirer is None:
            raise ValueError(
                "telemetry broker requires an explicit serial-role-aware acquirer"
            )
        self.acquirer = acquirer
        self.maintenance = maintenance_store or MaintenanceStore()
        self.dtc_ignores = dtc_ignore_store or DtcIgnoreStore()
        self.fuel_floor = fuel_floor_store or FuelFloorStore()
        self.definitions = definitions or METRICS
        self.last_readings = last_readings or LastReadings(self.definitions)
        self.monotonic = monotonic
        self.collector_interval_seconds = collector_interval_seconds
        self.acquisition_wait_seconds = acquisition_wait_seconds
        if history_interval_seconds <= 0:
            raise ValueError("history interval must be positive")
        self.passive_powertrain_reader = passive_powertrain_reader
        self.display_receiver = display_receiver
        self.usb_drop_recovery = usb_drop_recovery
        self.scan_tool_pause = scan_tool_pause
        self._auxiliary_thread: threading.Thread | None = None
        self._recovery_armed: set[str] = set()
        self._recent_recovery_errors: deque[str] = deque(maxlen=32)
        self._configure_drive_helpers(
            active_drive_supervisor, active_drive_enabled,
            auxiliary_drive_supervisor, auxiliary_drive_enabled, drive_dtc=drive_dtc,
        )
        self.interface_reconciler = interface_reconciler
        self.insights = insights
        from projects.vehicle_data.event_history import EventReader
        event_database = getattr(getattr(insights, "historian", None), "database", None)
        self.event_reader = EventReader(event_database, self._event_related_context) if isinstance(event_database, str) and event_database != ":memory:" else None
        self.history_interval_seconds = history_interval_seconds
        self.usb_can_monitor = usb_can_monitor
        self.engine_off_voltage_capture = engine_off_voltage_capture

        self._lock = threading.RLock()
        self._radar_history = radar_history or AlignmentHistory()
        self.radar_service = RadarServiceControl(
            history=self._radar_history,
            helpers_held=lambda: self._helper_hold.active,
        )
        # Prevent the passive collector from racing a client-triggered active
        # request before the cross-process observer/exclusive lock is reached.
        self._source_lock = threading.Lock()
        self._cache: dict[str, AcquisitionResult] = {}
        self._last_error: dict[str, AcquisitionResult] = {}
        self._last_attempt: dict[tuple[str, str], float] = {}
        self._inflight: dict[tuple[str, str], _Inflight] = {}
        self._interface_probe_state = "awaiting_first_probe"
        self._interface_probe_started = self.monotonic()
        self._receive_watch = ReceiveSilenceWatch()
        self._can_availability = CanAvailability(self._interface_probe_started)
        self._receive_silent_roles: tuple[str, ...] = ()
        self._interface_status: dict[str, object] = {
            "channel": getattr(self.acquirer, "channel", "c-can-unresolved"),
            "adapter_present": None,
            "up": None,
            "bitrate": None,
            "fd_enabled": None,
            "one_shot": None,
            "listen_only": None,
            "controller_state": None,
            "topology": {
                "bus": "unknown",
                "usable": False,
                "reason": "collector has not sampled interface state",
            },
            "active_inhibits": [],
        }
        self._collector_state = "stopped"
        self._collector_failure_detail: str | None = None
        self._collector_cycles = 0
        self._collector_last_cycle_at: str | None = None
        self._collector_thread: threading.Thread | None = None
        self._collector_stop = threading.Event()
        self._history_thread: threading.Thread | None = None
        self._history_stop = threading.Event()
        self._insights_closed = False
        self._history_sequence = 0
        self._supplemental_last_refresh_monotonic: float | None = None
        self._supplemental_cache: dict[str, dict[str, object]] = {
            "history": self._initial_supplemental_payload("history"),
            "health": self._initial_supplemental_payload("health"),
            "dtcs": self._initial_supplemental_payload("dtcs"),
        }
        # Memory-only product of history_recent.query, refreshed with the supplemental cache but
        # kept out of its status so a failure here never marks history/health/dtcs degraded.
        self._history_recent_cache: dict[str, object] | None = None
        self._history_series = history_series.SeriesService(metrics=self._history_series_metrics)
        self._supplemental_cache_status: dict[str, object] = {
            "enabled": insights is not None,
            "state": "starting" if insights is not None else "disabled",
            "refresh_interval_seconds": SUPPLEMENTAL_REFRESH_INTERVAL_SECONDS,
            "last_refreshed_at": None,
            "last_refresh_duration_ms": None,
            "last_error": None,
        }
        self._history_recorder: dict[str, object] = {
            "enabled": insights is not None,
            "state": "stopped" if insights is not None else "disabled",
            "interval_seconds": history_interval_seconds,
            "snapshots_stored": 0,
            "last_stored_at": None,
            "last_error": None,
        }
        self._interface_reconcile: dict[str, object] = {
            "enabled": interface_reconciler is not None,
            "ready": None,
            "detail": "waiting for serial-aware passive interface reconciliation",
        }
        self._passive_engine_evidence = "unknown"
        self._passive_stop_evidence_streak = 0
        self._passive_unknown_evidence_streak = 0
        self._engine_epoch_running = False
        self._active_drive_blocked_reason: str | None = None
        self._active_drive_blocked_detail: str | None = None
        self._active_drive_restoration_latched = False
        self._auxiliary_drive_blocked_reason: str | None = None
        self._auxiliary_drive_blocked_detail: str | None = None
        self._auxiliary_drive_restoration_latched = False
        self._helper_hold = HelperHoldControl(lambda: self.monotonic())
        # Startup armed-adapter check (armed_at_startup.py): vehicle roles not yet
        # conclusively observed, and faults found but not yet recorded on disk.
        self._startup_unassessed: set[str] = (
            set(CAN_BUS_ROLES) if interface_reconciler is not None else set()
        )
        self._armed_at_startup_faults: dict[str, ArmedRole] = {}
        self._armed_at_startup_logged: set[str] = set()
        self._wake_authorization_deadline: float | None = None
        self._wake_authorization_owner: int | None = None
        self._active_drive: dict[str, object] = {
            "enabled": self.active_drive_enabled,
            "state": "idle" if self.active_drive_enabled else "disabled",
            "reason": (
                "engine_not_running"
                if self.active_drive_enabled
                else "disabled_by_configuration"
            ),
            "detail": (
                "waiting for qualified passive engine-running evidence"
                if self.active_drive_enabled
                else "coordinated active-drive collection is disabled"
            ),
            "interface_mode": "listen_only",
            "helper_pid": None,
            "last_event_at": None,
            "restoration_failed": False,
        }
        self._auxiliary_drive: dict[str, object] = {
            "enabled": self.auxiliary_drive_enabled,
            "state": "idle" if self.auxiliary_drive_enabled else "disabled",
            "reason": (
                "engine_not_running"
                if self.auxiliary_drive_enabled
                else "disabled_by_configuration"
            ),
            "detail": (
                "waiting for the qualified broker engine-running epoch"
                if self.auxiliary_drive_enabled
                else "B-CAN auxiliary collection is disabled"
            ),
            "interface_mode": "listen_only",
            "helper_pid": None,
            "last_event_at": None,
            "restoration_failed": False,
            "metric": AUXILIARY_ODOMETER_METRIC,
            "quality": "candidate",
        }
        self._started_at = datetime.now(timezone.utc).isoformat()
        self._data_quality_sequence = 0
        self._active_data_quality: dict[str, dict[str, object]] = {}
        self._recent_data_quality: list[dict[str, object]] = []
        self._vehicle_state_observed_monotonic: float | None = None
        self._vehicle_state: dict[str, object] = initial_vehicle_state()
        self._bind_usb_drop_recovery()

    def _configure_drive_helpers(
        self, active_drive_supervisor, active_drive_enabled,
        auxiliary_drive_supervisor, auxiliary_drive_enabled, *, drive_dtc=None,
    ) -> None:
        """Keep each helper's enablement conditional on its actual supervisor."""
        self.drive_dtc = drive_dtc or DriveDtcControl()
        self.active_drive_supervisor = active_drive_supervisor
        self.active_drive_enabled = bool(
            active_drive_enabled and active_drive_supervisor is not None
        )
        self.auxiliary_drive_supervisor = auxiliary_drive_supervisor
        self.auxiliary_drive_enabled = bool(
            auxiliary_drive_enabled and auxiliary_drive_supervisor is not None
        )

    def list_metrics(self) -> dict[str, object]:
        return {
            "metrics": [
                self.definitions[name].public_dict()
                for name in sorted(self.definitions)
            ]
        }

    def snapshot_response(self) -> dict[str, object]:
        """Return one cache-only dashboard snapshot.

        Keeping status, the public metric catalog, and every cached metric in a
        single response lets the web tier remain registry-driven as the
        allowlist grows. This method never invokes an acquisition source.
        """
        return {
            "status": self.status_response(),
            "catalog": self.list_metrics()["metrics"],
            "metrics": {
                name: self.metric_response(name)
                for name in sorted(self.definitions)
            },
        }

    def history_response(self) -> dict[str, object]:
        """Return bounded SQLite-derived history without touching CAN."""
        if self.insights is None:
            return {
                "available": False,
                "reason": "history_disabled",
                "detail": "telemetry history is disabled by broker configuration",
            }
        try:
            from projects.vehicle_data.cruise_harvest import attach_summaries
            from projects.vehicle_data.fuel_economy import attach_fuel_economy
            history = attach_summaries(self.insights.history_response())
            return attach_fuel_economy(history, self.insights.historian)
        except Exception as exc:
            return {
                "available": False,
                "reason": "history_unavailable",
                "detail": f"history query failed: {type(exc).__name__}: {exc}",
            }

    def maintenance_response(self) -> dict[str, object]:
        result = self.maintenance.snapshot()
        result["odometer"] = self.metric_response("vehicle.odometer")
        result["oil_life"] = {
            # Source availability, not a live reading. The dashboard consumes
            # the separately timestamped metric/last_recorded observation.
            "available": "engine.oil_life_remaining" in self.definitions,
            "metric": "engine.oil_life_remaining",
            "detail": "PCM oil-life maintenance estimate; sampled once per minute while running. Dated last readings are not live. Recording an oil change does not reset the PCM.",
        }
        return result

    def record_oil_change(self, payload):
        return self.maintenance.add_oil_change(payload)

    def dtc_ignores_response(self) -> dict[str, object]:
        return self.dtc_ignores.snapshot()

    def dtc_ignores_request(self, payload):
        return self.dtc_ignores.request(payload)

    def fuel_floor_response(self) -> dict[str, object]:
        return self.fuel_floor.response()

    def fuel_floor_request(self, payload):
        return self.fuel_floor.request(payload, self.monotonic())

    def observe_fuel_tank_reading(self, level: int, observed_monotonic: float | None = None) -> None:
        """A fresh van tank reading, 0 included, from the B-CAN companion receiver.

        Called on the receive thread: it only queues the reading (receipt time when given).
        """
        self.fuel_floor.enqueue_van_level(
            level, self.monotonic() if observed_monotonic is None else observed_monotonic)

    def _note_fuel_rate(self, result: AcquisitionResult, rpm: object = None) -> None:
        """Queue a just-stored fuel-rate sample, paired with an engine speed, for the gauge.

        ``rpm`` is the engine speed of the sample's own snapshot when the caller has it; otherwise
        the cached one counts only while fresh. Called once per newly stored sample (never for a
        cache re-read); the gauge also ignores a repeated timestamp.
        """
        if result.metric != FUEL_RATE_METRIC or result.observed_monotonic is None:
            return
        now = self.monotonic()
        if rpm is None:
            with self._lock:
                cached = self._cache.get("engine.rpm")
            rpm_definition = self.definitions.get("engine.rpm")
            if (cached is not None and cached.available and rpm_definition is not None
                    and cached.observed_monotonic is not None
                    and now - cached.observed_monotonic <= rpm_definition.stale_after_seconds):
                rpm = cached.value
        self.fuel_floor.enqueue_fuel_rate(result.value, result.observed_monotonic, rpm, now)

    def health_response(self) -> dict[str, object]:
        """Return explainable, history-relative advisory assessments only."""
        if self.insights is None:
            return {
                "available": False,
                "reason": "early_warning_disabled",
                "detail": "early-warning evaluation is disabled by broker configuration",
            }
        try:
            return self.insights.health_response()
        except Exception as exc:
            return {
                "available": False,
                "reason": "early_warning_unavailable",
                "detail": (
                    "early-warning evaluation failed: "
                    f"{type(exc).__name__}: {exc}"
                ),
            }

    def dtc_response(self) -> dict[str, object]:
        """Return the saved DTC cache; this method cannot initiate a scan."""
        if self.insights is None:
            return {
                "available": False,
                "reason": "dtc_cache_disabled",
                "detail": "saved DTC cache access is disabled by broker configuration",
            }
        try:
            return self.insights.dtc_response()
        except Exception as exc:
            return {
                "available": False,
                "reason": "dtc_cache_unavailable",
                "detail": f"saved DTC cache read failed: {type(exc).__name__}: {exc}",
            }

    def _initial_supplemental_payload(self, kind: str) -> dict[str, object]:
        if self.insights is not None:
            return {
                "available": False,
                "reason": f"{kind}_cache_starting",
                "detail": (
                    "the background supplemental cache has not completed "
                    "its first refresh"
                ),
            }
        reasons = {
            "history": "history_disabled",
            "health": "early_warning_disabled",
            "dtcs": "dtc_cache_disabled",
        }
        details = {
            "history": "telemetry history is disabled by broker configuration",
            "health": "early-warning evaluation is disabled by broker configuration",
            "dtcs": "saved DTC cache access is disabled by broker configuration",
        }
        return {
            "available": False,
            "reason": reasons[kind],
            "detail": details[kind],
        }

    def _cached_supplemental_response(self, kind: str) -> dict[str, object]:
        """Return one memory-only product; never query SQLite or the DTC file."""

        with self._lock:
            payload = json.loads(json.dumps(self._supplemental_cache[kind]))
            cache_status = json.loads(
                json.dumps(self._supplemental_cache_status)
            )
        payload["broker_cache"] = cache_status
        return payload

    def cached_history_response(self) -> dict[str, object]:
        return self._cached_supplemental_response("history")

    def cached_history_recent_response(self) -> dict[str, object]:
        """The Drive sparklines' last 15 minutes, from memory (``history_recent.py``)."""

        with self._lock:
            cached = self._history_recent_cache
        if cached is None and self.insights is None:
            return {
                "available": False,
                "reason": "history_disabled",
                "detail": "telemetry history is disabled by broker configuration",
            }
        return history_recent.fresh_response(cached)

    def _history_series_metrics(self) -> tuple[str, ...]:
        trends = () if self.insights is None else self.insights.history_metrics
        return history_series.accepted_metrics(trends)

    def history_series_response(self, query_string: str):
        """``(status, payload)`` from memory for ``GET /v1/history/series`` (``history_series.py``)."""

        return self._history_series.respond(self.insights is not None, query_string)

    def _event_related_context(self):
        health = self.cached_health_response()
        return {"dtcs":self.cached_dtc_response(), "maintenance":self.maintenance.snapshot(),
                "health":{k:health.get(k) for k in ("evaluation_hook","notification_delivery","supplemental_cache")}}

    def event_request(self, method, path, payload=None):
        if self.event_reader is None:
            return 503, {"available": False, "detail": "Persistent event history is not configured"}
        return self.event_reader.request(method, path, payload)

    def cached_health_response(self) -> dict[str, object]:
        return self._cached_supplemental_response("health")

    def cached_dtc_response(self) -> dict[str, object]:
        return self._cached_supplemental_response("dtcs")

    def _refresh_supplemental_cache(self) -> None:
        """Refresh expensive products off the serialized Unix request path."""

        if self.insights is None:
            return
        started = self.monotonic()
        refreshed_at = datetime.now(timezone.utc).isoformat()
        loaders = {
            "history": self.history_response,
            "health": self.health_response,
            "dtcs": self.dtc_response,
        }
        refreshed: dict[str, dict[str, object]] = {}
        errors: dict[str, str] = {}
        for kind, loader in loaders.items():
            try:
                payload = loader()
                if not isinstance(payload, dict):
                    raise TypeError("supplemental response was not an object")
                refreshed[kind] = json.loads(json.dumps(payload))
            except Exception as exc:
                errors[kind] = f"{type(exc).__name__}: {exc}"
        try:
            recent = json.loads(json.dumps(history_recent.query(self.insights.historian)))
        except Exception:
            recent = None  # the previous product ages out through fresh_response
        try:
            self._history_series.refresh(self.insights.historian)  # records its own failures per key
        except Exception:
            pass
        duration_ms = max(0.0, self.monotonic() - started) * 1000.0
        with self._lock:
            if recent is not None:
                self._history_recent_cache = recent
            self._supplemental_cache.update(refreshed)
            self._supplemental_last_refresh_monotonic = self.monotonic()
            self._supplemental_cache_status.update(
                {
                    "state": "ready" if not errors else "degraded",
                    "last_refreshed_at": refreshed_at,
                    "last_refresh_duration_ms": round(duration_ms, 3),
                    "last_error": errors or None,
                }
            )

    def _serialize(
        self, result: AcquisitionResult, definition: MetricDefinition
    ) -> dict[str, object]:
        return result.as_dict(
            now_monotonic=self.monotonic(),
            stale_after_seconds=definition.stale_after_seconds,
        )

    def metric_response(self, metric: str) -> dict[str, object]:
        definition = self.definitions.get(metric)
        if definition is None:
            return {
                "metric": metric,
                "available": False,
                "reason": "unknown_metric",
                "detail": "metric is not in the public allowlist",
            }
        with self._lock:
            current = self._cache.get(metric)
            last_error = self._last_error.get(metric)
        if current is not None:
            payload = self._serialize(current, definition)
            if last_error is not None:
                payload["last_acquisition_error"] = {
                    "reason": last_error.reason,
                    "detail": last_error.detail,
                }
            return payload
        if last_error is not None:
            payload = self._serialize(last_error, definition)
        else:
            payload = {
                "metric": metric,
                "available": False,
                "unit": definition.unit,
                "reason": "stale",
                "detail": "no observation has been cached",
            }
        retained = self.last_readings.get(metric)
        if retained is not None:
            payload["last_recorded"] = retained
        return payload

    @staticmethod
    def _value_error(
        definition: MetricDefinition, value: object
    ) -> str | None:
        value_type = definition.value_type
        if value_type == "boolean":
            valid = type(value) is bool
        elif value_type == "integer":
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif value_type == "number":
            valid = (
                isinstance(value, int)
                and not isinstance(value, bool)
            ) or (
                isinstance(value, float)
                and math.isfinite(value)
            )
        elif value_type == "string":
            valid = isinstance(value, str)
        else:
            return f"registry has unsupported value_type {value_type!r}"
        if not valid:
            return f"value must have registry type {value_type}"
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if definition.minimum is not None and value < definition.minimum:
                return f"value is below minimum {definition.minimum}"
            if definition.maximum is not None and value > definition.maximum:
                return f"value is above maximum {definition.maximum}"
        return None

    @staticmethod
    def _source_for(definition: MetricDefinition, source_name: object):
        return next(
            (
                source
                for source in definition.sources
                if source.name == source_name
            ),
            None,
        )

    def _plausibility_error(
        self,
        metric: str,
        result: AcquisitionResult,
    ) -> str | None:
        """Reject physically impossible time derivatives before cache/history."""

        if metric != TRANSMISSION_OIL_TEMPERATURE_METRIC:
            return None
        if (
            result.source != "ccan.broadcast.0x1f7"
            or result.unit != "°F"
            or result.quality != "observed_alfa_scale"
            or result.observed_monotonic is None
            or not isinstance(result.value, (int, float))
            or isinstance(result.value, bool)
        ):
            return None
        with self._lock:
            previous = self._cache.get(metric)
        if (
            previous is None
            or not previous.available
            or previous.source != result.source
            or previous.unit != result.unit
            or previous.quality != result.quality
            or previous.observed_monotonic is None
            or not isinstance(previous.value, (int, float))
            or isinstance(previous.value, bool)
        ):
            return None
        elapsed = result.observed_monotonic - previous.observed_monotonic
        delta_f = abs(float(result.value) - float(previous.value))
        if elapsed < 0:
            return (
                "transmission-oil temperature arrived with an older "
                "monotonic observation timestamp"
            )
        if elapsed == 0:
            return (
                "transmission-oil temperature changed without a newer "
                "monotonic observation timestamp"
                if delta_f > 0
                else None
            )
        # OEM P0711 plausibility evidence is a delta criterion, not a general
        # rate limit: more than 10 °C within *less than* one second.  A large
        # legitimate warm-up/cool-down delta over a longer sampling gap is not
        # rejected here.
        if elapsed >= TRANSMISSION_TEMPERATURE_DELTA_WINDOW_SECONDS:
            return None
        if delta_f <= MAX_TRANSMISSION_TEMPERATURE_DELTA_F:
            return None
        delta_c = delta_f * 5.0 / 9.0
        return (
            f"transmission-oil temperature changed {delta_f:.3f} °F "
            f"({delta_c:.3f} °C) in {elapsed:.3f}s, exceeding the OEM-context "
            "10 °C delta within less than one second"
        )

    @staticmethod
    def _data_quality_key(metric: str, source: str, reason: str) -> str:
        return f"{metric}|{source}|{reason}"

    def _record_data_quality_rejection(
        self,
        *,
        metric: str,
        source: str,
        reason: str,
        detail: str,
        interface_mode: str,
        rejection_count: int = 1,
        evidence: dict[str, float] | None = None,
    ) -> None:
        """Latch and deduplicate acquisition-quality evidence in memory.

        The last good metric stays cached.  This path never changes interface
        state, creates an inhibit, or feeds the advisory notification outbox.
        """

        definition = self.definitions.get(metric)
        if definition is None:
            raise ValueError("data-quality event metric is not registered")
        source_definition = self._source_for(definition, source)
        if source_definition is None:
            raise ValueError("data-quality event source is not registered")
        if reason != "implausible_transition":
            raise ValueError("data-quality event reason is not allowlisted")
        if not isinstance(detail, str) or not detail or len(detail) > 4000:
            raise ValueError("data-quality event detail must be bounded text")
        if (
            not isinstance(rejection_count, int)
            or isinstance(rejection_count, bool)
            or not 1 <= rejection_count <= 10000
        ):
            raise ValueError("data-quality rejection count is out of bounds")
        if interface_mode not in ("listen_only", "armed_diagnostic"):
            raise ValueError("data-quality event interface mode is invalid")

        now = datetime.now(timezone.utc).isoformat()
        key = self._data_quality_key(metric, source, reason)
        with self._lock:
            incident = self._active_data_quality.get(key)
            if incident is None:
                self._data_quality_sequence += 1
                incident = {
                    "incident_id": (
                        f"{self._started_at}:{self._data_quality_sequence}"
                    ),
                    "producer_instance": self._started_at,
                    "metric": metric,
                    "source": source,
                    "bus": source_definition.bus,
                    "quality": source_definition.quality,
                    "reason": reason,
                    "status": "active",
                    "first_seen_at": now,
                    "last_seen_at": now,
                    "resolved_at": None,
                    "resolution_reason": None,
                    "rejection_count": rejection_count,
                    "detail": detail,
                    "interface_mode": interface_mode,
                    "evidence": dict(evidence or {}),
                    "notification_eligible": False,
                }
                self._active_data_quality[key] = incident
                self._recent_data_quality.append(incident)
                del self._recent_data_quality[:-MAX_RECENT_DATA_QUALITY_EVENTS]
            else:
                incident["last_seen_at"] = now
                incident["rejection_count"] = int(
                    incident.get("rejection_count", 0)
                ) + rejection_count
                incident["detail"] = detail
                incident["interface_mode"] = interface_mode
                incident["evidence"] = dict(evidence or {})
            self._last_error[metric] = failure(
                metric=metric,
                unit=definition.unit,
                reason=reason,
                detail=detail,
                bus=source_definition.bus,
                acquisition=source_definition.acquisition_class,
                interface_mode=interface_mode,
            )

    def _resolve_data_quality(self, metric: str, source: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            keys = [
                key
                for key, incident in self._active_data_quality.items()
                if incident.get("metric") == metric
                and incident.get("source") == source
            ]
            for key in keys:
                incident = self._active_data_quality.pop(key)
                incident["status"] = "resolved"
                incident["resolved_at"] = now
                incident["resolution_reason"] = "authoritative_good_sample"
            last_error = self._last_error.get(metric)
            if (
                keys
                and last_error is not None
                and last_error.reason == "implausible_transition"
            ):
                self._last_error.pop(metric, None)

    def _handle_data_quality_event(self, event: dict[str, object]) -> None:
        if event.get("interface_mode") != "armed_diagnostic":
            raise ValueError(
                "active data-quality event must report armed_diagnostic mode"
            )
        if event.get("metric") != TRANSMISSION_OIL_TEMPERATURE_METRIC:
            raise ValueError("active data-quality metric is not allowlisted")
        if event.get("source") != "ccan.broadcast.0x1f7":
            raise ValueError("active data-quality source is not allowlisted")
        if event.get("bus") != "c-can":
            raise ValueError("active data-quality bus is not allowlisted")
        if event.get("quality") != "observed_alfa_scale":
            raise ValueError("active data-quality evidence tier is invalid")
        reason = event.get("reason")
        detail = event.get("detail")
        rejection_count = event.get("rejection_count")
        if reason != "implausible_transition":
            raise ValueError("active data-quality reason is not allowlisted")
        if not isinstance(detail, str) or not detail:
            raise ValueError("active data-quality detail must be nonempty text")
        if (
            not isinstance(rejection_count, int)
            or isinstance(rejection_count, bool)
        ):
            raise ValueError("active data-quality rejection count must be an integer")
        numbers: dict[str, float] = {}
        for field_name in (
            "previous_value_c",
            "rejected_value_c",
            "delta_c",
            "elapsed_seconds",
        ):
            value = event.get(field_name)
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
            ):
                raise ValueError(
                    f"active data-quality {field_name} must be finite"
                )
            numbers[field_name] = float(value)
        if numbers["delta_c"] <= 10.0:
            raise ValueError(
                "active temperature rejection must exceed the 10 C criterion"
            )
        if not 0.0 < numbers["elapsed_seconds"] < 1.0:
            raise ValueError(
                "active temperature rejection must occur within less than one second"
            )
        calculated_delta = abs(
            numbers["rejected_value_c"] - numbers["previous_value_c"]
        )
        if not math.isclose(
            calculated_delta,
            numbers["delta_c"],
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("active temperature rejection delta is inconsistent")
        self._record_data_quality_rejection(
            metric=TRANSMISSION_OIL_TEMPERATURE_METRIC,
            source="ccan.broadcast.0x1f7",
            reason=reason,
            detail=detail,
            interface_mode="armed_diagnostic",
            rejection_count=rejection_count,
            evidence=numbers,
        )

    def _validate_acquirer_result(
        self,
        metric: str,
        definition: MetricDefinition,
        result: AcquisitionResult,
    ) -> AcquisitionResult:
        """Reject a misrouted source result before it can enter another cache."""
        if not result.available:
            if result.metric == metric and result.unit == definition.unit:
                return result
            return failure(
                metric=metric,
                unit=definition.unit,
                reason="invalid_source_result",
                detail="acquirer returned failure metadata for another metric",
            )
        source = self._source_for(definition, result.source)
        mismatches = []
        if result.metric != metric:
            mismatches.append("metric")
        if source is None:
            mismatches.append("source")
        if result.unit != definition.unit:
            mismatches.append("unit")
        if source is not None and result.bus != source.bus:
            mismatches.append("bus")
        if source is not None and result.quality != source.quality:
            mismatches.append("quality")
        value_error = self._value_error(definition, result.value)
        if value_error is not None:
            mismatches.append("value")
        if mismatches:
            return failure(
                metric=metric,
                unit=definition.unit,
                reason="invalid_source_result",
                detail=(
                    "acquirer result failed allowlist validation: "
                    + ", ".join(mismatches)
                ),
            )
        return result

    def publish_observation(
        self,
        metric: str,
        *,
        value: ScalarValue,
        unit: str,
        source: str,
        bus: str,
        quality: str,
        note_fuel_rate: bool = True,
    ) -> AcquisitionResult:
        """Accept one exact allowlisted observation over the local Unix API.

        Publisher timestamps are intentionally not accepted. The broker stamps
        both wall-clock and monotonic receipt time so cache age cannot be
        forged or accidentally inherited from a logger's clock domain.
        """
        received_monotonic = self.monotonic()
        definition = self.definitions.get(metric)
        if definition is None:
            return failure(
                metric=metric,
                unit="",
                reason="unknown_metric",
                detail="metric is not in the public allowlist",
            )
        source_definition = self._source_for(definition, source)
        if source_definition is None:
            return failure(
                metric=metric,
                unit=definition.unit,
                reason="invalid_observation",
                detail="source is not allowlisted for this metric",
            )
        if not source_definition.publisher_allowed:
            return failure(
                metric=metric,
                unit=definition.unit,
                reason="source_not_publishable",
                detail="source may only be populated by its in-process acquirer",
            )
        mismatches = []
        if unit != definition.unit:
            mismatches.append("unit")
        if bus != source_definition.bus:
            mismatches.append("bus")
        if quality != source_definition.quality:
            mismatches.append("quality")
        value_error = self._value_error(definition, value)
        if value_error is not None:
            mismatches.append(value_error)
        elif (
            source_definition.publisher_values is not None
            and value not in source_definition.publisher_values
        ):
            mismatches.append(
                "value is not permitted for publication by this source"
            )
        if mismatches:
            return failure(
                metric=metric,
                unit=definition.unit,
                reason="invalid_observation",
                detail="observation failed allowlist validation: "
                + ", ".join(mismatches),
            )
        result = success(
            metric=metric,
            unit=definition.unit,
            value=value,
            source=source_definition.name,
            bus=source_definition.bus,
            acquisition=source_definition.acquisition_class,
            quality=source_definition.quality,
            observed_monotonic=received_monotonic,
            detail="received from an allowlisted local observation publisher",
        )
        with self._lock:
            plausibility_error = self._plausibility_error(metric, result)
            if plausibility_error is not None:
                rejected = failure(
                    metric=metric,
                    unit=definition.unit,
                    reason="implausible_transition",
                    detail=plausibility_error,
                    bus=source_definition.bus,
                    acquisition=source_definition.acquisition_class,
                    interface_mode=result.interface_mode,
                )
                self._record_data_quality_rejection(
                    metric=metric,
                    source=source_definition.name,
                    reason="implausible_transition",
                    detail=plausibility_error,
                    interface_mode=result.interface_mode or "listen_only",
                )
            else:
                self._cache[metric] = result
                self.last_readings.observe(result)
                # Publisher success does not prove that a prior in-process CAN
                # acquisition failure (for example can_busy or restoration_failed)
                # has recovered. Keep that diagnostic until the acquirer itself
                # completes successfully.
                if (
                    self._last_error.get(metric) is not None
                    and self._last_error[metric].reason
                    == "implausible_transition"
                ):
                    # This rejection is produced by this same publisher admission
                    # path, so a later plausible sample does prove its recovery.
                    self._last_error.pop(metric, None)
                if metric == TRANSMISSION_OIL_TEMPERATURE_METRIC:
                    self._resolve_data_quality(metric, source_definition.name)
        if plausibility_error is not None:
            return rejected
        self._update_vehicle_state(result)
        if note_fuel_rate:
            self._note_fuel_rate(result)
        return result

    def _store_active_observation(self, event: dict[str, object]) -> None:
        metric = event.get("metric")
        source_name = event.get("source")
        if not isinstance(metric, str) or not isinstance(source_name, str):
            raise ValueError("active observation metric/source must be strings")
        if source_name not in ACTIVE_DRIVE_SOURCES:
            raise ValueError("active observation source is outside the helper allowlist")
        definition = self.definitions.get(metric)
        if definition is None:
            raise ValueError("active observation metric is not registered")
        source = self._source_for(definition, source_name)
        if source is None:
            raise ValueError("active observation source is not registered for metric")
        if event.get("unit") != definition.unit:
            raise ValueError("active observation unit does not match registry")
        if event.get("bus") != source.bus or event.get("quality") != source.quality:
            raise ValueError("active observation source metadata does not match registry")
        value = event.get("value")
        value_error = self._value_error(definition, value)
        if value_error is not None:
            raise ValueError(value_error)
        if self.display_receiver is not None and source_name in {
            "ccan.broadcast.0x0e0", "ccan.broadcast.0x5a0",
        }:
            # The continuous receiver owns these timestamps. A bounded helper
            # snapshot must not overwrite a newer on-change observation.
            return
        result = success(
            metric=metric,
            unit=definition.unit,
            value=value,
            source=source.name,
            bus=source.bus,
            acquisition=source.acquisition_class,
            quality=source.quality,
            observed_monotonic=self.monotonic(),
            detail=str(event.get("detail") or "coordinated active-drive observation"),
            interface_mode="armed_diagnostic",
        )
        with self._lock:
            plausibility_error = self._plausibility_error(metric, result)
            if plausibility_error is not None:
                self._record_data_quality_rejection(
                    metric=metric,
                    source=source.name,
                    reason="implausible_transition",
                    detail=plausibility_error,
                    interface_mode="armed_diagnostic",
                )
            else:
                self._cache[metric] = result
                self.last_readings.observe(result)
                self._radar_history.observe(result)
                self._last_error.pop(metric, None)
                if metric == TRANSMISSION_OIL_TEMPERATURE_METRIC:
                    self._resolve_data_quality(metric, source.name)
        if plausibility_error is not None:
            return
        if metric == "vehicle.odometer":
            self.maintenance.observe_odometer(result)
        self._update_vehicle_state(result)
        self._note_fuel_rate(result)
        if metric == "engine.crankshaft_torque":
            self._refresh_derived_power()

    def store_display_frame(self, observations, observed_at, observed_monotonic, mode):
        """Internal receive callback, never a caller-selectable timestamp API."""
        results = display_results(observations, self.definitions, observed_at,
                                  observed_monotonic, mode, self._validate_acquirer_result)
        # All fields of an ACC frame enter the cache together. Unknown fields
        # remain governed by their existing state/age gates; none is refreshed.
        with self._lock:
            for result in results:
                previous = self._cache.get(result.metric)
                if (previous is not None and previous.observed_monotonic is not None
                        and previous.observed_monotonic >= observed_monotonic):
                    continue
                self._cache[result.metric] = result
                self.last_readings.observe(result)

    def invalidate_bcan_companion(self, can_id=None):
        """Keep the dated last readings, but end their live receive evidence.

        ``can_id`` limits it to that frame's metrics; None is transport-wide loss.
        """
        metrics = BCAN_COMPANION_METRICS if can_id is None else METRICS_BY_FRAME.get(can_id, ())
        with self._lock:
            for metric in metrics:
                self._cache.pop(metric, None)

    def _refresh_derived_power(self) -> None:
        """Derive ECU-estimated crankshaft horsepower from exact fresh inputs."""

        definition = self.definitions.get(DERIVED_POWER_METRIC)
        if definition is None:
            return
        source = self._source_for(definition, DERIVED_POWER_SOURCE)
        if source is None:
            raise ValueError("derived crankshaft-power source is not registered")
        with self._lock:
            rpm = self._cache.get("engine.rpm")
            torque = self._cache.get("engine.crankshaft_torque")
            had_power = DERIVED_POWER_METRIC in self._cache

        reason = None
        detail = None
        if rpm is None or torque is None:
            reason = "source_unavailable"
            detail = "fresh RPM and current crankshaft torque are both required"
        elif not rpm.available or not torque.available:
            reason = "source_unavailable"
            detail = "one or more derived-power inputs are unavailable"
        elif (
            rpm.source != "ccan.broadcast.0x0fc"
            or rpm.unit != "rpm"
            or rpm.quality != "observed_alfa_scale"
            or torque.source != "pcm.did.06da"
            or torque.unit != "lb-ft"
            or torque.quality != "observed_alfa_scale"
        ):
            reason = "invalid_source_result"
            detail = "derived power inputs do not match the exact approved sources"
        elif (
            rpm.interface_mode != "armed_diagnostic"
            or torque.interface_mode != "armed_diagnostic"
        ):
            reason = "source_unavailable"
            detail = "derived power requires one coordinated armed observation interval"
        elif rpm.observed_monotonic is None or torque.observed_monotonic is None:
            reason = "source_unavailable"
            detail = "derived power inputs lack monotonic observation timestamps"
        elif not (
            isinstance(rpm.value, (int, float))
            and not isinstance(rpm.value, bool)
            and isinstance(torque.value, (int, float))
            and not isinstance(torque.value, bool)
        ):
            reason = "invalid_source_result"
            detail = "derived power inputs must be finite numeric observations"
        else:
            now = self.monotonic()
            rpm_age = max(0.0, now - rpm.observed_monotonic)
            torque_age = max(0.0, now - torque.observed_monotonic)
            skew = abs(rpm.observed_monotonic - torque.observed_monotonic)
            torque_stale_after = self.definitions[
                "engine.crankshaft_torque"
            ].stale_after_seconds
            if (
                rpm_age > self.definitions["engine.rpm"].stale_after_seconds
                or torque_age > torque_stale_after
            ):
                reason = "source_unavailable"
                detail = "derived power input is older than its registered freshness limit"
            elif skew > DERIVED_POWER_INPUT_MAX_SKEW_SECONDS:
                reason = "source_unavailable"
                detail = (
                    f"RPM/torque observation skew {skew:.3f}s exceeds "
                    f"{DERIVED_POWER_INPUT_MAX_SKEW_SECONDS:.3f}s"
                )
            else:
                value = (
                    float(torque.value)
                    * float(rpm.value)
                    / LBFT_RPM_PER_HORSEPOWER
                )
                value_error = self._value_error(definition, value)
                if value_error is not None:
                    reason = "invalid_source_result"
                    detail = value_error
                else:
                    # Derived freshness is constrained by the oldest input.
                    # Select wall and monotonic timestamps from that same input
                    # so an NTP adjustment cannot create mismatched provenance.
                    oldest_input = (
                        rpm
                        if rpm.observed_monotonic
                        <= torque.observed_monotonic
                        else torque
                    )
                    result = success(
                        metric=definition.name,
                        unit=definition.unit,
                        value=value,
                        source=source.name,
                        bus=source.bus,
                        acquisition=source.acquisition_class,
                        quality=source.quality,
                        observed_monotonic=oldest_input.observed_monotonic,
                        observed_at=oldest_input.observed_at,
                        detail=(
                            "ECU-estimated crankshaft power from current PCM "
                            f"torque and passive RPM; input skew {skew:.3f}s; "
                            "not measured wheel horsepower"
                        ),
                        interface_mode="armed_diagnostic",
                    )
                    with self._lock:
                        self._cache[definition.name] = result
                        self.last_readings.observe(result)
                        self._last_error.pop(definition.name, None)
                    return

        # A torque-triggered attempt with both inputs present must expose a
        # concrete pairing/freshness/source error even if this is the first
        # power result of the epoch.  Stay silent only while an input has not
        # arrived at all.
        if not had_power and (rpm is None or torque is None):
            return
        self._invalidate_derived_power(
            reason or "source_unavailable",
            detail or "derived power inputs are unavailable",
        )

    def _invalidate_derived_power(self, reason: str, detail: str) -> None:
        definition = self.definitions.get(DERIVED_POWER_METRIC)
        if definition is None:
            return
        source = self._source_for(definition, DERIVED_POWER_SOURCE)
        if source is None:
            return
        result = failure(
            metric=definition.name,
            unit=definition.unit,
            reason=reason,
            detail=detail,
            bus=source.bus,
            acquisition=source.acquisition_class,
            interface_mode="armed_diagnostic",
        )
        with self._lock:
            self._cache.pop(definition.name, None)
            self._last_error[definition.name] = result

    def _record_active_failure(
        self,
        reason: str,
        detail: str,
        *,
        interface_mode: str = "listen_only",
    ) -> None:
        if reason not in ACTIVE_DRIVE_FAILURE_REASONS and reason != self._pause_reason:
            reason = "helper_failed"
        with self._lock:
            # Engine-running PCM metrics must become inactive immediately when
            # their diagnostic owner stops. Do not leave a still-fresh pre-stop
            # sample looking live for the remainder of its TTL.
            for metric in (
                "generator.field_duty",
                "engine.crankshaft_torque",
                "engine.vvt_oil_temperature",
                "engine.oil_life_remaining",
                baro.DEFINITION.name,
                *RADAR_METRICS,
                DERIVED_POWER_METRIC,
            ):
                definition = self.definitions.get(metric)
                if definition is None:
                    continue
                source = definition.sources[0]
                result = failure(
                    metric=definition.name,
                    unit=definition.unit,
                    reason=reason,
                    detail=detail,
                    bus=source.bus,
                    acquisition=source.acquisition_class,
                    interface_mode=interface_mode,
                )
                self._cache.pop(definition.name, None)
                self._last_error[definition.name] = result

    def _record_active_metric_failure(
        self,
        event: dict[str, object],
    ) -> None:
        if event.get("interface_mode") != "armed_diagnostic":
            raise ValueError(
                "active metric failure must report armed_diagnostic mode"
            )
        metric = event.get("metric")
        source_name = event.get("source")
        if metric not in ACTIVE_DRIVE_OPTIONAL_METRICS:
            raise ValueError(
                "active metric failure is outside the optional metric allowlist"
            )
        if source_name not in ACTIVE_DRIVE_SOURCES:
            raise ValueError(
                "active metric failure source is outside the helper allowlist"
            )
        definition = self.definitions.get(metric)
        if definition is None:
            raise ValueError("active metric failure metric is not registered")
        source = self._source_for(definition, source_name)
        if source is None:
            raise ValueError(
                "active metric failure source is not registered for metric"
            )
        if event.get("unit") != definition.unit:
            raise ValueError(
                "active metric failure unit does not match registry"
            )
        if (
            event.get("bus") != source.bus
            or event.get("quality") != source.quality
        ):
            raise ValueError(
                "active metric failure source metadata does not match registry"
            )
        reason = event.get("reason")
        detail = event.get("detail")
        if reason not in ACTIVE_DRIVE_FAILURE_REASONS:
            raise ValueError(
                "active metric failure reason is not allowlisted"
            )
        if not isinstance(detail, str):
            raise ValueError("active metric failure detail must be a string")
        result = failure(
            metric=definition.name,
            unit=definition.unit,
            reason=reason,
            detail=detail,
            bus=source.bus,
            acquisition=source.acquisition_class,
            interface_mode="armed_diagnostic",
        )
        with self._lock:
            self._cache.pop(definition.name, None)
            self._last_error[definition.name] = result
        if metric == "engine.crankshaft_torque":
            self._invalidate_derived_power(reason, detail)

    def handle_active_drive_event(self, event: dict[str, object]) -> None:
        """Validate one trusted helper-pipe event; never expose this as an API."""
        if self.drive_dtc.handle_event(event):
            return
        event_type = event.get("type")
        if event_type == "observation":
            if event.get("interface_mode") != "armed_diagnostic":
                raise ValueError("active observation must report armed_diagnostic mode")
            self._store_active_observation(event)
            return
        if event_type == "metric_failure":
            self._record_active_metric_failure(event)
            return
        if event_type == "quality_event":
            self._handle_data_quality_event(event)
            return
        status = validate_helper_status(
            event, bus="c-can", failure_reasons=ACTIVE_DRIVE_FAILURE_REASONS,
        )
        state = status.state
        reason = status.reason
        detail = status.detail
        interface_mode = status.interface_mode
        with self._lock:
            self._active_drive.update(
                {
                    "state": state,
                    "reason": reason,
                    "detail": detail,
                    "interface_mode": interface_mode,
                    "last_event_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            if isinstance(event.get("pid"), int) and not isinstance(
                event.get("pid"), bool
            ):
                self._active_drive["helper_pid"] = event["pid"]
            if event_type == "final":
                self._active_drive["helper_pid"] = None
        if event_type == "status" and interface_mode == "armed_diagnostic":
            self._note_recovery_armed(ACTIVE_DRIVE, event.get("pid"))
        if event_type in ("failure", "final") and reason in ACTIVE_DRIVE_FAILURE_REASONS:
            self._record_active_failure(
                reason,
                detail,
                interface_mode=interface_mode,
            )
        if reason == "restoration_failed" or event.get("restored") is False:
            with self._lock:
                self._active_drive_restoration_latched = True
                self._active_drive["restoration_failed"] = True
            payload = None
            try:
                payload = can_operation_state.begin_inhibit(
                    ACTIVE_DRIVE_RESTORATION_INHIBIT,
                    channel="*",
                    reason=(
                        "broker could not verify active-drive listen-only "
                        f"restoration: {detail}"
                    ),
                )
            except Exception as exc:
                with self._lock:
                    self._active_drive["detail"] = (
                        f"{detail}; persistent restoration inhibit could not "
                        f"be recorded: {type(exc).__name__}: {exc}"
                    )

            if (recovery := self.usb_drop_recovery) is not None:
                recovery.capture(recovery.note_latch, ACTIVE_DRIVE, event, payload)

    def _record_auxiliary_failure(
        self,
        reason: str,
        detail: str,
        *,
        interface_mode: str = "listen_only",
    ) -> None:
        if reason not in ACTIVE_DRIVE_FAILURE_REASONS:
            reason = "helper_failed"
        definition = self.definitions.get(AUXILIARY_ODOMETER_METRIC)
        if definition is None:
            return
        source = definition.sources[0]
        result = failure(
            metric=definition.name,
            unit=definition.unit,
            reason=reason,
            detail=detail,
            bus=source.bus,
            acquisition=source.acquisition_class,
            interface_mode=interface_mode,
        )
        with self._lock:
            self._cache.pop(definition.name, None)
            self._last_error[definition.name] = result

    def handle_auxiliary_drive_event(self, event: dict[str, object]) -> None:
        """Validate one event from the fixed B-CAN helper."""
        event_type = event.get("type")
        if event_type == "observation":
            if (
                event.get("metric") != AUXILIARY_ODOMETER_METRIC
                or event.get("source") != "ics.did.2001"
                or event.get("bus") != "b-can"
                or event.get("quality") != "candidate"
                or event.get("interface_mode") != "armed_diagnostic"
            ):
                raise ValueError("B-CAN auxiliary observation is outside its fixed profile")
            self._store_active_observation(event)
            return
        status = validate_helper_status(
            event, bus="b-can", failure_reasons=ACTIVE_DRIVE_FAILURE_REASONS,
        )
        state = status.state
        reason = status.reason
        detail = status.detail
        interface_mode = status.interface_mode
        owner_route = None
        if event_type == "status":
            supervisor = self.auxiliary_drive_supervisor
            delegate = vars(supervisor).get("_delegate") if supervisor is not None else None
            attrs = vars(delegate or supervisor) if (delegate or supervisor) is not None else {}
            channel, serial, dev_id = (attrs.get("channel"), attrs.get("expected_usb_serial"), attrs.get("expected_dev_id"))
            if isinstance(channel,str) and isinstance(serial,str) and type(dev_id) is int:
                owner_route = {"channel":channel, "usb_serial":serial, "dev_id":dev_id}
        with self._lock:
            self._auxiliary_drive.update(
                {
                    "state": state,
                    "reason": reason,
                    "detail": detail,
                    "interface_mode": interface_mode,
                    "last_event_at": datetime.now(timezone.utc).isoformat(),
                    "owner_route": owner_route,
                }
            )
            pid = event.get("pid")
            if isinstance(pid, int) and not isinstance(pid, bool):
                self._auxiliary_drive["helper_pid"] = pid
            if event_type == "final":
                self._auxiliary_drive["helper_pid"] = None
        if event_type == "status" and interface_mode == "armed_diagnostic":
            self._note_recovery_armed(AUXILIARY_DRIVE, pid)
        if event_type in ("failure", "final"):
            self._record_auxiliary_failure(reason, detail, interface_mode=interface_mode)
        if reason == "restoration_failed" or event.get("restored") is False:
            with self._lock:
                self._auxiliary_drive_restoration_latched = True
                self._auxiliary_drive["restoration_failed"] = True
            payload = None
            try:
                payload = can_operation_state.begin_inhibit(
                    AUXILIARY_DRIVE_RESTORATION_INHIBIT,
                    channel="*",
                    reason=f"broker could not verify B-CAN restoration: {detail}",
                )
            except Exception as exc:
                with self._lock:
                    self._auxiliary_drive["detail"] = (
                        f"{detail}; persistent B-CAN restoration inhibit could "
                        f"not be recorded: {type(exc).__name__}: {exc}"
                    )

            if (recovery := self.usb_drop_recovery) is not None:
                recovery.capture(recovery.note_latch, AUXILIARY_DRIVE, event, payload)

    def _refresh_interface_status(self) -> None:
        probe_state = "ready"
        try:
            snapshot = self.acquirer.status_snapshot()
        except Exception as exc:
            probe_state = "failed"
            snapshot = {
                "channel": getattr(
                    self.acquirer, "channel", "c-can-unresolved"
                ),
                "adapter_present": None,
                "up": None,
                "bitrate": None,
                "fd_enabled": None,
                "one_shot": None,
                "listen_only": None,
                "controller_state": None,
                "topology": {
                    "bus": "unknown",
                    "usable": False,
                    "reason": f"status snapshot failed: {exc}",
                },
                "active_inhibits": ["status-unavailable"],
            }
        silent_roles: tuple[str, ...] = ()
        role_snapshot = snapshot.get("role_interfaces")
        role_payloads = (
            role_snapshot.get("roles") if isinstance(role_snapshot, dict) else None
        )
        if isinstance(role_payloads, dict):
            try:
                findings = self._receive_watch.update(role_payloads, self.monotonic())
                for role, finding in findings.items():
                    if isinstance(role_payloads.get(role), dict):
                        role_payloads[role]["receive_watch"] = finding
                silent_roles = self._receive_watch.silent_roles(findings)
            except Exception:
                # Deaf-adapter evidence is advisory; never let it break the
                # role-status path.
                silent_roles = ()
        if self.usb_can_monitor is not None:
            try:
                self.usb_can_monitor.reconcile(snapshot)
            except Exception:
                # USB incident evidence must never interfere with the normal
                # role-status path.  The monitor reports its own degraded
                # state and the next read-only role snapshot retries recovery.
                pass
        with self._lock:
            self._can_availability.observe(
                snapshot, probe_ok=probe_state == "ready", now=self.monotonic(),
                observed_at=datetime.now(timezone.utc).isoformat(),
            )
            self._interface_status = snapshot
            self._interface_probe_state = probe_state
            self._receive_silent_roles = silent_roles

    def _vehicle_state_snapshot(self, probe: dict) -> tuple[dict, float | None]:
        # The caller holds the same snapshot lock for the copy and its clock.
        return (
            json.loads(json.dumps(self._can_availability.effective_vehicle_state(
                self._vehicle_state, probe,
            ))),
            self._vehicle_state_observed_monotonic,
        )

    def _status_snapshot(self) -> StatusSnapshot:
        with self._lock:
            radar_alignment = self._radar_history.summary(self.monotonic())
            interface = json.loads(json.dumps(self._interface_status))
            interface_probe = {"state":self._interface_probe_state,
                               "elapsed_seconds":max(0, self.monotonic()-self._interface_probe_started),
                               "startup_grace_seconds":30, "producer_instance":self._started_at}
            inflight = [
                {"metric": metric, "mode": mode}
                for metric, mode in sorted(self._inflight)
            ]
            last_errors = {
                metric: {
                    "reason": result.reason,
                    "detail": result.detail,
                }
                for metric, result in self._last_error.items()
            }
            cached = {
                metric: self._serialize(result, self.definitions[metric])
                for metric, result in self._cache.items()
            }
            collector = {
                "state": self._collector_state,
                "cycles": self._collector_cycles,
                "last_cycle_at": self._collector_last_cycle_at,
                "interval_seconds": self.collector_interval_seconds,
                "failure_detail": self._collector_failure_detail,
            }
            history_recorder = json.loads(
                json.dumps(self._history_recorder)
            )
            supplemental_cache = json.loads(
                json.dumps(self._supplemental_cache_status)
            )
            active_drive = json.loads(json.dumps(self._active_drive))
            auxiliary_drive = json.loads(json.dumps(self._auxiliary_drive))
            accepted_temperature = self._cache.get(
                TRANSMISSION_OIL_TEMPERATURE_METRIC
            )
            temperature_quality_active = any(
                incident.get("metric") == TRANSMISSION_OIL_TEMPERATURE_METRIC
                and incident.get("source") == "ccan.broadcast.0x1f7"
                for incident in self._active_data_quality.values()
            )
            authoritative_good = []
            if (
                accepted_temperature is not None
                and accepted_temperature.available
                and accepted_temperature.source == "ccan.broadcast.0x1f7"
                and not temperature_quality_active
            ):
                authoritative_good.append(
                    {
                        "metric": TRANSMISSION_OIL_TEMPERATURE_METRIC,
                        "source": "ccan.broadcast.0x1f7",
                        "observed_at": (
                            accepted_temperature.observed_at.isoformat()
                            if accepted_temperature.observed_at is not None
                            else None
                        ),
                    }
                )
            data_quality = {
                "producer_instance": self._started_at,
                "active_count": len(self._active_data_quality),
                "active": json.loads(
                    json.dumps(list(self._active_data_quality.values()))
                ),
                "recent": json.loads(
                    json.dumps(self._recent_data_quality)
                ),
                "authoritative_good": authoritative_good,
                "notification_delivery": "disabled_by_design",
                "detail": (
                    "Raw sample rejections are data-quality evidence, not "
                    "vehicle-health advisories, and are never notified."
                ),
            }
            interface_reconcile = json.loads(
                json.dumps(self._interface_reconcile)
            )
            vehicle_state, vehicle_observed = self._vehicle_state_snapshot(interface_probe)
        return StatusSnapshot(
            radar_alignment=radar_alignment,
            interface=interface,
            interface_probe=interface_probe,
            inflight=inflight,
            last_errors=last_errors,
            cached=cached,
            collector=collector,
            history_recorder=history_recorder,
            supplemental_cache=supplemental_cache,
            active_drive=active_drive,
            auxiliary_drive=auxiliary_drive,
            data_quality=data_quality,
            interface_reconcile=interface_reconcile,
            vehicle_state=vehicle_state,
            vehicle_observed=vehicle_observed,
        )

    def status_response(self) -> dict[str, object]:
        snapshot = self._status_snapshot()
        if self.usb_can_monitor is None:
            usb_can_monitor = {
                "enabled": False,
                "state": "disabled",
                "receive_only": True,
                "hardware_actions": False,
                "detail": "kernel USB/CAN incident monitoring is disabled",
            }
        else:
            try:
                usb_can_monitor = self.usb_can_monitor.status_snapshot()
            except Exception as exc:
                usb_can_monitor = {
                    "enabled": True,
                    "state": "degraded",
                    "receive_only": True,
                    "hardware_actions": False,
                    "last_error": f"monitor status failed: {type(exc).__name__}: {exc}",
                }
        vehicle_state = snapshot.vehicle_state
        vehicle_observed = snapshot.vehicle_observed
        age_ms = (
            round(max(0.0, self.monotonic() - vehicle_observed) * 1000)
            if vehicle_observed is not None
            else None
        )
        ignition_definition = self.definitions.get("vehicle.ignition_on")
        ignition_stale = (
            vehicle_state.get("basis") == "ccan_0x2ef_ignition_gate"
            and vehicle_observed is not None
            and ignition_definition is not None
            and self.monotonic() - vehicle_observed
            > ignition_definition.stale_after_seconds
        )
        rpm_definition = self.definitions.get("engine.rpm")
        rpm_stale = (
            vehicle_state.get("basis") == "qualified_ccan_0x0fc_engine_speed"
            and vehicle_observed is not None
            and rpm_definition is not None
            and self.monotonic() - vehicle_observed
            > rpm_definition.stale_after_seconds
        )
        vehicle_state = build_vehicle_state(
            snapshot, age_ms=age_ms,
            ignition_stale=ignition_stale, rpm_stale=rpm_stale,
        )
        interface_view = build_interface_view(
            snapshot, auxiliary_drive_enabled=self.auxiliary_drive_enabled,
            auxiliary_restoration_latched=self._auxiliary_drive_restoration_latched,
        )
        if self.engine_off_voltage_capture is None:
            engine_off_voltage = {
                "enabled": False,
                "state": "disabled",
                "detail": "engine-off voltage capture is not configured",
            }
        else:
            try:
                engine_off_voltage = (
                    self.engine_off_voltage_capture.status_snapshot()
                )
            except Exception as exc:
                engine_off_voltage = {
                    "enabled": True,
                    "state": "error",
                    "last_error": (
                        "engine-off voltage status failed: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                }
        return build_status(
            snapshot, interface_view, vehicle_state,
            started_at=self._started_at,
            last_readings={
                "persistent": self.last_readings.path is not None,
                "storage_error": self.last_readings.storage_error,
            },
            display_receiver=(
                self.display_receiver.status() if self.display_receiver is not None
                else {"state": "disabled"}
            ),
            usb_can_monitor=usb_can_monitor,
            engine_off_voltage=engine_off_voltage,
            radar_polling_commissioned=LIVE_POLLING_COMMISSIONED,
            radar_storage_error=self._radar_history.storage_error,
            fuel_floor=self.fuel_floor.status_block(),
        )

    def _update_vehicle_state(self, result: AcquisitionResult) -> None:
        """Record supported passive conclusions, retaining clock/lock ordering."""
        if not accepts_state_observation(result):
            return
        state = qualified_engine_state(result)
        if state is None:
            if needs_current_authority(result):
                with self._lock:
                    current_basis = self._vehicle_state.get("basis")
                    current_observed = self._vehicle_state_observed_monotonic
                metric, eligible = preservation_authority(result, current_basis)
                definition = self.definitions.get(metric)
                if (
                    eligible
                    and current_observed is not None
                    and definition is not None
                    and self.monotonic() - current_observed
                    <= definition.stale_after_seconds
                ):
                    return
            state = passive_vehicle_state(
                result,
                ccan_silent=(
                    (not result.available or result.bus == B_CAN_ROLE)
                    and C_CAN_ROLE in self._receive_silent_roles_snapshot()
                ),
            )
        if state is None:
            return
        state["observed_at"] = (
            result.observed_at.isoformat()
            if result.observed_at is not None
            else datetime.now(timezone.utc).isoformat()
        )
        with self._lock:
            if not self._can_availability.admit_observation(result.observed_monotonic):
                return
            self._vehicle_state = state
            self._vehicle_state_observed_monotonic = (
                result.observed_monotonic
                if result.observed_monotonic is not None
                else self.monotonic()
            )

    def _receive_silent_roles_snapshot(self) -> tuple[str, ...]:
        with self._lock:
            return self._receive_silent_roles

    def _wake_state_conflicts(self, *, require_fresh: bool) -> tuple[str, ...]:
        now = self.monotonic()
        with self._lock:
            active_drive = dict(self._active_drive)
            auxiliary_drive = dict(self._auxiliary_drive)
            vehicle_state = self._can_availability.vehicle_state(
                now=now, elapsed_seconds=now - self._interface_probe_started,
            ) or dict(self._vehicle_state)
            restoration_latched = self._active_drive_restoration_latched
            auxiliary_restoration_latched = self._auxiliary_drive_restoration_latched
            collector_state = self._collector_state
            vehicle_observed = self._vehicle_state_observed_monotonic
            unrecorded = sorted(self._armed_at_startup_faults)
        conflicts = wake_state_conflicts(
            active_drive=active_drive, auxiliary_drive=auxiliary_drive,
            vehicle_state=vehicle_state, restoration_latched=restoration_latched,
            auxiliary_restoration_latched=auxiliary_restoration_latched,
            collector_state=collector_state, vehicle_observed=vehicle_observed,
            now=now, collector_interval_seconds=self.collector_interval_seconds,
            require_fresh=require_fresh,
        )
        if unrecorded:
            # A found fault blocks a wake TX whether or not its inhibit is on disk yet.
            conflicts = (*conflicts, (
                f"broker startup found {', '.join(unrecorded)} armed with no owner; "
                "its inhibit is not yet recorded"
            ))
        return conflicts

    def _begin_wake_authorization(self) -> tuple[str, ...]:
        conflicts = self._wake_state_conflicts(require_fresh=True)
        if conflicts:
            return conflicts
        with self._lock:
            # Passive C-CAN/B-CAN probes occur before this authorization.  The
            # fixed wake portion remains bounded below twelve seconds (one
            # final role probe, 1.5 s burst, signature/0x46C validation, and
            # exact restoration).  The deadline is established once and is
            # never extended by callbacks.
            self._wake_authorization_owner = threading.get_ident()
            self._wake_authorization_deadline = self.monotonic() + 12.0
        return ()

    def _end_wake_authorization(self) -> None:
        with self._lock:
            if self._wake_authorization_owner == threading.get_ident():
                self._wake_authorization_owner = None
                self._wake_authorization_deadline = None

    def wake_prearm_conflicts(self) -> tuple[str, ...]:
        """Return broker state which forbids a fixed parked wake.

        This callback is re-run by ``lib.can_wake`` while it owns the exact
        role/channel, immediately before link mutation and again before TX.
        Cross-process observers and active owners are enforced separately by
        the exclusive role/channel locks.
        """

        with self._lock:
            owner = self._wake_authorization_owner
            deadline = self._wake_authorization_deadline
        if owner != threading.get_ident() or deadline is None:
            return ("bounded broker wake authorization is not active",)
        if self.monotonic() > deadline:
            return ("bounded broker wake authorization expired",)
        return self._wake_state_conflicts(require_fresh=False)

    def acquire(self, metric: str, mode: str) -> AcquisitionResult:
        definition = self.definitions.get(metric)
        if definition is None:
            return failure(
                metric=metric,
                unit="",
                reason="unknown_metric",
                detail="metric is not in the public allowlist",
            )
        if mode not in definition.allowed_acquisition_modes:
            return failure(
                metric=metric,
                unit=definition.unit,
                reason="unsupported_mode",
                detail=f"unsupported acquisition mode {mode!r}",
            )
        if mode != "passive" and self._helper_hold.active:
            # Checked before the rate limit, so a refused wake costs no slot.
            return failure(
                metric=metric,
                unit=definition.unit,
                reason=HoldRefusal.HELPERS_HELD.value,
                detail="drive helpers are held for a broker restart; only passive reads run",
            )

        key = (metric, mode)
        owner = False
        with self._lock:
            entry = self._inflight.get(key)
            if entry is None:
                now = self.monotonic()
                minimum = (
                    definition.wake_min_interval_seconds
                    if mode == "wake_if_asleep"
                    else definition.passive_min_interval_seconds
                )
                previous = self._last_attempt.get(key)
                if previous is not None and now - previous < minimum:
                    remaining = max(0.0, minimum - (now - previous))
                    return failure(
                        metric=metric,
                        unit=definition.unit,
                        reason="rate_limited",
                        detail=f"retry in {remaining:.1f} seconds",
                    )
                self._last_attempt[key] = now
                entry = _Inflight()
                self._inflight[key] = entry
                owner = True

        if not owner:
            if not entry.event.wait(self.acquisition_wait_seconds):
                return failure(
                    metric=metric,
                    unit=definition.unit,
                    reason="acquisition_timeout",
                    detail="timed out waiting for the coalesced acquisition",
                )
            return (
                entry.result.with_coalesced()
                if entry.result is not None
                else failure(
                    metric=metric,
                    unit=definition.unit,
                    reason="acquisition_timeout",
                    detail="coalesced acquisition ended without a result",
                )
            )

        result: AcquisitionResult | None = None
        try:
            try:
                with self._source_lock:
                    result = self.acquirer.acquire(mode)
            except Exception as exc:
                result = failure(
                    metric=metric,
                    unit=definition.unit,
                    reason="source_unavailable",
                    detail=f"acquirer failed closed: {exc}",
                )
            try:
                result = self._validate_acquirer_result(
                    metric, definition, result
                )
                self._refresh_interface_status()
                self._update_vehicle_state(result)
            except Exception as exc:
                result = failure(
                    metric=metric,
                    unit=definition.unit,
                    reason="invalid_source_result",
                    detail=(
                        "source result validation failed closed: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                )
        finally:
            completed = result or failure(
                metric=metric,
                unit=definition.unit,
                reason="source_unavailable",
                detail="acquisition ended before producing a source result",
            )
            with self._lock:
                if completed.available:
                    self._cache[metric] = completed
                    self.last_readings.observe(completed)
                    self._last_error.pop(metric, None)
                elif completed.reason != "rate_limited":
                    self._last_error[metric] = completed
                entry.result = completed
                entry.event.set()
                self._inflight.pop(key, None)
            result = completed
        return result

    def start_collector(self) -> None:
        self.start_usb_monitor()
        self.fuel_floor.start(self.monotonic)
        # Prime expensive read-only products before the Unix listener starts.
        # Later refreshes run in the history thread, never in a request handler.
        if self.insights is not None:
            self._refresh_supplemental_cache()
        with self._lock:
            if self._collector_thread is not None:
                return
            self._collector_state = "starting"
            self._collector_failure_detail = None
            self._collector_stop.clear()
            thread = threading.Thread(
                target=self._collector_loop,
                name="van-telemetry-passive",
                # Active-drive cleanup must finish before process exit; a
                # daemon thread could be discarded while C-CAN is still armed.
                daemon=False,
            )
            self._collector_thread = thread
            thread.start()
            if self.insights is not None and self._history_thread is None:
                self._history_stop.clear()
                history_thread = threading.Thread(
                    target=self._history_loop,
                    name="van-telemetry-history",
                    daemon=False,
                )
                self._history_thread = history_thread
                self._history_recorder["state"] = "starting"
                history_thread.start()

    def start_usb_monitor(self) -> None:
        """Start only the receive-only kernel observer, when configured."""

        if self.usb_can_monitor is None:
            return
        try:
            self.usb_can_monitor.start()
        except Exception:
            # The broker remains useful when kernel event observation is not
            # available.  Monitor status carries the degraded reason.
            pass

    def _history_loop(self) -> None:
        """Record broker cache independently of a long active-drive owner."""
        with self._lock:
            self._history_recorder["state"] = "running"
        try:
            while not self._history_stop.is_set():
                captured_at = datetime.now(timezone.utc)
                # Owner custom-rule holds are timed on this clock, never stepped by NTP.
                recording_clock = self.monotonic()
                with self._lock:
                    self._history_sequence += 1
                    sequence = self._history_sequence
                monitor_batch = None
                try:
                    history_snapshot = self.snapshot_response()
                    if self.usb_can_monitor is not None:
                        monitor_batch = self.usb_can_monitor.persistence_batch()
                        history_snapshot["_usb_can_monitor"] = monitor_batch
                    result = self.insights.ingest_snapshot(
                        history_snapshot,
                        captured_at=captured_at,
                        ingest_key=f"broker:{self._started_at}:{sequence}",
                        recording_clock=recording_clock,
                    )
                except Exception as exc:
                    with self._lock:
                        self._history_recorder["state"] = "degraded"
                        self._history_recorder["last_error"] = (
                            f"{type(exc).__name__}: {exc}"
                        )
                else:
                    checkpoint_complete = (
                        getattr(result, "advisory_checkpoint_complete", None)
                        is True
                    )
                    if (
                        checkpoint_complete
                        and self.usb_can_monitor is not None
                        and isinstance(monitor_batch, dict)
                    ):
                        consumed_removals = set(
                            getattr(
                                result,
                                "advisory_consumed_event_ids",
                                (),
                            )
                        )
                        event_ids = [
                            event.get("event_id")
                            for event in monitor_batch.get("events", [])
                            if isinstance(event, dict)
                            and isinstance(event.get("event_id"), str)
                            and (
                                event.get("kind")
                                in USB_NONREMOVAL_EVENT_KINDS
                                or (
                                    event.get("kind")
                                    in USB_REMOVAL_EVENT_KINDS
                                    and event.get("event_id")
                                    in consumed_removals
                                )
                            )
                        ]
                        if event_ids:
                            self.usb_can_monitor.acknowledge_events(event_ids)
                    with self._lock:
                        self._history_recorder["state"] = (
                            "running" if checkpoint_complete else "degraded"
                        )
                        self._history_recorder["last_error"] = (
                            None
                            if checkpoint_complete
                            else getattr(
                                result,
                                "advisory_checkpoint_error",
                                "advisory checkpoint incomplete",
                            )
                        )
                        if not getattr(result, "duplicate", False):
                            self._history_recorder["snapshots_stored"] = int(
                                self._history_recorder["snapshots_stored"]
                            ) + 1
                        self._history_recorder["last_stored_at"] = getattr(
                            result, "captured_at", captured_at.isoformat()
                        )
                with self._lock:
                    supplemental_last = self._supplemental_last_refresh_monotonic
                if (
                    supplemental_last is None
                    or self.monotonic() - supplemental_last
                    >= SUPPLEMENTAL_REFRESH_INTERVAL_SECONDS
                ):
                    self._refresh_supplemental_cache()
                    try:
                        self.maintenance.flush()
                    except OSError as exc:
                        with self._lock:
                            self._history_recorder["last_error"] = f"Odometer persistence: {exc}"
                self._radar_history.flush()
                self.last_readings.flush()
                self._history_stop.wait(self.history_interval_seconds)
        finally:
            with self._lock:
                self._history_recorder["state"] = "stopped"

    def _collect_passive_powertrain(
        self, bus_result: AcquisitionResult
    ) -> int:
        self._passive_engine_evidence = "unknown"
        if not (
            bus_result.available
            and bus_result.bus == "c-can"
            and bus_result.acquisition == "passive"
            and self.passive_powertrain_reader is not None
        ):
            self._passive_stop_evidence_streak = 0
            self._passive_unknown_evidence_streak += 1
            return 0
        try:
            observations = self.passive_powertrain_reader.read()
        except Exception:
            self._passive_stop_evidence_streak = 0
            self._passive_unknown_evidence_streak += 1
            return 0
        drainer = getattr(
            self.passive_powertrain_reader,
            "drain_quality_events",
            None,
        )
        quality_events = drainer() if callable(drainer) else ()
        for event in quality_events:
            self._record_data_quality_rejection(
                metric=event.metric,
                source=event.source,
                reason=event.reason,
                detail=event.detail,
                interface_mode="listen_only",
                rejection_count=event.rejection_count,
                evidence={
                    "previous_value_c": event.previous_value_c,
                    "rejected_value_c": event.rejected_value_c,
                    "delta_c": event.delta_c,
                    "elapsed_seconds": event.elapsed_seconds,
                },
            )
        accepted = 0
        rpm_evidence = None
        fuel_rate_result = None
        for observation in observations:
            if self.display_receiver is not None and observation.source in {
                "ccan.broadcast.0x0e0", "ccan.broadcast.0x5a0",
            }:
                continue
            result = self.publish_observation(
                observation.metric,
                value=observation.value,
                unit=observation.unit,
                source=observation.source,
                bus="c-can",
                quality=observation.quality,
                note_fuel_rate=False,
            )
            accepted += int(result.available)
            if observation.metric == FUEL_RATE_METRIC and result.available:
                fuel_rate_result = result
            if (
                observation.metric == "engine.rpm"
                and result.available
                and observation.source == "ccan.broadcast.0x0fc"
                and isinstance(observation.value, (int, float))
                and not isinstance(observation.value, bool)
            ):
                rpm_evidence = (
                    "running"
                    if float(observation.value) >= 400.0
                    else "stopped"
                )
        # Metrics run in name order, so engine.fuel_rate is stored before engine.rpm; the gauge
        # pairs the rate with the engine speed of this same snapshot, not the previous one.
        snapshot_rpm = next((o.value for o in observations if o.metric == "engine.rpm"
                             and o.source == "ccan.broadcast.0x0fc"), None)
        if snapshot_rpm is not None:
            self.fuel_floor.enqueue_engine(snapshot_rpm, self.monotonic())
        if fuel_rate_result is not None:
            self._note_fuel_rate(fuel_rate_result, snapshot_rpm)
        if rpm_evidence == "running":
            self._passive_engine_evidence = "running"
            self._passive_stop_evidence_streak = 0
            self._passive_unknown_evidence_streak = 0
        elif rpm_evidence == "stopped":
            self._passive_engine_evidence = "stopped"
            self._passive_stop_evidence_streak += 1
            self._passive_unknown_evidence_streak = 0
        else:
            self._passive_stop_evidence_streak = 0
            self._passive_unknown_evidence_streak += 1
        return accepted

    def _engine_off_helpers_are_passive(self) -> bool:
        with self._lock:
            active = dict(self._active_drive)
            auxiliary = dict(self._auxiliary_drive)
        if (
            active.get("state") not in ("idle", "disabled")
            or active.get("interface_mode") != "listen_only"
            or active.get("helper_pid") is not None
            or active.get("restoration_failed") is True
            or self._active_drive_restoration_latched
        ):
            return False
        if not self.auxiliary_drive_enabled:
            return True
        return bool(
            auxiliary.get("state") == "idle"
            and auxiliary.get("interface_mode") == "listen_only"
            and auxiliary.get("helper_pid") is None
            and auxiliary.get("restoration_failed") is not True
            and not self._auxiliary_drive_restoration_latched
        )

    def _arm_engine_off_voltage_after_helper(
        self, outcome: dict[str, object]
    ) -> None:
        capture = self.engine_off_voltage_capture
        if capture is None or outcome.get("reason") != "engine_not_running":
            return
        if (
            outcome.get("restored") is not True
            or outcome.get("interface_mode") != "listen_only"
            or not self._engine_off_helpers_are_passive()
        ):
            capture.cancel(
                "engine stopped but exact passive helper restoration was not verified"
            )
            return
        capture.arm(engine_stopped_at=datetime.now(timezone.utc))
        self._engine_epoch_running = False

    def _update_engine_off_voltage_capture(
        self, result: AcquisitionResult
    ) -> None:
        capture = self.engine_off_voltage_capture
        if capture is None:
            return
        if self._passive_engine_evidence == "running":
            self._engine_epoch_running = True
            capture.cancel("engine-running evidence returned before capture completed")
            return
        status = capture.status_snapshot()
        if status.get("state") == "collecting":
            capture.observe(result)
            return
        epoch_ended = self._engine_epoch_running and (
            (
                self._passive_engine_evidence == "stopped"
                and self._passive_stop_evidence_streak >= 2
            )
            or (
                self._passive_engine_evidence == "unknown"
                and self._passive_unknown_evidence_streak >= 5
            )
        )
        if epoch_ended and self._engine_off_helpers_are_passive():
            capture.arm(engine_stopped_at=datetime.now(timezone.utc))
            self._engine_epoch_running = False
            capture.observe(result)

    # -- drive-helper hold (shared contract: helper_hold.py) ---------------

    def helper_hold_response(self) -> dict[str, object]:
        """`GET /v1/helpers/hold`: whether helpers are held and how each one stopped."""
        return self._helper_hold.reply(self._helper_pids())

    def helper_hold_request(self, payload: object) -> tuple[int, dict[str, object]]:
        """`POST /v1/helpers/hold`: hold on (202) or off (200), local socket only.

        Hold on stops running helpers through the supervisors' normal stop and
        returns at once; callers poll the GET body for each helper's outcome.
        Hold off takes effect at once; the collector lifts the `held` blocked
        reasons on its next cycle, before it decides any launch. The hold is
        admitted under the radar control's lock, so no alignment run can start
        between its check and the hold that would end its helper.
        """
        return self._helper_hold.request(
            payload,
            admit=self.radar_service.unless_run_active,
            stop_helpers=self._stop_drive_helpers,
            pids=self._helper_pids,
        )

    def _helper_pids(self) -> dict[str, int | None]:
        with self._lock:
            return {
                "active_drive": self._active_drive.get("helper_pid"),
                "auxiliary_drive": self._auxiliary_drive.get("helper_pid"),
            }

    def _stop_drive_helpers(self) -> None:
        for supervisor in (self.active_drive_supervisor, self.auxiliary_drive_supervisor):
            if supervisor is not None:
                supervisor.stop()

    def _settle_helper_hold(self) -> None:
        """Expire a lapsed hold and, once no hold is active, lift `held` blocks.

        Runs in the collector thread, which also makes every launch decision and
        writes the C-CAN blocked reason, so the end of a hold always takes
        effect before the next launch decision and never races those writes.
        """
        if self._helper_hold.settle():
            return
        with self._lock:
            for reason_attribute, detail_attribute in _BLOCKED_ATTRIBUTES.values():
                if getattr(self, reason_attribute) == HELD_BLOCKED_REASON:
                    setattr(self, reason_attribute, None)
                    setattr(self, detail_attribute, None)

    def _claim_helper_launch(self, helper: str) -> bool:
        """Claim a helper launch; False while held. Excludes a concurrent hold-on."""
        claimed = self._helper_hold.claim(helper)
        if claimed and helper == "active_drive" and self.scan_tool_pause is not None:
            self.scan_tool_pause.note_launch(self.radar_service.request_marker())
        if claimed and (recovery := self.usb_drop_recovery) is not None:
            with self._lock:
                self._recovery_armed.discard(helper)
            recovery.capture(recovery.begin_launch, helper)
        return claimed

    def _end_helper_run(self, helper: str, outcome: dict[str, object] | None) -> None:
        """Release a launch claim; give a helper a hold stopped the `held` block."""
        stopped_by_hold, still_held = self._helper_hold.finish(helper, outcome)
        if not stopped_by_hold:
            return
        reason_attribute, detail_attribute = _BLOCKED_ATTRIBUTES[helper]
        with self._lock:
            current = getattr(self, reason_attribute)
            blocked = blocked_reason_after_stop(
                current,
                stopped_by_hold=True,
                still_held=still_held,
                keep_reasons=RELAUNCH_BLOCKING_REASONS,
            )
            if blocked != current:
                setattr(self, reason_attribute, blocked)
                setattr(
                    self,
                    detail_attribute,
                    "stopped by a drive-helper hold; it may relaunch once the hold ends"
                    if blocked is not None
                    else None,
                )

    def _show_helpers_held(self, *, active: bool = True) -> None:
        reason = self._helper_hold.reason
        held = {
            "state": "idle",
            "reason": HELD_BLOCKED_REASON,
            "detail": (
                f"drive helpers are held ({reason or 'hold ending'}); no helper "
                "is launched until the hold ends or expires"
            ),
            "interface_mode": "listen_only",
        }
        with self._lock:
            if active:
                self._active_drive.update(held)
            if (
                self.auxiliary_drive_enabled
                and not self._auxiliary_drive_restoration_latched
            ):
                self._auxiliary_drive.update(held)

    def _run_active_drive_if_ready(self) -> None:
        self._settle_helper_hold()
        self._settle_scan_tool_pause()
        if not self.active_drive_enabled or self.active_drive_supervisor is None:
            return
        if self._active_drive_restoration_latched:
            self._record_active_failure(
                "restoration_failed",
                "active-drive polling is latched off after failed passive restoration",
            )
            return
        if self._passive_engine_evidence != "running":
            self._clear_engine_run_blocks()
            with self._lock:
                self._active_drive.update(
                    {
                        "state": "idle",
                        "reason": "engine_not_running",
                        "detail": (
                            "waiting for qualified passive 0x0FC engine-running "
                            "evidence; a failed running epoch is cleared only "
                            "after two explicit stopped samples or five "
                            "consecutive cycles without fresh RPM"
                        ),
                        "interface_mode": "listen_only",
                    }
                )
                if self.auxiliary_drive_enabled:
                    self._auxiliary_drive.update(
                        {
                            "state": "idle",
                            "reason": "engine_not_running",
                            "detail": "waiting for the qualified broker engine-running epoch",
                            "interface_mode": "listen_only",
                        }
                    )
            self._record_active_failure(
                "engine_not_running",
                "qualified passive engine-running evidence is absent",
            )
            return
        with self._lock:
            unrecorded = bool(self._armed_at_startup_faults)
        if unrecorded:
            self._show_armed_at_startup()
            return
        if self._helper_hold.active:
            self._show_helpers_held()
            return
        resuming = self._scan_tool_resume_ready()  # the pause's block may go, at the claim
        if self._active_drive_blocked_reason is not None and not resuming:
            self._show_active_blocked()
            return
        if self.display_receiver is not None and not self.display_receiver.pause_passive():
            self.display_receiver.resume_passive()
            if resuming:  # still paused, and the watch still observes
                self._show_active_blocked()
                return
            self._record_active_failure("can_busy", "display observer is still releasing its lease")
            return
        # From the watch's stop to the claim nothing waits: C-CAN is unobserved in between.
        resume = self._confirm_scan_tool_resume() if resuming else None
        if resuming and resume is None:
            if self.display_receiver is not None:
                self.display_receiver.resume_passive()
            self._show_active_blocked()
            return
        if not self._claim_helper_launch("active_drive"):
            # A hold landed after the check above; it wins and nothing launches.
            if resume is not None:
                self.scan_tool_pause.refuse_resume()
            if self.display_receiver is not None:
                self.display_receiver.resume_passive()
            self._show_helpers_held()
            return
        with claimed_run(lambda outcome: self._end_helper_run("active_drive", outcome)) as finished:
            self._apply_scan_tool_launch(resume)
            self._supervise_drive_epoch(finished)

    @property
    def _pause_reason(self) -> str | None:
        return None if self.scan_tool_pause is None else self.scan_tool_pause.reason

    def _pause_detail(self, blocked_detail: str) -> str:
        control = self.scan_tool_pause
        return blocked_detail if control is None else control.detail_text(blocked_detail)

    def _settle_scan_tool_pause(self) -> None:
        """Advance the scan-tool pause and apply its decision to the blocks (collector thread)."""
        if (control := self.scan_tool_pause) is None:
            return
        with self._lock:
            block = self._active_drive_blocked_reason
        decision = control.settle(block_reason=block, latched=self._any_drive_restoration_latched())
        status = control.status()
        with self._lock:
            if decision.action is scan_tool_pause_control.Action.MARK_PAUSED:
                self._active_drive_blocked_reason = control.reason
            elif decision.action is scan_tool_pause_control.Action.REVERT:
                self._active_drive_blocked_reason = decision.reason
                self._active_drive_blocked_detail = decision.detail
            self._active_drive[scan_tool_pause_control.STATUS_KEY] = status

    def _any_drive_restoration_latched(self) -> bool:
        return self._active_drive_restoration_latched or self._auxiliary_drive_restoration_latched

    def _scan_tool_resume_ready(self) -> bool:
        control = self.scan_tool_pause
        return control is not None and control.resume_ready(
            running=self._passive_engine_evidence == "running")

    def _confirm_scan_tool_resume(self) -> scan_tool_pause_control.ConfirmedResume | None:
        return self.scan_tool_pause.confirm_resume(
            admitted=lambda: not (self._collector_stop.is_set() or self._any_drive_restoration_latched()))

    def _apply_scan_tool_launch(self, resume: scan_tool_pause_control.ConfirmedResume | None) -> None:
        """The C-CAN launch is claimed: lift a confirmed resume's blocks and count it.

        Every launch republishes the pause status, because the collector now stays in
        the helper's run and would otherwise show the last cycle's for all of it.
        """
        if (control := self.scan_tool_pause) is None:
            return
        if resume is not None:
            control.commit_resume()
        status = control.status()
        with self._lock:
            if resume is not None:
                self._active_drive_blocked_reason = self._active_drive_blocked_detail = None
                left = resume.auxiliary_reason
                if left is not None and self._auxiliary_drive_blocked_reason == left:
                    self._auxiliary_drive_blocked_reason = self._auxiliary_drive_blocked_detail = None
            self._active_drive[scan_tool_pause_control.STATUS_KEY] = status

    def _show_scan_tool_pause(self) -> bool:
        """Show the pause instead of today's block; False when no pause is in effect."""
        control = self.scan_tool_pause
        if control is None or self._active_drive_blocked_reason != control.reason:
            return False
        active, auxiliary = control.display()
        if active is None:
            return False
        with self._lock:
            self._active_drive.update(active)
            if (auxiliary is not None and self.auxiliary_drive_enabled
                    and not self._auxiliary_drive_restoration_latched):
                self._auxiliary_drive.update(auxiliary)
        self._record_active_failure(control.reason, active["detail"])
        return True

    def _clear_engine_run_blocks(self) -> None:
        """Lift both helpers' relaunch blocks once passive evidence ends the running epoch."""
        stop_observed = (
            self._passive_engine_evidence == "stopped"
            and self._passive_stop_evidence_streak >= 2
        )
        epoch_ended = stop_observed or (
            self._passive_engine_evidence == "unknown"
            and self._passive_unknown_evidence_streak >= 5
        )
        control = self.scan_tool_pause
        if epoch_ended and control is not None and not control.end_engine_run(
                stop_observed=stop_observed):
            return  # a pause, or a block a scan tool may have caused, needs a seen stop
        if (
            self._active_drive_blocked_reason is not None
            and epoch_ended
        ):
            self._active_drive_blocked_reason = None
            self._active_drive_blocked_detail = None
        if self._auxiliary_drive_blocked_reason is not None and epoch_ended:
            self._auxiliary_drive_blocked_reason = None
            self._auxiliary_drive_blocked_detail = None

    def _show_active_blocked(self) -> None:
        if self._show_scan_tool_pause():
            return
        blocked_detail = self._active_drive_blocked_detail or (
            "the prior active-drive helper ended without retained detail"
        )
        display_detail = (
            f"{blocked_detail}; active-drive polling remains disabled until "
            "qualified passive evidence observes the engine stop"
        )
        shown_detail = self._pause_detail(display_detail)
        with self._lock:
            self._active_drive.update(
                {
                    "state": "blocked_until_engine_stop",
                    "reason": self._active_drive_blocked_reason,
                    "detail": shown_detail,
                    "interface_mode": "listen_only",
                }
            )
        self._record_active_failure(
            self._active_drive_blocked_reason,
            display_detail,
        )

    def _apply_active_end(self, outcome: dict[str, object]) -> None:
        """Record the validated C-CAN final: its relaunch block and any restoration latch."""
        reason = str(outcome.get("reason", "helper_failed"))
        if outcome.get("restored") is True or reason in RELAUNCH_BLOCKING_REASONS:
            with self._lock:
                self._active_drive_blocked_reason = reason
                self._active_drive_blocked_detail = str(
                    outcome.get("detail")
                    or "active-drive helper ended without detail"
                )
        if reason == "restoration_failed" or outcome.get("restored") is False:
            self._active_drive_restoration_latched = True
        if self.scan_tool_pause is not None:
            self.scan_tool_pause.on_active_end(
                outcome, detail=self._active_drive_blocked_detail,
                active_latched=self._active_drive_restoration_latched,
                auxiliary_latched=self._auxiliary_drive_restoration_latched,
                hold_active=self._helper_hold.active,
                radar_marker=self.radar_service.request_marker(),
                collector_stopping=self._collector_stop.is_set())

    def _apply_auxiliary_end(self, outcome: dict[str, object], *, teardown: bool) -> None:
        """Record the validated B-CAN final: its relaunch block and any restoration latch."""
        reason = str(outcome.get("reason", "helper_failed"))
        if (
            outcome.get("restored") is True
            or reason in RELAUNCH_BLOCKING_REASONS
        ):
            with self._lock:
                self._auxiliary_drive_blocked_reason = reason
                self._auxiliary_drive_blocked_detail = str(
                    outcome.get("detail")
                    or "B-CAN auxiliary helper ended without detail"
                )
        if reason == "restoration_failed" or outcome.get("restored") is False:
            self._auxiliary_drive_restoration_latched = True
        if self.scan_tool_pause is not None:
            self.scan_tool_pause.note_auxiliary_end(
                outcome, teardown=teardown, latched=self._auxiliary_drive_restoration_latched)

    def _resume_bcan_passive(self) -> None:
        if self.display_receiver is not None:
            self.display_receiver.resume_bcan_passive()

    def _admit_auxiliary_launch(self, auxiliary_ready: bool) -> str:
        """Order a B-CAN auxiliary launch like the C-CAN one: pause, then claim.

        Returns "launch" (claimed; the auxiliary thread resumes the passive
        companion when its run ends), "busy" (the companion kept its lease) or
        "held" / "skip". Every non-launch outcome leaves the companion resumed.
        """
        if not auxiliary_ready:
            return "skip"
        receiver = self.display_receiver
        if receiver is not None and not receiver.pause_bcan_passive():
            receiver.resume_bcan_passive()
            return "busy"
        if self._claim_helper_launch("auxiliary_drive"):
            return "launch"
        self._resume_bcan_passive()
        return "held"

    def _show_auxiliary_can_busy(self) -> None:
        with self._lock:
            self._auxiliary_drive.update(
                {
                    "state": "idle",
                    "reason": "can_busy",
                    "detail": "the B-CAN companion observer is still releasing its lease",
                    "interface_mode": "listen_only",
                    "last_event_at": datetime.now(timezone.utc).isoformat(),
                }
            )

    def _supervise_drive_epoch(self, finished: list[dict[str, object]]) -> None:
        """Run one claimed engine-running epoch: both helpers, then their outcomes.

        ``finished`` receives the C-CAN outcome once it is validated and applied.
        """
        with self._lock:
            self._active_drive.update(
                {
                    "state": "starting",
                    "reason": "running_gate_satisfied",
                    "detail": "starting the coordinated active-drive helper",
                    "interface_mode": "listen_only",
                    "last_event_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        auxiliary_stop = threading.Event()
        auxiliary_thread = None
        auxiliary_ready = (
            self.auxiliary_drive_enabled
            and self.auxiliary_drive_supervisor is not None
            and not self._auxiliary_drive_restoration_latched
            and self._auxiliary_drive_blocked_reason is None
        )
        auxiliary_admission = self._admit_auxiliary_launch(auxiliary_ready)
        if auxiliary_admission == "launch":
            with self._lock:
                self._auxiliary_drive.update(
                    {
                        "state": "starting",
                        "reason": "running_gate_satisfied",
                        "detail": "starting the independent B-CAN auxiliary helper",
                        "interface_mode": "listen_only",
                        "last_event_at": datetime.now(timezone.utc).isoformat(),
                    }
                )

            def run_auxiliary() -> None:
                with claimed_run(
                    lambda outcome: self._end_helper_run("auxiliary_drive", outcome)
                ) as finished:
                    # The shutdown event too: stop_collector's stop() reaches nothing
                    # before the supervisor has built its delegate.
                    outcome = self.auxiliary_drive_supervisor.run(self._helper_hold.stop_condition(
                        StopWhenAny(auxiliary_stop, self._collector_stop)))
                    teardown = auxiliary_stop.is_set()  # ended by this epoch's teardown
                    try:
                        self.handle_auxiliary_drive_event(outcome)
                    except (KeyError, TypeError, ValueError) as exc:
                        outcome = {
                            "type": "final",
                            "state": "restoration_failed",
                            "reason": "restoration_failed",
                            "detail": (
                                "B-CAN auxiliary final event rejected: "
                                f"{exc}; passive restoration is unverified"
                            ),
                            "restored": False,
                            "interface_mode": "armed_diagnostic",
                        }
                        self.handle_auxiliary_drive_event(outcome)
                    self._apply_auxiliary_end(outcome, teardown=teardown)
                    finished.append(outcome)

            def supervise_auxiliary() -> None:
                try:
                    run_auxiliary()
                finally:
                    # Only a finished run frees B-CAN for the passive companion; the
                    # epoch's bounded join below must not, since it proves nothing.
                    self._resume_bcan_passive()

            try:
                auxiliary_thread = threading.Thread(
                    target=supervise_auxiliary,
                    name="van-telemetry-bcan-auxiliary",
                    daemon=True,
                )
                self._auxiliary_thread = auxiliary_thread
                auxiliary_thread.start()
            except BaseException:
                self._end_helper_run("auxiliary_drive", None)  # never ran
                self._resume_bcan_passive()
                raise
        elif auxiliary_admission == "busy":
            self._show_auxiliary_can_busy()
        elif auxiliary_ready:
            # Claim refused: a hold started after this epoch's C-CAN claim.
            self._show_helpers_held(active=False)
        elif self.auxiliary_drive_enabled:
            auxiliary_detail = self._auxiliary_drive_blocked_detail or (
                "the prior B-CAN auxiliary helper ended without retained detail"
            )
            with self._lock:
                self._auxiliary_drive.update(
                    {
                        "state": (
                            "restoration_failed"
                            if self._auxiliary_drive_restoration_latched
                            else "blocked_until_engine_stop"
                        ),
                        "reason": (
                            "restoration_failed"
                            if self._auxiliary_drive_restoration_latched
                            else self._auxiliary_drive_blocked_reason
                            or "helper_failed"
                        ),
                        "detail": (
                            "B-CAN auxiliary polling remains disabled until "
                            "the restoration fault is repaired"
                            if self._auxiliary_drive_restoration_latched
                            else (
                                f"{auxiliary_detail}; B-CAN auxiliary polling "
                                "remains disabled until engine stop"
                            )
                        ),
                        "interface_mode": "listen_only",
                    }
                )

        try:
            outcome = self.drive_dtc.run(
                self.active_drive_supervisor, self._helper_hold.stop_condition(self._collector_stop)
            )
        finally:
            if self.display_receiver is not None:
                self.display_receiver.resume_passive()
            auxiliary_stop.set()
            if self.auxiliary_drive_supervisor is not None:
                self.auxiliary_drive_supervisor.stop()
            if auxiliary_thread is not None:
                auxiliary_thread.join(15.0)
                if auxiliary_thread.is_alive():
                    self.handle_auxiliary_drive_event(
                        {
                            "type": "final",
                            "state": "restoration_failed",
                            "reason": "restoration_failed",
                            "detail": (
                                "B-CAN auxiliary supervisor did not complete bounded "
                                "cleanup after the C-CAN running epoch ended"
                            ),
                            "restored": False,
                            "interface_mode": "armed_diagnostic",
                        }
                    )
        try:
            self.handle_active_drive_event(outcome)
        except (KeyError, TypeError, ValueError) as exc:
            outcome = {
                "type": "final",
                "state": "restoration_failed",
                "reason": "restoration_failed",
                "detail": (
                    f"active-drive final event rejected: {exc}; the parent "
                    "could not verify final listen-only restoration"
                ),
                "restored": False,
                "interface_mode": "armed_diagnostic",
            }
            self.handle_active_drive_event(outcome)
        self._apply_active_end(outcome)
        finished.append(outcome)
        self._arm_engine_off_voltage_after_helper(outcome)
        self._refresh_interface_status()

    def _inhibit_armed_at_startup(self, reconcile: dict[str, object]) -> None:
        """Assess pending vehicle roles once each; inhibit any found armed with no owner.

        A found fault is latched in memory first; while any latched fault is
        not yet on disk, no helper is admitted (``_run_active_drive_if_ready``),
        so the collector never enters a helper epoch and retries the write
        every cycle.
        """
        if self._startup_unassessed:
            helper_roles = {"active_drive": C_CAN_ROLE, "auxiliary_drive": B_CAN_ROLE}
            owned = frozenset(
                helper_roles[helper] for helper in self._helper_hold.claimed_helpers()
            )
            with self._lock:
                nonpassive = any(mode != "passive" for _metric, mode in self._inflight)
            assessment = assess_startup_roles(
                reconcile,
                pending_roles=[r for r in CAN_BUS_ROLES if r in self._startup_unassessed],
                owned_roles=owned,
                inhibits=can_operation_state.all_active_inhibits(),
                nonpassive_inflight=nonpassive,
            )
            self._startup_unassessed -= assessment.assessed
            with self._lock:  # wake authorization reads these from API threads
                for armed in assessment.armed:
                    self._armed_at_startup_faults[armed.role] = armed
        self._record_armed_at_startup()

    def _record_armed_at_startup(self) -> None:
        """Write each latched fault's wildcard inhibit; keep it latched until written."""
        with self._lock:
            latched = list(self._armed_at_startup_faults.values())
        for armed in latched:
            try:
                can_operation_state.begin_inhibit(
                    armed.inhibit_name, channel="*", reason=armed.inhibit_reason
                )
            except Exception as exc:
                if armed.role not in self._armed_at_startup_logged:
                    self._armed_at_startup_logged.add(armed.role)
                    print(
                        f"{datetime.now(timezone.utc).isoformat()} could not record "
                        f"{armed.inhibit_name} (retrying each cycle; helpers stay off): "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                continue
            with self._lock:
                del self._armed_at_startup_faults[armed.role]

    def _show_armed_at_startup(self) -> None:
        with self._lock:
            roles = ", ".join(sorted(self._armed_at_startup_faults))
        blocked = {
            "state": "idle",
            "reason": "inhibited",
            "detail": (
                f"broker startup found {roles} armed with no owner and has not yet "
                "recorded its inhibit; no helper is launched"
            ),
            "interface_mode": "listen_only",
        }
        with self._lock:
            self._active_drive.update(blocked)
            if (
                self.auxiliary_drive_enabled
                and not self._auxiliary_drive_restoration_latched
            ):
                self._auxiliary_drive.update(blocked)

    def _bind_usb_drop_recovery(self) -> None:
        if self.usb_drop_recovery is not None:
            self.usb_drop_recovery.bind(
                clear_latches=self._clear_restoration_latches,
                display_receiver=self.display_receiver,
            )

    def _note_recovery_armed(self, helper: str, pid: object) -> None:
        if self.usb_drop_recovery is None or type(pid) is not int or pid <= 0:
            return
        with self._lock:
            if helper in self._recovery_armed:
                return
            self._recovery_armed.add(helper)
        self.usb_drop_recovery.capture(self.usb_drop_recovery.note_armed, helper, pid)

    def _recovery_gates(self) -> BrokerGates:
        with self._lock:
            latched = frozenset(helper for helper in OWNED_INHIBITS
                                if getattr(self, f"_{helper}_restoration_latched"))
            return BrokerGates(
                claimed=self._helper_hold.claimed_helpers(), hold_active=self._helper_hold.active,
                startup_faults_unrecorded=bool(self._armed_at_startup_faults), latched=latched,
                auxiliary_thread_alive=self._auxiliary_thread is not None and self._auxiliary_thread.is_alive(),
                stopping=self._collector_stop.is_set(),
            )

    def _clear_restoration_latches(self, helpers, incident_id: str) -> None:
        update = dict(
            restoration_failed=False, state="idle", reason="engine_not_running",
            interface_mode="listen_only", helper_pid=None,
            detail=f"restoration latch cleared by automatic USB re-enumeration recovery "
                   f"(incident {incident_id[:8]}); waiting for qualified engine-running evidence",
        )
        with self._lock:
            for helper in OWNED_INHIBITS.keys() & helpers:
                setattr(self, f"_{helper}_restoration_latched", False)
                getattr(self, f"_{helper}").update(update)

    def _run_usb_drop_recovery(self) -> None:
        try:
            self.usb_drop_recovery.run_if_due(self._recovery_gates)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"[:240].splitlines()[0]
            if message not in self._recent_recovery_errors:
                self._recent_recovery_errors.append(message)
                logging.getLogger(__name__).error("usb-drop-recovery unexpected error: %s", message)

    def _collector_loop(self) -> None:
        with self._lock:
            self._collector_state = "running"
        try:
            while not self._collector_stop.is_set():
                if self.interface_reconciler is not None:
                    try:
                        reconcile = self.interface_reconciler.reconcile_if_needed()
                    except Exception as exc:
                        reconcile = {
                            "enabled": True,
                            "ready": False,
                            "detail": (
                                "serial-aware passive reconciliation failed "
                                f"closed: {type(exc).__name__}: {exc}"
                            ),
                        }
                    with self._lock:
                        self._interface_reconcile = reconcile
                    self._inhibit_armed_at_startup(reconcile)
                if self.usb_drop_recovery is not None:
                    self._run_usb_drop_recovery()
                # Initial reconciliation records role topology under exclusive
                # locks. Do not let a long-lived observer overtake that step.
                if self.display_receiver is not None:
                    self.display_receiver.start()
                result = self.acquire("battery.voltage", "passive")
                self._collect_passive_powertrain(result)
                self._update_engine_off_voltage_capture(result)
                self._run_active_drive_if_ready()
                with self._lock:
                    self._collector_cycles += 1
                    self._collector_last_cycle_at = datetime.now(
                        timezone.utc
                    ).isoformat()
                self._collector_stop.wait(
                    self.collector_interval_seconds
                )
        except Exception as exc:
            with self._lock:
                self._collector_state = "failed"
                self._collector_failure_detail = (
                    f"{type(exc).__name__}: {exc}"
                )
            self._record_active_failure(
                "helper_failed",
                "telemetry collector stopped after an unexpected exception: "
                f"{type(exc).__name__}: {exc}",
            )
        finally:
            if self.active_drive_supervisor is not None:
                self.active_drive_supervisor.stop()
            if self.auxiliary_drive_supervisor is not None:
                self.auxiliary_drive_supervisor.stop()
            with self._lock:
                if self._collector_state != "failed":
                    self._collector_state = "stopped"

    def stop_collector(self, timeout: float = 10.0) -> None:
        self._collector_stop.set()
        self._history_stop.set()
        if self.display_receiver is not None:
            self.display_receiver.stop()
        if self.active_drive_supervisor is not None:
            self.active_drive_supervisor.stop()
        if self.auxiliary_drive_supervisor is not None:
            self.auxiliary_drive_supervisor.stop()
        with self._lock:
            thread = self._collector_thread
            history_thread = self._history_thread
        # Active-drive restoration has priority, and the two joins together
        # must stay inside the caller's one shutdown budget.
        deadline = time.monotonic() + max(0.0, float(timeout))
        if thread is not None:
            thread.join(max(0.0, deadline - time.monotonic()))
        if history_thread is not None:
            history_thread.join(max(0.0, deadline - time.monotonic()))
        if self.scan_tool_pause is not None:
            self.scan_tool_pause.close()
        with self._lock:
            if history_thread is None or not history_thread.is_alive():
                self._history_thread = None
            if thread is not None and thread.is_alive():
                # Retain the non-daemon handle so a caller can inspect or retry
                # shutdown; losing it would make an armed child cleanup
                # impossible to supervise.
                self._collector_state = "stop_timeout"
            else:
                self._collector_thread = None
                if self._collector_state != "failed":
                    self._collector_state = "stopped"

    def close(self) -> None:
        """Release offline storage after all background threads stop."""
        self.stop_collector()
        if self.event_reader is not None:
            self.event_reader.close()
        if self.usb_can_monitor is not None:
            self.usb_can_monitor.close()
        with self._lock:
            history_alive = bool(
                self._history_thread is not None
                and self._history_thread.is_alive()
            )
            should_close = bool(
                self.insights is not None
                and not self._insights_closed
                and not history_alive
            )
            if should_close:
                self._insights_closed = True
        if should_close:
            self.insights.close()
        self.maintenance.flush()
        self._radar_history.flush()
        self.last_readings.flush()
        self.fuel_floor.stop(self.monotonic)
        self.drive_dtc.close()


def _reading_stores(history_db):
    """Construct the three dated-reading stores beside the configured history."""
    maintenance_store = MaintenanceStore(pathlib.Path(history_db).with_name("maintenance.json"))
    radar_history = AlignmentHistory(pathlib.Path(history_db).with_name("radar-alignment.json"))
    last_readings = LastReadings(METRICS, pathlib.Path(history_db).with_name("last-readings.json"))
    return maintenance_store, radar_history, last_readings


def _board_a_monitor_ids(monitor) -> tuple[str, ...]:
    from projects.vehicle_data.usb_recovery_contract import BOARD_A_SERIAL

    return tuple(incident["incident_id"] for incident in monitor.status_snapshot()["active"]
                 if BOARD_A_SERIAL in incident["affected_serials"])


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if (
        args.collector_interval <= 0
        or args.probe_seconds <= 0
        or args.history_interval <= 0
    ):
        raise SystemExit("collector/probe/history intervals must be positive")
    if args.read_timeout <= 0:
        raise SystemExit("read timeout must be positive")
    if args.enable_advisory_notifications and not args.advisory_ntfy_topic:
        raise SystemExit(
            "--enable-advisory-notifications requires --advisory-ntfy-topic"
        )
    if args.advisory_ntfy_topic and not args.enable_advisory_notifications:
        raise SystemExit(
            "--advisory-ntfy-topic requires --enable-advisory-notifications"
        )
    if args.no_history and args.enable_advisory_notifications:
        raise SystemExit("advisory notifications require history to be enabled")
    try:
        socket_mode = int(args.socket_mode, 8)
    except ValueError:
        raise SystemExit("--socket-mode must be an octal value") from None
    if socket_mode & 0o007:
        raise SystemExit("refusing a world-accessible broker Unix socket")

    from projects.vehicle_data.api import serve_unix
    from projects.vehicle_data.can_interfaces import PassiveInterfaceManager
    from projects.vehicle_data.can_runtime import (
        PassiveRoleReconciler,
        RoleAwareActiveDriveSupervisor,
        RoleAwareAuxiliaryDriveSupervisor,
        RoleAwareCcanPowertrainReader,
        RoleAwareVoltageAcquirer,
    )
    from projects.vehicle_data.early_warning import EarlyWarningEvaluator
    from projects.vehicle_data.custom_warnings import DEFAULT_RULES_PATH
    from projects.vehicle_data.historian import TelemetryHistorian
    from projects.vehicle_data.insights import TelemetryInsights
    from projects.vehicle_data.notifications import NtfyAdvisoryNotificationSink
    from projects.vehicle_data.usb_can_monitor import UsbCanIncidentMonitor
    from projects.vehicle_data.voltage_notifier import PassiveVoltageNotifier
    from lib.netlink_interface_state import interface_state_netlink_or_ip

    broker_holder: dict[str, TelemetryBroker] = {}
    # Only reads through the manager move off `ip`; the reconciler and voltage backend keep theirs.
    interface_manager = PassiveInterfaceManager(
        interface_state_reader=interface_state_netlink_or_ip
    )
    interface_reconciler = PassiveRoleReconciler(interface_manager)
    acquirer = RoleAwareVoltageAcquirer(
        interface_manager,
        probe_seconds=args.probe_seconds,
        read_timeout=args.read_timeout,
        wake_authorization_begin=lambda: broker_holder[
            "broker"
        ]._begin_wake_authorization(),
        wake_authorization_end=lambda: broker_holder[
            "broker"
        ]._end_wake_authorization(),
        wake_prearm_check=lambda: broker_holder[
            "broker"
        ].wake_prearm_conflicts(),
    )
    passive_powertrain_reader = RoleAwareCcanPowertrainReader(
        interface_manager,
        probe_seconds=min(args.probe_seconds, 0.25),
        read_timeout=min(args.read_timeout, 0.5),
    )
    usb_can_monitor = UsbCanIncidentMonitor()
    engine_off_voltage_path = pathlib.Path(
        args.engine_off_voltage_state
        or pathlib.Path(args.history_db).with_name("engine-off-voltage.json")
    )
    engine_off_voltage_capture = EngineOffVoltageCapture(engine_off_voltage_path)
    active_drive_enabled = not args.no_active_drive
    active_supervisor = None
    auxiliary_supervisor = None
    auxiliary_drive_enabled = active_drive_enabled and not args.no_auxiliary_drive
    def active_factory(**kwargs):
        broker = broker_holder["broker"]
        return broker.radar_service.supervisor(
            ActiveDriveSupervisor, drive_dtc=broker.drive_dtc,
            enable_barometric_pressure=args.enable_barometric_pressure, **kwargs,
        )

    auxiliary_factory = AuxiliaryDriveSupervisor
    recovery = None
    if args.enable_usb_drop_recovery:
        from projects.vehicle_data.usb_recovery import UsbDropRecovery

        recovery = UsbDropRecovery.if_enabled(
            args.enable_usb_drop_recovery, interface_manager,
            radar_marker=lambda: broker_holder["broker"].radar_service.request_marker(),
            monitor_ids=lambda: _board_a_monitor_ids(usb_can_monitor),
        )
        if recovery is not None:
            active_factory = recovery.launch_recorder(ACTIVE_DRIVE, active_factory)
            auxiliary_factory = recovery.launch_recorder(AUXILIARY_DRIVE, auxiliary_factory)

    if active_drive_enabled:
        active_supervisor = RoleAwareActiveDriveSupervisor(
            interface_manager,
            event_handler=lambda event: broker_holder[
                "broker"
            ].handle_active_drive_event(event),
            supervisor_factory=active_factory,
        )
    if auxiliary_drive_enabled:
        auxiliary_supervisor = RoleAwareAuxiliaryDriveSupervisor(
            interface_manager,
            event_handler=lambda event: broker_holder[
                "broker"
            ].handle_auxiliary_drive_event(event),
            supervisor_factory=auxiliary_factory,
        )

    maintenance_store, radar_history, last_readings = _reading_stores(args.history_db)
    dtc_ignore_store = DtcIgnoreStore(pathlib.Path(args.history_db).with_name(DTC_IGNORE_FILE))
    fuel_floor_store = FuelFloorStore(pathlib.Path(args.history_db).with_name(FUEL_FLOOR_FILE))
    insights = None
    if not args.no_history:
        historian = TelemetryHistorian(args.history_db)
        radar_history.restore_from_historian(historian)
        last_readings.restore_from_historian(historian)
        # One indexed lookup at startup recovers the dated prior ICS reading.
        maintenance_store.restore_odometer(historian.latest_sample("vehicle.odometer"))
        maintenance_store.flush()
        notification_sink = (
            NtfyAdvisoryNotificationSink(args.advisory_ntfy_topic)
            if args.enable_advisory_notifications
            else None
        )
        insights = TelemetryInsights(
            historian,
            warning_evaluator=EarlyWarningEvaluator(historian,
                custom_rules_path=DEFAULT_RULES_PATH),
            notification_sink=notification_sink,
            enable_notification_delivery=args.enable_advisory_notifications,
            voltage_notifier=PassiveVoltageNotifier.from_args(args),
            dtc_cache_path=args.dtc_cache,
        )
    broker = TelemetryBroker(
        acquirer=acquirer,
        collector_interval_seconds=args.collector_interval,
        passive_powertrain_reader=passive_powertrain_reader,
        active_drive_supervisor=active_supervisor,
        active_drive_enabled=active_drive_enabled,
        auxiliary_drive_supervisor=auxiliary_supervisor,
        auxiliary_drive_enabled=auxiliary_drive_enabled,
        interface_reconciler=interface_reconciler,
        insights=insights,
        history_interval_seconds=args.history_interval,
        usb_can_monitor=usb_can_monitor,
        engine_off_voltage_capture=engine_off_voltage_capture,
        maintenance_store=maintenance_store,
        dtc_ignore_store=dtc_ignore_store,
        fuel_floor_store=fuel_floor_store,
        radar_history=radar_history,
        last_readings=last_readings,
        drive_dtc=DriveDtcControl.from_args(args),
        usb_drop_recovery=recovery,
        scan_tool_pause=scan_tool_pause_control.from_args(args, interface_manager),
    )
    broker_holder["broker"] = broker
    from projects.vehicle_data.display_receivers import DisplayReceivers
    broker.display_receiver = DisplayReceivers(interface_manager, broker)
    if recovery is not None:
        # The receivers need broker callbacks; their completed binding precedes the collector.
        broker._bind_usb_drop_recovery()
    broker.start_usb_monitor()
    if not args.no_collector:
        broker.start_collector()
    with diagnostic_safety.interrupt_on_termination() as termination:
        try:
            serve_unix(broker, args.socket, mode=socket_mode)
        finally:
            termination.begin_cleanup()
            broker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
