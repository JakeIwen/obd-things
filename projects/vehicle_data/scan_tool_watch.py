"""Receive-only C-CAN tester watch for the scan-tool pause; it has no send path.

Runs only while both drive helpers are stopped, so every frame that passes the
tester filters is another tester's: the Pi's own request signatures are
deliberately not excluded (AlfaOBD itself read the Pi's `22 01A1`). It holds the
same shared passive turn and leases as the display feeds, re-proves the route
(identity, healthy, listen-only, no inhibit) once a second and yields to a
waiting cooperative active owner. Anything that stops observation (lease,
route, adapter, truncation, exception) is recorded as a gap; only the evidence
it writes leaves this module. A requested stop reads what is still queued and
publishes final evidence, which alone decides whether a resume may go ahead.
"""
from __future__ import annotations

import socket
import struct
import threading
import time

from lib import can_handoff
from projects.vehicle_data import pcm_electrical as pcm
from projects.vehicle_data import scan_tool_pause as pause
from projects.vehicle_data.can_interfaces import C_CAN_ROLE
from projects.vehicle_data.display_route import check_display_route, passive_display_route
from projects.vehicle_data.tester_request_filters import FILTERS

SO_RXQ_OVFL = getattr(socket, "SO_RXQ_OVFL", 40)
C_CAN_BITRATE = 500000
THREAD_NAME = "van-scan-tool-watch"


class WatchEvidence:
    """What the watch has observed, on the monotonic clock; written only by the watch thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._observing = False
        self._segment_start = None
        self._heartbeat = None
        self._closed = 0.0
        self._frames = 0
        self._first_observed = None
        self._first_at = None
        self._classify_at = None
        self._last_tester = None
        self._stopped_start = None

    def _beat(self, now):
        """Extend the open segment to ``now`` (lock held), or start one after a late beat."""
        if not self._observing:
            return
        if now - self._heartbeat > pause.OBSERVATION_GAP_SECONDS:
            self._close_segment()
            self._observing, self._segment_start = True, now
        self._heartbeat = now
        missing = pause.CLASSIFY_OBSERVED_SECONDS - self._closed
        if self._classify_at is None and now - self._segment_start >= missing:
            self._classify_at = self._segment_start + missing

    def _close_segment(self):
        if self._observing and self._segment_start is not None and self._heartbeat is not None:
            self._closed += max(0.0, self._heartbeat - self._segment_start)
        self._observing = False
        self._segment_start = None

    def begin(self, now: float) -> None:
        """Observation starts: the filtered socket is bound inside a verified lease."""
        with self._lock:
            self._close_segment()
            self._observing, self._segment_start, self._heartbeat = True, now, now

    def heartbeat(self, now: float) -> None:
        """Everything queued up to ``now`` has been read; a late beat breaks continuity."""
        with self._lock:
            self._beat(now)

    def foreign(self, now: float) -> None:
        """A tester request (or lost frames, which may have been one) was received at ``now``."""
        # One update: a snapshot between the beat and the frame would read this
        # frame's own time as proof of quiet.
        with self._lock:
            self._beat(now)
            self._frames += 1
            if self._first_observed is None:
                open_part = (now - self._segment_start
                             if self._observing and self._segment_start is not None else 0.0)
                self._first_observed = self._closed + max(0.0, open_part)
                self._first_at = now
            self._last_tester = now

    def gap(self, now: float) -> None:
        """Observation stopped; the open segment ends at its last heartbeat."""
        with self._lock:
            self._close_segment()

    def finish(self, now: float) -> None:
        """A requested stop, with the queue read up to ``now``: keep the final segment's start."""
        with self._lock:
            self._beat(now)
            self._stopped_start = self._segment_start
            self._close_segment()

    def end(self) -> None:
        with self._lock:
            self._close_segment()

    def snapshot(self, *, alive: bool) -> pause.Evidence:
        with self._lock:
            return pause.Evidence(
                alive=alive, observing=self._observing, segment_start=self._segment_start,
                heartbeat=self._heartbeat, closed_seconds=self._closed,
                tester_frames=self._frames, first_tester_observed=self._first_observed,
                first_tester_at=self._first_at, classify_observed_at=self._classify_at,
                last_tester=self._last_tester, stopped_segment_start=self._stopped_start,
            )


class ScanToolWatch:
    """One daemon thread observing C-CAN tester requests until ``stop``."""

    def __init__(self, manager, *, evidence: WatchEvidence | None = None,
                 socket_factory=socket.socket, monotonic=time.monotonic,
                 route=passive_display_route, check_route=check_display_route,
                 yield_requested=can_handoff.passive_yield_requested):
        self.manager = manager
        self.evidence = evidence if evidence is not None else WatchEvidence()
        self.socket_factory = socket_factory
        self.monotonic = monotonic
        self.route = route
        self.check_route = check_route
        self.yield_requested = yield_requested
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def snapshot(self) -> pause.Evidence:
        return self.evidence.snapshot(alive=self.alive)

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("scan-tool watch already started")
        self._thread = threading.Thread(target=self.run, name=THREAD_NAME, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = pause.WATCH_STOP_SECONDS) -> bool:
        """Ask the thread to end; True once it has (its socket closed, lease released)."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return not self.alive

    def _check(self, route) -> None:
        self.check_route(self.manager, C_CAN_ROLE, "C-CAN", C_CAN_BITRATE, route, listen_only=True)

    def _open(self, channel: str):
        sock = self.socket_factory(pcm.AF_CAN, socket.SOCK_RAW, pcm.CAN_RAW)
        try:
            sock.setsockopt(pcm.SOL_CAN_RAW, pcm.CAN_RAW_FILTER,
                            b"".join(struct.pack("=II", *item) for item in FILTERS))
            sock.setsockopt(socket.SOL_SOCKET, SO_RXQ_OVFL, 1)
            sock.bind((channel,))
            sock.settimeout(pause.RECEIVE_TIMEOUT_SECONDS)
        except BaseException:
            sock.close()
            raise
        return sock

    def _receive(self, sock, dropped: int) -> int:
        """Read one frame or time out; record it. Returns the kernel's drop counter."""
        try:
            frame, ancillary, flags, _address = sock.recvmsg(
                pcm.CAN_FRAME_SIZE, socket.CMSG_SPACE(4))
        except (socket.timeout, BlockingIOError):
            self.evidence.heartbeat(self.monotonic())
            return dropped
        now = self.monotonic()
        for level, kind, value in ancillary:
            if level == socket.SOL_SOCKET and kind == SO_RXQ_OVFL:
                count = struct.unpack("=I", value[:4])[0] if len(value) >= 4 else None
                if count != dropped:
                    self.evidence.foreign(now)  # lost frames may have been tester requests
                    dropped = count
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(frame) != pcm.CAN_FRAME_SIZE:
            self.evidence.gap(now)
            self.evidence.begin(now)
            return dropped
        # The kernel filter admits only tester requests, and the helpers are stopped.
        self.evidence.foreign(now)
        return dropped

    def _observe(self, route) -> None:
        channel = route[0]
        self._check(route)
        sock = self._open(channel)
        try:
            self.evidence.begin(self.monotonic())
            next_check = self.monotonic() + pause.ROUTE_RECHECK_SECONDS
            next_control = float("-inf")
            dropped = 0
            while not self._stop.is_set():
                if self.monotonic() >= next_control:
                    # A waiting wake or active owner holds the gate exclusively;
                    # release our shared turn within one receive timeout.
                    if self.yield_requested(C_CAN_ROLE):
                        return
                    next_control = self.monotonic() + pause.RECEIVE_TIMEOUT_SECONDS
                if self.monotonic() >= next_check:
                    self._check(route)
                    next_check = self.monotonic() + pause.ROUTE_RECHECK_SECONDS
                dropped = self._receive(sock, dropped)
            # A request may have been queued since the last read. One read without
            # waiting settles it: any frame there already breaks the quiet.
            sock.settimeout(0.0)
            self._receive(sock, dropped)
            self.evidence.finish(self.monotonic())
        finally:
            self.evidence.gap(self.monotonic())
            sock.close()

    def run(self) -> None:
        try:
            while not self._stop.is_set():
                retry = pause.RECEIVE_TIMEOUT_SECONDS
                try:
                    with self.route(self.manager, C_CAN_ROLE) as route:
                        self._observe(route)
                except Exception:  # fail closed: not observing
                    self.evidence.gap(self.monotonic())
                    # Every attempt appends to the observer lock files, and a pause can
                    # last as long as the fault does.
                    retry = pause.FAILURE_RETRY_SECONDS
                self._stop.wait(retry)
        finally:
            self.evidence.end()
