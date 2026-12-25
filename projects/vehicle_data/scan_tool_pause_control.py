"""Broker side of the scan-tool pause: the one pause record, its watch, its journal lines.

Only the broker's collector thread advances the pause (the B-CAN auxiliary thread
calls only ``note_auxiliary_end``; shutdown calls ``close``; API threads only read).
The control's lock is a leaf lock: callers never hold ``broker._lock`` while
calling in, and the watch is stopped (a bounded join) outside it. The rules
themselves are in the pure ``scan_tool_pause`` module; this class only applies them.

A resume takes three calls, so that the bus is watched until the launch:
``resume_ready`` (nothing changes, the watch runs on), then, with every other
admission step behind it, ``confirm_resume`` (stops the watch and judges its final
evidence), then, once the launch is claimed, ``commit_resume`` (which counts it) or
``refuse_resume``. Anything short of a claim leaves the pause in place, uncounted,
with a fresh watch and a fresh quiet period.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import threading
import time

from projects.vehicle_data import scan_tool_pause as pause
from projects.vehicle_data.scan_tool_pause import Ineligible, Outcome, PauseRecord, PauseState

ARGUMENT = pause.FLAG.removeprefix("--").replace("-", "_")
STATUS_KEY = pause.STATUS_KEY  # re-exported for the broker
JOURNAL_PREFIX = "scan-tool-pause"
STARTUP_LINE = "scan-tool resume enabled"


class Action(StrEnum):
    NONE = "none"
    MARK_PAUSED = "mark_paused"
    REVERT = "revert"


@dataclass(frozen=True)
class Decision:
    """What the broker must do to its C-CAN block after ``settle``.

    ``REVERT`` carries the reason and detail the pause replaced.
    """

    action: Action = Action.NONE
    reason: str | None = None
    detail: str | None = None


NOTHING = Decision()


@dataclass(frozen=True)
class ConfirmedResume:
    """A resume whose quiet period held up to the watch's stop; claim the launch now.

    ``auxiliary_reason`` is the B-CAN block this epoch's teardown left, which may go
    too while it is still that; None when the B-CAN helper ended on its own.
    """

    auxiliary_reason: str | None


def _journal(text: str) -> None:
    # The collector already prints its journal lines this way.
    print(f"{JOURNAL_PREFIX} {text}", flush=True)


class ScanToolPauseControl:
    def __init__(self, *, watch_factory, monotonic=time.monotonic,
                 wall=lambda: datetime.now(timezone.utc), journal=_journal):
        self._watch_factory = watch_factory
        self._monotonic = monotonic
        self._wall = wall
        self._journal = journal
        self._lock = threading.Lock()
        self._record = PauseRecord()
        self._watch = None
        self._stop_deferred = False  # a resume's watch stop timed out; it is still ending
        self._logged: set[str] = set()  # lines journalled once per pause

    @property
    def reason(self) -> str:
        return pause.REASON

    def _now_iso(self) -> str:
        return self._wall().isoformat()

    def _journal_once(self, text: str) -> None:
        with self._lock:
            if text in self._logged:
                return
            self._logged.add(text)
        self._journal(text)

    # Helper ends -----------------------------------------------------------

    def note_launch(self, radar_marker) -> None:
        """A C-CAN claim succeeded: remember the radar marker; forget the last ends.

        The last outcome explains why the helper is off, so it ends with a launch
        (``commit_resume`` then records the launch's own ``resumed``).
        """
        with self._lock:
            pause.forget_outcome(self._record)
            self._record.tester_block = False  # a launch has no block
            self._record.radar_at_claim = radar_marker
            self._record.auxiliary_resumable = False
            self._record.auxiliary_reason = None

    def note_auxiliary_end(self, outcome: dict, *, teardown: bool, latched: bool) -> None:
        resumable = pause.auxiliary_resumable(outcome, teardown=teardown, latched=latched)
        with self._lock:
            self._record.auxiliary_resumable = resumable
            self._record.auxiliary_reason = str(outcome.get("reason")) if resumable else None

    def on_active_end(self, outcome: dict, *, detail: str, active_latched: bool,
                      auxiliary_latched: bool, hold_active: bool, radar_marker,
                      collector_stopping: bool) -> bool:
        """Start checking an eligible C-CAN end; True when a watch was started."""
        with self._lock:
            end = pause.ActiveEnd(
                reason=str(outcome.get("reason", "helper_failed")),
                restored=outcome.get("restored"),
                interface_mode=outcome.get("interface_mode"),
                active_latched=active_latched, auxiliary_latched=auxiliary_latched,
                hold_active=hold_active, radar_at_claim=self._record.radar_at_claim,
                radar_at_end=radar_marker, collector_stopping=collector_stopping,
            )
            candidate = pause.is_candidate(end)
            pause.note_stand_down(self._record, candidate)
            if not candidate:
                return False
            refusal = pause.eligibility(end, self._record.resumes)
            if refusal is None and self._watch is not None and self._watch.alive:
                refusal = Ineligible.WATCH_START_FAILED  # an earlier watch has not ended yet
            if refusal is None:
                try:
                    watch = self._watch_factory()
                    watch.start()
                except Exception:
                    refusal = Ineligible.WATCH_START_FAILED
            if refusal is not None:
                pause.note_outcome(self._record, refusal, self._now_iso())
            else:
                self._watch, self._stop_deferred = watch, False
                self._logged.clear()
                pause.begin_checking(self._record, end, detail, self._monotonic())
        if refusal is not None:
            self._journal(f"{pause.outcome_text(refusal)} ({end.reason})")
            return False
        self._journal(f"checking ({end.reason})")
        return True

    # Collector cycle ---------------------------------------------------------

    def _stop_watch(self) -> bool:
        """Stop the current watch outside the lock; keep its handle while it is still alive."""
        with self._lock:
            watch = self._watch
        if watch is None:
            return True
        stopped = watch.stop(pause.WATCH_STOP_SECONDS)
        with self._lock:
            if stopped and self._watch is watch:
                self._watch = None
        return stopped

    def _finish(self, outcome: Outcome | Ineligible) -> None:
        with self._lock:
            reason = self._record.original_reason
            watch = self._watch
            pause.note_outcome(self._record, outcome, self._now_iso())
            self._stop_deferred = False
            if outcome is Outcome.NOT_SCAN_TOOL:
                self._record.tester_block = False
        self._journal(f"{pause.outcome_text(outcome)} ({reason})")
        self._stop_watch()
        # A request too late to make this a pause still shows that a tester is there.
        if watch is not None and watch.snapshot().tester_frames:
            with self._lock:
                pause.note_tester(self._record)

    def _snapshot(self):
        watch = self._watch
        return watch.snapshot() if watch is not None else pause.Evidence()

    def settle(self, *, block_reason, latched: bool) -> Decision:
        """Advance the pause one collector cycle; the broker applies the returned decision.

        This never ends a pause in a resume: that is ``confirm_resume``'s alone.
        """
        decided = None
        with self._lock:
            record = self._record
            state = record.state
            if state is PauseState.NONE:
                return NOTHING
            original = (record.original_reason, record.original_detail)
            expected = original[0] if state is PauseState.CHECKING else pause.REASON
            abandon = latched or block_reason != expected
            if not abandon and state is PauseState.CHECKING:
                decided = pause.classify(record.ended_at, self._snapshot(), self._monotonic())
                if decided is PauseState.PAUSED:
                    pause.mark_paused(record, self._now_iso())
        if abandon:
            self._finish(Outcome.ABANDONED)
            if latched and state is PauseState.PAUSED:
                return Decision(Action.REVERT, reason=original[0], detail=original[1])
            return NOTHING
        if decided is PauseState.PAUSED:
            self._journal(f"paused ({original[0]})")
            return Decision(Action.MARK_PAUSED)
        if decided is not None:
            self._finish(decided)
            return NOTHING
        if state is PauseState.PAUSED:
            self._replace_dead_watch()
        return NOTHING

    def _replace_dead_watch(self) -> None:
        """A pause always has a watch: one that ended without a usable final evidence is replaced."""
        with self._lock:
            watch = self._watch
            if watch is not None and (watch.alive or pause.quiet_confirmed(
                    watch.snapshot(), self._monotonic())):
                return
            self._watch, self._stop_deferred = None, False
        self._start_fresh_watch()

    def _start_fresh_watch(self) -> None:
        """Observe again from nothing; a failed start leaves the pause and is retried next cycle."""
        try:
            watch = self._watch_factory()
            watch.start()
        except Exception:
            self._journal_once("watch start failed; still paused, retrying")
            return
        with self._lock:
            self._watch = watch

    # Resume --------------------------------------------------------------------

    def resume_ready(self, *, running: bool) -> bool:
        """The quiet period is due (or its watch is still ending); decides nothing yet."""
        with self._lock:
            if self._record.state is not PauseState.PAUSED or not running:
                return False
            return self._stop_deferred or pause.resume_due(
                self._record, self._snapshot(), self._monotonic(), running=running)

    def confirm_resume(self, *, admitted) -> ConfirmedResume | None:
        """Stop the watch and judge its final evidence; None leaves the pause in place.

        The caller claims the launch at once and answers with ``commit_resume`` or
        ``refuse_resume``. ``admitted`` is asked after the join, which is long enough
        for a shutdown to begin or a late B-CAN end to latch; the next cycle, if there
        is one, settles what a refusal here means.
        """
        with self._lock:
            watch = self._watch
        if watch is None:
            return None
        if not self._stop_watch():
            with self._lock:
                self._stop_deferred = True
            self._journal_once("watch stop timed out; resume deferred")
            return None
        final = watch.snapshot()
        with self._lock:
            self._stop_deferred = False
            confirmed = pause.quiet_confirmed(final, self._monotonic())
            left = self._record.auxiliary_reason if self._record.auxiliary_resumable else None
        if not admitted():
            return None
        if not confirmed:
            self._journal("resume withdrawn; the quiet period starts again")
            self._start_fresh_watch()
            return None
        return ConfirmedResume(auxiliary_reason=left)

    def commit_resume(self) -> None:
        """The confirmed resume's launch is claimed: end the pause and count it."""
        with self._lock:
            pause.note_outcome(self._record, Outcome.RESUMED, self._now_iso())
            count = self._record.resumes
        self._journal(f"resumed ({count} of {pause.RESUME_LIMIT})")

    def refuse_resume(self) -> None:
        """The confirmed resume's launch was not claimed: stay paused and observe again."""
        self._start_fresh_watch()

    # Engine run ----------------------------------------------------------------

    def end_engine_run(self, *, stop_observed: bool) -> bool:
        """Passive evidence no longer shows this engine run; True when its blocks may go.

        Losing sight of the engine is not a stop: a USB outage or another bus owner
        does that with the engine running and the tester still talking. So without an
        observed stop a pause and its watch carry on, a block that a tester of this run
        may have caused stays (the resume limit's among them), and the count is never reset.
        """
        with self._lock:
            active = self._record.state is not PauseState.NONE
            kept = active or self._record.tester_block
        if kept and not stop_observed:
            return False
        if active:
            self._finish(Outcome.ENGINE_STOPPED)
        else:
            self._stop_watch()
        with self._lock:
            if self._record.last_outcome != Outcome.ENGINE_STOPPED:
                pause.forget_outcome(self._record)
            if stop_observed:
                self._record.resumes = 0
                self._record.tester_in_run = self._record.tester_block = False
        return True

    def close(self) -> None:
        self._stop_watch()

    # Readers -------------------------------------------------------------------

    def display(self) -> tuple[dict | None, dict | None]:
        with self._lock:
            return pause.display_updates(self._record)

    def detail_text(self, blocked_detail: str) -> str:
        with self._lock:
            return pause.detail_text(self._record, blocked_detail)

    def status(self) -> dict:
        with self._lock:
            return pause.status_view(self._record, self._snapshot(), self._monotonic(),
                                     self._wall())


def from_args(args, manager, *, monotonic=time.monotonic) -> ScanToolPauseControl | None:
    """The control when the flag is on, else None (the broker then behaves as without it)."""
    if not getattr(args, ARGUMENT, False):
        return None
    from projects.vehicle_data.scan_tool_watch import ScanToolWatch

    _journal_startup()
    return ScanToolPauseControl(
        watch_factory=lambda: ScanToolWatch(manager, monotonic=monotonic), monotonic=monotonic)


def _journal_startup() -> None:
    print(STARTUP_LINE, flush=True)
