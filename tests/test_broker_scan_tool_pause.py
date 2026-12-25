"""The broker's scan-tool pause (`--enable-scan-tool-resume`), through the real epoch loop.

Drives ``_run_active_drive_if_ready`` with scripted supervisors (the pattern of
``tests/test_broker_helper_hold.py``) and a scripted watch. Persistent inhibit
writes are patched out; nothing here reaches CAN, a socket or a service.
"""
import tempfile
import threading
import time
import unittest
from unittest import mock

from projects.vehicle_data import broker_cli, drive_dtc_contract
from projects.vehicle_data import scan_tool_pause as pause
from projects.vehicle_data.broker import TelemetryBroker
from projects.vehicle_data.drive_dtc_budget import DriveDtcBudget
from projects.vehicle_data.drive_dtc_control import DriveDtcControl
from projects.vehicle_data.scan_tool_pause_control import ScanToolPauseControl
from tests.helper_startup_support import WAIT_SECONDS
from tests.test_broker_helper_hold import HOLD_OFF, HOLD_ON, RESTORED
from tests.test_drive_dtc_budget import BOOT
from tests.test_scan_tool_pause_control import Clock, FakeWatch
import tests.test_active_drive as drive_tests

MALFORMED = {
    "type": "final",
    "state": "idle",
    "reason": "malformed_response",
    "detail": "response SingleFrame length 2 is not 5",
    "interface_mode": "listen_only",
    "restored": True,
}
FAILED_AUXILIARY = {
    "type": "final",
    "state": "restoration_failed",
    "reason": "restoration_failed",
    "detail": "listen-only readback failed",
    "interface_mode": "armed_diagnostic",
    "restored": False,
}


class EndingSupervisor:
    """Each run returns the next scripted final at once (the last one repeats)."""

    def __init__(self, *finals, before_return=None):
        self.finals = list(finals)
        self.before_return = before_return
        self.calls = 0

    def run(self, stop):
        self.calls += 1
        if self.before_return is not None:
            self.before_return()
        final = self.finals.pop(0) if len(self.finals) > 1 else self.finals[0]
        return dict(final)

    def stop(self):
        pass


class TeardownSupervisor:
    """Runs until the epoch's stop condition, then returns the restored teardown final."""

    def __init__(self, final=RESTORED):
        self.final = final
        self.calls = 0
        self.returned = threading.Event()

    def run(self, stop):
        self.calls += 1
        deadline = time.monotonic() + WAIT_SECONDS
        while not stop.is_set():
            if time.monotonic() > deadline:
                raise AssertionError("scripted auxiliary helper was never stopped")
            time.sleep(0.005)
        self.returned.set()
        return dict(self.final)

    def stop(self):
        pass


class OwnEndSupervisor(TeardownSupervisor):
    """Ends on its own, before the C-CAN epoch's teardown."""

    def run(self, stop):
        self.calls += 1
        self.returned.set()
        return dict(self.final)


class PauseCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("projects.vehicle_data.broker.can_operation_state.begin_inhibit")
        self.begin_inhibit = patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = Clock()
        self.watches = []
        self.journal = []

    def broker(self, *finals, auxiliary=None, enabled=True, drive_dtc=None):
        def factory():
            self.watches.append(FakeWatch(self.clock))
            return self.watches[-1]

        self.control = (ScanToolPauseControl(watch_factory=factory, monotonic=self.clock,
                                             journal=self.journal.append) if enabled else None)
        self.active = EndingSupervisor(*(finals or (MALFORMED, RESTORED)))
        self.auxiliary = TeardownSupervisor() if auxiliary is None else auxiliary
        broker = TelemetryBroker(
            acquirer=drive_tests.BrokerActiveDriveTests.Acquirer(),
            monotonic=drive_tests.BrokerActiveDriveTests.Clock(),
            active_drive_supervisor=self.active,
            active_drive_enabled=True,
            auxiliary_drive_supervisor=self.auxiliary,
            auxiliary_drive_enabled=self.auxiliary is not False,
            scan_tool_pause=self.control,
            drive_dtc=drive_dtc,
        )
        broker._passive_engine_evidence = "running"
        return broker

    def cycle(self, broker, seconds=1.0):
        self.clock.now += seconds
        broker._run_active_drive_if_ready()

    def add_tester_request(self):
        self.watches[-1].testers.append(self.clock.now + 0.1)

    def active_status(self, broker):
        return broker.status_response()["active_drive"]

    def paused(self, broker):
        """First epoch ends malformed, a tester talks: the broker is paused."""
        self.cycle(broker)
        self.assertEqual((self.active.calls, self.auxiliary.calls), (1, 1))
        self.assertEqual(self.control.status()["state"], "checking")
        self.add_tester_request()
        self.cycle(broker)
        self.assertEqual(self.control.status()["state"], "paused")
        return broker

    def lose_engine(self, broker, cycles=6, seconds=1.0):
        """Cycles with no RPM evidence at all, past the five that end an ordinary block."""
        for streak in range(1, cycles + 1):
            broker._passive_engine_evidence = "unknown"
            broker._passive_unknown_evidence_streak = streak
            self.cycle(broker, seconds)
        broker._passive_engine_evidence = "running"
        broker._passive_unknown_evidence_streak = 0

    def stop_engine(self, broker):
        broker._passive_engine_evidence = "stopped"
        broker._passive_stop_evidence_streak = 2
        self.cycle(broker)


class FlagTests(unittest.TestCase):
    def test_flag_is_off_by_default_and_parses(self):
        parser = broker_cli.build_parser()
        required = ["serve", "--can-interface-mode", "dual-usbcanfd"]
        self.assertFalse(parser.parse_args(required).enable_scan_tool_resume)
        self.assertTrue(parser.parse_args([*required, pause.FLAG]).enable_scan_tool_resume)


class ScanToolPauseBrokerTests(PauseCase):
    def test_flag_off_keeps_todays_block_and_adds_no_status_key(self):
        broker = self.broker(enabled=False)
        self.cycle(broker)
        self.cycle(broker, 120.0)
        status = self.active_status(broker)
        self.assertNotIn(pause.STATUS_KEY, status)
        self.assertEqual((status["state"], status["reason"]),
                         ("blocked_until_engine_stop", "malformed_response"))
        self.assertNotIn("checking", status["detail"])
        self.assertEqual(self.active.calls, 1)

    def test_pause_then_quiet_relaunches_both_helpers_in_the_same_engine_run(self):
        broker = self.paused(self.broker())
        status = self.active_status(broker)
        self.assertEqual((status["state"], status["reason"], status["detail"]),
                         ("idle", "scan_tool_connected", pause.PAUSE_DETAIL))
        self.assertEqual(status["interface_mode"], "listen_only")
        self.assertEqual(status[pause.STATUS_KEY]["state"], "paused")
        auxiliary = broker.status_response()["auxiliary_drive"]
        self.assertEqual((auxiliary["state"], auxiliary["reason"]), ("idle", "scan_tool_connected"))
        self.cycle(broker, 30.0)
        self.assertEqual(self.active.calls, 1)  # still paused
        self.cycle(broker, 31.0)
        self.assertEqual((self.active.calls, self.auxiliary.calls), (2, 2))
        self.assertTrue(self.watches[0].stopped)
        pause_status = self.active_status(broker)[pause.STATUS_KEY]
        self.assertEqual((pause_status["resumes"], pause_status["last_outcome"]), (1, "resumed"))
        self.assertIn("resumed (1 of 3)", self.journal)

    def test_polled_metrics_carry_the_pause_reason_with_a_constant_detail(self):
        broker = self.paused(self.broker())
        first = broker.metric_response("generator.field_duty")
        self.cycle(broker, 5.0)
        second = broker.metric_response("generator.field_duty")
        self.assertEqual(first["reason"], "scan_tool_connected")
        self.assertEqual((first["reason"], first["detail"]), (second["reason"], second["detail"]))

    def test_checking_appends_to_todays_block_detail(self):
        broker = self.broker()
        self.cycle(broker)
        self.cycle(broker)
        status = self.active_status(broker)
        self.assertEqual(status["state"], "blocked_until_engine_stop")
        self.assertTrue(status["detail"].endswith(pause.CHECKING_SUFFIX))

    def test_no_tester_keeps_todays_block(self):
        broker = self.broker()
        self.cycle(broker)
        self.cycle(broker, 15.0)
        self.cycle(broker, 120.0)
        status = self.active_status(broker)
        self.assertEqual((status["state"], status["reason"]),
                         ("blocked_until_engine_stop", "malformed_response"))
        self.assertFalse(status["detail"].endswith(pause.CHECKING_SUFFIX))
        self.assertEqual(status[pause.STATUS_KEY]["last_outcome"], "not_scan_tool")
        self.assertEqual(self.active.calls, 1)

    def test_unobserved_keeps_todays_block(self):
        broker = self.broker()
        self.cycle(broker)
        self.watches[0].stopped = True  # the watch never observes
        self.cycle(broker, 45.0)
        self.cycle(broker, 120.0)
        self.assertEqual(self.active_status(broker)[pause.STATUS_KEY]["last_outcome"], "unobserved")
        self.assertEqual(self.active_status(broker)["reason"], "malformed_response")
        self.assertEqual(self.active.calls, 1)

    def test_cap_of_three_resumes_then_todays_block(self):
        broker = self.broker(MALFORMED)
        self.cycle(broker)
        for count in (1, 2, 3):
            self.add_tester_request()
            self.cycle(broker)
            self.cycle(broker, 61.0)  # resumes and relaunches; the helper fails again
            self.assertEqual(self.active.calls, count + 1)
        self.cycle(broker, 120.0)  # the status object is refreshed at the next cycle's settle
        self.assertEqual((self.active.calls, len(self.watches)), (4, 3))
        status = self.active_status(broker)
        self.assertEqual(status[pause.STATUS_KEY]["last_outcome"], "limit_reached")
        self.assertEqual(status[pause.STATUS_KEY]["resumes"], 3)
        self.assertEqual(status["state"], "blocked_until_engine_stop")

    def test_engine_stop_ends_the_pause_and_resets_the_count(self):
        broker = self.paused(self.broker(MALFORMED))
        self.cycle(broker, 61.0)
        self.assertEqual(self.control.status()["resumes"], 1)
        self.stop_engine(broker)
        self.assertEqual(self.control.status()["resumes"], 0)
        self.assertTrue(self.watches[-1].stopped)
        self.assertEqual(self.control.status()["last_outcome"], "engine_stopped")
        self.assertIsNone(broker._active_drive_blocked_reason)

    def test_an_engine_stop_ends_the_run_that_follows_a_loss_of_evidence(self):
        broker = self.paused(self.broker(MALFORMED))
        self.lose_engine(broker)
        broker._passive_engine_evidence = "stopped"
        broker._passive_stop_evidence_streak = 1
        self.cycle(broker)  # one stopped sample is not yet a stop
        self.assertEqual(self.control.status()["state"], "paused")
        self.stop_engine(broker)
        self.assertEqual(self.control.status()["state"], "none")
        self.assertIsNone(broker._active_drive_blocked_reason)
        self.assertIsNone(broker._auxiliary_drive_blocked_reason)

    def test_losing_rpm_evidence_with_a_tester_present_relaunches_nothing(self):
        broker = self.broker(MALFORMED)
        self.cycle(broker)
        self.add_tester_request()
        self.cycle(broker)
        self.cycle(broker, 61.0)  # one resume used; the helper fails again
        self.assertEqual((self.active.calls, self.control.status()["resumes"]), (2, 1))
        self.add_tester_request()
        self.cycle(broker)
        blocks = (broker._active_drive_blocked_reason, broker._auxiliary_drive_blocked_reason)
        for _ in range(3):
            self.add_tester_request()
            self.lose_engine(broker, seconds=10.0)
            self.cycle(broker, 0.0)  # running again
            self.add_tester_request()
            self.cycle(broker)
        self.assertEqual((self.active.calls, self.auxiliary.calls), (2, 2))
        status = self.control.status()
        self.assertEqual((status["state"], status["resumes"]), ("paused", 1))
        self.assertEqual((broker._active_drive_blocked_reason,
                          broker._auxiliary_drive_blocked_reason), blocks)
        self.assertTrue(self.watches[-1].alive)

    def test_losing_rpm_evidence_past_the_limit_relaunches_nothing(self):
        broker = self.broker(MALFORMED)
        self.cycle(broker)
        for _ in range(3):
            self.add_tester_request()
            self.cycle(broker)
            self.cycle(broker, 61.0)
        self.cycle(broker)
        limited = self.active_status(broker)
        self.assertEqual(limited[pause.STATUS_KEY]["last_outcome"], "limit_reached")
        for _ in range(2):
            self.lose_engine(broker)
            self.cycle(broker)  # running again, no stop seen
            self.assertEqual((self.active.calls, self.auxiliary.calls), (4, 4))
            self.assertEqual(self.active_status(broker), limited)
            self.assertIsNotNone(broker._auxiliary_drive_blocked_reason)
        self.stop_engine(broker)
        self.assertIsNone(broker._active_drive_blocked_reason)
        self.assertIsNone(broker._auxiliary_drive_blocked_reason)
        self.assertEqual(self.control.status()["resumes"], 0)
        broker._passive_engine_evidence = "running"
        broker._passive_stop_evidence_streak = 0
        self.cycle(broker)
        self.assertEqual((self.active.calls, self.auxiliary.calls), (5, 5))

    def test_a_request_received_after_the_check_gave_up_waiting_relaunches_nothing(self):
        """The check ends, its watch's stop times out, and only then a tester talks."""
        for outcome, seconds in (("not_scan_tool", 15.0), ("unobserved", 45.0)):
            with self.subTest(outcome=outcome):
                self.watches.clear()
                broker = self.broker(MALFORMED)
                self.cycle(broker)
                watch = self.watches[0]
                watch.stop_works, watch.observes = False, outcome == "not_scan_tool"
                self.cycle(broker, seconds)
                self.assertEqual(self.control.status()["last_outcome"], outcome)
                self.add_tester_request()
                self.clock.now += 1.0
                watch.stop_works = True
                watch.stop(0)  # the thread ends by itself, with the request received
                self.lose_engine(broker)
                self.cycle(broker)  # running again, no stop seen
                self.assertEqual((self.active.calls, self.auxiliary.calls), (1, 1))
                self.assertEqual(self.active_status(broker)["reason"], "malformed_response")
                self.stop_engine(broker)
                self.assertIsNone(broker._active_drive_blocked_reason)
                self.assertIsNone(broker._auxiliary_drive_blocked_reason)
                broker._passive_engine_evidence = "running"
                broker._passive_stop_evidence_streak = 0
                self.cycle(broker)
                self.assertEqual((self.active.calls, self.auxiliary.calls), (2, 2))

    def test_losing_rpm_evidence_with_the_tester_gone_still_needs_the_quiet_period(self):
        broker = self.paused(self.broker())
        self.lose_engine(broker, cycles=6, seconds=1.0)
        self.cycle(broker)
        self.assertEqual(self.active.calls, 1)
        self.cycle(broker, 50.0)
        self.assertEqual(self.active.calls, 1)
        self.cycle(broker, 5.0)
        self.assertEqual((self.active.calls, self.auxiliary.calls), (2, 2))
        self.assertEqual(self.control.status()["resumes"], 1)

    def test_losing_rpm_evidence_during_the_check_does_not_end_it(self):
        broker = self.broker()
        self.cycle(broker)
        self.lose_engine(broker)
        self.assertEqual(self.control.status()["state"], "checking")
        self.assertEqual(broker._active_drive_blocked_reason, "malformed_response")
        self.cycle(broker, 15.0)
        self.assertEqual(self.control.status()["last_outcome"], "not_scan_tool")
        self.assertEqual(self.active.calls, 1)

    def test_with_no_pause_a_loss_of_evidence_clears_the_ordinary_blocks(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                broker = self.broker(enabled=enabled)
                self.cycle(broker)
                self.cycle(broker, 15.0)  # with the flag on: no scan tool, today's block
                self.assertEqual(broker._active_drive_blocked_reason, "malformed_response")
                self.lose_engine(broker, cycles=4)
                self.assertEqual(broker._active_drive_blocked_reason, "malformed_response")
                self.lose_engine(broker, cycles=5)
                self.assertIsNone(broker._active_drive_blocked_reason)
                self.assertIsNone(broker._auxiliary_drive_blocked_reason)
                self.cycle(broker)
                self.assertEqual((self.active.calls, self.auxiliary.calls), (2, 2))

    def test_a_parked_surviving_pause_looks_idle_and_passive(self):
        """What the parked restart preflight, a wake and the engine-off capture read."""
        broker = self.paused(self.broker())
        self.lose_engine(broker)
        broker._passive_engine_evidence = "unknown"
        broker._passive_unknown_evidence_streak = 7
        self.cycle(broker)
        status = broker.status_response()
        for helper in ("active_drive", "auxiliary_drive"):
            self.assertEqual((status[helper]["state"], status[helper]["interface_mode"],
                              status[helper].get("helper_pid")), ("idle", "listen_only", None))
        self.assertIsNone(status["current_owner"])
        self.assertTrue(broker._engine_off_helpers_are_passive())
        self.assertEqual(status["active_drive"][pause.STATUS_KEY]["state"], "paused")

    def test_a_tester_that_reconnects_during_a_hold_is_seen(self):
        broker = self.paused(self.broker())
        code, _body = broker.helper_hold_request(dict(HOLD_ON))
        self.assertIn(code, (200, 202))
        self.cycle(broker)
        self.assertEqual(self.active_status(broker)["reason"], "held")
        self.cycle(broker, 61.0)  # the quiet period comes due during the hold
        self.assertEqual(broker._active_drive_blocked_reason, "scan_tool_connected")
        self.assertTrue(self.watches[0].alive)
        self.assertEqual(self.control.status()["resumes"], 0)
        self.add_tester_request()
        self.cycle(broker, 10.0)
        broker.helper_hold_request(dict(HOLD_OFF))
        self.cycle(broker)
        self.assertEqual(self.active_status(broker)["reason"], "scan_tool_connected")
        self.cycle(broker, 48.0)
        self.assertEqual(self.active.calls, 1)
        self.cycle(broker, 2.0)
        self.assertEqual(self.active.calls, 2)
        self.assertEqual(len(self.watches), 1)

    def test_quiet_observed_during_a_hold_counts_when_it_ends(self):
        broker = self.paused(self.broker())
        broker.helper_hold_request(dict(HOLD_ON))
        self.cycle(broker, 61.0)
        self.assertEqual(self.active.calls, 1)
        broker.helper_hold_request(dict(HOLD_OFF))
        self.cycle(broker)
        self.assertEqual((self.active.calls, self.control.status()["resumes"]), (2, 1))

    def test_a_display_receiver_that_keeps_its_lease_leaves_the_pause_and_its_watch(self):
        broker = self.paused(self.broker())
        broker.display_receiver = receiver = mock.Mock()
        receiver.pause_passive.return_value = False
        self.cycle(broker, 61.0)
        self.assertEqual(self.active_status(broker)["reason"], "scan_tool_connected")
        self.assertEqual(self.control.status()["resumes"], 0)
        self.assertEqual(broker.metric_response("generator.field_duty")["reason"],
                         "scan_tool_connected")
        self.assertTrue(self.watches[0].alive)
        receiver.resume_passive.assert_called_once_with()
        self.add_tester_request()  # seen, because the same watch runs on
        receiver.pause_passive.return_value = True
        self.cycle(broker, 50.0)
        self.assertEqual(self.active.calls, 1)
        self.cycle(broker, 11.0)
        self.assertEqual((self.active.calls, len(self.watches)), (2, 1))

    def refuse_during_stop(self, broker, hook):
        """The quiet period comes due and ``hook`` runs while the watch is stopping."""
        self.watches[-1].on_stop = hook
        self.cycle(broker, 61.0)
        self.assertEqual((self.active.calls, self.auxiliary.calls), (1, 1))
        self.assertEqual(self.control.status()["resumes"], 0)
        self.assertEqual(broker._active_drive_blocked_reason, "scan_tool_connected")
        self.assertIsNotNone(broker._auxiliary_drive_blocked_reason)

    def test_a_tester_request_received_during_the_stop_keeps_the_pause(self):
        broker = self.paused(self.broker())
        self.refuse_during_stop(
            broker, lambda: self.watches[0].testers.append(self.clock.now))
        self.cycle(broker, 59.0)
        self.assertEqual(self.active.calls, 1)
        self.cycle(broker, 1.0)
        self.assertEqual((self.active.calls, len(self.watches)), (2, 2))

    def test_a_hold_that_lands_before_the_claim_restarts_the_observation(self):
        broker = self.paused(self.broker())
        self.refuse_during_stop(broker, lambda: broker.helper_hold_request(dict(HOLD_ON)))
        self.assertEqual(self.active_status(broker)["reason"], "held")
        self.assertTrue(self.watches[1].alive)
        broker.helper_hold_request(dict(HOLD_OFF))
        self.cycle(broker, 59.0)
        self.assertEqual(self.active.calls, 1)
        self.cycle(broker, 1.0)
        self.assertEqual((self.active.calls, self.control.status()["resumes"]), (2, 1))

    def test_a_shutdown_during_the_stop_launches_nothing(self):
        broker = self.paused(self.broker())
        self.refuse_during_stop(broker, lambda: broker.stop_collector(timeout=1.0))
        self.assertEqual(len(self.watches), 1)  # and nothing watches again
        self.assertFalse(self.watches[0].alive)

    def test_a_new_run_does_not_show_the_previous_outcome(self):
        broker = self.broker(MALFORMED)
        self.cycle(broker)
        self.cycle(broker, 15.0)
        self.assertEqual(self.control.status()["last_outcome"], "not_scan_tool")
        self.stop_engine(broker)
        self.cycle(broker)
        self.assertIsNone(self.active_status(broker)[pause.STATUS_KEY]["last_outcome"])
        broker._passive_engine_evidence = "running"
        shown = []
        self.active.before_return = lambda: shown.append(
            self.active_status(broker)[pause.STATUS_KEY])
        self.cycle(broker)  # a healthy launch: what the status says while the helper runs
        self.assertEqual((shown[0]["state"], shown[0]["last_outcome"]), ("none", None))

    def test_a_run_after_a_stop_that_ended_a_pause_does_not_show_it(self):
        broker = self.paused(self.broker())
        self.stop_engine(broker)
        self.cycle(broker)
        self.assertEqual(self.active_status(broker)[pause.STATUS_KEY]["last_outcome"],
                         "engine_stopped")  # what the parked page shows
        broker._passive_engine_evidence = "running"
        shown = []
        self.active.before_return = lambda: shown.append(
            self.active_status(broker)[pause.STATUS_KEY])
        self.cycle(broker)
        self.assertEqual((shown[0]["state"], shown[0]["last_outcome"]), ("none", None))

    def test_the_status_during_a_resumed_run_names_the_resume(self):
        broker = self.paused(self.broker())
        shown = []
        self.active.before_return = lambda: shown.append(
            self.active_status(broker)[pause.STATUS_KEY])
        self.cycle(broker, 61.0)
        self.assertEqual((shown[0]["state"], shown[0]["last_outcome"], shown[0]["resumes"]),
                         ("none", "resumed", 1))
        self.stop_engine(broker)
        self.cycle(broker)
        status = self.active_status(broker)[pause.STATUS_KEY]
        self.assertEqual((status["last_outcome"], status["resumes"]), (None, 0))

    def test_the_control_is_never_called_under_the_broker_lock(self):
        """The control's lock is a leaf: taking it inside the broker's would order the two."""
        broker = self.broker(MALFORMED)
        control, free = self.control, []

        def lock_is_free():
            taken = broker._lock.acquire(timeout=WAIT_SECONDS / 10)
            if taken:
                broker._lock.release()
            free.append(taken)

        class Checked:
            def __getattr__(self, name):
                value = getattr(control, name)
                if not callable(value):
                    return value

                def call(*args, **kwargs):
                    other = threading.Thread(target=lock_is_free)
                    other.start()
                    other.join()
                    assert free[-1], f"{name} called under the broker lock"
                    return value(*args, **kwargs)
                return call
        broker.scan_tool_pause = Checked()
        self.cycle(broker)
        self.cycle(broker)  # checking
        self.add_tester_request()
        self.cycle(broker)
        self.cycle(broker, 61.0)  # resumed, and stood down again
        self.stop_engine(broker)
        broker.stop_collector(timeout=1.0)
        self.assertGreater(len(free), 12)

    def test_bcan_latch_makes_the_end_ineligible(self):
        broker = self.broker(auxiliary=TeardownSupervisor(FAILED_AUXILIARY))
        self.cycle(broker)
        self.assertEqual(self.watches, [])
        self.assertEqual(self.control.status()["last_outcome"], "ineligible:restoration_latched")

    def test_radar_service_request_during_the_run_makes_the_end_ineligible(self):
        broker = self.broker()
        markers = iter([(0, False), (1, False)])
        broker.radar_service.request_marker = lambda: next(markers)
        self.cycle(broker)
        self.assertEqual(self.watches, [])
        self.assertEqual(self.control.status()["last_outcome"], "ineligible:radar_service")

    def test_auxiliary_that_ended_on_its_own_stays_blocked(self):
        own = OwnEndSupervisor({**RESTORED, "reason": "response_timeout"})
        broker = self.broker(auxiliary=own)
        own_returned = own.returned
        self.active.before_return = lambda: self.assertTrue(own_returned.wait(WAIT_SECONDS))
        self.paused(broker)
        self.cycle(broker, 61.0)
        self.assertEqual((self.active.calls, own.calls), (2, 1))
        self.assertEqual(broker._auxiliary_drive_blocked_reason, "response_timeout")

    def test_watch_stop_timeout_defers_the_resume(self):
        broker = self.paused(self.broker())
        self.watches[0].stop_works = False
        self.cycle(broker, 61.0)
        self.cycle(broker)
        self.assertEqual(self.active.calls, 1)
        self.assertEqual(self.journal.count("watch stop timed out; resume deferred"), 1)
        self.watches[0].stop_works = True
        self.cycle(broker)
        self.assertEqual(self.active.calls, 2)

    def test_non_candidate_reasons_never_pause(self):
        # engine_not_running is also how a drive DTC schedule violation ends the helper.
        for reason in ("helper_failed", "bus_asleep", "engine_not_running"):
            with self.subTest(reason=reason):
                self.watches.clear()
                broker = self.broker({**MALFORMED, "reason": reason})
                self.cycle(broker)
                self.cycle(broker, 120.0)
                self.assertEqual(self.watches, [])
                self.assertEqual(self.active_status(broker)[pause.STATUS_KEY]["state"], "none")

    def test_stop_collector_closes_the_watch(self):
        broker = self.paused(self.broker())
        broker.stop_collector(timeout=1.0)
        self.assertTrue(self.watches[0].stopped)


class DriveDtcTests(PauseCase):
    """The hourly drive DTC read (`--enable-drive-dtc-reads`) runs in the same helper sessions."""

    def drive_dtc(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        budget = DriveDtcBudget(directory.name, monotonic=self.clock, boot_id=lambda: BOOT)
        control = DriveDtcControl(enabled=True, directory=directory.name, budget=budget,
                                  monotonic=self.clock)
        self.addCleanup(control.close, 2.0)
        return control

    def test_a_resumed_session_keeps_the_hour_between_dtc_passes(self):
        """A resume must not buy an extra transmission: the budget spans the pause."""
        control = self.drive_dtc()
        broker = self.broker(MALFORMED, drive_dtc=control)
        launches = []  # (reservation id, origin, earliest pass on the clock) of each session

        def session():
            words = control.launch_arguments()
            values = dict(zip(words[1::2], words[2::2], strict=True))
            origin = float(values["--drive-dtc-origin"])
            launches.append((values["--drive-dtc-reservation"], origin,
                             origin + float(values["--drive-dtc-first-due"])))
            if len(launches) == 1:
                self.clock.now += 4000.0  # long enough that this session may have run a pass

        self.active.before_return = session
        self.paused(broker)
        ended = self.clock.now - 1.0  # `paused` runs one 1 s cycle after the end
        last_possible_pass = min(ended, launches[0][2] + drive_dtc_contract.WINDOW_SECONDS)
        self.cycle(broker, 61.0)
        self.assertEqual((self.active.calls, len(launches)), (2, 2))
        self.assertNotEqual(launches[0][0], launches[1][0])
        self.assertGreaterEqual(launches[1][2],
                                last_possible_pass + drive_dtc_contract.INTERVAL_SECONDS)

    def test_a_refused_dtc_capability_relaunches_without_touching_the_pause(self):
        never_started = {**RESTORED, "restored": None, "interface_mode": "unknown"}
        broker = self.broker(never_started, MALFORMED, drive_dtc=self.drive_dtc())
        self.cycle(broker)
        status = self.active_status(broker)[pause.STATUS_KEY]
        self.assertEqual((self.watches, status["last_outcome"], status["resumes"]), ([], None, 0))
        self.cycle(broker)  # today's immediate relaunch; its malformed end is checked as usual
        self.assertEqual((self.active.calls, len(self.watches)), (2, 1))
        self.assertEqual(self.control.status()["state"], "checking")
