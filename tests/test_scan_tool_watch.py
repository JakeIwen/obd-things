"""Receive-only scan-tool watch: socket setup, lease, route, gaps, overflow, stop."""
import ast
from contextlib import contextmanager
import socket
import struct
import threading
import time
from pathlib import Path

from projects.vehicle_data import scan_tool_pause as pause
from projects.vehicle_data import scan_tool_watch
from projects.vehicle_data.scan_tool_watch import ScanToolWatch, WatchEvidence
from projects.vehicle_data.tester_request_filters import FILTERS

ROUTE = ("can7", "SERIAL-A", 0)
TIMEOUT = "timeout"


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Log:
    def __init__(self):
        self.in_lease = False
        self.leases = 0
        self.sends = []


class FakeSocket:
    """Scripted receive queue. Any send method is recorded and raises.

    ``queued`` is what a read without waiting (timeout 0, at a requested stop) finds.
    """

    def __init__(self, script, clock, log, on_empty, step=0.25):
        self.script, self.clock, self.log, self.on_empty, self.step = list(script), clock, log, on_empty, step
        self.options, self.bound, self.bound_in_lease, self.timeouts, self.closed = [], None, None, [], False
        self.queued = []

    def __getattr__(self, name):
        if name.startswith("send"):
            self.log.sends.append(name)
            raise AssertionError(f"scan-tool watch called {name}")
        raise AttributeError(name)

    def setsockopt(self, *args):
        self.options.append(args)

    def bind(self, address):
        self.bound, self.bound_in_lease = address, self.log.in_lease

    def settimeout(self, value):
        self.timeouts.append(value)

    def recvmsg(self, size, ancillary_size):
        if self.timeouts[-1] == 0.0:
            if not self.queued:
                raise BlockingIOError
            return self.queued.pop(0)
        self.clock.now += self.step
        if not self.script:
            self.on_empty()
            raise socket.timeout
        item = self.script.pop(0)
        if item == TIMEOUT:
            raise socket.timeout
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            item()
            raise socket.timeout
        return item

    def close(self):
        self.closed = True


def frame(can_id=0x98DA10F1, data=b"\x02\x3e\x01" + bytes(5)):
    return struct.pack("=IB3x8s", can_id, 8, data)


def received(can_id=0x98DA10F1, *, ancillary=(), flags=0, raw=None):
    return (raw if raw is not None else frame(can_id), list(ancillary), flags, ("can7",))


def overflow(count):
    return (socket.SOL_SOCKET, scan_tool_watch.SO_RXQ_OVFL, struct.pack("=I", count))


def make_watch(*scripts, route_fails=None, yield_at=None, check=None):
    """A watch whose each lease gets the next scripted socket; stops when scripts run out."""
    clock, log = Clock(), Log()
    sockets = []
    pending = list(scripts)
    holder = {}

    def stop_soon():
        holder["watch"]._stop.set()

    def factory(*args):
        script = pending.pop(0) if pending else []
        sock = FakeSocket(script, clock, log, on_empty=stop_soon)
        sockets.append(sock)
        return sock

    @contextmanager
    def route(manager, role):
        assert role == "c-can"
        log.leases += 1
        if route_fails is not None and route_fails(log.leases):
            raise RuntimeError("C-CAN lease unavailable")
        log.in_lease = True
        try:
            yield ROUTE
        finally:
            log.in_lease = False

    checks = []

    def check_route(manager, role, label, bitrate, checked, *, listen_only):
        checks.append((role, label, bitrate, checked, listen_only, clock.now))
        if check is not None:
            check(len(checks))

    def yielding(role):
        return yield_at is not None and yield_at(clock.now)

    watch = ScanToolWatch(object(), socket_factory=factory, monotonic=clock, route=route,
                          check_route=check_route, yield_requested=yielding)
    watch._stop.wait = lambda timeout: watch._stop.is_set()  # no real time between leases
    holder["watch"] = watch
    return watch, clock, log, sockets, checks


def test_socket_is_receive_only_filtered_and_bound_inside_the_lease():
    watch, _clock, log, sockets, checks = make_watch([TIMEOUT, received()])
    watch.run()
    sock = sockets[0]
    assert sock.options[0][:2] == (101, 1)
    assert list(struct.iter_unpack("=II", sock.options[0][2])) == list(FILTERS)
    assert (socket.SOL_SOCKET, scan_tool_watch.SO_RXQ_OVFL, 1) in sock.options
    assert sock.bound == ("can7",) and sock.bound_in_lease is True
    assert sock.timeouts == [pause.RECEIVE_TIMEOUT_SECONDS, 0.0] and sock.closed
    assert checks[0][:5] == ("c-can", "C-CAN", 500000, ROUTE, True)
    assert log.sends == []
    evidence = watch.snapshot()
    assert evidence.tester_frames == 1 and not evidence.observing and not evidence.alive


def test_module_has_no_send_path():
    tree = ast.parse(Path(scan_tool_watch.__file__).read_text())
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not {name for name in names if name.startswith("send")}


def test_quiet_observation_accumulates_and_a_tester_frame_restarts_quiet():
    watch, clock, _log, _sockets, _checks = make_watch([TIMEOUT] * 8 + [received()] + [TIMEOUT] * 4)
    snapshots = []
    original = watch.evidence.heartbeat

    def spy(now):
        original(now)
        snapshots.append(watch.evidence.snapshot(alive=True))
    watch.evidence.heartbeat = spy
    watch.run()
    before = snapshots[7]
    assert before.tester_frames == 0 and pause.observed_seconds(before) == 2.0
    after = snapshots[-1]
    assert after.tester_frames == 1 and after.first_tester_observed == 2.25
    # Read at 102.25; the last beat (the stop) is at 103.5.
    assert after.heartbeat == 103.5 and pause.quiet_seconds(after, after.heartbeat) == 1.25


def test_route_check_failure_ends_observation_and_retries_in_a_new_lease():
    def second_check_fails(count):
        if count == 2:
            raise RuntimeError("C-CAN display route is no longer healthy")

    watch, _clock, log, sockets, _checks = make_watch([TIMEOUT] * 6, [TIMEOUT] * 2,
                                                      check=second_check_fails)
    watch.run()
    assert log.leases == 2 and len(sockets) == 2 and all(sock.closed for sock in sockets)
    assert len(sockets[0].script) == 2  # left at the failed recheck, 1 s after binding
    evidence = watch.snapshot()
    # First lease: 100.0-101.0 until the failed recheck; second: 101.0-101.75.
    assert evidence.closed_seconds == 1.0 + 0.75 and not evidence.observing


def test_lease_refusal_is_not_observing():
    watch, clock, log, sockets, _checks = make_watch(route_fails=lambda n: True)
    watch.evidence.begin(clock.now)

    def stop_after_three(timeout):
        if log.leases >= 3:
            watch._stop.set()
        return False
    watch._stop.wait = stop_after_three
    watch.run()
    assert sockets == [] and not watch.snapshot().observing


def test_yield_request_releases_the_lease_promptly():
    requested = []

    def once_at_101(now):
        if now >= 101.0 and not requested:
            requested.append(now)
            return True
        return False

    watch, _clock, log, sockets, _checks = make_watch([TIMEOUT] * 20, [TIMEOUT], yield_at=once_at_101)
    watch.run()
    assert log.leases == 2 and sockets[0].closed
    assert len(sockets[0].script) == 16  # left within one receive timeout of the request


def test_truncated_frame_breaks_continuity():
    watch, _clock, _log, _sockets, _checks = make_watch(
        [TIMEOUT] * 4 + [received(flags=socket.MSG_TRUNC)] + [TIMEOUT] * 2)
    watch.run()
    evidence = watch.snapshot()
    assert evidence.tester_frames == 0
    # 100.0-101.0, then a new segment from the truncated read at 101.25 to the stop at 102.0.
    assert evidence.closed_seconds == 1.0 + 0.75


def test_short_frame_breaks_continuity():
    watch, _clock, _log, _sockets, _checks = make_watch([TIMEOUT, received(raw=b"\x00" * 5), TIMEOUT])
    watch.run()
    # 100.0-100.25, then from the short read at 100.5 to the stop at 101.0.
    assert watch.snapshot().tester_frames == 0 and watch.snapshot().closed_seconds == 0.75


def test_receive_queue_overflow_counts_as_a_tester_request():
    watch, _clock, _log, _sockets, _checks = make_watch(
        [received(ancillary=[overflow(0)]), received(ancillary=[overflow(3)])])
    watch.run()
    # Two frames plus one overflow observation.
    assert watch.snapshot().tester_frames == 3


def test_a_raising_receive_leaves_not_observing_and_retries():
    watch, _clock, log, sockets, _checks = make_watch([TIMEOUT, OSError("adapter gone")], [TIMEOUT])
    watch.run()
    assert log.leases == 2 and all(sock.closed for sock in sockets)
    assert not watch.snapshot().observing


def test_late_heartbeat_restarts_the_segment():
    evidence = WatchEvidence()
    evidence.begin(0.0)
    evidence.heartbeat(1.0)
    evidence.heartbeat(3.5)  # a 2.5 s host stall
    snap = evidence.snapshot(alive=True)
    assert snap.closed_seconds == 1.0 and snap.segment_start == 3.5
    assert pause.quiet_seconds(snap, 3.5) == 0.0


def quiet_then(*last, queued=()):
    """A watch stopped after 61 quiet seconds, with ``last`` read during the stop."""
    watch, clock, _log, sockets, _checks = make_watch([TIMEOUT] * 243)

    def during_stop():
        watch._stop.set()
        return last[0] if last else TIMEOUT
    original = watch.socket_factory

    def factory(*args):
        sock = original(*args)
        sock.queued = list(queued)
        plain = sock.recvmsg

        def recvmsg(size, ancillary_size):
            if sock.timeouts[-1] and not sock.script:
                sock.script.append(during_stop())
            return plain(size, ancillary_size)
        sock.recvmsg = recvmsg
        return sock
    watch.socket_factory = factory
    watch.run()
    return pause.quiet_confirmed(watch.snapshot(), clock.now), watch.snapshot()


def test_final_evidence_of_a_requested_stop_covers_what_was_still_queued():
    confirmed, evidence = quiet_then()
    assert confirmed and evidence.stopped_segment_start == 100.0 and evidence.heartbeat == 161.0
    # A request read while the stop was being asked for, or still queued on the socket.
    assert quiet_then(received())[0] is False
    confirmed, evidence = quiet_then(queued=[received()])
    assert confirmed is False and evidence.tester_frames == 1
    # Lost or damaged frames break the quiet too, and so does an adapter error.
    assert quiet_then(queued=[received(flags=socket.MSG_TRUNC)])[0] is False
    assert quiet_then(received(ancillary=[overflow(2)]))[0] is False
    confirmed, evidence = quiet_then(OSError("adapter gone"))
    assert confirmed is False and evidence.stopped_segment_start is None


def test_a_yield_leaves_no_final_evidence():
    watch, clock, _log, _sockets, _checks = make_watch([TIMEOUT] * 300, yield_at=lambda now: now >= 165.0)
    watch._stop.wait = lambda timeout: watch._stop.set()  # the stop comes while yielded
    watch.run()
    assert not pause.quiet_confirmed(watch.snapshot(), clock.now)


def test_no_snapshot_reads_a_tester_frame_as_quiet():
    """The frame and its time are published together: every snapshot at that time shows the frame."""
    evidence = WatchEvidence()
    evidence.begin(0.0)
    for second in range(1, 60):
        evidence.heartbeat(float(second))
    seen = []

    class SnapshotOnRelease:
        """The evidence lock, with a reader that gets in at every release."""

        def __init__(self, lock):
            self.lock, self.reading = lock, False

        def __enter__(self):
            self.lock.acquire()

        def __exit__(self, *exc):
            self.lock.release()
            if not self.reading:
                self.reading = True
                seen.append(evidence.snapshot(alive=True))
                self.reading = False
    evidence._lock = SnapshotOnRelease(evidence._lock)
    evidence.foreign(60.0)
    assert seen and all(pause.quiet_seconds(snap, 60.0) < pause.QUIET_SECONDS for snap in seen)


def test_the_time_the_observation_was_enough_is_kept_across_gaps():
    evidence = WatchEvidence()
    evidence.begin(0.0)
    for second in range(1, 11):
        evidence.heartbeat(float(second))
    evidence.gap(10.0)
    evidence.begin(30.0)
    for second in range(31, 41):
        evidence.heartbeat(second + 0.25)
    snap = evidence.snapshot(alive=True)
    assert snap.classify_observed_at == 35.0 and snap.first_tester_at is None
    evidence.foreign(40.5)
    assert evidence.snapshot(alive=True).first_tester_at == 40.5


def test_failed_attempts_are_spaced_out_but_a_yield_is_retried_promptly():
    waits = []

    def run(**options):
        waits.clear()
        watch, _clock, log, _sockets, _checks = make_watch([TIMEOUT] * 9, **options)

        def wait(timeout):
            waits.append(timeout)
            if len(waits) == 3:
                watch._stop.set()
        watch._stop.wait = wait
        watch.run()
        return log.leases
    assert run(route_fails=lambda n: True) == 3
    assert waits == [pause.FAILURE_RETRY_SECONDS] * 3
    run(yield_at=lambda now: True)
    assert waits == [pause.RECEIVE_TIMEOUT_SECONDS] * 3
    # Several attempts still fit before the classification deadline, with room to observe.
    assert 3 * pause.FAILURE_RETRY_SECONDS + pause.CLASSIFY_OBSERVED_SECONDS < pause.CLASSIFY_DEADLINE_SECONDS


def test_stop_releases_within_the_timeout():
    sockets_ready = threading.Event()
    # Each receive waits 10 ms of real time, as a quiet bus would up to the timeout.
    watch, clock, log, sockets, _checks = make_watch([lambda: time.sleep(0.01)] * 1000)
    original = watch.socket_factory

    def factory(*args):
        sock = original(*args)
        sockets_ready.set()
        return sock
    watch.socket_factory = factory
    watch.start()
    assert sockets_ready.wait(2.0)
    assert watch.alive
    assert watch.stop(pause.WATCH_STOP_SECONDS) is True
    assert not watch.alive and sockets[0].closed and log.in_lease is False
    assert not watch.snapshot().observing


def test_stop_reports_false_when_the_thread_cannot_end():
    entered, release = threading.Event(), threading.Event()

    @contextmanager
    def stuck_route(manager, role):
        entered.set()
        release.wait(5.0)  # a lease wait that does not see the stop request
        raise RuntimeError("lease wait ended")
        yield ROUTE

    watch = ScanToolWatch(object(), route=stuck_route, check_route=lambda *a, **k: None,
                          yield_requested=lambda role: False)
    watch.start()
    assert entered.wait(2.0)
    assert watch.stop(0.1) is False and watch.alive
    release.set()
    assert watch.stop(2.0) is True
