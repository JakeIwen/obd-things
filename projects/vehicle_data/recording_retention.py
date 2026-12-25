"""Keep the automatic drive recordings under the owner's size cap.

Deletes the oldest unprotected recordings once all of them together take more than
``CAP_BYTES``.  Protected are recordings that tracked work or a handoff cites, the longest
three-bus drives of each month up to an hour, everything younger than ``MIN_AGE``, and anything
the harvesters may still need or that cannot be judged.  The policy and its evidence are in
``docs/data-archive.md``, section "Drive recording retention".

Without ``--apply`` it prints the plan and changes nothing.  This module has no CAN access.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
from typing import Iterable, Mapping, Sequence

from lib import capture_pipeline as capture
from lib.reports import atomic_json
from lib.timeutil import utc_now
from projects.vehicle_data.cruise_harvest import read_trips
from projects.vehicle_data.drive_recorder import DEFAULT_OUT_ROOT, DEFAULT_REQUIRED_MOUNT
from projects.vehicle_data.notifications import local_zone
from projects.vehicle_data.van_scan_harvest import BUSES, completed_chunks, load_state

REPO = Path(__file__).resolve().parents[2]
GB = 10**9  # Decimal, as the owner stated the policy and as Finder shows sizes.
CAP_BYTES = 42 * GB
KEEP_SECONDS_PER_MONTH = 3600.0
MIN_AGE = timedelta(days=30)
# A drive's recording can start before its trip does.
TRIP_MARGIN = timedelta(days=1)
DEFAULT_HISTORY = Path("/var/lib/van-telemetry/history.sqlite3")
# The recorder rotates chunks every 10 minutes; a longer span means a clock jump.
MAX_CHUNK_SECONDS = 3600.0

NAME = re.compile(r"broker-drive-(20\d{6}T\d{6})\d{6}")
DELETING = ".deleting-"
# Findings cite whole names, bare timestamps in tables, and shortened names such as
# `broker-drive-20260925T02*`, which protect every recording that starts that way.
CITATION = (
    r"(broker-drive-)?20[0-9]{6}T[0-9]{12}|broker-drive-20[0-9]{6}T[0-9]{0,11}"
)


class RetentionError(RuntimeError):
    """The rules cannot be applied safely, so nothing may be deleted."""


@dataclass(frozen=True)
class Recording:
    path: Path
    started: datetime
    bytes: int

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def month(self) -> str:
        return self.started.astimezone(local_zone()).strftime("%Y-%m")


@dataclass(frozen=True)
class Plan:
    recordings: list[Recording]
    protected: Mapping[str, str]  # recording name -> reason
    keep: Mapping[str, str]  # to be remembered as kept forever
    delete: list[Recording]
    cap_bytes: int

    @property
    def total(self) -> int:
        return sum(item.bytes for item in self.recordings)

    @property
    def total_after(self) -> int:
        return self.total - sum(item.bytes for item in self.delete)

    def summary(self) -> dict[str, object]:
        return {
            "recordings": len(self.recordings),
            "total_gb": round(self.total / GB, 2),
            "cap_gb": round(self.cap_bytes / GB, 2),
            "after_gb": round(self.total_after / GB, 2),
            "over_cap_after": self.total_after > self.cap_bytes,
            "protected": dict(Counter(self.protected.values())),
            "delete": [item.name for item in self.delete],
        }


def allocated_bytes(directory: Path) -> int:
    """Disk space under one directory; exFAT rounds each file up to 128 KiB."""

    def fail(error: OSError) -> None:
        raise error

    return sum(
        os.lstat(os.path.join(folder, name)).st_blocks * 512
        for folder, _dirs, files in os.walk(directory, onerror=fail)
        for name in files
    )


def list_recordings(root: Path) -> list[Recording]:
    """Automatic drive recordings, oldest first.  Anything else in the folder is not ours."""
    found = []
    for entry in os.scandir(root):
        match = NAME.fullmatch(entry.name)
        if match is None or not entry.is_dir(follow_symlinks=False):
            continue
        started = datetime.strptime(match[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        found.append(Recording(Path(entry.path), started, allocated_bytes(Path(entry.path))))
    return sorted(found, key=lambda item: item.name)


def _bus_intervals(bus_dir: Path) -> list[tuple[float, float]]:
    """Merged recorded times of one bus, from its chunk manifest."""
    spans = sorted(
        (float(chunk["first_frame_timestamp"] or 0), float(chunk["last_frame_timestamp"] or 0))
        for chunk in completed_chunks(bus_dir)
    )
    merged: list[tuple[float, float]] = []
    for start, end in spans:
        if not 0 < end - start <= MAX_CHUNK_SECONDS:  # Also drops NaN and infinity.
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def three_bus_seconds(recording: Path) -> float:
    """Time during which all three buses were recorded at once."""
    common = _bus_intervals(recording / BUSES[0])
    for bus in BUSES[1:]:
        others = _bus_intervals(recording / bus)
        common = [
            (max(start, other_start), min(end, other_end))
            for start, end in common
            for other_start, other_end in others
            if max(start, other_start) < min(end, other_end)
        ]
    return sum(end - start for start, end in common)


def is_harvested(recording: Path, harvest_dir: Path) -> bool:
    """Whether van_scan_harvest has read every full-stream file, by size and manifest hash.

    A `.partial` or salvaged file has no manifest entry the harvester could follow, so it was
    never read and its recording stays.
    """
    state = load_state(harvest_dir, recording.name)
    if state["campaign"] != recording.name:
        return False
    for bus in BUSES:
        receipts = state["buses"].get(bus, {}).get("chunks", {})
        chunks = {chunk["name"]: chunk for chunk in completed_chunks(recording / bus)}
        for file in (recording / bus).glob("chunk_*_full*"):
            chunk, receipt = chunks.get(file.name), receipts.get(file.name)
            if (
                chunk is None
                or receipt is None
                or receipt["error"] is not None
                or not chunk["sha256"]
                or (receipt["sha256"], receipt["size"]) != (chunk["sha256"], chunk["size"])
            ):
                return False
    return True


def cruise_window_start(database: Path) -> datetime:
    """Recordings from here on may still be needed by cruise_harvest, which reads recent trips."""
    trips = read_trips(database)
    if not trips:
        raise RetentionError(f"no trips in {database}, so the cruise harvest cannot be judged")
    oldest = min(trip["started_us"] for trip in trips)
    return datetime.fromtimestamp(oldest / 1e6, timezone.utc) - TRIP_MARGIN


def cited_prefixes(repo: Path, *, run=subprocess.run) -> set[str]:
    """Recording names and shortened names cited by the repository or its handoffs.

    ``master`` is searched beside the working files, so a checkout left on another branch
    cannot drop a citation.  No result at all means the search broke, not that nothing is cited.
    """
    cited: set[str] = set()
    grep = ["git", "-C", str(repo), "grep", "-IohE"]
    for where, command in (
        ("working files", [*grep, "--untracked", "-e", CITATION]),
        ("master", [*grep, "-e", CITATION, "master"]),
    ):
        done = run(command, capture_output=True, text=True, timeout=120, check=False)
        if done.returncode != 0 or not done.stdout.strip():
            raise RetentionError(
                f"citation search failed ({where}, exit {done.returncode}): "
                f"{(done.stderr or 'no citation found').strip()[:300]}"
            )
        cited.update(done.stdout.split())
    for note in (repo / ".agent").rglob("*.md"):  # Ignored by git, so read directly.
        text = note.read_text(encoding="utf-8", errors="replace")
        cited.update(match[0] for match in re.finditer(CITATION, text))
    return {name if name.startswith("broker-drive-") else f"broker-drive-{name}" for name in cited}


def monthly_picks(seconds: Mapping[Recording, float]) -> set[str]:
    """The longest drives of each month until they reach an hour; all of a shorter month."""
    months: dict[str, list[Recording]] = defaultdict(list)
    for recording in seconds:
        months[recording.month].append(recording)
    picks = set()
    for recordings in months.values():
        total = 0.0
        for recording in sorted(recordings, key=lambda item: (-seconds[item], item.name)):
            if total >= KEEP_SECONDS_PER_MONTH:
                break
            picks.add(recording.name)
            total += seconds[recording]
    return picks


def make_plan(
    recordings: list[Recording],
    *,
    cap_bytes: int,
    now: datetime,
    cited: Iterable[str],
    kept: Mapping[str, str],
    cruise_from: datetime,
    harvest_dir: Path,
) -> Plan:
    """Decide what to delete.  Every recording is judged, so the choice cannot drift."""
    seconds: dict[Recording, float] = {}
    held: dict[str, str] = {}
    for recording in recordings:
        try:
            seconds[recording] = three_bus_seconds(recording.path)
            if not is_harvested(recording.path, harvest_dir):
                held[recording.name] = "not harvested yet"
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            held[recording.name] = "unreadable"
    prefixes = tuple(cited)
    picks = monthly_picks(seconds)
    oldest_open = now - MIN_AGE
    protected: dict[str, str] = {}
    keep: dict[str, str] = {}
    for recording in recordings:
        name = recording.name
        forever = (
            "cited" if name.startswith(prefixes)
            else "monthly hour" if name in picks
            else kept.get(name)
        )
        if forever:
            protected[name] = forever
            closed = recording.month < oldest_open.astimezone(local_zone()).strftime("%Y-%m")
            if closed or forever == "cited":
                keep[name] = forever
        elif recording.started > oldest_open:
            protected[name] = "recent"
        elif recording.started > cruise_from:
            protected[name] = "recent trips"
        elif name in held:
            protected[name] = held[name]
    excess = sum(item.bytes for item in recordings) - cap_bytes
    delete = []
    for recording in recordings:
        if excess <= 0:
            break
        if recording.name not in protected:
            delete.append(recording)
            excess -= recording.bytes
    return Plan(recordings, protected, keep, delete, cap_bytes)


class Ledger:
    """What was kept and deleted, stored beside the recordings on the same disk."""

    def __init__(self, root: Path) -> None:
        self.folder = root.with_name(f"{root.name}-retention")
        self.kept_path = self.folder / "kept.json"
        self.log_path = self.folder / "deleted.jsonl"

    def kept(self) -> dict[str, str]:
        """Recordings chosen to stay forever, so no later run can choose differently."""
        try:
            names = json.loads(self.kept_path.read_text(encoding="utf-8"))["kept"]
            if not isinstance(names, dict):
                raise ValueError("'kept' is not an object")
            return {str(name): str(reason) for name, reason in names.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RetentionError(f"cannot read {self.kept_path}: {exc}") from exc

    def remember(self, kept: Mapping[str, str]) -> None:
        merged = {**kept, **self.kept()}
        if merged != self.kept():
            atomic_json(self.kept_path, {"kept": merged}, sort_keys=True, fsync=True)

    def log(self, event: str, name: str, size: int | None = None) -> None:
        capture.append_manifest(
            self.log_path, {"at": utc_now(), "event": event, "name": name, "bytes": size}
        )

    def unfinished_deletions(self) -> set[str]:
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return set()
        names = set()
        for line in lines:
            try:
                entry = json.loads(line)
                if entry["event"] == "deleting":
                    names.add(entry["name"])
                elif entry["event"] == "deleted":
                    names.discard(entry["name"])
            except (ValueError, KeyError, TypeError):
                continue
        return names


def _remove(path: Path, mount: Path) -> None:
    """Remove one directory after proving it is a real one on the expected disk."""
    device = capture.require_writable_mount(path, mount)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
        raise RetentionError(f"refusing to delete {path}: not a directory on {mount}")
    shutil.rmtree(path)


def finish_interrupted(root: Path, mount: Path, ledger: Ledger) -> None:
    """Finish deletions this program logged and started before being interrupted."""
    unfinished = ledger.unfinished_deletions()
    for entry in sorted(os.scandir(root), key=lambda item: item.name):
        name = entry.name.removeprefix(DELETING)
        if os.path.lexists(root / name):  # Never renamed, so this is something else.
            continue
        if entry.name.startswith(DELETING) and NAME.fullmatch(name) and name in unfinished:
            _remove(Path(entry.path), mount)
            ledger.log("deleted", name)


def delete_recordings(
    plan: Plan, root: Path, mount: Path, ledger: Ledger, harvest_dir: Path
) -> None:
    """Delete in order.  A recording leaves the harvesters' view before its files go."""
    for recording in plan.delete:
        capture.require_writable_mount(recording.path, mount)
        doomed = root / f"{DELETING}{recording.name}"
        if os.path.lexists(doomed):  # Before logging, or the log would claim a stranger.
            raise RetentionError(f"{doomed.name} already exists and is not ours; move it away")
        with capture.campaign_file_lock(recording.path):
            if not is_harvested(recording.path, harvest_dir):
                raise RetentionError(f"{recording.name} changed since it was judged")
            ledger.log("deleting", recording.name, recording.bytes)
            os.rename(recording.path, doomed)
        _remove(doomed, mount)
        ledger.log("deleted", recording.name, recording.bytes)


def enforce(
    root: Path, mount: Path, repo: Path, history: Path, *, cap_bytes: int, apply: bool, now: datetime,
) -> Plan:
    """Plan, and with ``apply`` carry out, one pass."""
    capture.require_writable_mount(root, mount)
    ledger = Ledger(root)
    recordings = list_recordings(root)
    if sum(item.bytes for item in recordings) <= cap_bytes:
        return Plan(recordings, {}, {}, [], cap_bytes)
    harvest_dir = repo / "tmp" / "vehicle_data" / "van_scans"
    plan = make_plan(
        recordings,
        cap_bytes=cap_bytes,
        now=now,
        cited=cited_prefixes(repo),
        kept=ledger.kept(),
        cruise_from=cruise_window_start(history),
        harvest_dir=harvest_dir,
    )
    if apply:
        ledger.remember(plan.keep)
        delete_recordings(plan, root, mount, ledger, harvest_dir)
    return plan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--require-mount", type=Path, default=DEFAULT_REQUIRED_MOUNT)
    parser.add_argument("--repo", type=Path, default=REPO, help="checkout with citations and harvest state")
    parser.add_argument("--history-db", type=Path, default=DEFAULT_HISTORY)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="delete; without it only the plan is printed")
    mode.add_argument("--preview-cap-gb", type=float, help="print the plan for another cap")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cap = CAP_BYTES if args.preview_cap_gb is None else int(args.preview_cap_gb * GB)
    where = (args.root, args.require_mount, args.repo, args.history_db)
    now = datetime.now(timezone.utc)
    try:
        if args.apply:
            ledger = Ledger(args.root)
            capture.require_writable_mount(args.root, args.require_mount)
            ledger.folder.mkdir(exist_ok=True)
            with capture.campaign_file_lock(ledger.folder):
                finish_interrupted(args.root, args.require_mount, ledger)
                plan = enforce(*where, cap_bytes=cap, apply=True, now=now)
        else:
            plan = enforce(*where, cap_bytes=cap, apply=False, now=now)
    except (
        OSError, RetentionError, capture.CaptureError, subprocess.SubprocessError, sqlite3.Error
    ) as exc:
        print(f"nothing more deleted: {type(exc).__name__}: {exc}", flush=True)
        return 2
    print(json.dumps(plan.summary(), indent=2))
    return 1 if plan.total_after > plan.cap_bytes else 0


if __name__ == "__main__":
    raise SystemExit(main())
