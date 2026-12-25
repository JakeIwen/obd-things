"""Scan-tool pause control: transitions, decisions, journal lines, watch lifetime."""
import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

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
    """Evidence the test sets directly; stop() can be told to time out.

    ``testers`` are absolute frame times; ``segment_at`` moves the open segment's start
    (a gap); ``on_stop`` runs inside stop(), before the thread ends; without ``observes``
    the thread lives but never gets its lease.
    """

    def __init__(self, clock):
        self.clock, self.started, self.stopped, self.stop_works = clock, False, False, True
        self.start_at = self.segment_at = self.stopped_at = self.on_stop = None
        self.testers = []
        self.observes = True

    @property
    def alive(self):
        return self.started and not self.stopped

    def start(self):
        self.started, self.start_at = True, self.clock.now
        self.segment_at = self.start_at

    def stop(self, timeout):
        if self.on_stop is not None and self.alive:
            hook, self.on_stop = self.on_stop, None
            hook()
        if self.stop_works and not self.stopped:
            self.stopped, self.stopped_at = True, self.clock.now
        return self.stopped

    def snapshot(self):
        now = self.clock.now if self.stopped_at is None else self.stopped_at
        seen = [t for t in self.testers if t <= now]
        classified = self.start_at + pause.CLASSIFY_OBSERVED_SECONDS
        observed = self.observes and (self.alive or self.stopped_at is not None)
        return Evidence(alive=self.alive, observing=self.observes and self.alive, segment_start=self.segment_at,
                        heartbeat=now if observed else None,
                        tester_frames=len(seen),
                        first_tester_observed=(seen[0] - self.start_at) if seen else None,
                        first_tester_at=seen[0] if seen else None,
                        classify_observed_at=classified if observed and now >= classified else None,
                        last_tester=seen[-1] if seen else None,
                        stopped_segment_start=self.segment_at if self.stopped_at else None)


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


def settle(control, reason, *, latched=False):
    return control.settle(block_reason=reason, latched=latched)


def confirm(control, *, admitted=True):
    """One cycle's resume attempt up to the claim, as the broker makes it."""
    assert settle(control, "scan_tool_connected") is control_module.NOTHING
    if not control.resume_ready(running=True):
        return None
    return control.confirm_resume(admitted=lambda: admitted)


def resume(control):
    """A resume attempt whose launch claim succeeds; True when it resumed."""
    if confirm(control) is None:
        return False
    control.note_launch((0, False))
    control.commit_resume()
    return True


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
    assert not resume(control)
    clock.now += 1.0
    assert resume(control) and watches[0].stopped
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
        assert resume(control)
    assert not control.on_active_end(ENDED, **FACTS)
    assert len(watches) == 3 and control.status()["last_outcome"] == "limit_reached"
    assert journal[-1] == "limit_reached (malformed_response)"
    assert not control.end_engine_run(stop_observed=False)  # the limit's block stays
    assert (control.status()["resumes"], control.status()["last_outcome"]) == (3, "limit_reached")
    assert not control.on_active_end(ENDED, **FACTS)
    assert control.end_engine_run(stop_observed=True)
    assert control.status()["resumes"] == 0 and control.status()["last_outcome"] is None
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
    control.end_engine_run(stop_observed=True)  # its stop timed out; the thread is still alive
    assert not control.on_active_end(ENDED, **FACTS)
    assert len(watches) == 1 and journal[-1] == "ineligible:watch_start_failed (malformed_response)"


def test_watch_stop_timeout_defers_the_resume_and_logs_once():
    control, clock, journal, watches = make()
    pause_once(control, clock, watches)
    watches[0].stop_works = False
    clock.now += 61.0
    for _ in range(3):
        assert not resume(control)
    assert journal.count("watch stop timed out; resume deferred") == 1
    watches[0].stop_works = True  # the thread ends, still quiet up to now
    assert resume(control)


def assert_paused_afresh(control, clock, watches, *, count):
    """Still paused with nothing counted, on a new watch that needs its own 60 s."""
    status = control.status()
    assert (status["state"], status["resumes"]) == ("paused", 0)
    assert len(watches) == count and watches[-1].alive
    clock.now += 59.0
    assert not resume(control)
    clock.now += 1.0
    assert resume(control) and control.status()["resumes"] == 1


def test_a_tester_frame_received_during_the_stop_withdraws_the_resume():
    control, clock, journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    watches[0].on_stop = lambda: watches[0].testers.append(clock.now)
    assert not resume(control)
    assert "resume withdrawn; the quiet period starts again" in journal
    assert_paused_afresh(control, clock, watches, count=2)


def test_a_gap_during_the_stop_withdraws_the_resume():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    watches[0].on_stop = lambda: setattr(watches[0], "segment_at", clock.now)
    assert not resume(control)
    assert_paused_afresh(control, clock, watches, count=2)


def test_a_delayed_stop_is_judged_by_its_final_evidence():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    watches[0].stop_works = False
    clock.now += 61.0
    assert not resume(control)  # due, but the thread has not ended
    clock.now += 1.0
    watches[0].testers.append(clock.now)  # it receives this before it ends
    watches[0].stop_works = True
    assert not resume(control)
    assert_paused_afresh(control, clock, watches, count=2)


def test_a_watch_that_ended_long_before_the_decision_is_replaced():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    watches[0].stop_works = False
    clock.now += 61.0
    assert not resume(control)
    watches[0].stop_works = True
    watches[0].stop(0)  # ends by itself, then nothing watches for 3 s
    clock.now += 3.0
    assert not resume(control)
    assert_paused_afresh(control, clock, watches, count=2)


def test_a_refused_claim_keeps_the_pause_uncounted():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    assert confirm(control) is not None
    control.refuse_resume()
    assert_paused_afresh(control, clock, watches, count=2)


def test_an_unadmitted_resume_neither_counts_nor_watches_again():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    assert confirm(control, admitted=False) is None
    assert control.status()["state"] == "paused" and control.status()["resumes"] == 0
    assert len(watches) == 1 and not watches[0].alive


def test_a_failed_watch_start_keeps_the_pause_and_is_retried():
    clock, journal, watches, broken = Clock(), [], [], []

    def factory():
        if broken:
            raise OSError("no thread")
        watches.append(FakeWatch(clock))
        return watches[-1]
    control = ScanToolPauseControl(watch_factory=factory, monotonic=clock, journal=journal.append)
    control.note_launch((0, False))
    pause_once(control, clock, watches)
    clock.now += 61.0
    assert confirm(control) is not None
    broken.append(True)
    control.refuse_resume()
    for _ in range(3):
        assert not resume(control)
    assert control.status()["state"] == "paused"
    assert journal.count("watch start failed; still paused, retrying") == 1
    broken.clear()
    assert not resume(control)
    assert_paused_afresh(control, clock, watches, count=2)


def test_engine_stop_during_a_pause_ends_it_and_resets_the_count():
    control, clock, journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    assert not control.resume_ready(running=False)
    assert control.end_engine_run(stop_observed=True)
    assert watches[0].stopped and control.status()["last_outcome"] == "engine_stopped"
    assert control.status()["state"] == "none"


def test_losing_sight_of_the_engine_leaves_a_check_or_a_pause_alone():
    control, clock, _journal, watches = make()
    assert control.on_active_end(ENDED, **FACTS)
    assert not control.end_engine_run(stop_observed=False)
    assert control.status()["state"] == "checking" and watches[0].alive
    watches[0].testers.append(clock.now)
    settle(control, "malformed_response")
    assert not control.end_engine_run(stop_observed=False)
    assert control.status()["state"] == "paused" and watches[0].alive


def run_with_a_resumed_tester():
    """A run in which a tester was seen, paused for and resumed after."""
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    clock.now += 61.0
    assert resume(control)
    return control, clock, watches


def refused(control, **facts):
    assert not control.on_active_end(ENDED, **{**FACTS, **facts})


def unwatched(control, clock, watches):
    assert control.on_active_end(ENDED, **FACTS)
    watches[-1].stopped = True
    clock.now += 45.0
    settle(control, "malformed_response")
    assert control.status()["last_outcome"] == "unobserved"


def quiet_check(control, clock, watches):
    assert control.on_active_end(ENDED, **FACTS)
    clock.now += 15.0
    settle(control, "malformed_response")
    assert control.status()["last_outcome"] == "not_scan_tool"


def test_unknown_evidence_lifts_an_ended_checks_block_only_when_no_tester_was_seen():
    cases = {
        "ineligible": lambda c, k, w: refused(c, hold_active=True),
        "unobserved": unwatched,
    }
    for name, stand_down in cases.items():
        control, clock, _journal, watches = make()
        stand_down(control, clock, watches)
        assert control.end_engine_run(stop_observed=False), name
        control, clock, watches = run_with_a_resumed_tester()
        stand_down(control, clock, watches)
        assert not control.end_engine_run(stop_observed=False), name
        assert control.end_engine_run(stop_observed=True), name
        stand_down(control, clock, watches)  # a new run knows of no tester
        assert control.end_engine_run(stop_observed=False), name


def test_a_check_that_saw_no_tester_releases_the_block_even_after_an_earlier_pause():
    control, clock, watches = run_with_a_resumed_tester()
    quiet_check(control, clock, watches)
    assert control.end_engine_run(stop_observed=False)
    assert control.status()["resumes"] == 1


def test_a_tester_seen_too_late_for_a_pause_still_keeps_the_block():
    control, clock, _journal, watches = make()
    assert control.on_active_end(ENDED, **FACTS)
    watches[0].testers.append(clock.now + 15.5)
    clock.now += 16.0
    settle(control, "malformed_response")
    assert control.status()["last_outcome"] == "not_scan_tool"
    assert not control.end_engine_run(stop_observed=False)


def end_check_while_the_watch_hangs(outcome):
    """A check that saw no tester ends as ``outcome`` but its watch's stop times out."""
    control, clock, _journal, watches = make()
    assert control.on_active_end(ENDED, **FACTS)
    watches[0].stop_works = False
    if outcome == "unobserved":
        watches[0].observes = False
    clock.now += 45.0 if outcome == "unobserved" else 15.0
    settle(control, "malformed_response")
    assert control.status()["last_outcome"] == outcome and watches[0].alive
    return control, clock, watches


@pytest.mark.parametrize("outcome", ["not_scan_tool", "unobserved"])
@pytest.mark.parametrize("late_request", [True, False])
def test_a_check_whose_watch_has_not_ended_holds_the_block_until_a_stop(outcome, late_request):
    control, clock, watches = end_check_while_the_watch_hangs(outcome)
    assert not control.end_engine_run(stop_observed=False)  # it may yet receive a request
    clock.now += 1.0
    if late_request:
        watches[0].testers.append(clock.now)
    watches[0].stop_works = True
    assert not control.end_engine_run(stop_observed=False)
    assert control.end_engine_run(stop_observed=True)
    assert control.on_active_end(ENDED, **FACTS)  # the next run is checked by a new watch
    clock.now += 15.0
    settle(control, "malformed_response")
    assert control.end_engine_run(stop_observed=False)


def test_a_stand_down_refused_while_an_old_watch_is_ending_holds_its_block():
    for facts in ({}, {"hold_active": True}):
        control, clock, _journal, watches = make()
        pause_once(control, clock, watches)
        watches[0].stop_works = False
        assert control.end_engine_run(stop_observed=True)  # its stop timed out
        control.note_launch((0, False))
        refused(control, **facts)
        assert len(watches) == 1
        assert not control.end_engine_run(stop_observed=False)
        assert control.end_engine_run(stop_observed=True)


def test_only_the_retirement_stops_or_lets_go_of_a_watch():
    """A second place would be able to drop what the watch received last."""
    tree = ast.parse(Path(control_module.__file__).read_text())
    stops, lets_go = set(), set()
    for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        for node in ast.walk(function):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "stop"):
                stops.add(function.name)
            if (isinstance(node, ast.Attribute) and node.attr == "_watch"
                    and isinstance(node.ctx, ast.Store)):
                lets_go.add(function.name)
    assert stops == {"_retire_watch"}
    assert lets_go == {"__init__", "_retire_watch", "_start_watch"}


def test_a_pause_abandoned_for_a_latch_keeps_its_block():
    control, clock, _journal, watches = make()
    pause_once(control, clock, watches)
    assert settle(control, "scan_tool_connected", latched=True).action is Action.REVERT
    assert not control.end_engine_run(stop_observed=False)
    assert control.end_engine_run(stop_observed=True)


def test_an_ordinary_helper_end_after_a_resume_is_not_the_testers():
    """`engine_not_running` is the usual end of a drive; its block must not outlive it."""
    control, _clock, _watches = run_with_a_resumed_tester()
    assert not control.on_active_end({**ENDED, "reason": "engine_not_running"}, **FACTS)
    assert control.end_engine_run(stop_observed=False)


def test_a_launch_ends_the_previous_outcome():
    control, _clock, _journal, _watches = make()
    assert not control.on_active_end(ENDED, **{**FACTS, "hold_active": True})
    assert control.status()["last_outcome"] == "ineligible:hold_active"
    control.note_launch((0, False))
    assert control.status()["last_outcome"] is None and control.status()["last_outcome_at"] is None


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
    assert confirm(control).auxiliary_reason == "engine_not_running"
    control.note_launch((0, False))
    control.commit_resume()
    control.note_auxiliary_end({"reason": "response_timeout", "restored": True},
                               teardown=False, latched=False)
    pause_once(control, clock, watches)
    assert control.display()[1] is None
    clock.now += 61.0
    assert confirm(control).auxiliary_reason is None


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
