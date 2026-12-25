"""A nearly full recording disk is announced at every GB, with what is filling it."""

from collections import namedtuple
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from projects.vehicle_data import disk_fill_alerts as alerts
from projects.vehicle_data.notifications import render_message
from projects.vehicle_data.recorder_storage import ntfy_notifier

GB = 10**9
NOW = datetime(2030, 1, 10, 12, tzinfo=timezone.utc)
Usage = namedtuple("Usage", "total used free")


class Watch:
    def __init__(self, tmp_path):
        self.state = tmp_path / "state.json"
        self.notify = mock.Mock()
        self.now = NOW
        self.sizes = {"eBooks": 60 * GB, "Audio": 100 * GB}

    def look(self, free_gb, measure=None):
        """One timer run.  Returns the level in the title it sent, or None."""
        self.notify.reset_mock()
        alerts.check(
            Path("/mnt/EXFAT512"), Path("/recordings"), self.state, self.notify, now=self.now,
            disk_usage=lambda _path: Usage(494 * GB, 0, int(free_gb * GB)),
            measure=measure or (lambda _path: dict(self.sizes)),
        )
        if not self.notify.called:
            return None
        return int(self.notify.call_args.args[0].split(": ")[1].split()[0])

    @property
    def text(self):
        return self.notify.call_args.args[1]


@pytest.fixture
def watch(tmp_path):
    return Watch(tmp_path)


def test_every_gb_alerts_once_down_to_full(watch):
    assert [watch.look(free) for free in (74, 16.0, 15.99, 15.2, 14.9, 14.9)] == [
        None, None, 15, None, 14, None]
    assert [watch.look(level + 0.5) for level in range(13, -1, -1)] == list(range(13, -1, -1))
    assert watch.look(0) is None


def test_a_large_drop_sends_one_alert_for_the_level_reached(watch):
    assert [watch.look(free) for free in (40, 3.5, 3.4, 2.9)] == [None, 3, None, 2]


def test_levels_repeat_only_after_space_really_returns(watch):
    assert [watch.look(free) for free in (15.5, 16.5, 15.5)] == [15, None, None]
    assert [watch.look(free) for free in (17.0, 15.5)] == [None, 15]
    assert [watch.look(free) for free in (10.5, 11.5, 10.5, 12.5, 11.5)] == [10, None, None, None, 11]


def test_failed_delivery_is_tried_again(watch):
    watch.look(74)
    watch.notify.side_effect = RuntimeError("ntfy down")
    with pytest.raises(alerts.DeliveryError, match="ntfy down"):
        watch.look(14.5)
    watch.notify.side_effect = None
    assert watch.look(14.5) == 14
    assert watch.look(14.5) is None


def test_alert_names_sender_growth_and_recordings(watch):
    watch.look(74)
    watch.now += timedelta(days=7)
    watch.sizes = {"eBooks": 65 * GB, "Audio": 148 * GB, "New": 2 * GB, "Same": 1000}
    watch.look(12.3)
    assert "12.3 of 494 GB free on EXFAT512" in watch.text
    assert "Grew most in 7 days: Audio +48.0 GB, eBooks +5.0 GB, New +2.0 GB" in watch.text
    assert "Drive recordings use 215.0 of their 42 GB" in watch.text
    assert "Sent by van-disk-fill-alert on vanpi" in watch.text


def test_alert_still_goes_out_without_folder_sizes(watch):
    def broken(_path):
        raise RuntimeError("du failed")

    assert watch.look(9.5, measure=broken) == 9
    assert "could not be read" in watch.text and "Sent by" in watch.text


def test_first_run_has_no_growth_to_report(watch):
    assert watch.look(9.5) == 9
    assert "Largest: Audio 100.0 GB, eBooks 60.0 GB" in watch.text


def test_snapshots_are_daily_and_bounded(watch):
    measure = mock.Mock(return_value={"a": 1})
    for _hour in range(24 * 12):
        watch.look(74, measure)
        watch.now += timedelta(hours=1)
    assert measure.call_count in (12, 13)
    assert len(json.loads(watch.state.read_text())["snapshots"]) == alerts.SNAPSHOTS_KEPT


def test_damaged_state_starts_over(watch):
    for content in ("", "[]", '{"alerted_level": 3}', '{"alerted_level": 3, "snapshots": [1]}'):
        watch.state.write_text(content)
        assert watch.look(9.5) == 9


def test_the_phone_message_keeps_the_whole_text(watch):
    """The shared template drops a line holding one of its banned words, such as a folder name."""
    run = mock.Mock(return_value=SimpleNamespace(returncode=0, stderr=""))
    watch.sizes["Mad"] = 200 * GB
    watch.notify = mock.Mock(side_effect=ntfy_notifier("van-telemetry", run=run))
    watch.look(14.5)
    argv = run.call_args.args[0]
    assert argv[argv.index("--title") + 1] == "Van disk filling up: 14 GB left"
    assert "another folder 200.0 GB" in argv[-1] and "Sent by van-disk-fill-alert" in argv[-1]
    assert "about 3 GB" in argv[-1]
    assert render_message({"title": "x", "tier": 2, "assessment": {"reason": watch.text}})[1].startswith("14.5")


def test_real_folder_sizes_add_up(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "file").write_bytes(b"x" * 300_000)
    (tmp_path / "loose").write_bytes(b"x" * 500_000)
    try:
        sizes = alerts.folder_sizes(tmp_path)
    except RuntimeError as exc:
        pytest.skip(f"needs GNU du: {exc}")
    assert sizes["a"] >= 300_000 and sizes[alerts.LOOSE_FILES] >= 500_000


def test_unmounted_disk_is_refused(tmp_path):
    assert not os.path.ismount(tmp_path)
    state = tmp_path / "state.json"
    argv = ["--mount", str(tmp_path), "--state-path", str(state), "--ntfy-topic", "van-telemetry"]
    assert alerts.main(argv) == 2
    assert not state.exists()
