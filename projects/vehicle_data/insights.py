"""Cache-only history, early-warning, and DTC dashboard integration.

This module deliberately has no CAN transport.  It stores broker snapshots in
the offline historian and serves bounded summaries from SQLite or an atomic
JSON DTC cache.  In particular, reading the DTC dashboard can never start a
diagnostic request or clear a code.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re  # noqa: F401  re-exported for callers
import threading
import time
from typing import Mapping, Protocol, Sequence  # noqa: F401  Protocol re-exported for callers

from lib.modules import MODULES  # noqa: F401  re-exported for callers
from lib.timeutil import nonnegative_int as _nonnegative_int  # noqa: F401  re-exported for callers
from projects.vehicle_data import drift_warnings
# Names imported below that this module does not use are re-exported for callers.
from projects.vehicle_data.advisory_dispatch import (  # noqa: F401
    MAX_DELIVERY_ERROR_CHARS,
    AdvisoryNotificationDispatcher,
    AdvisoryNotificationSink,
    DisabledAdvisoryNotificationSink,
)
from projects.vehicle_data.api import MAX_RESPONSE_BYTES
from projects.vehicle_data.dtc_descriptions import describe_dtc
from projects.vehicle_data.drive_reads import RESULTS_FILENAME, drive_reads_response
from projects.vehicle_data.dtc_response_fit import fit_response
from projects.vehicle_data.early_warning import (
    EarlyWarningEvaluator,
    InfrastructureHealthEvaluator,
)
from projects.vehicle_data.historian import TelemetryHistorian
from projects.vehicle_data.dtc_cache_validation import (  # noqa: F401
    HEX_BYTE, DtcCacheValidationError, timestamp_or_none,
)
from projects.vehicle_data.parked_dtc_cache import (  # noqa: F401
    DTC_AVAILABILITY,
    DTC_CACHE_SCHEMA_VERSION,
    DTC_GROUPS,
    DTC_OBSERVATION_STATES,
    DTC_RESULT_STATES,
    _COVERAGE_KEYS,
    _DTC_RECORD_KEYS,
    _MODULE_KEYS,
    _RAW_DTC,
    _exact_keys,
    _validate_dtc_cache,
    _validate_dtc_coverage,
    _validate_dtc_grouping,
    _validate_dtc_history_fields,
    _validate_dtc_observation_state,
    _validate_dtc_record,
    _validate_dtc_status_fields,
    _validate_module_identity,
    _validate_module_result_fields,
    _validate_module_rows,
    _validate_module_state_consistency,
    _validated_dtc_cache_header,
    _validated_dtc_groups,
    _validated_dtc_record_module,
)
from projects.vehicle_data.voltage_notifier import PassiveVoltageNotifier, observe_safely
from projects.vehicle_data.van_scan_cache import (
    MAX_VAN_SCAN_CACHE_BYTES, VAN_SCAN_CACHE_NAME, validate_van_scan_cache,
)


DEFAULT_HISTORY_METRICS = (
    "battery.voltage",
    "engine.oil_pressure",
    "engine.coolant_temperature",
    "engine.vvt_oil_temperature",
    "engine.crankshaft_power",
    "transmission.oil_temperature",
    "generator.field_duty",
    "tire.pressure.fl",
    "tire.pressure.fr",
    "tire.pressure.rl",
    "tire.pressure.rr",
)
MAX_DTC_CACHE_BYTES = MAX_RESPONSE_BYTES
MAINTENANCE_CHECK_INTERVAL_SECONDS = 60 * 60
DRIFT_INTERVAL = timedelta(hours=24)
USB_REMOVAL_KINDS = frozenset(
    (
        "usb_parent_hub_removed",
        "usb_can_adapter_removed",
        "usb_can_netdev_removed",
    )
)


def _unavailable(kind: str, detail: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "available": False,
        "reason": f"{kind}_unavailable",
        "detail": detail,
    }


class TelemetryInsights:
    """Thread-safe facade for the broker's slower cache-only data products."""

    def __init__(
        self,
        historian: TelemetryHistorian,
        *,
        warning_evaluator: EarlyWarningEvaluator | None = None,
        infrastructure_evaluator: InfrastructureHealthEvaluator | None = None,
        notification_sink: AdvisoryNotificationSink | None = None,
        enable_notification_delivery: bool = False,
        voltage_notifier: PassiveVoltageNotifier | None = None,
        dtc_cache_path: str | Path,
        van_scan_cache_path: str | Path | None = None,
        history_metrics: Sequence[str] = DEFAULT_HISTORY_METRICS,
        maintenance_check_interval_seconds: float = MAINTENANCE_CHECK_INTERVAL_SECONDS,
    ) -> None:
        self.historian = historian
        self.warning_evaluator = warning_evaluator or EarlyWarningEvaluator(
            historian
        )
        self.infrastructure_evaluator = (
            infrastructure_evaluator or InfrastructureHealthEvaluator(historian)
        )
        self.notification_dispatcher = AdvisoryNotificationDispatcher(
            historian,
            sink=notification_sink,
            enabled=enable_notification_delivery,
        )
        self.voltage_notifier = voltage_notifier
        self.dtc_cache_path = Path(dtc_cache_path)
        # The van's own health checks, harvested passively beside the Pi's DTC cache.
        self.van_scan_cache_path = (
            Path(van_scan_cache_path)
            if van_scan_cache_path is not None
            else self.dtc_cache_path.with_name(VAN_SCAN_CACHE_NAME)
        )
        self._van_scan_identity: tuple[int, int, int, int] | None = None
        self._van_scan_payload: dict[str, object] | None = None
        self.history_metrics = tuple(dict.fromkeys(history_metrics))
        if not self.history_metrics:
            raise ValueError("at least one history metric is required")
        if maintenance_check_interval_seconds <= 0:
            raise ValueError("maintenance_check_interval_seconds must be positive")
        self.maintenance_check_interval_seconds = maintenance_check_interval_seconds
        self._maintenance_lock = threading.Lock()
        self._maintenance_next_check = 0.0
        self._maintenance_hook: dict[str, object] = {
            "interval_seconds": maintenance_check_interval_seconds,
            "last_checked_at": None,
            "last_result": None,
            "last_error": None,
        }
        self._advisory_lock = threading.Lock()
        self._advisory_hook: dict[str, object] = {
            "mode": "on_ingest",
            "last_evaluated_at": None,
            "last_result": None,
            "last_error": None,
        }
        self._dtc_lock = threading.Lock()
        self._dtc_identity: tuple[int, int, int, int] | None = None
        self._dtc_payload: dict[str, object] | None = None
        # Tier-2 drift notices: evaluated at most daily from the maintenance
        # hook, cached here and merged into every advisory persistence call.
        self._drift_lock = threading.Lock()
        self._drift: dict[str, object] = {
            "last_run_at": None,
            "last_error": None,
            "assessments": [],
        }
        try:
            self._drift_path = drift_warnings.state_path_for(historian)
        except Exception:
            self._drift_path = None
        if self._drift_path is not None:
            state = drift_warnings.load_state(self._drift_path)
            if state is not None:
                # Findings saved by other rule revisions are kept for continuity
                # but re-evaluated at the first maintenance check.
                current = drift_warnings.state_is_current(state["assessments"])
                self._drift["last_run_at"] = state["last_run_at"] if current else None
                self._drift["assessments"] = state["assessments"]

    def close(self) -> None:
        self.historian.close()
        if self.voltage_notifier is not None:
            self.voltage_notifier.close()

    def ingest_snapshot(
        self,
        snapshot: Mapping[str, object],
        *,
        captured_at: datetime,
        ingest_key: str,
        recording_clock: float | None = None,
    ):
        """Store one snapshot and evaluate warnings at its capture time.

        ``recording_clock`` is the broker's monotonic clock read beside ``captured_at``; owner
        custom-rule holds are timed on it. Offline callers may omit it: capture time then stands
        in, which gives the live result whenever the wall clock did not step.
        """
        result = self.historian.ingest_snapshot(
            snapshot,
            captured_at=captured_at,
            ingest_key=ingest_key,
        )
        checkpoint_complete = False
        consumed_event_ids: tuple[str, ...] = ()
        checkpoint_error: str | None = "duplicate_snapshot_not_evaluated"
        monitor = snapshot.get("_usb_can_monitor")
        monitor = monitor if isinstance(monitor, Mapping) else {}
        monitor_events = monitor.get("events", [])
        monitor_events = monitor_events if isinstance(monitor_events, list) else []
        monitor_removal_event_ids = tuple(
            event.get("event_id")
            for event in monitor_events
            if isinstance(event, Mapping)
            and event.get("kind") in USB_REMOVAL_KINDS
            and isinstance(event.get("event_id"), str)
        )
        if not result.duplicate:
            (
                checkpoint_complete,
                consumed_event_ids,
                checkpoint_error,
            ) = self._evaluate_and_persist_advisories(
                result.snapshot_id,
                snapshot=snapshot,
                captured_at=captured_at,
                monitor_removal_event_ids=monitor_removal_event_ids,
                recording_clock=recording_clock,
            )
        self._maybe_run_maintenance(captured_at=captured_at)
        try:
            return replace(
                result,
                advisory_checkpoint_complete=checkpoint_complete,
                advisory_consumed_event_ids=consumed_event_ids,
                advisory_checkpoint_error=checkpoint_error,
            )
        except TypeError:
            # Lightweight injected historian results used by offline callers
            # may not be dataclasses.  Preserve their shape while exposing the
            # same explicit acknowledgement contract.
            result.advisory_checkpoint_complete = checkpoint_complete
            result.advisory_consumed_event_ids = consumed_event_ids
            result.advisory_checkpoint_error = checkpoint_error
            return result

    def _evaluate_vehicle(self, snapshot, snapshot_id, captured_at, recording_clock):
        """Vehicle rules, then the battery notifier, before anything is persisted."""
        recording = (snapshot_id, captured_at.timestamp() if recording_clock is None else recording_clock)
        vehicle = self.warning_evaluator.evaluate(at=captured_at, recording=recording)
        observe_safely(self.voltage_notifier, snapshot, vehicle, captured_at)
        return vehicle

    def _evaluate_and_persist_advisories(
        self,
        snapshot_id: int,
        *,
        snapshot: Mapping[str, object],
        captured_at: datetime,
        monitor_removal_event_ids: tuple[str, ...] = (),
        recording_clock: float | None = None,
    ) -> tuple[bool, tuple[str, ...], str | None]:
        evaluated_at = captured_at.astimezone(timezone.utc).isoformat()
        try:
            vehicle = self._evaluate_vehicle(snapshot, snapshot_id, captured_at, recording_clock)
            infrastructure = self.infrastructure_evaluator.evaluate(
                snapshot_id,
                at=captured_at,
            )
            vehicle_assessments = list(vehicle.get("assessments", []))
            infrastructure_assessments = list(infrastructure.get("assessments", []))
            evaluated_rules = {
                assessment.get("rule")
                for assessment in (*vehicle_assessments, *infrastructure_assessments)
                if isinstance(assessment, Mapping)
            }
            drift = [
                assessment
                for assessment in self._drift_assessments()
                if assessment.get("rule") not in evaluated_rules
            ]
            assessments = [
                *vehicle_assessments,
                *drift,
                *infrastructure_assessments,
            ]
            authoritative_rule_keys = tuple(
                assessment.get("rule")
                for assessment in assessments
                if isinstance(assessment, Mapping)
            )
            persistence = self.historian.record_advisory_assessments(
                assessments,
                evaluated_at=captured_at,
                authoritative_rule_keys=authoritative_rule_keys,
            )
            persistence_result = persistence.as_dict()
            usb_event_ids: tuple[str, ...] = ()
            for assessment in infrastructure.get("assessments", []):
                if (
                    isinstance(assessment, Mapping)
                    and assessment.get("rule")
                    == "usb_can_transient_disconnect"
                ):
                    current = assessment.get("current")
                    current = current if isinstance(current, Mapping) else {}
                    values = current.get("event_ids", [])
                    if isinstance(values, list):
                        usb_event_ids = tuple(
                            value for value in values if isinstance(value, str)
                        )
                    break
            self.historian.mark_usb_can_advisory_events_consumed(
                usb_event_ids,
                consumed_at=captured_at,
                snapshot_id=snapshot_id,
            )
            consumed_event_ids = (
                self.historian.usb_can_advisory_consumed_event_ids(
                    monitor_removal_event_ids
                )
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            with self._advisory_lock:
                self._advisory_hook.update(
                    {
                        "last_evaluated_at": evaluated_at,
                        "last_result": None,
                        "last_error": error,
                    }
                )
            return False, (), error
        else:
            delivery_error = None
            try:
                delivery = self.notification_dispatcher.dispatch(at=captured_at)
            except Exception as exc:
                # Advisory persistence and USB event consumption are already
                # durable.  A delivery-boundary failure remains represented by
                # the outbox and must not make the broker retain/replay the
                # kernel event queue.
                delivery_error = (
                    f"notification dispatch failed: {type(exc).__name__}: {exc}"
                )
                delivery = {
                    "enabled": self.notification_dispatcher.enabled,
                    "last_error": delivery_error,
                }
            with self._advisory_lock:
                self._advisory_hook.update(
                    {
                        "last_evaluated_at": evaluated_at,
                        "last_result": {
                            "vehicle_assessments": len(
                                vehicle.get("assessments", [])
                            ),
                            "infrastructure_assessments": len(
                                infrastructure.get("assessments", [])
                            ),
                            "drift_assessments": len(drift),
                            "persistence": persistence_result,
                            "delivery": delivery,
                        },
                        "last_error": delivery_error,
                    }
                )
            return True, consumed_event_ids, None

    def _maybe_run_maintenance(self, *, captured_at: datetime) -> None:
        """Run the historian's daily-gated maintenance at most once per hour."""

        now_monotonic = time.monotonic()
        with self._maintenance_lock:
            if now_monotonic < self._maintenance_next_check:
                return
            # Reserve the interval before doing work so concurrent ingest calls
            # cannot start duplicate retention passes.
            self._maintenance_next_check = (
                now_monotonic + self.maintenance_check_interval_seconds
            )
        checked_at = captured_at.astimezone(timezone.utc).isoformat()
        try:
            maintenance = self.historian.maybe_run_maintenance(now=captured_at)
            maintenance_result = maintenance.as_dict()
        except Exception as exc:
            with self._maintenance_lock:
                self._maintenance_hook.update(
                    {
                        "last_checked_at": checked_at,
                        "last_result": None,
                        "last_error": f"{type(exc).__name__}: {exc}",
                    }
                )
        else:
            with self._maintenance_lock:
                self._maintenance_hook.update(
                    {
                        "last_checked_at": checked_at,
                        "last_result": maintenance_result,
                        "last_error": None,
                    }
                )
        # A separate second step: it runs whether maintenance succeeded, was
        # not due, or raised, and its failures never touch the maintenance hook.
        self._maybe_run_drift(captured_at=captured_at)

    def _drift_assessments(self) -> list[dict[str, object]]:
        with self._drift_lock:
            return copy.deepcopy(list(self._drift["assessments"]))

    def _maybe_run_drift(self, *, captured_at: datetime) -> None:
        """Run the tier-2 drift job when the last run is 24 h old (by data time).

        The gate compares snapshot times, never ``time.monotonic()``; the caller
        already limits this to one check per maintenance interval.
        """

        try:
            moment = captured_at.astimezone(timezone.utc)
            with self._drift_lock:
                last_text = self._drift["last_run_at"]
                previous = {
                    item.get("rule"): item.get("state")
                    for item in self._drift["assessments"]
                    if isinstance(item, Mapping)
                }
            last = None
            if isinstance(last_text, str):
                try:
                    last = datetime.fromisoformat(last_text.replace("Z", "+00:00"))
                except ValueError:
                    last = None
            if last is not None and last.tzinfo is not None and (
                timedelta(0) <= moment - last < DRIFT_INTERVAL
            ):
                return
            assessments = drift_warnings.evaluate_drift(
                self.historian,
                at=moment,
                previous_state=previous,
            )
            assessments = json.loads(json.dumps(list(assessments), allow_nan=False))
        except Exception as exc:
            with self._drift_lock:
                self._drift["last_error"] = f"{type(exc).__name__}: {exc}"
            return
        last_run_at = moment.isoformat()
        with self._drift_lock:
            self._drift.update(
                {
                    "last_run_at": last_run_at,
                    "last_error": None,
                    "assessments": assessments,
                }
            )
            path = self._drift_path
        if path is None:
            return
        try:
            drift_warnings.save_state(
                path,
                last_run_at=last_run_at,
                assessments=assessments,
            )
        except Exception as exc:
            with self._drift_lock:
                self._drift["last_error"] = (
                    f"drift state not saved: {type(exc).__name__}: {exc}"
                )

    def drift_status(self) -> dict[str, object]:
        with self._drift_lock:
            assessments = self._drift["assessments"]
            return {
                "last_run_at": self._drift["last_run_at"],
                "last_error": self._drift["last_error"],
                "finding_count": sum(
                    1
                    for item in assessments
                    if isinstance(item, Mapping) and item.get("state") == "warning"
                ),
            }

    def history_response(self) -> dict[str, object]:
        """Return bounded aggregates plus at most 96 downsampled points/metric."""

        summary = self.historian.dashboard_summary(
            metrics=self.history_metrics
        )
        comparisons = summary.get("trip_comparison", {}).get("metrics", {})
        windows = summary.get("windows", {})
        seven = windows.get("7d", {}).get("metrics", {})
        thirty = windows.get("30d", {}).get("metrics", {})
        trends: dict[str, object] = {}
        for metric in self.history_metrics:
            series = self.historian.metric_series(
                metric,
                window_seconds=24 * 60 * 60,
                max_points=96,
            )
            current = comparisons.get(metric, {}).get("current_trip")
            seven_metric = seven.get(metric)
            thirty_metric = thirty.get(metric)
            units = series.get("units") or []
            unit = units[0] if len(units) == 1 else None
            if unit is None:
                for candidate in (current, seven_metric, thirty_metric):
                    candidate_units = (
                        candidate.get("units")
                        if isinstance(candidate, Mapping)
                        else None
                    )
                    if isinstance(candidate_units, list) and len(candidate_units) == 1:
                        unit = candidate_units[0]
                        break
            trends[metric] = {
                "unit": unit,
                "current_trip": current,
                "prior_trips": comparisons.get(metric, {}).get("prior_trips"),
                "current_minus_prior_median": comparisons.get(metric, {}).get(
                    "current_minus_prior_median"
                ),
                "days_7": seven_metric,
                "days_30": thirty_metric,
                "sparkline": series.get("points", []),
                "series": {
                    key: series.get(key)
                    for key in (
                        "start_at",
                        "end_at",
                        "bucket_seconds",
                        "point_limit",
                        "mixed_provenance",
                        "series_basis",
                        "rollup_backlog",
                    )
                },
            }
        summary["metric_trends"] = trends
        with self._maintenance_lock:
            summary["maintenance_hook"] = json.loads(
                json.dumps(self._maintenance_hook)
            )
        summary["available"] = True
        summary["detail"] = (
            "Bounded, cache-only history; missing and stale observations remain "
            "explicit coverage gaps."
        )
        return summary

    def health_response(self) -> dict[str, object]:
        summary = self.warning_evaluator.evaluate()
        # New lists, never in-place extension: an evaluator may hand back the
        # same summary object on every call.
        existing = summary.get("assessments")
        existing = list(existing) if isinstance(existing, list) else []
        active = summary.get("active")
        active = list(active) if isinstance(active, list) else []
        known = {item.get("rule") for item in existing if isinstance(item, Mapping)}
        drift = [
            item for item in self._drift_assessments() if item.get("rule") not in known
        ]
        summary["assessments"] = [*existing, *drift]
        summary["active"] = [
            *active,
            *(copy.deepcopy(item) for item in drift if item.get("state") == "warning"),
        ]
        summary["drift"] = self.drift_status()
        try:
            summary["episodes"] = self.historian.advisory_summary()
        except (AttributeError, RuntimeError, ValueError) as exc:
            summary["episodes"] = _unavailable(
                "advisory_history",
                f"persisted advisory history is unavailable: {exc}",
            )
        try:
            summary["data_quality"] = self.historian.data_quality_summary()
        except (AttributeError, RuntimeError, ValueError) as exc:
            summary["data_quality"] = _unavailable(
                "data_quality_history",
                f"persisted data-quality history is unavailable: {exc}",
            )
        try:
            summary["usb_can_incidents"] = (
                self.historian.usb_can_incident_summary()
            )
        except (AttributeError, RuntimeError, ValueError) as exc:
            summary["usb_can_incidents"] = _unavailable(
                "usb_can_incident_history",
                f"persisted USB CAN incident history is unavailable: {exc}",
            )
        with self._advisory_lock:
            summary["evaluation_hook"] = json.loads(
                json.dumps(self._advisory_hook)
            )
        summary["notification_delivery"] = self.notification_dispatcher.status()
        summary["available"] = True
        summary["detail"] = (
            "History-relative advisory evidence only; this is not a diagnosis "
            "or an opaque health score."
        )
        from projects.vehicle_data.health_summary import health_overview
        return health_overview(summary)

    def dtc_response(self) -> dict[str, object]:
        """Saved parked, van and optional drive reads, never diagnostic I/O.

        ``in_vehicle_scan`` is additive: the Pi's groups, modules and coverage are unchanged, and
        the in-vehicle results (a ``19 02 0D`` status mask read by the van's own diagnostic
        client, harvested passively) are never merged into them here.  Neither part can start a
        diagnostic request. ``drive_reads`` is a separate, validated projection of
        bounded saved results, omitted when its file is absent.
        """

        payload = self._pi_dtc_response()
        payload["in_vehicle_scan"] = self._van_scan_response()
        drive = drive_reads_response(self.dtc_cache_path.with_name(RESULTS_FILENAME))
        if drive.get("reason") != "not_read":
            payload["drive_reads"] = drive
        return fit_response(payload, MAX_RESPONSE_BYTES)

    def _van_scan_response(self) -> dict[str, object]:
        """Read the harvester's bounded atomic cache; never perform diagnostic I/O."""

        path = self.van_scan_cache_path
        try:
            with path.open("rb") as handle:
                stat_result = os.fstat(handle.fileno())
                identity = (
                    int(stat_result.st_ino),
                    int(stat_result.st_mtime_ns),
                    int(stat_result.st_ctime_ns),
                    int(stat_result.st_size),
                )
                if identity == self._van_scan_identity and self._van_scan_payload is not None:
                    return copy.deepcopy(self._van_scan_payload)
                raw = handle.read(MAX_VAN_SCAN_CACHE_BYTES + 1)
        except FileNotFoundError:
            return {
                "available": False,
                "reason": "not_harvested",
                "detail": "No in-vehicle health check has been harvested yet.",
            }
        except OSError as exc:
            return {
                "available": False,
                "reason": "in_vehicle_scan_unavailable",
                "detail": f"in-vehicle scan cache read failed: {exc}",
            }
        if len(raw) > MAX_VAN_SCAN_CACHE_BYTES:
            return {
                "available": False,
                "reason": "in_vehicle_scan_unavailable",
                "detail": "in-vehicle scan cache exceeds its 256 KiB limit",
            }
        try:
            cache = validate_van_scan_cache(json.loads(raw))
        except (UnicodeDecodeError, json.JSONDecodeError, DtcCacheValidationError) as exc:
            return {
                "available": False,
                "reason": "in_vehicle_scan_unavailable",
                "detail": f"in-vehicle scan cache is invalid: {exc}",
            }
        modules = []
        for module in cache["modules"]:
            records = []
            for record in module["dtcs"]:
                records.append(
                    {
                        **record,
                        **describe_dtc(module["module_key"], record["fca_display"]),
                    }
                )
            modules.append({**module, "dtcs": records})
        payload = {
            "available": True,
            "acquisition": "passive_recording",
            "source": "in_vehicle_scan",
            "provenance": cache["provenance"],
            "tester_source": cache.get("tester_source"),
            "dtc_request": cache.get("dtc_request"),
            "status_mask_note": cache.get("status_mask_note"),
            "generated_at": cache.get("generated_at"),
            "scan_count": cache["scan_count"],
            "last_scan": cache["last_scan"],
            "modules": modules,
        }
        self._van_scan_identity = identity
        self._van_scan_payload = payload
        return copy.deepcopy(payload)

    def _pi_dtc_response(self) -> dict[str, object]:
        """Read one bounded atomic cache; never perform diagnostic I/O."""

        with self._dtc_lock:
            try:
                with self.dtc_cache_path.open("rb") as handle:
                    stat_result = os.fstat(handle.fileno())
                    if stat_result.st_size > MAX_DTC_CACHE_BYTES:
                        return _unavailable(
                            "dtc_cache",
                            "saved DTC cache exceeds the broker's one-megabyte limit",
                        )
                    identity = (
                        int(stat_result.st_ino),
                        int(stat_result.st_mtime_ns),
                        int(stat_result.st_ctime_ns),
                        int(stat_result.st_size),
                    )
                    if (
                        identity == self._dtc_identity
                        and self._dtc_payload is not None
                    ):
                        return json.loads(json.dumps(self._dtc_payload))
                    raw = handle.read(MAX_DTC_CACHE_BYTES + 1)
                if len(raw) > MAX_DTC_CACHE_BYTES:
                    return _unavailable(
                        "dtc_cache",
                        "saved DTC cache exceeds the broker's one-megabyte limit",
                    )
                payload = _validate_dtc_cache(json.loads(raw))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                return _unavailable("dtc_cache", f"saved DTC cache is invalid: {exc}")
            except DtcCacheValidationError as exc:
                return _unavailable(
                    "dtc_cache", f"saved DTC cache schema is invalid: {exc}"
                )
            payload["available"] = True
            payload["acquisition"] = "cache_only"
            described = 0
            description_total = 0
            for entries in payload["groups"].values():
                for record in entries:
                    description = describe_dtc(
                        record.get("module_key"),
                        record.get("fca_display"),
                    )
                    record.update(description)
                    description_total += 1
                    if description["description_reviewed"]:
                        described += 1
            payload["description_catalog"] = {
                "scope": "reporting_module_and_fca_display_code",
                "reviewed_records": described,
                "returned_records": description_total,
                "sources": (
                    "Reviewed short titles from the local 2022 ProMaster OEM "
                    "service information and repository-verified vehicle findings"
                ),
                "detail": (
                    "A DTC title explains the code definition; it is not a diagnosis "
                    "or proof of current vehicle state."
                ),
            }
            payload.setdefault(
                "detail",
                "Saved ReadDTCInformation results only; this endpoint cannot scan or clear.",
            )
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            ).encode()
            if len(encoded) >= MAX_RESPONSE_BYTES:
                return _unavailable(
                    "dtc_cache",
                    "saved DTC cache response exceeds the broker transport limit",
                )
            self._dtc_identity = identity
            self._dtc_payload = payload
            return json.loads(encoded)


__all__ = (
    "AdvisoryNotificationDispatcher",
    "AdvisoryNotificationSink",
    "DEFAULT_HISTORY_METRICS",
    "DisabledAdvisoryNotificationSink",
    "DTC_CACHE_SCHEMA_VERSION",
    "DtcCacheValidationError",
    "MAINTENANCE_CHECK_INTERVAL_SECONDS",
    "MAX_VAN_SCAN_CACHE_BYTES",
    "VAN_SCAN_CACHE_NAME",
    "MAX_DTC_CACHE_BYTES",
    "TelemetryInsights",
)
