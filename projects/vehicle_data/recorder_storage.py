"""Free-space gate of the drive recorder between drives.

Low disk space is a condition to wait out, not a crash: the recorder fills its
own disk, so exiting on it made every later drive fail until systemd gave up,
with nobody told.  ``StorageGate`` keeps the daemon waiting, says so by phone
once per episode, and lets it resume by itself when space returns.  It warns
earlier too, while drives still record.

This module only reads free space.  It never deletes a recording: raw vehicle
captures have no automatic deletion (docs/data-archive.md).
"""

from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Callable

from lib import capture_pipeline as capture
from lib.timeutil import utc_now
from projects.vehicle_data.notifications import NtfyAdvisoryNotificationSink

GIB = 1024**3
# A drive starts only with this much above the soft floor, because crossing the
# floor mid-drive ends all three buses.  A 2.5-hour drive wrote 0.5 GiB.
START_HEADROOM_BYTES = 1 * GIB
# Warn while this much is left above the start line: about three weeks of driving.
LOW_SPACE_BYTES = 2 * GIB
# Space must clear the warning line by this much before a new episode can alert.
REARM_BYTES = 1 * GIB

Notify = Callable[[str, str, str], None]


class StorageGate:
    """Decide whether a drive may start, and announce low space once per episode."""

    def __init__(
        self,
        out_root: Path,
        policy: capture.DiskPolicy,
        *,
        notify: Notify | None = None,
        disk_free: Callable[[Path], int] = capture.available_bytes,
    ) -> None:
        self.out_root = out_root
        self.start_bytes = policy.soft_free_bytes + START_HEADROOM_BYTES
        self.warn_bytes = self.start_bytes + LOW_SPACE_BYTES
        self.notify = notify
        self.disk_free = disk_free
        self._blocked_detail: str | None = None
        self._announced: set[str] = set()

    def blocked_detail(self) -> str | None:
        """Why no drive can be recorded now, worded once per episode; else None."""
        try:
            # With the disk unmounted, free space would be read from the SD card
            # below the mount point; the recorder's own mount check reports that.
            if not self.out_root.is_dir():
                return None
            free = self.disk_free(self.out_root)
        except (OSError, capture.CaptureError):
            return None
        if free <= self.start_bytes:
            if self._blocked_detail is None:
                self._blocked_detail = (
                    f"recording paused: {free / GIB:.1f} GiB free under {self.out_root}, "
                    f"a drive needs more than {self.start_bytes / GIB:.1f} GiB"
                )
            self._announce(
                "blocked",
                "Drive recorder paused",
                f"Drives are not being recorded: {free / GIB:.1f} GiB free, "
                f"needs {self.start_bytes / GIB:.1f} GiB",
                "Free space on EXFAT512; recording resumes by itself",
            )
            return self._blocked_detail
        self._blocked_detail = None
        if free <= self.warn_bytes:
            self._announce(
                "low",
                "Drive recorder disk is filling up",
                f"{(free - self.start_bytes) / GIB:.1f} GiB left before drives "
                "stop being recorded",
                "Free space on EXFAT512",
            )
        elif free > self.warn_bytes + REARM_BYTES:
            self._announced.clear()
        return None

    def _announce(self, level: str, title: str, reason: str, action: str) -> None:
        if level in self._announced:
            return
        # A paused recorder needs no second, milder message about the same disk.
        self._announced.update({level, "low"})
        if self.notify is None:
            return
        try:
            self.notify(title, reason, action)
        except Exception as exc:  # An undelivered alert must never stop recording.
            print(f"{utc_now()} storage alert not delivered: {exc}", flush=True)


def ntfy_notifier(topic: str, *, run=subprocess.run) -> Notify:
    """Send through the same host ntfy helper and wording rules as the broker's alerts."""
    sink = NtfyAdvisoryNotificationSink(topic, run=run)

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
