"""The drive recorder waits out a full disk, says so once, and resumes by itself."""

import json
from pathlib import Path
import shlex
from types import SimpleNamespace
from unittest import mock

import pytest

from lib import capture_pipeline as capture
from projects.vehicle_data import drive_recorder
from projects.vehicle_data.recorder_storage import GIB, StorageGate, ntfy_notifier
from tests.test_vehicle_drive_recorder import ready_status

UNITS = Path(drive_recorder.__file__).parent / "systemd"
POLICY = capture.DiskPolicy(20 * GIB, 15 * GIB)


class Stop(Exception):
    """Ends the daemon loop from the injected sleep."""


def gate(tmp_path, free, notify=None):
    """A gate over a real folder whose free space the test sets through ``free``."""
    return StorageGate(tmp_path, POLICY, notify=notify, disk_free=lambda _path: free["bytes"])


def test_start_line_sits_above_the_soft_floor(tmp_path):
    free = {"bytes": 21 * GIB}
    storage = gate(tmp_path, free)
    assert "recording paused" in storage.blocked_detail()
    free["bytes"] += 1
    assert storage.blocked_detail() is None


def test_each_level_alerts_once_until_space_is_really_back(tmp_path):
    notify = mock.Mock()
    free = {"bytes": 30 * GIB}
    storage = gate(tmp_path, free, notify)
    titles = lambda: [call.args[0] for call in notify.call_args_list]

    storage.blocked_detail()
    assert titles() == []
    for level in (22 * GIB, 22 * GIB, 23 * GIB + 1, 22 * GIB):
        free["bytes"] = level
        storage.blocked_detail()
    assert titles() == ["Drive recorder disk is filling up"]
    for level in (20 * GIB, 19 * GIB, 22 * GIB, 20 * GIB):
        free["bytes"] = level
        storage.blocked_detail()
    assert titles()[1:] == ["Drive recorder paused"]
    free["bytes"] = 40 * GIB
    storage.blocked_detail()
    free["bytes"] = 20 * GIB
    storage.blocked_detail()
    # Straight to paused: the milder warning adds nothing.
    assert titles()[2:] == ["Drive recorder paused"]


def test_detail_is_stable_while_free_space_drifts(tmp_path):
    free = {"bytes": 20 * GIB}
    storage = gate(tmp_path, free)
    first = storage.blocked_detail()
    free["bytes"] = 18 * GIB
    assert storage.blocked_detail() == first


def test_unmounted_disk_is_left_to_the_mount_check(tmp_path):
    storage = StorageGate(
        tmp_path / "absent", POLICY, notify=mock.Mock(), disk_free=lambda _path: 0
    )
    assert storage.blocked_detail() is None
    storage.notify.assert_not_called()


def test_undelivered_alert_does_not_stop_the_recorder(tmp_path, capsys):
    notify = mock.Mock(side_effect=RuntimeError("ntfy down"))
    storage = gate(tmp_path, {"bytes": 1}, notify)
    assert storage.blocked_detail()
    assert storage.blocked_detail()
    notify.assert_called_once()
    assert "ntfy down" in capsys.readouterr().out


def run_daemon(tmp_path, free_steps, record):
    """Run the daemon with an armed broker; each sleep moves to the next free-space step."""
    steps = iter(free_steps)
    free = {"bytes": next(steps)}
    states, sleeps = [], []
    args = SimpleNamespace(
        socket="/unused.sock", state_path=tmp_path / "state.json", out_root=tmp_path
    )

    def sleep(seconds):
        states.append(json.loads(args.state_path.read_text()))
        sleeps.append(seconds)
        try:
            free["bytes"] = next(steps)
        except StopIteration:
            raise Stop from None

    client = mock.Mock()
    client.request.return_value = (200, ready_status())
    build = lambda out_root, policy, *, notify: StorageGate(
        out_root, policy, notify=notify, disk_free=lambda _path: free["bytes"]
    )
    with (
        mock.patch.object(drive_recorder, "StorageGate", build),
        mock.patch.object(drive_recorder, "record_one_interval", record),
        pytest.raises(Stop),
    ):
        drive_recorder.run_daemon(args, POLICY, client=client, sleep=sleep)
    return states, sleeps


def test_daemon_waits_out_a_full_disk_then_records(tmp_path):
    record = mock.Mock(return_value=tmp_path / "broker-drive-x")
    states, sleeps = run_daemon(tmp_path, [20 * GIB, 20 * GIB, 30 * GIB], record)
    assert [state["status"] for state in states] == ["storage_low", "storage_low", "waiting"]
    assert "20.0 GiB free" in states[0]["detail"]
    assert states[2]["last_capture_dir"].endswith("broker-drive-x")
    assert sleeps == [drive_recorder.STORAGE_WAIT_SECONDS] * 2 + [drive_recorder.WAIT_SECONDS]
    record.assert_called_once()


def test_ntfy_message_names_the_problem_and_the_remedy(tmp_path):
    run = mock.Mock(return_value=SimpleNamespace(returncode=0, stderr=""))
    gate(tmp_path, {"bytes": 20 * GIB}, ntfy_notifier("van-telemetry", run=run)).blocked_detail()
    argv = run.call_args.args[0]
    assert argv[argv.index("--title") + 1] == "Drive recorder paused"
    assert argv[argv.index("--priority") + 1] == "high"
    assert argv[-2] == "van-telemetry"
    assert "20.0 GiB free, needs 21.0 GiB" in argv[-1]
    assert "Free space on EXFAT512" in argv[-1]


def test_installed_unit_sets_the_floors_and_both_alerts():
    lines = (UNITS / "van-drive-recorder.service").read_text().splitlines()
    values = dict(line.split("=", 1) for line in lines if "=" in line)
    argv = shlex.split(values["ExecStart"])
    args = drive_recorder.build_parser().parse_args(argv[3:])
    assert drive_recorder.validate_args(args) == POLICY
    assert args.storage_alert_ntfy_topic == "van-telemetry"
    assert (UNITS / values["OnFailure"]).is_file()
