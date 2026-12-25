"""Pure rules of the scan-tool pause: when a stand-down is a pause, and when it ends.

When another tester talks to the PCM, the C-CAN helper reads its reply as a bad
answer and ends; the broker then blocks the helpers for the engine run. With the
pause enabled, a receive-only watch decides whether a tester was present (any
tester request in the first ``classify_observed_seconds`` of observation) and,
if so, relaunches the helpers after ``quiet_seconds`` of continuous observation
with no tester request, at most ``resume_limit`` times per engine run.

The JSON sidecar owns every name and number (the dashboard reads it too).
Nothing here opens a socket, starts a thread or imports the broker: the watch
supplies :class:`Evidence` and the control acts on these decisions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import json
from pathlib import Path
from types import MappingProxyType

VOCABULARY = json.loads(Path(__file__).with_name("scan_tool_pause.json").read_text())
FLAG = VOCABULARY["flag"]
FLAG_HELP = VOCABULARY["flag_help"]
REASON = VOCABULARY["reason"]
PAUSE_DETAIL = VOCABULARY["pause_detail"]
CHECKING_SUFFIX = VOCABULARY["checking_suffix"]
LIMITS = MappingProxyType(VOCABULARY["limits"])
CLASSIFY_OBSERVED_SECONDS = LIMITS["classify_observed_seconds"]
CLASSIFY_DEADLINE_SECONDS = LIMITS["classify_deadline_seconds"]
QUIET_SECONDS = LIMITS["quiet_seconds"]
RESUME_LIMIT = LIMITS["resume_limit"]
OBSERVATION_GAP_SECONDS = LIMITS["observation_gap_seconds"]
WATCH_STOP_SECONDS = LIMITS["watch_stop_seconds"]
RECEIVE_TIMEOUT_SECONDS = LIMITS["receive_timeout_seconds"]
ROUTE_RECHECK_SECONDS = LIMITS["route_recheck_seconds"]
FAILURE_RETRY_SECONDS = LIMITS["failure_retry_seconds"]
STATUS_KEY = VOCABULARY["status_key"]
STATUS_FIELDS = tuple(VOCABULARY["status_fields"])

# The broker's relaunch-blocking helper reasons (broker.RELAUNCH_BLOCKING_REASONS;
# a test pins the equality, since this pure module may not import the broker).
# A foreign reply can surface as any of the four.
CANDIDATE_REASONS = frozenset(
    {"malformed_response", "response_rejected", "response_timeout", "session_required"}
)
# The auxiliary helper's final when the epoch teardown terminated it.
AUXILIARY_TEARDOWN_REASON = "engine_not_running"
LISTEN_ONLY = "listen_only"


class PauseState(StrEnum):
    NONE = "none"
    CHECKING = "checking"
    PAUSED = "paused"


class Outcome(StrEnum):
    NOT_SCAN_TOOL = "not_scan_tool"
    UNOBSERVED = "unobserved"
    ABANDONED = "abandoned"
    ENGINE_STOPPED = "engine_stopped"
    RESUMED = "resumed"
    LIMIT_REACHED = "limit_reached"
    INELIGIBLE = "ineligible"


class Ineligible(StrEnum):
    NOT_RESTORED = "not_restored"
    RESTORATION_LATCHED = "restoration_latched"
    HOLD_ACTIVE = "hold_active"
    RADAR_SERVICE = "radar_service"
    COLLECTOR_STOPPING = "collector_stopping"
    WATCH_START_FAILED = "watch_start_failed"


def outcome_text(value: Outcome | Ineligible) -> str:
    """Status/journal text: ``ineligible:<fact>`` for a refused fact, else the outcome."""
    if isinstance(value, Ineligible):
        return f"{Outcome.INELIGIBLE}:{value}"
    return str(value)


@dataclass(frozen=True)
class ActiveEnd:
    """The facts at a validated C-CAN helper end that decide eligibility."""

    reason: str
    restored: object
    interface_mode: object
    active_latched: bool
    auxiliary_latched: bool
    hold_active: bool
    radar_at_claim: object
    radar_at_end: object
    collector_stopping: bool


@dataclass(frozen=True)
class Evidence:
    """One snapshot of the watch (monotonic seconds).

    ``closed_seconds`` sums finished observation segments; the open segment
    runs from ``segment_start`` to the last ``heartbeat``. ``first_tester_observed``
    is the observed total when the first tester frame arrived, ``first_tester_at``
    its time, and ``classify_observed_at`` the time the total reached
    ``classify_observed_seconds``. ``stopped_segment_start`` is set only in the final
    evidence of a watch that observed up to its requested stop (``heartbeat`` is then
    the stop); any other end of observation leaves it None.
    """

    alive: bool = False
    observing: bool = False
    segment_start: float | None = None
    heartbeat: float | None = None
    closed_seconds: float = 0.0
    tester_frames: int = 0
    first_tester_observed: float | None = None
    first_tester_at: float | None = None
    classify_observed_at: float | None = None
    last_tester: float | None = None
    stopped_segment_start: float | None = None


@dataclass
class PauseRecord:
    """The broker's one pause record; only the control mutates it."""

    state: PauseState = PauseState.NONE
    resumes: int = 0
    ended_at: float | None = None
    paused_at: str | None = None
    original_reason: str | None = None
    original_detail: str | None = None
    last_outcome: str | None = None
    last_outcome_at: str | None = None
    radar_at_claim: object = None
    auxiliary_resumable: bool = False
    auxiliary_reason: str | None = None
    # A tester was seen since the last observed engine stop.
    tester_in_run: bool = False
    # The current block follows a stand-down that tester may have caused, so only an
    # observed stop may lift it: losing sight of the engine proves nothing about the tester.
    tester_block: bool = False


def is_candidate(end: ActiveEnd) -> bool:
    """Only the relaunch-blocking reasons are considered; others keep today's handling silently."""
    return end.reason in CANDIDATE_REASONS


def radar_untouched(at_claim: object, at_end: object) -> bool:
    """No radar service run was requested during the run nor is active (USB recovery's rule)."""
    def marker(value):
        return (isinstance(value, tuple) and len(value) == 2
                and type(value[0]) is int and type(value[1]) is bool)
    return (marker(at_claim) and marker(at_end) and not at_claim[1] and not at_end[1]
            and at_claim[0] == at_end[0])


def eligibility(end: ActiveEnd, resumes: int) -> Outcome | Ineligible | None:
    """None when a candidate end may be checked; else the first failing fact."""
    if end.restored is not True or end.interface_mode != LISTEN_ONLY:
        return Ineligible.NOT_RESTORED
    if end.active_latched or end.auxiliary_latched:
        return Ineligible.RESTORATION_LATCHED
    if end.hold_active:
        return Ineligible.HOLD_ACTIVE
    if not radar_untouched(end.radar_at_claim, end.radar_at_end):
        return Ineligible.RADAR_SERVICE
    if resumes >= RESUME_LIMIT:
        return Outcome.LIMIT_REACHED
    if end.collector_stopping:
        return Ineligible.COLLECTOR_STOPPING
    return None


def auxiliary_resumable(outcome: dict, *, teardown: bool, latched: bool) -> bool:
    """True only for an auxiliary run that the C-CAN epoch's teardown ended, restored."""
    return (teardown and outcome.get("restored") is True and not latched
            and outcome.get("reason") == AUXILIARY_TEARDOWN_REASON)


def fresh(evidence: Evidence, now: float) -> bool:
    """The watch is alive, inside an observation segment, with a recent heartbeat."""
    return (evidence.alive and evidence.observing and evidence.segment_start is not None
            and evidence.heartbeat is not None
            and 0.0 <= now - evidence.heartbeat <= OBSERVATION_GAP_SECONDS)


def observed_seconds(evidence: Evidence) -> float:
    """Total observation so far: closed segments plus the open one up to its heartbeat."""
    open_part = 0.0
    if (evidence.observing and evidence.segment_start is not None
            and evidence.heartbeat is not None):
        open_part = max(0.0, evidence.heartbeat - evidence.segment_start)
    return evidence.closed_seconds + open_part


def classify(ended_at: float, evidence: Evidence, now: float) -> PauseState | Outcome | None:
    """PAUSED, NOT_SCAN_TOOL or UNOBSERVED once decided; None while still checking.

    The deadline is judged by when the evidence arose, not by when the collector
    reads it: evidence from before it counts late, evidence from after it never.
    """
    def in_time(at: float | None) -> bool:
        return at is not None and at - ended_at <= CLASSIFY_DEADLINE_SECONDS

    first = evidence.first_tester_observed
    if (first is not None and first < CLASSIFY_OBSERVED_SECONDS
            and in_time(evidence.first_tester_at)):
        return PauseState.PAUSED
    if in_time(evidence.classify_observed_at):
        return Outcome.NOT_SCAN_TOOL
    if now - ended_at >= CLASSIFY_DEADLINE_SECONDS:
        return Outcome.UNOBSERVED
    return None


def quiet_seconds(evidence: Evidence, now: float) -> float:
    """Continuous observation with no tester frame; 0 whenever observation is not fresh."""
    if not fresh(evidence, now):
        return 0.0
    start = evidence.segment_start
    if evidence.last_tester is not None and evidence.last_tester > start:
        start = evidence.last_tester
    return max(0.0, evidence.heartbeat - start)


def quiet_confirmed(evidence: Evidence, now: float) -> bool:
    """The final evidence of a stopped watch still proves the quiet period, just now.

    A tester frame, gap or overflow after the resume came due shortens the final
    segment; a stop that took long leaves the bus unobserved since its heartbeat.
    """
    start = evidence.stopped_segment_start
    if evidence.alive or start is None or evidence.heartbeat is None:
        return False
    if evidence.last_tester is not None and evidence.last_tester > start:
        start = evidence.last_tester
    return (evidence.heartbeat - start >= QUIET_SECONDS
            and 0.0 <= now - evidence.heartbeat <= OBSERVATION_GAP_SECONDS)


def resume_due(record: PauseRecord, evidence: Evidence, now: float, *, running: bool) -> bool:
    return (record.state is PauseState.PAUSED and running
            and quiet_seconds(evidence, now) >= QUIET_SECONDS)


def display_updates(record: PauseRecord) -> tuple[dict | None, dict | None]:
    """The (active, auxiliary) status updates for a pause; None where nothing changes.

    The detail is constant for the whole pause: history opens a new gap row
    whenever a metric's reason or detail changes.
    """
    if record.state is not PauseState.PAUSED:
        return None, None
    paused = {"state": "idle", "reason": REASON, "detail": PAUSE_DETAIL,
              "interface_mode": LISTEN_ONLY}
    return paused, (dict(paused) if record.auxiliary_resumable else None)


def detail_text(record: PauseRecord, blocked_detail: str) -> str:
    """Active-drive status detail for the current block, given today's blocked detail."""
    if record.state is PauseState.PAUSED:
        return PAUSE_DETAIL
    if record.state is PauseState.CHECKING:
        return blocked_detail + CHECKING_SUFFIX
    return blocked_detail


def _wall_of(monotonic_at: float | None, now: float, wall_now: datetime) -> str | None:
    if monotonic_at is None:
        return None
    return (wall_now - timedelta(seconds=max(0.0, now - monotonic_at))).isoformat()


def status_view(record: PauseRecord, evidence: Evidence, now: float,
                wall_now: datetime) -> dict:
    """The ``active_drive.scan_tool_pause`` status object (ISO UTC times)."""
    watching = record.state is not PauseState.NONE
    return dict(zip(STATUS_FIELDS, (
        str(record.state),
        record.resumes,
        RESUME_LIMIT,
        QUIET_SECONDS,
        round(quiet_seconds(evidence, now), 1) if watching else None,
        record.paused_at,
        _wall_of(evidence.last_tester, now, wall_now) if watching else None,
        record.original_reason,
        record.last_outcome,
        record.last_outcome_at,
    ), strict=True))


def note_stand_down(record: PauseRecord, candidate: bool) -> None:
    """A C-CAN helper end: a candidate is the known tester's doing until the watch shows none."""
    record.tester_block = candidate and record.tester_in_run


def note_tester(record: PauseRecord) -> None:
    record.tester_in_run = record.tester_block = True


def begin_checking(record: PauseRecord, end: ActiveEnd, detail: str, now: float) -> None:
    record.state = PauseState.CHECKING
    record.ended_at = now
    record.original_reason = end.reason
    record.original_detail = detail
    record.paused_at = None


def mark_paused(record: PauseRecord, wall: str) -> None:
    note_tester(record)
    record.state = PauseState.PAUSED
    record.paused_at = wall


def note_outcome(record: PauseRecord, outcome: Outcome | Ineligible, wall: str) -> None:
    """Record a terminal outcome and return to ``none`` (count increases on a resume)."""
    if outcome is Outcome.RESUMED:
        record.resumes += 1
    record.state = PauseState.NONE
    record.ended_at = None
    record.paused_at = None
    record.original_reason = None
    record.original_detail = None
    record.last_outcome = outcome_text(outcome)
    record.last_outcome_at = wall


def forget_outcome(record: PauseRecord) -> None:
    """The last outcome no longer describes the current engine run or launch."""
    record.last_outcome = None
    record.last_outcome_at = None
