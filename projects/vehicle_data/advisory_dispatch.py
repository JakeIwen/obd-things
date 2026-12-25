"""Deliver persisted advisory notifications from the historian's outbox to one sink.

The dispatcher marks each row delivered or failed; which rows are due is the historian's policy.
The ntfy sink is in ``notifications.py``.  This module has no CAN access.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import threading
from typing import Mapping, Protocol

from projects.vehicle_data.historian import TelemetryHistorian


MAX_DELIVERY_ERROR_CHARS = 1000


class AdvisoryNotificationSink(Protocol):
    """Optional delivery boundary; no external sink is implemented here."""

    enabled: bool

    def deliver(self, payload: Mapping[str, object]) -> None: ...


class DisabledAdvisoryNotificationSink:
    """Safe default which cannot perform an external notification."""

    enabled = False

    def deliver(self, payload: Mapping[str, object]) -> None:
        raise RuntimeError("advisory notification delivery is disabled")


class AdvisoryNotificationDispatcher:
    """Drain persisted, deduplicated outbox rows only when explicitly enabled."""

    def __init__(
        self,
        historian: TelemetryHistorian,
        *,
        sink: AdvisoryNotificationSink | None = None,
        enabled: bool = False,
    ) -> None:
        self.historian = historian
        self.sink = sink or DisabledAdvisoryNotificationSink()
        self.enabled = bool(enabled and self.sink.enabled)
        self._lock = threading.Lock()
        self._dispatch_lock = threading.Lock()
        self._status: dict[str, object] = {
            "enabled": self.enabled,
            "sink": type(self.sink).__name__,
            "last_attempt_at": None,
            "last_delivered": 0,
            "last_failed": 0,
            "last_error": None,
        }

    def status(self) -> dict[str, object]:
        with self._lock:
            return json.loads(json.dumps(self._status))

    def dispatch(
        self,
        *,
        at: datetime | None = None,
        limit: int = 10,
    ) -> dict[str, object]:
        # Serialize the complete claim-by-query/deliver/mark cycle.  Without
        # this boundary, two callers can fetch the same pending row and both
        # invoke an external sink before either marks it delivered.
        with self._dispatch_lock:
            return self._dispatch_once(at=at, limit=limit)

    @staticmethod
    def _delivery_error(exc: Exception) -> str:
        detail = f"{type(exc).__name__}: {exc}"
        if len(detail) > MAX_DELIVERY_ERROR_CHARS:
            detail = detail[: MAX_DELIVERY_ERROR_CHARS - 1] + "…"
        return detail

    def _dispatch_once(
        self,
        *,
        at: datetime | None = None,
        limit: int = 10,
    ) -> dict[str, object]:
        moment = at or datetime.now(timezone.utc)
        attempted_at = moment.astimezone(timezone.utc).isoformat()
        if not self.enabled:
            with self._lock:
                self._status.update(
                    {
                        "last_attempt_at": attempted_at,
                        "last_delivered": 0,
                        "last_failed": 0,
                        "last_error": "delivery_disabled",
                    }
                )
            return self.status()
        delivered = 0
        failed = 0
        last_error = None
        for item in self.historian.pending_advisory_notifications(
            at=moment,
            limit=limit,
        ):
            try:
                self.sink.deliver(item["payload"])
            except Exception as exc:
                failed += 1
                last_error = self._delivery_error(exc)
                self.historian.mark_advisory_notification_failed(
                    int(item["id"]),
                    error=last_error,
                    attempted_at=moment,
                )
            else:
                delivered += 1
                self.historian.mark_advisory_notification_delivered(
                    int(item["id"]),
                    delivered_at=moment,
                )
        with self._lock:
            self._status.update(
                {
                    "last_attempt_at": attempted_at,
                    "last_delivered": delivered,
                    "last_failed": failed,
                    "last_error": last_error,
                }
            )
        return self.status()
