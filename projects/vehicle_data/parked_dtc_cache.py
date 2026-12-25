"""Validate the saved parked DTC cache (``dtc-cache.json``) before the dashboard shows it.

``insights.py`` reads the file and builds the response; this module only checks the decoded
payload against its compact schema and has no file, network or CAN access.
"""

from __future__ import annotations

import re
from typing import Mapping

from lib.modules import MODULES
from lib.timeutil import nonnegative_int as _nonnegative_int
from projects.vehicle_data.dtc_cache_validation import HEX_BYTE, DtcCacheValidationError, timestamp_or_none


DTC_CACHE_SCHEMA_VERSION = 2
DTC_GROUPS = (
    "current",
    "pending",
    "confirmed_history",
    "incomplete_only",
    "other",
)
DTC_AVAILABILITY = frozenset(("available", "unavailable", "never_scanned"))
DTC_RESULT_STATES = frozenset(
    (
        "dtcs_present",
        "no_dtcs",
        "status_coverage_incomplete",
        "unavailable",
        "never_scanned",
    )
)
DTC_OBSERVATION_STATES = frozenset(
    (
        "observed_in_latest_success",
        "stale_after_unavailable_attempt",
        "retained_incompatible_status_mask",
    )
)
_RAW_DTC = re.compile(r"[0-9A-F]{6}\Z")

_COVERAGE_KEYS = frozenset(
    (
        "total_modules",
        "available_modules",
        "unavailable_modules",
        "never_scanned_modules",
        "modules_with_dtcs",
        "modules_no_dtcs",
        "modules_status_coverage_incomplete",
        "modules_with_last_known_dtcs",
        "last_attempt_at",
        "last_success_at",
    )
)
_MODULE_KEYS = frozenset(
    (
        "module_key",
        "module_name",
        "logical_bus",
        "resolved_channel",
        "bitrate",
        "availability",
        "result_state",
        "unavailable_reason",
        "last_attempt_at",
        "last_success_at",
        "successful_scans",
        "unavailable_scans",
        "consecutive_unavailable",
        "last_success_dtc_count",
        "status_availability_mask",
        "absence_authoritative",
    )
)
_DTC_RECORD_KEYS = frozenset(
    (
        "module_key",
        "module_name",
        "logical_bus",
        "resolved_channel",
        "module_availability",
        "module_result_state",
        "latest_attempt_successful",
        "last_attempt_at",
        "last_success_at",
        "raw_dtc",
        "fca_display",
        "status",
        "status_flags",
        "display_group",
        "current",
        "pending",
        "confirmed",
        "warning_indicator_requested",
        "incomplete_only",
        "present",
        "observation_state",
        "status_availability_mask",
        "first_seen_at",
        "last_seen_at",
        "observation_count",
        "episode_count",
        "recurrence_count",
        "status_changed_at",
        "resolved_at",
    )
)


def _exact_keys(value: object, expected: frozenset[str], label: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise DtcCacheValidationError(f"{label} must be an object")
    actual = frozenset(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise DtcCacheValidationError(
            f"{label} fields do not match schema-v2 "
            f"(missing={missing}, extra={extra})"
        )
    return value


def _validate_module_identity(
    row: Mapping,
    *,
    index: int,
    expected_modules: frozenset[str],
    by_key: Mapping[str, Mapping],
) -> str:
    module_key = row["module_key"]
    if not isinstance(module_key, str) or module_key not in expected_modules:
        raise DtcCacheValidationError(
            f"modules[{index}].module_key is not a registry module"
        )
    if module_key in by_key:
        raise DtcCacheValidationError(f"duplicate module row {module_key!r}")
    registry = MODULES[module_key]
    if row["logical_bus"] != registry.bus or row["bitrate"] != registry.bitrate:
        raise DtcCacheValidationError(
            f"module row {module_key!r} does not match registry bus/bitrate"
        )
    if not isinstance(row["module_name"], str) or not row["module_name"].strip():
        raise DtcCacheValidationError(f"module row {module_key!r} has no name")
    if row["resolved_channel"] is not None and (
        not isinstance(row["resolved_channel"], str)
        or not row["resolved_channel"]
    ):
        raise DtcCacheValidationError(
            f"module row {module_key!r} has an invalid resolved channel"
        )
    return module_key


def _validate_module_result_fields(
    row: Mapping,
    *,
    module_key: str,
) -> tuple[object, object, object, object, object]:
    availability = row["availability"]
    result_state = row["result_state"]
    if availability not in DTC_AVAILABILITY or result_state not in DTC_RESULT_STATES:
        raise DtcCacheValidationError(
            f"module row {module_key!r} has an unknown availability/result state"
        )
    expected_results = {
        "never_scanned": {"never_scanned"},
        "unavailable": {"unavailable"},
        "available": {
            "dtcs_present",
            "no_dtcs",
            "status_coverage_incomplete",
        },
    }
    if result_state not in expected_results[availability]:
        raise DtcCacheValidationError(
            f"module row {module_key!r} has inconsistent availability/result state"
        )
    for field in (
        "successful_scans",
        "unavailable_scans",
        "consecutive_unavailable",
    ):
        if not _nonnegative_int(row[field]):
            raise DtcCacheValidationError(
                f"module row {module_key!r}.{field} must be nonnegative"
            )
    if not timestamp_or_none(row["last_attempt_at"]) or not timestamp_or_none(
        row["last_success_at"]
    ):
        raise DtcCacheValidationError(
            f"module row {module_key!r} has an invalid timestamp"
        )
    dtc_count = row["last_success_dtc_count"]
    if dtc_count is not None and not _nonnegative_int(dtc_count):
        raise DtcCacheValidationError(
            f"module row {module_key!r} has an invalid last DTC count"
        )
    mask = row["status_availability_mask"]
    if mask is not None and (
        not isinstance(mask, str) or HEX_BYTE.fullmatch(mask) is None
    ):
        raise DtcCacheValidationError(
            f"module row {module_key!r} has an invalid status mask"
        )
    if not isinstance(row["absence_authoritative"], bool):
        raise DtcCacheValidationError(
            f"module row {module_key!r}.absence_authoritative must be boolean"
        )
    return availability, result_state, dtc_count, mask, row["successful_scans"]


def _validate_module_state_consistency(
    row: Mapping,
    *,
    module_key: str,
    availability: object,
    result_state: object,
    dtc_count: object,
    mask: object,
    successful_scans: object,
) -> None:
    if successful_scans == 0:
        if row["last_success_at"] is not None or dtc_count is not None or mask is not None:
            raise DtcCacheValidationError(
                f"module row {module_key!r} claims success fields without a success"
            )
    elif row["last_success_at"] is None or mask is None or dtc_count is None:
        raise DtcCacheValidationError(
            f"module row {module_key!r} is missing its successful result fields"
        )
    if availability == "never_scanned":
        if (
            row["last_attempt_at"] is not None
            or successful_scans != 0
            or row["unavailable_scans"] != 0
            or row["unavailable_reason"] is not None
            or row["absence_authoritative"]
        ):
            raise DtcCacheValidationError(
                f"never-scanned module row {module_key!r} contains scan state"
            )
    else:
        if row["last_attempt_at"] is None:
            raise DtcCacheValidationError(
                f"module row {module_key!r} has no latest attempt timestamp"
            )
        if availability == "unavailable":
            if not isinstance(row["unavailable_reason"], str) or not row[
                "unavailable_reason"
            ]:
                raise DtcCacheValidationError(
                    f"unavailable module row {module_key!r} has no reason"
                )
        elif row["unavailable_reason"] is not None:
            raise DtcCacheValidationError(
                f"available module row {module_key!r} has an unavailable reason"
            )
    if result_state == "no_dtcs" and (
        dtc_count != 0 or not row["absence_authoritative"]
    ):
        raise DtcCacheValidationError(
            f"module row {module_key!r} does not prove authoritative zero DTCs"
        )
    if result_state == "status_coverage_incomplete" and (
        dtc_count != 0 or row["absence_authoritative"]
    ):
        raise DtcCacheValidationError(
            f"module row {module_key!r} misstates incomplete status coverage"
        )
    if result_state == "dtcs_present" and (
        not isinstance(dtc_count, int) or dtc_count <= 0
    ):
        raise DtcCacheValidationError(
            f"module row {module_key!r} has no positive DTC count"
        )


def _validate_module_rows(rows: object) -> dict[str, Mapping]:
    if not isinstance(rows, list):
        raise DtcCacheValidationError("modules must be an array")
    expected_modules = frozenset(MODULES)
    if len(rows) != len(expected_modules):
        raise DtcCacheValidationError(
            f"modules must contain all {len(expected_modules)} registry rows"
        )
    by_key: dict[str, Mapping] = {}
    for index, candidate in enumerate(rows):
        row = _exact_keys(candidate, _MODULE_KEYS, f"modules[{index}]")
        module_key = _validate_module_identity(
            row,
            index=index,
            expected_modules=expected_modules,
            by_key=by_key,
        )
        availability, result_state, dtc_count, mask, successful_scans = (
            _validate_module_result_fields(row, module_key=module_key)
        )
        _validate_module_state_consistency(
            row,
            module_key=module_key,
            availability=availability,
            result_state=result_state,
            dtc_count=dtc_count,
            mask=mask,
            successful_scans=successful_scans,
        )
        by_key[module_key] = row
    if frozenset(by_key) != expected_modules:
        raise DtcCacheValidationError("modules do not cover the complete registry")
    return by_key


def _validated_dtc_record_module(
    candidate: object,
    *,
    group: str,
    index: int,
    modules: Mapping[str, Mapping],
) -> tuple[Mapping, Mapping]:
    record = _exact_keys(candidate, _DTC_RECORD_KEYS, f"groups.{group}[{index}]")
    module_key = record["module_key"]
    module = modules.get(module_key) if isinstance(module_key, str) else None
    if module is None:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] references an unknown module"
        )
    for field, module_field in (
        ("module_name", "module_name"),
        ("logical_bus", "logical_bus"),
        ("resolved_channel", "resolved_channel"),
        ("module_availability", "availability"),
        ("module_result_state", "result_state"),
        ("last_attempt_at", "last_attempt_at"),
        ("last_success_at", "last_success_at"),
    ):
        if record[field] != module[module_field]:
            raise DtcCacheValidationError(
                f"groups.{group}[{index}].{field} disagrees with its module row"
            )
    if record["latest_attempt_successful"] is not (
        module["availability"] == "available"
    ):
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] has inconsistent latest-attempt state"
        )
    return record, module


def _validate_dtc_status_fields(record: Mapping, *, group: str, index: int) -> None:
    if not isinstance(record["raw_dtc"], str) or _RAW_DTC.fullmatch(
        record["raw_dtc"]
    ) is None:
        raise DtcCacheValidationError(f"groups.{group}[{index}] has an invalid DTC")
    if not isinstance(record["status"], str) or HEX_BYTE.fullmatch(
        record["status"]
    ) is None:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] has an invalid status byte"
        )
    if not isinstance(record["status_flags"], list) or not all(
        isinstance(flag, str) for flag in record["status_flags"]
    ):
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] has invalid status flags"
        )
    for field in (
        "current",
        "pending",
        "confirmed",
        "warning_indicator_requested",
        "incomplete_only",
        "present",
    ):
        if not isinstance(record[field], bool):
            raise DtcCacheValidationError(
                f"groups.{group}[{index}].{field} must be boolean"
            )
    if record["present"] is not True:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] is not a present saved state"
        )


def _validate_dtc_observation_state(
    record: Mapping,
    module: Mapping,
    *,
    group: str,
    index: int,
) -> None:
    observation_state = record["observation_state"]
    if observation_state not in DTC_OBSERVATION_STATES:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] has an unknown observation state"
        )
    if observation_state == "stale_after_unavailable_attempt" and module[
        "availability"
    ] != "unavailable":
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] stale state disagrees with module availability"
        )
    if observation_state != "stale_after_unavailable_attempt" and module[
        "availability"
    ] != "available":
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] observation state requires an available module"
        )


def _validate_dtc_grouping(record: Mapping, *, group: str, index: int) -> None:
    expected_display_group = group if group != "other" else None
    if expected_display_group is not None and record["display_group"] != expected_display_group:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] has the wrong display group"
        )
    if group == "other" and record["display_group"] in DTC_GROUPS[:-1]:
        raise DtcCacheValidationError(
            f"groups.other[{index}] contains a standard grouped record"
        )
    semantic_flag = {
        "current": "current",
        "pending": "pending",
        "confirmed_history": "confirmed",
        "incomplete_only": "incomplete_only",
    }.get(group)
    if semantic_flag is not None and record[semantic_flag] is not True:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] lacks its grouping status bit"
        )


def _validate_dtc_history_fields(record: Mapping, *, group: str, index: int) -> None:
    mask = record["status_availability_mask"]
    if not isinstance(mask, str) or HEX_BYTE.fullmatch(mask) is None:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] has an invalid status mask"
        )
    for field in ("first_seen_at", "last_seen_at", "status_changed_at"):
        if not isinstance(record[field], str) or not record[field].strip():
            raise DtcCacheValidationError(
                f"groups.{group}[{index}].{field} is not a timestamp"
            )
    if record["resolved_at"] is not None:
        raise DtcCacheValidationError(
            f"groups.{group}[{index}] unexpectedly contains a resolved record"
        )
    for field in ("observation_count", "episode_count", "recurrence_count"):
        if not _nonnegative_int(record[field]):
            raise DtcCacheValidationError(
                f"groups.{group}[{index}].{field} must be nonnegative"
            )


def _validate_dtc_record(
    candidate: object,
    *,
    group: str,
    index: int,
    modules: Mapping[str, Mapping],
) -> None:
    record, module = _validated_dtc_record_module(
        candidate,
        group=group,
        index=index,
        modules=modules,
    )
    _validate_dtc_status_fields(record, group=group, index=index)
    _validate_dtc_observation_state(
        record,
        module,
        group=group,
        index=index,
    )
    _validate_dtc_grouping(record, group=group, index=index)
    _validate_dtc_history_fields(record, group=group, index=index)


def _validated_dtc_cache_header(payload: object) -> tuple[dict, int]:
    if not isinstance(payload, dict):
        raise DtcCacheValidationError("saved DTC cache root is not a JSON object")
    required_top_level = frozenset(
        (
            "schema_version",
            "generated_at",
            "acquisition",
            "compact",
            "per_group_limit",
            "group_counts",
            "group_returned_counts",
            "groups_truncated",
            "coverage",
            "groups",
            "modules",
        )
    )
    _exact_keys(payload, required_top_level, "saved DTC cache")
    if payload["schema_version"] != DTC_CACHE_SCHEMA_VERSION:
        raise DtcCacheValidationError("saved DTC cache is not schema version 2")
    if payload["acquisition"] != "cache_only" or payload["compact"] is not True:
        raise DtcCacheValidationError("saved DTC cache is not a compact cache-only summary")
    if not timestamp_or_none(payload["generated_at"]) or payload["generated_at"] is None:
        raise DtcCacheValidationError("saved DTC cache has no generation timestamp")
    limit = payload["per_group_limit"]
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise DtcCacheValidationError("saved DTC cache has an invalid group limit")
    return payload, limit


def _validated_dtc_groups(
    payload: Mapping,
    *,
    limit: int,
) -> tuple[Mapping, Mapping, Mapping, dict[str, Mapping]]:
    groups = _exact_keys(payload["groups"], frozenset(DTC_GROUPS), "groups")
    counts = _exact_keys(
        payload["group_counts"], frozenset(DTC_GROUPS), "group_counts"
    )
    returned = _exact_keys(
        payload["group_returned_counts"],
        frozenset(DTC_GROUPS),
        "group_returned_counts",
    )
    modules = _validate_module_rows(payload["modules"])
    for group in DTC_GROUPS:
        entries = groups[group]
        if not isinstance(entries, list):
            raise DtcCacheValidationError(f"groups.{group} must be an array")
        if not _nonnegative_int(counts[group]) or not _nonnegative_int(returned[group]):
            raise DtcCacheValidationError(f"{group} counts must be nonnegative integers")
        if returned[group] != len(entries) or returned[group] > counts[group]:
            raise DtcCacheValidationError(f"{group} returned count does not match its records")
        if returned[group] > limit:
            raise DtcCacheValidationError(f"groups.{group} exceeds the compact limit")
        for index, record in enumerate(entries):
            _validate_dtc_record(record, group=group, index=index, modules=modules)
    expected_truncated = any(returned[group] < counts[group] for group in DTC_GROUPS)
    if not isinstance(payload["groups_truncated"], bool) or payload[
        "groups_truncated"
    ] != expected_truncated:
        raise DtcCacheValidationError("groups_truncated does not match group counts")
    return groups, counts, returned, modules


def _validate_dtc_coverage(
    payload: Mapping,
    *,
    groups: Mapping,
    modules: Mapping[str, Mapping],
) -> None:
    coverage = _exact_keys(payload["coverage"], _COVERAGE_KEYS, "coverage")
    for field in _COVERAGE_KEYS - {"last_attempt_at", "last_success_at"}:
        if not _nonnegative_int(coverage[field]):
            raise DtcCacheValidationError(f"coverage.{field} must be nonnegative")
    if not timestamp_or_none(coverage["last_attempt_at"]) or not timestamp_or_none(
        coverage["last_success_at"]
    ):
        raise DtcCacheValidationError("coverage timestamps are invalid")
    module_rows = list(modules.values())
    expected_coverage = {
        "total_modules": len(module_rows),
        "available_modules": sum(row["availability"] == "available" for row in module_rows),
        "unavailable_modules": sum(
            row["availability"] == "unavailable" for row in module_rows
        ),
        "never_scanned_modules": sum(
            row["availability"] == "never_scanned" for row in module_rows
        ),
        "modules_with_dtcs": sum(
            row["result_state"] == "dtcs_present" for row in module_rows
        ),
        "modules_no_dtcs": sum(
            row["result_state"] == "no_dtcs" for row in module_rows
        ),
        "modules_status_coverage_incomplete": sum(
            row["result_state"] == "status_coverage_incomplete" for row in module_rows
        ),
    }
    for field, expected in expected_coverage.items():
        if coverage[field] != expected:
            raise DtcCacheValidationError(
                f"coverage.{field} does not match the module rows"
            )
    if coverage["modules_with_last_known_dtcs"] > len(module_rows):
        raise DtcCacheValidationError(
            "coverage.modules_with_last_known_dtcs exceeds total modules"
        )
    attempt_times = [row["last_attempt_at"] for row in module_rows if row["last_attempt_at"]]
    success_times = [row["last_success_at"] for row in module_rows if row["last_success_at"]]
    if coverage["last_attempt_at"] != (max(attempt_times) if attempt_times else None):
        raise DtcCacheValidationError("coverage.last_attempt_at does not match module rows")
    if coverage["last_success_at"] != (max(success_times) if success_times else None):
        raise DtcCacheValidationError("coverage.last_success_at does not match module rows")
    returned_modules = {
        record["module_key"]
        for group in DTC_GROUPS
        for record in groups[group]
    }
    if len(returned_modules) > coverage["modules_with_last_known_dtcs"]:
        raise DtcCacheValidationError(
            "returned DTC records exceed modules with last-known DTC state"
        )


def _validate_dtc_cache(payload: object) -> dict[str, object]:
    validated, limit = _validated_dtc_cache_header(payload)
    groups, _counts, _returned, modules = _validated_dtc_groups(
        validated,
        limit=limit,
    )
    _validate_dtc_coverage(
        validated,
        groups=groups,
        modules=modules,
    )
    return validated
