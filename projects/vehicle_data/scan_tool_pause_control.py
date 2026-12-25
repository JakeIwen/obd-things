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

A watch goes away only through ``_retire_watch``, which folds its final evidence into
the record. Nothing may conclude "no tester" from a watch that is still alive: it can
still receive a request.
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
        self._stop_deferred = False  # the last stop timed out; that watch is still ending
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
        if refusal is not None:
            self._retire_watch()  # one still ending may know of a tester
        elif not self._start_watch():
            refusal = Ineligible.WATCH_START_FAILED
        with self._lock:
            if refusal is not None:
                pause.note_outcome(self._record, refusal, self._now_iso())
            else:
                self._logged.clear()
                pause.begin_checking(self._record, end, detail, self._monotonic())
        if refusal is not None:
            self._journal(f"{pause.outcome_text(refusal)} ({end.reason})")
            return False
        self._journal(f"checking ({end.reason})")
        return True

    # Watch lifetime ------------------------------------------------------------

    def _retire_watch(self) -> pause.Evidence | None:
        """Stop the watch (a bounded join) and fold its final evidence into the record.

        The only place that stops a watch or lets go of one. None while the thread has
        not ended: what it still receives cannot be known, so the block is held as if a
        tester were there, until an observed engine stop.
        """
        with self._lock:
            watch = self._watch
        if watch is None:
            return pause.Evidence()
        ended = watch.stop(pause.WATCH_STOP_SECONDS)
        final = watch.snapshot()
        with self._lock:
            if final.tester_frames or not ended:
                pause.note_tester(self._record)
            self._stop_deferred = not ended
            if ended and self._watch is watch:
                self._watch = None
        return final if ended else None

    def _start_watch(self) -> bool:
        """Observe from nothing; False when the previous watch has not ended or the start fails."""
        if self._retire_watch() is None:
            return False
        try:
            watch = self._watch_factory()
            watch.start()
        except Exception:
            return False
        with self._lock:
            self._watch = watch
        return True

    # Collector cycle ---------------------------------------------------------

    def _finish(self, outcome: Outcome | Ineligible) -> None:
        final = self._retire_watch()
        with self._lock:
            reason = self._record.original_reason
            if outcome is Outcome.NOT_SCAN_TOOL and final is not None and not final.tester_frames:
                self._record.tester_block = False
            pause.note_outcome(self._record, outcome, self._now_iso())
        self._journal(f"{pause.outcome_text(outcome)} ({reason})")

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
        self._watch_again()

    def _watch_again(self) -> None:
        """Start a paused run's quiet period afresh; a failed start is retried next cycle."""
        if not self._start_watch():
            self._journal_once("watch start failed; still paused, retrying")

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
        final = self._retire_watch()
        if final is None:
            self._journal_once("watch stop timed out; resume deferred")
            return None
        with self._lock:
            confirmed = pause.quiet_confirmed(final, self._monotonic())
            left = self._record.auxiliary_reason if self._record.auxiliary_resumable else None
        if not admitted():
            return None
        if not confirmed:
            self._journal("resume withdrawn; the quiet period starts again")
            self._watch_again()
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
        self._watch_again()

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
        if active and not stop_observed:
            return False
        if active:
            self._finish(Outcome.ENGINE_STOPPED)
        else:
            self._retire_watch()
        with self._lock:
            if self._record.tester_block and not stop_observed:
                return False
            if self._record.last_outcome != Outcome.ENGINE_STOPPED:
                pause.forget_outcome(self._record)
            if stop_observed:
                self._record.resumes = 0
                self._record.tester_in_run = self._record.tester_block = False
        return True

    def close(self) -> None:
        self._retire_watch()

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
