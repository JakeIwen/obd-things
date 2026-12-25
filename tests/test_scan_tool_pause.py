"""Pure scan-tool pause rules: eligibility, classification, quiet period, cap, status."""
from bisect import bisect_left, bisect_right
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from projects.vehicle_data import broker
from projects.vehicle_data import scan_tool_pause as pause
from projects.vehicle_data.scan_tool_pause import Evidence, Ineligible, Outcome, PauseRecord, PauseState

FIXTURE = Path(__file__).with_name("fixtures") / "scan_tool_incident_20261123.json"
CLEAN_END = pause.ActiveEnd(
    reason="malformed_response", restored=True, interface_mode="listen_only",
    active_latched=False, auxiliary_latched=False, hold_active=False,
    radar_at_claim=(4, False), radar_at_end=(4, False), collector_stopping=False,
)


def observing(start, now, *, testers=(), closed=0.0):
    """Evidence of one continuous segment from ``start`` to ``now`` with these tester times."""
    low, high = bisect_left(testers, start), bisect_right(testers, now)  # testers are sorted
    classified = start + pause.CLASSIFY_OBSERVED_SECONDS - closed
    return Evidence(
        alive=True, observing=True, segment_start=start, heartbeat=now,
        closed_seconds=closed, tester_frames=high - low,
        first_tester_observed=(closed + testers[low] - start) if high > low else None,
        first_tester_at=testers[low] if high > low else None,
        classify_observed_at=classified if now >= classified else None,
        last_tester=testers[high - 1] if high > low else None,
    )


def test_candidates_are_exactly_the_broker_relaunch_blocking_reasons():
    assert pause.CANDIDATE_REASONS == broker.RELAUNCH_BLOCKING_REASONS
    for reason in sorted(broker.RELAUNCH_BLOCKING_REASONS):
        assert pause.is_candidate(replace(CLEAN_END, reason=reason))
    for reason in ("helper_failed", "bus_asleep", "engine_not_running", "restoration_failed"):
        assert not pause.is_candidate(replace(CLEAN_END, reason=reason))


def test_vocabulary_round_trips_through_the_json():
    data = json.loads(Path(pause.__file__).with_name("scan_tool_pause.json").read_text())
    assert [state.value for state in PauseState] == data["states"]
    assert [outcome.value for outcome in Outcome] == data["outcomes"]
    assert [fact.value for fact in Ineligible] == data["ineligible_facts"]
    assert pause.REASON == data["reason"] == "scan_tool_connected"
    assert pause.FLAG == "--enable-scan-tool-resume"
    assert dict(pause.LIMITS) == {
        "classify_observed_seconds": 15, "classify_deadline_seconds": 45,
        "quiet_seconds": 60, "resume_limit": 3, "observation_gap_seconds": 2.0,
        "watch_stop_seconds": 2.0, "receive_timeout_seconds": 0.25,
        "route_recheck_seconds": 1.0, "failure_retry_seconds": 5.0,
    }
    view = pause.status_view(PauseRecord(), Evidence(), 0.0, datetime.now(timezone.utc))
    assert tuple(view) == tuple(data["status_fields"])
    # The pause reason never comes from a helper and never blocks relaunch itself.
    assert pause.REASON not in broker.RELAUNCH_BLOCKING_REASONS
    assert pause.REASON not in broker.ACTIVE_DRIVE_FAILURE_REASONS


@pytest.mark.parametrize(("change", "expected"), [
    ({}, None),
    ({"restored": False}, Ineligible.NOT_RESTORED),
    ({"restored": None}, Ineligible.NOT_RESTORED),
    ({"interface_mode": "armed_diagnostic"}, Ineligible.NOT_RESTORED),
    ({"active_latched": True}, Ineligible.RESTORATION_LATCHED),
    ({"auxiliary_latched": True}, Ineligible.RESTORATION_LATCHED),
    ({"hold_active": True}, Ineligible.HOLD_ACTIVE),
    ({"radar_at_end": (5, False)}, Ineligible.RADAR_SERVICE),
    ({"radar_at_end": (4, True)}, Ineligible.RADAR_SERVICE),
    ({"radar_at_claim": (4, True)}, Ineligible.RADAR_SERVICE),
    ({"radar_at_claim": None}, Ineligible.RADAR_SERVICE),
    ({"collector_stopping": True}, Ineligible.COLLECTOR_STOPPING),
])
def test_eligibility_names_the_first_failing_fact(change, expected):
    assert pause.eligibility(replace(CLEAN_END, **change), 0) is expected


def test_cap_refuses_after_three_resumes_and_takes_precedence_over_later_facts():
    assert pause.eligibility(CLEAN_END, 2) is None
    assert pause.eligibility(CLEAN_END, 3) is Outcome.LIMIT_REACHED
    assert pause.eligibility(replace(CLEAN_END, collector_stopping=True), 3) is Outcome.LIMIT_REACHED
    assert pause.outcome_text(Outcome.LIMIT_REACHED) == "limit_reached"
    assert pause.outcome_text(Ineligible.HOLD_ACTIVE) == "ineligible:hold_active"


def test_resume_count_rises_only_on_resume():
    record = PauseRecord()
    for outcome in (Outcome.NOT_SCAN_TOOL, Outcome.UNOBSERVED, Outcome.ABANDONED, Ineligible.HOLD_ACTIVE):
        pause.note_outcome(record, outcome, "t")
    assert record.resumes == 0
    for _ in range(3):
        pause.begin_checking(record, CLEAN_END, "d", 0.0)
        pause.mark_paused(record, "t")
        pause.note_outcome(record, Outcome.RESUMED, "t")
    assert record.resumes == 3 and record.state is PauseState.NONE
    assert pause.eligibility(CLEAN_END, record.resumes) is Outcome.LIMIT_REACHED


def test_classify_tester_frame_inside_the_window_is_a_pause():
    assert pause.classify(0.0, observing(3.0, 4.0, testers=[3.5]), 4.0) is PauseState.PAUSED
    # 14.9 s observed when the frame came: still inside the window.
    assert pause.classify(0.0, observing(3.0, 20.0, testers=[17.9]), 20.0) is PauseState.PAUSED


def test_classify_fifteen_quiet_observed_seconds_is_not_a_scan_tool():
    assert pause.classify(0.0, observing(3.0, 17.9), 17.9) is None
    assert pause.classify(0.0, observing(3.0, 18.0), 18.0) is Outcome.NOT_SCAN_TOOL
    # A frame after the window does not reclassify it.
    assert pause.classify(0.0, observing(3.0, 19.0, testers=[18.5]), 19.0) is Outcome.NOT_SCAN_TOOL


def test_classify_counts_observed_time_across_gaps_and_gives_up_at_the_deadline():
    # 10 s in an earlier segment plus 4.9 s now: not yet decided.
    evidence = observing(30.0, 34.9, closed=10.0)
    assert pause.classify(0.0, evidence, 34.9) is None
    assert pause.classify(0.0, observing(30.0, 35.0, closed=10.0), 35.0) is Outcome.NOT_SCAN_TOOL
    # Never observed, or observed too little, by the 45 s deadline: today's block.
    assert pause.classify(0.0, Evidence(alive=True), 44.9) is None
    assert pause.classify(0.0, Evidence(alive=True), 45.0) is Outcome.UNOBSERVED
    assert pause.classify(0.0, observing(40.0, 45.0, closed=5.0), 45.0) is Outcome.UNOBSERVED
    # A tester frame seen in an earlier segment, inside the window, is still a pause.
    early = replace(observing(30.0, 45.0, closed=10.0), first_tester_observed=6.0,
                    first_tester_at=12.0, tester_frames=1, last_tester=12.0)
    assert pause.classify(0.0, early, 45.0) is PauseState.PAUSED


def test_the_classification_deadline_is_elapsed_time_whenever_the_collector_reads():
    # An inhibit kept the watch from observing until 45 s; the frame at 45.2 s is too late.
    late = observing(45.0, 45.5, testers=[45.2])
    assert late.first_tester_observed < pause.CLASSIFY_OBSERVED_SECONDS
    assert pause.classify(0.0, late, 45.5) is Outcome.UNOBSERVED
    assert pause.classify(0.0, observing(31.0, 46.5), 46.5) is Outcome.UNOBSERVED  # 15 s at 46 s
    # Evidence from before the deadline counts when the collector reads it late.
    assert pause.classify(0.0, observing(40.0, 50.0, testers=[44.8]), 50.0) is PauseState.PAUSED
    assert pause.classify(0.0, observing(29.0, 50.0), 50.0) is Outcome.NOT_SCAN_TOOL


def test_quiet_runs_from_the_later_of_segment_start_and_last_tester():
    assert pause.quiet_seconds(observing(0.0, 50.0, testers=[10.0]), 50.0) == 40.0
    assert pause.quiet_seconds(observing(20.0, 50.0), 50.0) == 30.0
    # A tester frame in an earlier segment does not shorten the current one.
    stale = replace(observing(20.0, 50.0), last_tester=15.0, tester_frames=1)
    assert pause.quiet_seconds(stale, 50.0) == 30.0


def test_quiet_is_zero_without_fresh_observation():
    evidence = observing(0.0, 70.0)
    assert pause.quiet_seconds(evidence, 72.0) == 70.0
    assert pause.quiet_seconds(evidence, 72.1) == 0.0  # heartbeat older than 2 s
    assert pause.quiet_seconds(replace(evidence, alive=False), 70.0) == 0.0  # dead watch
    assert pause.quiet_seconds(replace(evidence, observing=False), 70.0) == 0.0
    assert pause.quiet_seconds(Evidence(), 70.0) == 0.0


def test_resume_due_needs_a_pause_a_running_engine_and_sixty_quiet_seconds():
    record = PauseRecord(state=PauseState.PAUSED)
    assert not pause.resume_due(record, observing(0.0, 59.9), 59.9, running=True)
    assert pause.resume_due(record, observing(0.0, 60.0), 60.0, running=True)
    assert not pause.resume_due(record, observing(0.0, 60.0), 60.0, running=False)
    assert not pause.resume_due(record, replace(observing(0.0, 90.0), alive=False), 90.0, running=True)
    for state in (PauseState.NONE, PauseState.CHECKING):
        assert not pause.resume_due(PauseRecord(state=state), observing(0.0, 90.0), 90.0, running=True)


def test_final_evidence_confirms_only_sixty_quiet_seconds_up_to_a_recent_stop():
    final = Evidence(heartbeat=60.0, stopped_segment_start=0.0)
    assert pause.quiet_confirmed(final, 60.0) and pause.quiet_confirmed(final, 62.0)
    assert not pause.quiet_confirmed(final, 62.1)  # unobserved for too long since the stop
    assert not pause.quiet_confirmed(replace(final, alive=True), 60.0)
    assert not pause.quiet_confirmed(replace(final, last_tester=0.1), 60.0)
    assert not pause.quiet_confirmed(replace(final, stopped_segment_start=0.1), 60.0)
    assert not pause.quiet_confirmed(replace(final, stopped_segment_start=None), 60.0)


def test_pause_display_and_detail_stay_constant_for_the_whole_pause():
    record = PauseRecord()
    assert pause.display_updates(record) == (None, None)
    assert pause.detail_text(record, "bad answer") == "bad answer"
    pause.begin_checking(record, CLEAN_END, "bad answer", 0.0)
    assert pause.detail_text(record, "bad answer") == "bad answer" + pause.CHECKING_SUFFIX
    pause.mark_paused(record, "2026-11-23T23:51:46+00:00")
    seen = {repr(pause.display_updates(record)) for _ in range(5)}
    assert len(seen) == 1
    active, auxiliary = pause.display_updates(record)
    assert active == {"state": "idle", "reason": "scan_tool_connected",
                      "detail": pause.PAUSE_DETAIL, "interface_mode": "listen_only"}
    assert auxiliary is None
    record.auxiliary_resumable = True
    assert pause.display_updates(record)[1] == active
    assert not any(char.isdigit() for char in pause.PAUSE_DETAIL)


def test_auxiliary_resumable_only_for_a_restored_teardown_end():
    ended = {"reason": "engine_not_running", "restored": True}
    assert pause.auxiliary_resumable(ended, teardown=True, latched=False)
    assert not pause.auxiliary_resumable(ended, teardown=False, latched=False)
    assert not pause.auxiliary_resumable(ended, teardown=True, latched=True)
    assert not pause.auxiliary_resumable({**ended, "restored": False}, teardown=True, latched=False)
    assert not pause.auxiliary_resumable({**ended, "reason": "response_timeout"},
                                         teardown=True, latched=False)


def test_status_view_reports_times_in_utc_and_hides_watch_fields_when_idle():
    wall = datetime(2026, 11, 23, 23, 53, 0, tzinfo=timezone.utc)
    record = PauseRecord()
    pause.begin_checking(record, CLEAN_END, "bad answer", 0.0)
    pause.mark_paused(record, "2026-11-23T23:51:46+00:00")
    view = pause.status_view(record, observing(3.0, 80.0, testers=[50.0]), 80.0, wall)
    assert view["state"] == "paused" and view["original_reason"] == "malformed_response"
    assert view["quiet_seconds"] == 30.0 and view["quiet_needed_seconds"] == 60
    assert view["last_tester_request_at"] == (wall - timedelta(seconds=30)).isoformat()
    pause.note_outcome(record, Outcome.RESUMED, wall.isoformat())
    view = pause.status_view(record, observing(3.0, 80.0, testers=[50.0]), 80.0, wall)
    assert view["state"] == "none" and view["resumes"] == 1 and view["last_outcome"] == "resumed"
    assert view["quiet_seconds"] is None and view["last_tester_request_at"] is None
    assert view["original_reason"] is None and view["last_outcome_at"] == wall.isoformat()


def incident_tester_times():
    data = json.loads(FIXTURE.read_text())
    times, tenths = [], 0
    for delta in data["tenths_delta"]:
        tenths += delta
        times.append(tenths / 10)
    return times, data


def test_incident_fixture_is_small_and_carries_only_times():
    assert FIXTURE.stat().st_size < 40_000
    data = json.loads(FIXTURE.read_text())
    assert set(data) == {"description", "stand_down_mountain", "capture_end_tenths", "tenths_delta"}
    assert all(type(value) is int and value >= 0 for value in data["tenths_delta"])


def test_incident_replay_pauses_quickly_waits_out_the_module_switch_and_resumes_after_the_last_request():
    times, data = incident_tester_times()
    opened = 3.0  # the end is applied and the watch bound about 3 s after the failed poll
    record = PauseRecord()
    pause.begin_checking(record, CLEAN_END, "SingleFrame length 2 is not 5", 1.0)
    decided = None
    now = opened
    while decided is None:
        now += 0.25
        decided = pause.classify(1.0, observing(opened, now, testers=times), now)
    assert decided is PauseState.PAUSED and now <= opened + 1.0
    pause.mark_paused(record, data["stand_down_mountain"])

    resumed_at = None
    end = data["capture_end_tenths"] / 10
    while now < end:
        now += 0.25
        if pause.resume_due(record, observing(opened, now, testers=times), now, running=True):
            resumed_at = now
            break
    gap_start = max((b - a, a) for a, b in zip(times, times[1:]))[1]
    assert gap_start == pytest.approx(217.2)  # the 34 s PCM-to-TCM switch did not resume
    assert resumed_at == pytest.approx(times[-1] + pause.QUIET_SECONDS, abs=0.25)
    stand_down = datetime.fromisoformat(data["stand_down_mountain"])
    assert (stand_down + timedelta(seconds=resumed_at)).strftime("%H:%M") == "17:23"
