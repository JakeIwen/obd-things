"""Scan-tool pause control: transitions, decisions, journal lines, watch lifetime."""
from datetime import datetime, timezone
from types import SimpleNamespace

from projects.vehicle_data import scan_tool_pause as pause
from projects.vehicle_data import scan_tool_pause_control as control_module
from projects.vehicle_data.scan_tool_pause import Evidence
from projects.vehicle_data.scan_tool_pause_control import Action, ScanToolPauseControl

ENDED = {"type": "final", "reason": "malformed_response", "restored": True,
         "interface_mode": "listen_only", "detail": "SingleFrame length 2 is not 5"}
FACTS = dict(detail="bad answer", active_latched=False, auxiliary_latched=False,
             hold_active=False, radar_marker=(0, False), collector_stopping=False)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeWatch:
    """Evidence the test sets directly; stop() can be told to time out."""

    def __init__(self, clock):
        self.clock, self.started, self.stopped, self.stop_works = clock, False, False, True
        self.start_at = None
        self.testers = []

    @property
    def alive(self):
        return self.started and not self.stopped

    def start(self):
        self.started, self.start_at = True, self.clock.now

    def stop(self, timeout):
        if self.stop_works:
            self.stopped = True
        return self.stopped

    def snapshot(self):
        now = self.clock.now
        seen = [t for t in self.testers if t <= now]
        return Evidence(alive=self.alive, observing=self.alive, segment_start=self.start_at,
                        heartbeat=now if self.alive else None,
                        tester_frames=len(seen),
                        first_tester_observed=(seen[0] - self.start_at) if seen else None,
                        last_tester=seen[-1] if seen else None)


def make():
    clock, journal, watches = Clock(), [], []

    def factory():
        watches.append(FakeWatch(clock))
        return watches[-1]

    control = ScanToolPauseControl(
        watch_factory=factory, monotonic=clock,
        wall=lambda: datetime(2026, 11, 23, 23, 51, 46, tzinfo=timezone.utc),
        journal=journal.append)
    control.note_launch((0, False))
    return control, clock, journal, watches


def settle(control, reason, *, running=True, latched=False, auxiliary=None):
    return control.settle(block_reason=reason, auxiliary_reason=auxiliary, latched=latched,
                          running=running)


def pause_once(control, clock, watches):
    assert control.on_active_end(ENDED, **FACTS)
    watches[-1].testers.append(clock.now + 0.5)
    clock.now += 1.0
    assert settle(control, "malformed_response").action is Action.MARK_PAUSED


def test_tester_traffic_pauses_then_quiet_resumes_and_counts():
    control, clock, journal, watches = make()
    pause_once(control, clock, watches)
    assert control.status()["state"] == "paused"
    assert control.display()[0]["reason"] == "scan_tool_connected"
    clock.now += 59.0
    assert settle(control, "scan_tool_connected").action is Action.NONE
    clock.now += 1.0
    decision = settle(control, "scan_tool_connected")
    assert decision.action is Action.RESUME and watches[0].stopped
    status = control.status()
    assert status["state"] == "none" and status["resumes"] == 1 and status["last_outcome"] == "resumed"
    assert journal == ["checking (malformed_response)", "paused (malformed_response)", "resumed (1 of 3)"]


def test_no_tester_in_fifteen_observed_seconds_keeps_the_block():
    control, clock, journal, watches = make()
    assert control.on_active_end(ENDED, **FACTS)
    clock.now += 14.9
    assert settle(control, "malformed_response") is control_module.NOTHING
    clock.now += 0.1
    assert settle(control, "malformed_response").action is Action.NONE
    assert watches[0].stopped and control.status()["last_outcome"] == "not_scan_tool"
    assert journal[-1] == "not_scan_tool (malformed_response)"


def test_unobservable_watch_gives_up_at_the_deadline():
    control, clock, journal, watches = make()
    assert control.on_active_end(ENDED, **FACTS)
    watches[0].stopped = True  # never observes (thread gone)
    clock.now += 44.0
    settle(control, "malformed_response")
    assert control.status()["state"] == "checking"
    clock.now += 1.0
    settle(control, "malformed_response")
    assert control.status()["last_outcome"] == "unobserved"


def test_cap_of_three_then_limit_reached_without_a_watch():
    control, clock, journal, watches = make()
    for _ in range(3):
        pause_once(control, clock, watches)
        clock.now += 61.0
        assert settle(control, "scan_tool_connected").action is Action.RESUME
        control.note_launch((0, False))
    assert not control.on_active_end(ENDED, **FACTS)
    assert len(watches) == 3 and control.status()["last_outcome"] == "limit_reached"
    assert journal[-1] == "limit_reached (malformed_response)"
    control.end_engine_run()
    assert control.status()["resumes"] == 0
    assert control.on_active_end(ENDED, **FACTS)


def test_non_candidate_reasons_are_silent_and_never_watch():
    control, _clock, journal, watches = make()
    for reason in ("helper_failed", "bus_asleep", "engine_not_running", "restoration_failed"):
        assert not control.on_active_end({**ENDED, "reason": reason}, **FACTS)
    assert watches == [] and journal == [] and control.status()["last_outcome"] is None


def test_ineligible_facts_are_recorded_and_journalled():
    control, _clock, journal, watches = make()
    assert not control.on_active_end(ENDED, **{**FACTS, "hold_active": True})
    assert not control.on_active_end(ENDED, **{**FACTS, "radar_marker": (1, False)})
    assert not control.on_active_end({**ENDED, "restored": False}, **FACTS)
    assert watches == []
    assert journal == ["ineligible:hold_active (malformed_response)",
                       "ineligible:radar_service (malformed_response)",
                       "ineligible:not_restored (malformed_response)"]


def test_watch_that_fails_to_start_or_has_not_ended_refuses():
    clock = Clock()
    journal = []

    def broken():
        raise OSError("no thread")
    control = ScanToolPauseControl(watch_factory=broken, monotonic=clock, journal=journal.append)
    control.note_launch((0, False))
    assert not control.on_active_end(ENDED, **FACTS)
    assert control.status()["last_outcome"] == "ineligible:watch_start_failed"

    control, clock, journal, watches = make()
    assert control.on_active_end(ENDED, **FACTS)
    watches[0].stop_works = False
    control.end_engine_run()  # its stop timed out; the thread is still alive
    assert not control.on_active_end(ENDED, **FACTS)
    assert len(watches) == 1 and journal[-1] == "ineligible:watch_start_failed (malformed_response)"


def test_watch_stop_timeout_defers_the_resume_and_logs_once():
    control, clock, journal, watches = make()
    pause_once(control, clock, watches)
    watches[0].stop_works = False
    clock.now += 61.0
    for _ in range(3):
        assert settle(control, "scan_tool_connected").action is Action.NONE
    assert journal.count("watch stop timed out; resume deferred") == 1
    watches[0].stop_works = True  # the thread ends; quiet is not re-proved from a dead watch
    assert settle(control, "scan_tool_connected").action is Action.RESUME


def test_engine_stop_during_a_pause_ends_it_and_resets_the_count():
    control, clock, journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    assert settle(control, "scan_tool_connected", running=False).action is Action.NONE
    control.end_engine_run()
    assert watches[0].stopped and control.status()["last_outcome"] == "engine_stopped"
    assert control.status()["state"] == "none"


def test_latch_reverts_a_pause_and_a_changed_reason_abandons():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    decision = settle(control, "scan_tool_connected", latched=True)
    assert decision.action is Action.REVERT
    assert (decision.reason, decision.detail) == ("malformed_response", "bad answer")
    assert control.status()["last_outcome"] == "abandoned" and watches[0].stopped

    control.note_launch((0, False))
    assert control.on_active_end(ENDED, **FACTS)
    assert settle(control, "held").action is Action.NONE
    assert control.status()["last_outcome"] == "abandoned" and watches[1].stopped


def test_auxiliary_block_clears_only_after_a_teardown_end():
    control, clock, _journal, watches = make()
    control.note_auxiliary_end({"reason": "engine_not_running", "restored": True},
                               teardown=True, latched=False)
    pause_once(control, clock, watches)
    assert control.display()[1] is not None
    clock.now += 61.0
    decision = settle(control, "scan_tool_connected", auxiliary="engine_not_running")
    assert decision.clear_auxiliary is True

    control.note_launch((0, False))
    control.note_auxiliary_end({"reason": "response_timeout", "restored": True},
                               teardown=False, latched=False)
    pause_once(control, clock, watches)
    assert control.display()[1] is None
    clock.now += 61.0
    assert settle(control, "scan_tool_connected", auxiliary="response_timeout").clear_auxiliary is False


def test_checking_detail_and_status_fields():
    control, clock, _journal, watches = make()
    assert control.detail_text("bad") == "bad"
    assert control.on_active_end(ENDED, **FACTS)
    assert control.detail_text("bad") == "bad" + pause.CHECKING_SUFFIX
    assert tuple(control.status()) == pause.STATUS_FIELDS


def test_flag_off_builds_nothing_and_flag_on_builds_a_control(capsys):
    assert control_module.from_args(SimpleNamespace(enable_scan_tool_resume=False), object()) is None
    assert capsys.readouterr().out == ""
    built = control_module.from_args(SimpleNamespace(enable_scan_tool_resume=True), object())
    assert isinstance(built, ScanToolPauseControl) and built.reason == "scan_tool_connected"
    assert capsys.readouterr().out == "scan-tool resume enabled\n"
