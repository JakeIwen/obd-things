"""Free-space gate of the drive recorder between drives.

Low disk space is a condition to wait out, not a crash: exiting on it made every
later drive fail until systemd gave up, with nobody told.  ``StorageGate`` keeps
the daemon waiting, says so by phone once per episode, and lets it resume by
itself when space returns.  The episode is kept in a small file, so restarting
the service does not repeat an alert.

This module only reads free space.  ``disk_fill_alerts`` warns earlier, at every
GB, and ``recording_retention`` keeps the recordings under their size cap.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
from typing import Callable

from lib import capture_pipeline as capture
from lib.timeutil import utc_now
from projects.vehicle_data.notifications import NtfyAdvisoryNotificationSink

GIB = 1024**3
# A drive starts only with this much above the soft floor, because crossing the
# floor mid-drive ends all three buses.  A 2.5-hour drive wrote 0.5 GiB.
START_HEADROOM_BYTES = 1 * GIB
# Space must clear the start line by this much before a new episode can alert.
REARM_BYTES = 1 * GIB

# The host helper queues the message on disk when the server does not answer.
# Killing it earlier would lose the alert, and nothing is recording meanwhile.
NOTIFY_TIMEOUT_SECONDS = 30.0
NOTIFY_RETRY_SECONDS = 600.0

Notify = Callable[[str, str, str], None]


class StorageGate:
    """Decide whether a drive may start, and announce low space once per episode."""

    def __init__(
        self,
        out_root: Path,
        required_mount: Path,
        policy: capture.DiskPolicy,
        *,
        episode_path: Path,
        notify: Notify | None = None,
        mount_check: Callable[[Path, Path], object] = capture.require_writable_mount,
        disk_free: Callable[[Path], int] = capture.available_bytes,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.out_root = out_root
        self.required_mount = required_mount
        self.start_bytes = policy.soft_free_bytes + START_HEADROOM_BYTES
        self.episode_path = episode_path
        self.notify = notify
        self.mount_check = mount_check
        self.disk_free = disk_free
        self.monotonic = monotonic
        self._blocked_detail: str | None = None
        self._announced = self._load_announced()
        self._retry_at = 0.0

    def blocked_detail(self) -> str | None:
        """Why no drive can be recorded now, worded once per episode; else None."""
        free = self._free_bytes()
        if free is None or free > self.start_bytes:
            self._blocked_detail = None
            if free is not None and free > self.start_bytes + REARM_BYTES:
                self._set_announced(False)
            return None
        if self._blocked_detail is None:
            self._blocked_detail = (
                f"recording paused: {free / GIB:.1f} GiB free under {self.out_root}, "
                f"a drive needs more than {self.start_bytes / GIB:.1f} GiB"
            )
        self._announce(
            "Drive recorder paused",
            f"Drives are not being recorded: {free / GIB:.1f} GiB free, "
            f"needs {self.start_bytes / GIB:.1f} GiB",
            "Free space on EXFAT512; recording resumes by itself",
        )
        return self._blocked_detail

    def _free_bytes(self) -> int | None:
        """Free space on the recording disk, or None for the recorder's own checks.

        With the disk unmounted, the number would describe the SD card under the
        mount point.  A missing output folder on the mounted disk is fine.
        """
        try:
            self.mount_check(self.out_root, self.required_mount)
            return self.disk_free(self.out_root)
        except (OSError, capture.CaptureError):
            return None

    def _announce(self, title: str, reason: str, action: str) -> None:
        if (
            self.notify is None
            or self._announced
            or self.monotonic() < self._retry_at
        ):
            return
        try:
            self.notify(title, reason, action)
        except Exception as exc:  # An undelivered alert must never stop recording.
            self._retry_at = self.monotonic() + NOTIFY_RETRY_SECONDS
            print(f"{utc_now()} storage alert not delivered: {exc}", flush=True)
            return
        self._set_announced(True)

    def _load_announced(self) -> bool:
        try:
            return "blocked" in json.loads(
                self.episode_path.read_text(encoding="utf-8")
            )["announced"]
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _set_announced(self, announced: bool) -> None:
        if announced == self._announced:
            return
        self._announced = announced
        try:
            capture.atomic_write_json(
                self.episode_path, {"announced": ["blocked"] if announced else []}
            )
        except OSError as exc:
            print(f"{utc_now()} storage alert record not saved: {exc}", flush=True)


def ntfy_notifier(topic: str, *, run=subprocess.run) -> Notify:
    """Send through the same host ntfy helper and wording rules as the broker's alerts."""
    sink = NtfyAdvisoryNotificationSink(
        topic, run=run, timeout_seconds=NOTIFY_TIMEOUT_SECONDS
    )

    def notify(title: str, reason: str, action: str) -> None:
        sink.deliver(
            {
                "advisory": True,
                "state": "warning",
                "tier": 1,
                "category": "can_infrastructure",
                "title": title,
                "evaluated_at": utc_now(),
                "assessment": {"reason": reason, "action": action},
            }
        )

    return notify
