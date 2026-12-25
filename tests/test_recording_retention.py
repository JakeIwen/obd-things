"""Old drive recordings go when the cap is exceeded, and nothing worth keeping goes with them."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
from unittest import mock

import pytest

from lib import capture_pipeline as capture
from projects.vehicle_data import recording_retention as retention
from projects.vehicle_data.van_scan_harvest import BUSES

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2030, 12, 1, tzinfo=timezone.utc)
CHUNK_BYTES = 1 << 20


class Disk:
    """A scratch recording disk plus a git checkout that cites some recordings."""

    def __init__(self, tmp_path):
        self.mount = tmp_path / "disk"
        self.root = self.mount / "broker-drive"
        self.repo = tmp_path / "repo"
        self.history = tmp_path / "history.sqlite3"
        self.root.mkdir(parents=True)
        self.repo.mkdir()
        self.trips(NOW)
        self.git("init", "-q", "-b", "master")
        (self.repo / ".gitignore").write_text("tmp/\n")
        self.cite("finding.md", "broker-drive-20200101T000000000000")

    def git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True, capture_output=True,
        )

    def cite(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "cite")

    def record(self, start, minutes, harvested=True, buses=BUSES, offsets=(0, 0, 0)):
        """One recording with a single chunk per bus, each starting at its offset in minutes."""
        name = f"broker-drive-{start}000000"
        state = {"version": 1, "campaign": name, "buses": {}, "scans": {}}
        for bus, offset in zip(BUSES, offsets):
            folder = self.root / name / bus
            folder.mkdir(parents=True)
            if bus not in buses:
                continue
            chunk = folder / "chunk_000000_full.candump.zst"
            chunk.write_bytes(b"x" * CHUNK_BYTES)
            first = 1000.0 + 60 * offset
            entry = json.dumps({
                "type": "chunk", "complete": True, "sequence": 0,
                "first_frame_timestamp": first, "last_frame_timestamp": first + 60 * minutes,
                "streams": {"full": {
                    "complete": True, "path": str(chunk), "compressed_bytes": CHUNK_BYTES, "sha256": "ab",
                }},
            })
            # A repeated entry must not count twice toward the hour.
            (folder / "manifest.jsonl").write_text(f"{entry}\n{entry}\n")
            if harvested:
                receipt = {"error": None, "size": CHUNK_BYTES, "sha256": "ab"}
                state["buses"][bus] = {"chunks": {chunk.name: receipt}}
        self.state(name).parent.mkdir(parents=True, exist_ok=True)
        self.state(name).write_text(json.dumps(state))
        return name

    def state(self, name):
        return self.repo / "tmp/vehicle_data/van_scans/state" / f"{name}.json"

    def trips(self, *starts):
        """Replace the trip history that cruise_harvest reads."""
        with sqlite3.connect(self.history) as db:
            db.execute("DROP TABLE IF EXISTS trips")
            db.execute("CREATE TABLE trips(id INTEGER, started_us, ended_us, started_at, ended_at)")
            for number, start in enumerate(starts):
                us = int(start.timestamp() * 1e6)
                db.execute("INSERT INTO trips VALUES(?,?,?,'','')", (number, us, us + 1))
        db.close()

    def names(self):
        return sorted(path.name for path in self.root.iterdir())

    def used(self):
        return sum(item.bytes for item in retention.list_recordings(self.root))

    def run(self, *extra, cap=0):
        with mock.patch.object(retention, "CAP_BYTES", cap), mock.patch.object(
            retention, "datetime", mock.Mock(wraps=datetime, now=lambda _zone: NOW)
        ):
            return retention.main([
                "--root", str(self.root), "--require-mount", str(self.mount),
                "--repo", str(self.repo), "--history-db", str(self.history), *extra,
            ])


@pytest.fixture
def disk(tmp_path, monkeypatch):
    monkeypatch.setattr(
        capture, "require_writable_mount", lambda _path, mount: mount.stat().st_dev
    )
    return Disk(tmp_path)


def month(disk, year_month, *minutes):
    """Recordings on consecutive days of one month."""
    return [disk.record(f"{year_month}{day:02d}T120000", length) for day, length in enumerate(minutes, 10)]


def test_without_apply_nothing_changes(disk, capsys):
    month(disk, "203001", 60, 5)
    before = disk.names()
    disk.run()
    disk.run("--preview-cap-gb", "0")
    assert disk.names() == before
    assert json.loads(capsys.readouterr().out.split("}\n{")[0] + "}")["delete"] == [before[1]]
    assert not disk.root.with_name("broker-drive-retention").exists()


def test_oldest_go_first_and_only_until_the_cap_is_met(disk):
    first = month(disk, "203001", 60, 5, 6, 7)
    one = disk.used() // 4
    assert disk.run("--apply", cap=2 * one) == 0
    assert disk.names() == [first[0], first[3]]
    assert disk.run("--apply", cap=2 * one) == 0
    assert disk.names() == [first[0], first[3]]


def test_under_the_cap_nothing_is_judged_or_deleted(disk):
    names = month(disk, "203001", 60, 5)
    (disk.repo / "finding.md").unlink()  # Would make the citation search refuse.
    assert disk.run("--apply", cap=disk.used()) == 0
    assert disk.names() == names


def test_each_month_keeps_its_longest_drives_up_to_an_hour(disk):
    january = month(disk, "203001", 10, 50, 5, 20, 8)
    february = month(disk, "203002", 5, 6)
    assert disk.run("--apply") == 1  # Everything left is protected, still over a cap of 0.
    assert disk.names() == [january[1], january[3], *february]


def test_month_follows_van_time(disk):
    # 05:00 UTC on 1 February is still January in the van.
    late = disk.record("20300201T050000", 60)
    month(disk, "203001", 5)
    own = disk.record("20300210T120000", 5)
    disk.run("--apply")
    assert disk.names() == [late, own]


def test_the_hour_counts_only_time_all_three_buses_recorded(disk):
    partial = disk.record("20300110T120000", 59, buses=("c-can",))
    full = disk.record("20300111T120000", 59)
    second = disk.record("20300112T120000", 2)
    disk.run("--apply")
    assert disk.names() == [full, second]
    assert partial not in disk.names()


@pytest.mark.parametrize("text", [
    "see `{name}`", "| `{stamp}` | 5.78 |", "`{short}*` (4 short sets)",
])
def test_cited_recordings_stay(disk, text):
    _hour, cited, plain = month(disk, "203001", 60, 5, 6)
    stamp = cited.removeprefix("broker-drive-")
    disk.cite("table.md", text.format(name=cited, stamp=stamp, short=cited[:24]))
    disk.run("--apply")
    assert cited in disk.names() and plain not in disk.names()


def test_citations_on_master_and_in_handoffs_count(disk):
    _hour, on_master, in_note, plain = month(disk, "203001", 60, 5, 6, 7)
    disk.cite("a.md", on_master)
    disk.git("checkout", "-qb", "other")
    disk.cite("a.md", "gone here, 20200101T000000000000")
    note = disk.repo / ".agent/handoffs/x.md"
    note.parent.mkdir(parents=True)
    note.write_text(in_note)
    (disk.repo / ".git/info/exclude").write_text(".agent/\n")
    disk.run("--apply")
    assert on_master in disk.names() and in_note in disk.names()
    assert plain not in disk.names()


def test_failed_citation_search_deletes_nothing(disk, capsys):
    names = month(disk, "203001", 60, 5)
    disk.cite("finding.md", "nothing cited any more")
    assert disk.run("--apply") == 2
    assert "nothing more deleted" in capsys.readouterr().out
    assert disk.names() == names


def test_the_hour_needs_the_buses_at_the_same_time(disk):
    # 55 minutes on every bus, but only 5 of them shared.
    staggered = disk.record("20300110T120000", 55, offsets=(0, 50, 25))
    full = disk.record("20300111T120000", 54)
    second = disk.record("20300112T120000", 6)
    disk.run("--apply")
    assert disk.names() == [full, second]
    assert staggered not in disk.names()


def damage(disk, name, change):
    state = json.loads(disk.state(name).read_text())
    change(state)
    disk.state(name).write_text(json.dumps(state))


@pytest.mark.parametrize("change", [
    lambda state: state["buses"].clear(),
    lambda state: state.update(campaign="broker-drive-other"),
    lambda state: state["buses"]["b-can"]["chunks"].update({"chunk_000000_full.candump.zst": {}}),
    lambda state: state["buses"]["b-can"]["chunks"]["chunk_000000_full.candump.zst"].update(error="bad"),
    lambda state: state["buses"]["b-can"]["chunks"]["chunk_000000_full.candump.zst"].update(sha256="cd"),
    lambda state: state["buses"]["b-can"]["chunks"]["chunk_000000_full.candump.zst"].update(size=1),
])
def test_a_recording_without_a_matching_harvest_receipt_stays(disk, change):
    names = month(disk, "203001", 60, 5)
    damage(disk, names[1], change)
    assert disk.run("--apply") == 1
    assert disk.names() == names


@pytest.mark.parametrize("leftover", [
    "chunk_000001_full.candump.zst.partial", "chunk_000001_full.candump.recovered-1.zst",
])
def test_a_recording_with_an_unread_salvage_file_stays(disk, leftover):
    names = month(disk, "203001", 60, 5)
    (disk.root / names[1] / "c-can" / leftover).write_bytes(b"x")
    assert disk.run("--apply") == 1
    assert disk.names() == names


def test_recent_and_unreadable_recordings_stay(disk):
    names = month(disk, "203001", 60, 5)
    disk.state(names[1]).write_text("{broken")
    names.append(disk.record((NOW - timedelta(days=29)).strftime("%Y%m%dT%H%M%S"), 5))
    assert disk.run("--apply") == 1
    assert disk.names() == names


def test_recordings_of_the_trips_cruise_harvest_still_reads_stay(disk):
    """A parked van keeps old trips among the latest 20."""
    hour, old, in_window = month(disk, "203001", 60, 5, 6)
    disk.trips(datetime(2030, 1, 12, 13, tzinfo=timezone.utc), NOW)
    disk.run("--apply")
    assert disk.names() == [hour, in_window]
    assert old not in disk.names()


def test_without_a_readable_trip_history_nothing_is_deleted(disk):
    names = month(disk, "203001", 60, 5)
    disk.trips()
    assert disk.run("--apply") == 2
    disk.history.unlink()
    assert disk.run("--apply") == 2
    assert disk.names() == names


def test_kept_recordings_stay_kept_when_the_evidence_changes(disk):
    hour, cited, plain = month(disk, "203001", 60, 5, 6)
    disk.cite("a.md", cited)
    disk.run("--apply")
    assert disk.names() == [hour, cited]
    disk.cite("a.md", "citation removed")
    # Ties go to the older name, so on its own the choice would now move away from `hour`.
    rival = disk.record("20300105T120000", 60)
    disk.run("--apply")
    assert disk.names() == [rival, hour, cited]


def test_damaged_record_of_kept_recordings_stops_deletion(disk):
    names = month(disk, "203001", 60, 5)
    folder = disk.root.with_name("broker-drive-retention")
    folder.mkdir()
    (folder / "kept.json").write_text("{")
    assert disk.run("--apply") == 2
    assert disk.names() == names


def test_other_entries_are_never_touched(disk):
    month(disk, "203001", 60, 5)
    manual = disk.root / "broker-drive-manual"
    manual.mkdir()
    outside = disk.mount / "elsewhere"
    outside.mkdir()
    link = disk.root / "broker-drive-20300109T120000000000"
    link.symlink_to(outside)
    stray = disk.root / ".deleting-broker-drive-20300108T120000000000"
    stray.mkdir()
    disk.run("--apply")
    # The stray was not started by this program, so its log does not claim it.
    assert {manual.name, link.name, stray.name} <= set(disk.names()) and outside.is_dir()


def test_interrupted_deletion_is_finished_even_below_the_cap(disk):
    hour, gone = month(disk, "203001", 60, 5)
    with mock.patch.object(retention.shutil, "rmtree", side_effect=OSError("disk went away")):
        assert disk.run("--apply") == 2
    assert disk.names() == [f".deleting-{gone}", hour]
    assert disk.run("--apply", cap=10**12) == 0
    assert disk.names() == [hour]
    # The finished deletion does not claim a copy someone puts back.
    (disk.root / f".deleting-{gone}").mkdir()
    assert disk.run("--apply", cap=10**12) == 0
    assert disk.names() == [f".deleting-{gone}", hour]


def test_a_stranger_under_the_deletion_name_survives_repeated_runs(disk):
    _hour, old = month(disk, "203001", 60, 5)
    stranger = disk.root / f".deleting-{old}"
    stranger.mkdir()
    (stranger / "file").write_text("not ours")
    before = disk.names()
    assert [disk.run("--apply"), disk.run("--apply"), disk.run("--apply", cap=10**12)] == [2, 2, 0]
    assert disk.names() == before and (stranger / "file").exists()


def test_a_failed_rename_claims_nothing(disk):
    _hour, old = month(disk, "203001", 60, 5)
    with mock.patch.object(retention.os, "rename", side_effect=OSError("no")):
        assert disk.run("--apply") == 2
    stranger = disk.root / f".deleting-{old}"
    stranger.mkdir()
    assert disk.run("--apply", cap=10**12) == 0
    assert {old, stranger.name} <= set(disk.names())


def test_a_recording_in_use_is_not_deleted(disk):
    _hour, busy = month(disk, "203001", 60, 5)
    with capture.campaign_file_lock(disk.root / busy):
        assert disk.run("--apply") == 2
    assert busy in disk.names()


def test_unmounted_disk_is_refused(tmp_path, monkeypatch, capsys):
    disk = Disk(tmp_path)  # The real mount check: a plain folder is not a mount.
    names = month(disk, "203001", 60, 5)
    assert disk.run("--apply") == 2
    assert "not a mount point" in capsys.readouterr().out
    assert disk.names() == names


def test_real_findings_protect_the_recordings_they_name():
    if not (REPO / ".git").exists():
        pytest.skip("needs the git data, which a compute source snapshot does not carry")
    cited = tuple(retention.cited_prefixes(REPO))
    # Split, because the search reads this file too.  A whole name, a bare timestamp in a table,
    # a pinned range member and a shorthand.
    for day, clock in (
        ("20261014", "T180442821084"), ("20260905", "T021334472723"),
        ("20260915", "T195427610749"), ("20260925", "T031442208483"),
    ):
        assert f"broker-drive-{day}{clock}".startswith(cited), (day, clock)


def test_policy_and_unit():
    assert retention.CAP_BYTES == 42 * 10**9
    unit = (REPO / "projects/vehicle_data/systemd/van-recording-retention.service").read_text()
    assert "-m projects.vehicle_data.recording_retention --apply\n" in unit
    assert "ReadWritePaths=/mnt/EXFAT512\n" in unit
