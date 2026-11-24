"""Broker side of the scan-tool pause: the one pause record, its watch, its journal lines.

Only the broker's collector thread calls ``on_active_end``, ``settle``,
``end_engine_run`` and ``close`` (the B-CAN auxiliary thread calls only
``note_auxiliary_end``; API threads only ``status``). The control's lock is a
leaf lock: callers never hold ``broker._lock`` while calling in, and the watch
is stopped (a bounded join) outside it. The rules themselves are in the pure
``scan_tool_pause`` module; this class only applies them.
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
    RESUME = "resume"
    REVERT = "revert"


@dataclass(frozen=True)
class Decision:
    """What the broker must do to its blocks after ``settle``.

    ``REVERT`` carries the reason and detail the pause replaced; ``RESUME``
    says whether the B-CAN block left by this epoch's teardown may go too
    (only while it still has ``auxiliary_reason``).
    """

    action: Action = Action.NONE
    reason: str | None = None
    detail: str | None = None
    clear_auxiliary: bool = False
    auxiliary_reason: str | None = None


NOTHING = Decision()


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
        self._resume_pending = False
        self._deferral_logged = False

    @property
    def reason(self) -> str:
        return pause.REASON

    def _now_iso(self) -> str:
        return self._wall().isoformat()

    # Helper ends -----------------------------------------------------------

    def note_launch(self, radar_marker) -> None:
        """A C-CAN claim succeeded: remember the radar marker; forget the last auxiliary end."""
        with self._lock:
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
            if not pause.is_candidate(end):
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
                self._watch, self._resume_pending, self._deferral_logged = watch, False, False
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
            pause.note_outcome(self._record, outcome, self._now_iso())
            self._resume_pending = False
        self._journal(f"{pause.outcome_text(outcome)} ({reason})")
        self._stop_watch()

    def _snapshot(self):
        watch = self._watch
        return watch.snapshot() if watch is not None else pause.Evidence()

    def settle(self, *, block_reason, auxiliary_reason, latched: bool, running: bool) -> Decision:
        """Advance the pause one collector cycle; the broker applies the returned decision."""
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
            elif not abandon and not self._resume_pending:
                self._resume_pending = pause.resume_due(
                    record, self._snapshot(), self._monotonic(), running=running)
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
        if state is PauseState.CHECKING:
            return NOTHING
        return self._resume_if_stopped(running, auxiliary_reason)

    def _resume_if_stopped(self, running: bool, auxiliary_reason) -> Decision:
        """Resume once the watch has ended (lease released); a timed-out stop retries next cycle."""
        with self._lock:
            if not (self._resume_pending and running):
                return NOTHING
        if not self._stop_watch():
            with self._lock:
                log = not self._deferral_logged
                self._deferral_logged = True
            if log:
                self._journal("watch stop timed out; resume deferred")
            return NOTHING
        with self._lock:
            record = self._record
            clear_auxiliary = (record.auxiliary_resumable
                               and auxiliary_reason == record.auxiliary_reason)
            left = record.auxiliary_reason
            pause.note_outcome(record, Outcome.RESUMED, self._now_iso())
            record.auxiliary_resumable, record.auxiliary_reason = False, None
            self._resume_pending = False
            count = record.resumes
        self._journal(f"resumed ({count} of {pause.RESUME_LIMIT})")
        return Decision(Action.RESUME, clear_auxiliary=clear_auxiliary, auxiliary_reason=left)

    def end_engine_run(self) -> None:
        """Passive evidence ended the engine-running epoch: drop any pause and reset the count."""
        with self._lock:
            active = self._record.state is not PauseState.NONE
        if active:
            self._finish(Outcome.ENGINE_STOPPED)
        else:
            self._stop_watch()
        with self._lock:
            self._record.resumes = 0
            self._resume_pending = False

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
