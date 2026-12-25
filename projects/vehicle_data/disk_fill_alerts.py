"""Tell the owner at every GB when the recording disk is nearly full, and what is filling it.

Runs from a timer, apart from the drive recorder, so it also works while a drive records or the
recorder is down.  It names the folders that grew most, because the recordings are capped
(``recording_retention``) and the cause is usually something else.  Reads sizes only.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Callable, Mapping, Sequence

from lib.reports import atomic_json
from projects.vehicle_data.drive_recorder import DEFAULT_OUT_ROOT, DEFAULT_REQUIRED_MOUNT
from projects.vehicle_data.notifications import FORBIDDEN_WORDS_RE
from projects.vehicle_data.recorder_storage import Notify, ntfy_notifier
from projects.vehicle_data.recording_retention import CAP_BYTES, GB

REPO = Path(__file__).resolve().parents[2]
DEFAULT_STATE = REPO / "tmp" / "vehicle_data" / "disk-fill-alerts.json"
SENDER = "van-disk-fill-alert on vanpi"

QUIET_LEVEL = 16  # Whole GB free; the first alert comes below this.
REARM_LEVELS = 2  # Space must rise this many GB above the last alert to allow a repeat.
SNAPSHOT_EVERY = timedelta(hours=23)
SNAPSHOTS_KEPT = 8  # A week of growth plus today.
NAMED_FOLDERS = 3
SMALLEST_GROWTH = GB // 10
DU_TIMEOUT_SECONDS = 120.0
LOOSE_FILES = "loose files"


class DeliveryError(RuntimeError):
    """The alert did not go out; the next run tries again."""


def folder_sizes(mount: Path, *, run=subprocess.run) -> dict[str, int]:
    """Allocated bytes of each top-level folder, with files outside any folder as one entry."""
    done = run(
        ["du", "-0", "-x", "-B1", "--max-depth=1", str(mount)],
        capture_output=True, text=True, timeout=DU_TIMEOUT_SECONDS, check=False,
    )
    sizes = {}
    for row in done.stdout.split("\0"):
        size, _tab, path = row.partition("\t")
        if path:
            sizes[path] = int(size)
    total = sizes.pop(str(mount), None)
    if total is None:
        raise RuntimeError(f"du could not size {mount}: {done.stderr.strip()[:200]}")
    named = {Path(path).name: size for path, size in sizes.items()}
    return {**named, LOOSE_FILES: total - sum(named.values())}


def load_state(path: Path) -> dict[str, object]:
    """Last alert level and daily folder sizes.  A damaged file starts over: one repeat at worst."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return {
            "alerted_level": int(state["alerted_level"]),
            "snapshots": [
                {
                    "at": datetime.fromisoformat(item["at"]).isoformat(),
                    "sizes": {str(name): int(size) for name, size in item["sizes"].items()},
                }
                for item in state["snapshots"]
            ],
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"alerted_level": QUIET_LEVEL, "snapshots": []}


def cause(sizes: Mapping[str, int], snapshots: Sequence[Mapping], now: datetime) -> str:
    """Name the folders that grew most since the oldest snapshot, else the largest ones."""

    def listed(amounts: Mapping[str, int], sign: str) -> str:
        top = sorted(amounts.items(), key=lambda item: -item[1])[:NAMED_FOLDERS]
        # The message template drops a whole line that holds one of its banned words.
        return ", ".join(
            f"{'another folder' if FORBIDDEN_WORDS_RE.search(name) else name} {sign}{size / GB:.1f} GB"
            for name, size in top
        )

    largest = f"Largest: {listed(sizes, '')}"
    if not snapshots:
        return largest
    first = snapshots[0]
    grown = {
        name: size - first["sizes"].get(name, 0)
        for name, size in sizes.items()
        if size - first["sizes"].get(name, 0) >= SMALLEST_GROWTH
    }
    hours = (now - datetime.fromisoformat(first["at"])).total_seconds() / 3600
    span = f"{hours / 24:.0f} days" if hours >= 36 else f"{max(1, round(hours))} h"
    if not grown:
        return f"No folder grew much in {span}. {largest}"
    return f"Grew most in {span}: {listed(grown, '+')}"


def check(
    mount: Path,
    recordings: Path,
    state_path: Path,
    notify: Notify,
    *,
    now: datetime,
    disk_usage: Callable = shutil.disk_usage,
    measure: Callable[[Path], dict[str, int]] = folder_sizes,
) -> str | None:
    """One pass.  Returns the alert text that was sent, or None if none was due."""
    state = load_state(state_path)
    snapshots = state["snapshots"]
    usage = disk_usage(mount)
    level = usage.free // GB
    alerted = state["alerted_level"]
    if level >= alerted + REARM_LEVELS:
        alerted = min(level, QUIET_LEVEL)
    alerting = level < alerted
    snapshot_due = not snapshots or (
        abs(now - datetime.fromisoformat(snapshots[-1]["at"])) >= SNAPSHOT_EVERY
    )
    sizes = None
    if alerting or snapshot_due:
        try:
            sizes = measure(mount)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"folder sizes unavailable: {exc}", flush=True)
    message = failure = None
    if alerting:
        why = cause(sizes, snapshots, now) if sizes else "Folder sizes could not be read"
        message = (
            f"{usage.free / GB:.1f} of {usage.total / GB:.0f} GB free on {mount.name}. {why}. "
            f"{_recordings_text(recordings, measure)}. Sent by {SENDER}"
        )
        try:
            notify(
                f"Van disk filling up: {level} GB left", message,
                "Free some space; drives stop being recorded at about 3 GB",
            )
            alerted = level
        except Exception as exc:
            failure = exc
    if snapshot_due and sizes:
        snapshots = [*snapshots, {"at": now.isoformat(), "sizes": sizes}][-SNAPSHOTS_KEPT:]
    new_state = {"alerted_level": alerted, "snapshots": snapshots}
    if new_state != state:
        atomic_json(state_path, new_state)
    if failure is not None:
        raise DeliveryError(f"alert not delivered: {failure}") from failure
    return message


def _recordings_text(recordings: Path, measure: Callable[[Path], dict[str, int]]) -> str:
    try:
        used = sum(measure(recordings).values())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return f"Drive recordings are capped at {CAP_BYTES // GB} GB"
    return f"Drive recordings use {used / GB:.1f} of their {CAP_BYTES // GB} GB"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mount", type=Path, default=DEFAULT_REQUIRED_MOUNT)
    parser.add_argument("--recordings", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--state-path", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--ntfy-topic", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not os.path.ismount(args.mount):
        # The free space would be the SD card's.
        print(f"{args.mount} is not mounted", flush=True)
        return 2
    try:
        sent = check(
            args.mount, args.recordings, args.state_path, ntfy_notifier(args.ntfy_topic),
            now=datetime.now(timezone.utc),
        )
    except DeliveryError as exc:
        print(exc, flush=True)
        return 1
    if sent:
        print(sent, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
