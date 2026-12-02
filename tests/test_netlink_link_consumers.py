"""Differential tests: the broker's consumers behave identically with the netlink-or-ip reader.

Each scenario runs twice through the real ``PassiveInterfaceManager`` (over a
fake sysfs and a fake kernel that answers both netlink and ``ip -details``):
once with the plain ``canbus.interface_state`` reader and once with
``interface_state_netlink_or_ip`` injected and its netlink reads failing. The
reconcile decisions and link calls, the availability latch and wake-admission
evidence, and the ``wake_if_asleep`` route must be the same, because a failed
netlink read must never become a new trigger for any of them.
"""

import contextlib
import functools
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lib import can_wake, canbus, diagnostic_safety
from lib.can_role_resolver import SysfsCanRoleResolver
from lib.netlink_interface_state import interface_state_netlink_or_ip
from projects.vehicle_data.can_availability import CAN_ADAPTER_MISSING, CanAvailability
from projects.vehicle_data.can_interfaces import PassiveInterfaceManager
from projects.vehicle_data.can_runtime import PassiveRoleReconciler, RoleAwareVoltageAcquirer
from projects.vehicle_data.models import success
from projects.vehicle_data.wake_state import wake_state_conflicts
from tests.netlink_link_fixtures import DOWN_FLAGS, STANDARD_PRINT_CONFIG, FakeKernel, Link
from tests.test_can_role_resolver import FakeLocks, FakeSysfs

FIXED = datetime(2026, 12, 1, tzinfo=timezone.utc)
# The checkout's real lock directory, read before any rig redirects it. (Not all
# of tmp/: run_tests.py keeps its venv there, and lazy imports read it.)
CHECKOUT_LOCK_DIR = os.path.realpath(diagnostic_safety.LOCK_DIR)
_recorded_paths = None  # a list while PrivateStateTests records file access


def _record_file_access(event, args):
    # An audit hook cannot be removed, so it stays inert unless a test records.
    if _recorded_paths is not None and event in ("open", "os.mkdir") and args:
        if isinstance(args[0], (str, bytes, os.PathLike)):
            _recorded_paths.append(os.fsdecode(args[0]))


sys.addaudithook(_record_file_access)
BITRATES = {"can7": 500000, "can2": 125000, "can9": 500000, "can11": 500000}


def ready(name):
    return Link(name=name, index=int(name[3:]), bitrate=BITRATES[name])


def down(name):
    return Link(name=name, index=int(name[3:]), flags=DOWN_FLAGS, state=4, bitrate=None, ctrlmode=0)


def parked_links():
    """C-CAN can7, B-CAN can2, CAN-CH can9 passive-ready; the spare can4 down."""
    return {"can7": ready("can7"), "can2": ready("can2"), "can9": ready("can9"), "can4": down("can4")}


class Rig:
    """One run of a scenario: a real manager with either reader over one fake kernel."""

    def __init__(self, root, links, *, netlink, netlink_faults=()):
        self.sysfs = FakeSysfs(root)
        self.sysfs.add_default_layout()
        self.kernel = FakeKernel(links, netlink_faults=netlink_faults if netlink else ())
        reader = (
            functools.partial(
                interface_state_netlink_or_ip,
                socket_factory=self.kernel.socket_factory,
                print_config=STANDARD_PRINT_CONFIG,
            )
            if netlink
            else canbus.interface_state
        )
        self.manager = PassiveInterfaceManager(
            resolver=SysfsCanRoleResolver(self.sysfs.class_net),
            interface_state_reader=reader,
            rx_counter_reader=lambda _channel: 0,
            locks=FakeLocks(),
            wall_clock=lambda: FIXED,
        )
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(canbus.subprocess, "run", side_effect=self.kernel.run))
        # The real scheduling turns (can_handoff.passive_turn, taken before the
        # manager) run against a private lock directory, so a live holder in
        # the checkout's tmp/locks can neither change an outcome nor contend.
        self.lock_dir = root.parent / "locks"
        self.stack.enter_context(mock.patch.object(diagnostic_safety, "LOCK_DIR", str(self.lock_dir)))

    def rename(self, old, new):
        """Renumber a netdev, which changes the topology generation."""
        (self.sysfs.class_net / old).rename(self.sysfs.class_net / new)
        self.kernel.links[new] = replace(self.kernel.links.pop(old), name=new, index=int(new[3:]))
        if old in self.kernel.netlink_faults:
            self.kernel.netlink_faults.add(new)

    def close(self):
        self.stack.close()


def run_twice(test, scenario, links, faults):
    """Return (plain ip transcript, wrapper transcript, wrapper rig's kernel)."""
    transcripts = []
    with tempfile.TemporaryDirectory() as parent:
        # One sysfs path for both runs, so path-bearing status fields compare equal.
        root = Path(parent) / "rig"
        for netlink in (False, True):
            rig = Rig(root, dict(links), netlink=netlink, netlink_faults=faults)
            try:
                transcripts.append(scenario(rig))
            finally:
                rig.close()
                shutil.rmtree(root)
    return transcripts[0], transcripts[1], rig.kernel


class ReconcileDifferentialTests(unittest.TestCase):
    """Finding 1: a failed netlink read must not select a role for link configuration."""

    def reconcile_scenario(self, steps):
        def scenario(rig):
            configure = mock.Mock(return_value=True)
            keep_down = mock.Mock(return_value=True)
            topology_writer = mock.Mock()
            reconciler = PassiveRoleReconciler(
                rig.manager,
                configure=configure,
                keep_down=keep_down,
                inhibit_reader=lambda _channel: (),
                topology_writer=topology_writer,
                wall_clock=lambda: FIXED,
            )
            results = []
            with mock.patch(
                "projects.vehicle_data.can_runtime.diagnostic_safety.channel_lock",
                side_effect=lambda _name: contextlib.nullcontext(),
            ):
                for step in steps:
                    step(rig)
                    results.append(reconciler.reconcile_if_needed())
            return {
                "results": results,
                "configure": configure.call_args_list,
                "keep_down": keep_down.call_args_list,
                "topology": topology_writer.call_args_list,
            }
        return scenario

    @staticmethod
    def make_actionable(rig):
        # C-CAN down (needs configure); the spare up and listen-only (needs keep-down).
        rig.kernel.links["can7"] = down("can7")
        rig.kernel.links["can4"] = replace(ready("can7"), name="can4", index=4)

    def assert_same(self, plain, wrapped, kernel):
        self.assertEqual(plain, wrapped)
        self.assertTrue(kernel.netlink_reads, "the wrapper should have tried netlink")
        self.assertTrue(kernel.ip_runs)

    def test_stable_generation_with_actionable_ip_state(self):
        steps = [lambda rig: None, self.make_actionable]
        plain, wrapped, kernel = run_twice(
            self, self.reconcile_scenario(steps), parked_links(), {"can7", "can2", "can9", "can4"}
        )
        self.assert_same(plain, wrapped, kernel)
        self.assertEqual(wrapped["results"][1]["interaction"].split()[0], "targeted")
        self.assertEqual([call.args for call in wrapped["configure"]], [("can7", 500000)])
        self.assertEqual([call.args for call in wrapped["keep_down"]], [("can4",)])

    def test_startup_and_generation_change_with_actionable_ip_state(self):
        steps = [self.make_actionable, lambda rig: rig.rename("can9", "can11")]
        plain, wrapped, kernel = run_twice(
            self, self.reconcile_scenario(steps), parked_links(), {"can7", "can2", "can9", "can4"}
        )
        self.assert_same(plain, wrapped, kernel)
        self.assertNotEqual(wrapped["results"][0]["generation"], wrapped["results"][1]["generation"])
        self.assertEqual(len(wrapped["configure"]), 2)
        self.assertEqual(len(wrapped["keep_down"]), 2)

    def test_netlink_failure_with_ready_ip_state_changes_no_link(self):
        steps = [lambda rig: None, lambda rig: None]
        plain, wrapped, kernel = run_twice(
            self, self.reconcile_scenario(steps), parked_links(), {"can7", "can2", "can9", "can4"}
        )
        self.assert_same(plain, wrapped, kernel)
        self.assertEqual(wrapped["configure"], [])
        self.assertEqual(wrapped["keep_down"], [])
        self.assertEqual(wrapped["results"][1]["interaction"], "read-only readiness check; no link change")


class AvailabilityDifferentialTests(unittest.TestCase):
    """Finding 2: a failed CAN-CH read must latch (or not) exactly as the ip path does."""

    def availability_scenario(self, ip_during_fault):
        def scenario(rig):
            acquirer = RoleAwareVoltageAcquirer(rig.manager, inhibit_reader=lambda _channel: ())
            availability = CanAvailability(started_monotonic=0.0)
            transcript = []
            for now, links_update, faults in (
                (100.0, {}, set()),
                (101.0, {"can9": ip_during_fault}, {"can9"}),
                (102.0, {"can9": ready("can9")}, set()),
                (103.0, {}, set()),
            ):
                for name, link in links_update.items():
                    if link is None:
                        rig.kernel.links.pop(name, None)
                    else:
                        rig.kernel.links[name] = link
                # Only the wrapper run ever opens a route socket.
                rig.kernel.netlink_faults = set(faults)
                snapshot = acquirer.status_snapshot()
                availability.observe(snapshot, probe_ok=True, now=now, observed_at=FIXED.isoformat())
                latched = availability.vehicle_state(now=now, elapsed_seconds=now)
                conflicts = wake_state_conflicts(
                    active_drive={"state": "idle", "interface_mode": "listen_only"},
                    auxiliary_drive={"state": "idle", "interface_mode": "listen_only"},
                    vehicle_state=latched or {"state": "parked", "running": False},
                    restoration_latched=False, auxiliary_restoration_latched=False,
                    collector_state="running", vehicle_observed=now, now=now,
                    collector_interval_seconds=1.0, require_fresh=True,
                )
                admitted = availability.admit_observation(now + 0.5)
                transcript.append((snapshot, latched, conflicts, admitted))
            return transcript
        return scenario

    def run_case(self, ip_during_fault):
        plain, wrapped, kernel = run_twice(
            self, self.availability_scenario(ip_during_fault), parked_links(), ()
        )
        self.assertEqual(plain, wrapped)
        self.assertIn("can9", kernel.netlink_reads)
        return wrapped

    def test_canch_absent_to_ip_latches_like_ip(self):
        transcript = self.run_case(None)
        _snapshot, latched, conflicts, _admitted = transcript[1]
        self.assertIsNotNone(latched, "an absent CAN-CH must latch the unavailable state")
        self.assertEqual(latched["basis"], CAN_ADAPTER_MISSING)
        self.assertIn("broker vehicle state is not safe for a parked wake", conflicts)
        role = transcript[1][0]["role_interfaces"]["roles"]["can-ch"]
        self.assertIs(role["actual"]["present"], False)

    def test_canch_healthy_to_ip_stays_unlatched(self):
        transcript = self.run_case(ready("can9"))
        self.assertTrue(all(latched is None for _s, latched, _c, _a in transcript))
        self.assertTrue(all(conflicts == () for _s, _l, conflicts, _a in transcript))


class WakeIfAsleepDifferentialTests(unittest.TestCase):
    """Finding 3: a failed C-CAN netlink read must not turn a passive sample into a B-CAN wake."""

    def wake_scenario(self, rig):
        sample = success(
            metric="battery.voltage", unit="V", value=12.6, source="ccan.broadcast.0x41a",
            bus="c-can", acquisition="passive", quality="verified", observed_monotonic=1.0,
        )

        def delegate(*, channel, expected_bus, **_kwargs):
            result = sample if expected_bus == "c-can" else SimpleNamespace(available=False, reason="bus_asleep")
            return SimpleNamespace(acquire=lambda _mode: result)

        factory = mock.Mock(side_effect=delegate)
        wake = mock.Mock(return_value=can_wake.WakeResult(
            role="b-can", source="bcan.network_wake.0x7ff", detail="fixed wake validated", voltage=12.4,
        ))
        acquirer = RoleAwareVoltageAcquirer(
            rig.manager, delegate_factory=factory, wake_once=wake,
            wake_authorization_begin=lambda: (), wake_authorization_end=lambda: None,
            wake_prearm_check=lambda: (),
        )
        result = acquirer.acquire("wake_if_asleep")
        return {
            "outcome": (result.available, result.bus, result.acquisition, result.value),
            "buses": [call.kwargs["expected_bus"] for call in factory.call_args_list],
            "wakes": wake.call_count,
        }

    def run_case(self, ccan_link):
        links = parked_links()
        if ccan_link is None:
            del links["can7"]
        else:
            links["can7"] = ccan_link
        plain, wrapped, kernel = run_twice(self, self.wake_scenario, links, {"can7"})
        self.assertEqual(plain, wrapped)
        self.assertIn("can7", kernel.netlink_reads)
        return wrapped

    def test_successful_ip_sample_is_used_and_no_wake_is_attempted(self):
        result = self.run_case(ready("can7"))
        self.assertEqual(result["outcome"], (True, "c-can", "passive", 12.6))
        self.assertEqual(result["wakes"], 0)

    def test_wake_only_when_the_ip_path_also_finds_ccan_unavailable(self):
        result = self.run_case(None)
        self.assertEqual(result["buses"], ["b-can"])
        self.assertEqual(result["wakes"], 1)


class PrivateStateTests(unittest.TestCase):
    """The rigs take real scheduling turns, but only in their own temporary directory."""

    def test_no_scenario_touches_the_checkout_lock_directory(self):
        global _recorded_paths
        _recorded_paths = []
        try:
            WakeIfAsleepDifferentialTests().run_case(ready("can7"))
            WakeIfAsleepDifferentialTests().run_case(None)
            AvailabilityDifferentialTests().run_case(None)
            reconcile = ReconcileDifferentialTests()
            run_twice(
                reconcile,
                reconcile.reconcile_scenario([lambda rig: None, reconcile.make_actionable]),
                parked_links(),
                {"can7"},
            )
        finally:
            recorded, _recorded_paths = _recorded_paths, None
        paths = [os.path.realpath(path) for path in recorded]
        leaked = [p for p in paths if p == CHECKOUT_LOCK_DIR or p.startswith(CHECKOUT_LOCK_DIR + os.sep)]
        self.assertEqual(leaked, [])
        turns = [p for p in paths if os.path.basename(p).startswith("active-diagnostics-can-handoff-")]
        self.assertTrue(turns, "the real passive turn should have run in the rig's lock directory")


if __name__ == "__main__":
    unittest.main()
