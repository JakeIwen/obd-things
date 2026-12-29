import importlib.util
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from projects.vehicle_data.can_availability import (
    CAN_ADAPTER_INITIALIZING,
    CAN_ADAPTER_MISSING,
    CAN_ADAPTER_RECOVERING,
)

REPO = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = REPO / "projects" / "battery" / "voltage_mon.py"
if not MODULE_PATH.is_file():
    raise unittest.SkipTest(
        "repo-test source bundle omits projects/battery/voltage_mon.py"
    )
SPEC = importlib.util.spec_from_file_location("voltage_mon_under_test", MODULE_PATH)
voltage_mon = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(voltage_mon)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.setting = root / "schedule"
        self.lock = root / "monitor.lock"
        self.enterContext(mock.patch.multiple(
            voltage_mon, SCHEDULE_PATH=self.setting, LOCK=self.lock,
            WRAPPER_LOG=root / "monitor.log", NTFY_VOLTAGE_URL="https://ntfy.invalid/test",
        ))
        self.enterContext(mock.patch.object(sys, "argv", ["voltage_mon.py", "--scheduled"]))
        self.status = self.enterContext(mock.patch.object(voltage_mon, "broker_vehicle_state", return_value=None))
        self.online = self.enterContext(mock.patch.object(voltage_mon, "have_connectivity", return_value=True))
        self.acquire = self.enterContext(mock.patch.object(voltage_mon, "acquire", return_value=(11.8, "ok")))
        self.csv = self.enterContext(mock.patch.object(voltage_mon.bv, "append_csv"))
        self.alert = self.enterContext(mock.patch.object(voltage_mon, "maybe_alert"))
        self.log = self.enterContext(mock.patch.object(voltage_mon, "log"))

    def write_setting(self, data=b"on\n", mode=0o600):
        temporary = self.setting.with_suffix(".new")
        temporary.write_bytes(data)
        temporary.chmod(mode)
        temporary.replace(self.setting)

    def assert_disabled(self):
        self.assertIsNone(voltage_mon.main())
        self.assertFalse(self.lock.exists())
        for effect in (self.status, self.online, self.acquire, self.csv, self.alert, self.log):
            effect.assert_not_called()

    def test_only_exact_private_opt_in_can_start_a_tick(self):
        self.assert_disabled()
        for data in (b"off\n", b"", b"on", b"ON\n", b"on\r\n", b"on\n\0", b"on\n" + b"x" * 65536):
            with self.subTest(data=data[:8]):
                self.write_setting(data)
                self.assert_disabled()
        for mode in (0o400, 0o640, 0o606, 0o700, 0o1600):
            with self.subTest(mode=oct(mode)):
                self.write_setting(mode=mode)
                self.assert_disabled()

    def test_links_fifo_directory_and_other_owner_are_refused(self):
        self.write_setting()
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assert_disabled()
        target = self.setting.rename(self.setting.with_suffix(".target"))
        self.setting.symlink_to(target)
        self.assert_disabled()
        self.setting.unlink()
        self.setting.mkdir()
        self.assert_disabled()
        self.setting.rmdir()
        os.mkfifo(self.setting, 0o600)
        real_open = os.open

        def guarded_open(path, flags):
            # A regression here must fail the test instead of hanging the suite.
            self.assertTrue(flags & os.O_NONBLOCK)
            return real_open(path, flags)

        with mock.patch.object(os, "open", guarded_open):
            self.assert_disabled()

    def test_file_errors_fail_closed(self):
        self.write_setting()
        for operation in ("open", "fstat", "read"):
            with self.subTest(operation=operation), mock.patch.object(os, operation, side_effect=OSError):
                self.assert_disabled()

    def test_replacement_during_connectivity_check_cancels_before_acquire(self):
        self.write_setting()

        def disable():
            self.write_setting(b"off\n")
            return True

        self.online.side_effect = disable
        self.assertIsNone(voltage_mon.main())
        self.status.assert_called_once_with()
        self.online.assert_called_once_with()
        for effect in (self.acquire, self.csv, self.alert, self.log):
            effect.assert_not_called()

    def test_enabled_run_still_logs_alerts_and_returns_low_exit_code(self):
        self.write_setting()
        with self.assertRaises(SystemExit) as exited:
            voltage_mon.main()
        self.assertEqual(exited.exception.code, 2)
        self.status.assert_called_once_with()
        self.online.assert_called_once_with()
        self.acquire.assert_called_once_with(passive_only=False)
        self.csv.assert_called_once_with(voltage_mon.bv.CSV_PATH, 11.8, "ok")
        self.alert.assert_called_once_with(11.8, mock.ANY)

    def test_off_disables_even_a_scheduled_passive_request(self):
        sys.argv.extend(["--passive-only", "--no-notify"])
        self.assert_disabled()

    def test_manual_calls_still_work_with_schedule_off(self):
        self.write_setting(b"off\n")
        for args in ([], ["--no-notify"], ["--passive-only", "--no-notify"]):
            with self.subTest(args=args):
                sys.argv[1:] = args
                with self.assertRaises(SystemExit) as exited:
                    voltage_mon.main()
                self.assertEqual(exited.exception.code, 2)
                self.acquire.assert_called_once_with(passive_only="--passive-only" in args)
                self.acquire.reset_mock()
        self.alert.assert_called_once_with(11.8, mock.ANY)
        self.assertEqual(self.csv.call_count, 3)

    def test_old_no_argument_wrapper_is_gated_during_rollout(self):
        # Use the old wrapper's actual stdout/stderr arrangement. The child
        # has a private lock and no broker or network access.
        script = """
import sys
from pathlib import Path
from unittest.mock import Mock
from projects.battery import voltage_mon as monitor
root = Path(sys.argv.pop())
monitor.WRAPPER_LOG = root / "monitor.log"
monitor.SCHEDULE_PATH = root / "schedule"
monitor.LOCK = root / "monitor.lock"
monitor.broker_vehicle_state = Mock(side_effect=AssertionError("unexpected broker status"))
monitor.main()
"""
        with voltage_mon.WRAPPER_LOG.open("a") as output:
            subprocess.run(
                [sys.executable, "-B", "-c", script, str(self.lock.parent)], cwd=REPO, timeout=10,
                stdout=output, stderr=subprocess.STDOUT, check=True,
            )
        self.assertEqual(voltage_mon.WRAPPER_LOG.read_text(), "")
        self.assertFalse(self.lock.exists())


class WrapperTests(unittest.TestCase):
    def run_wrapper(self, *args, legacy=False):
        # Exercise the real shell dispatch with a recording module in an isolated
        # checkout. macOS lacks the Pi's absolute timeout and Python commands.
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        battery = root / "projects" / "battery"
        battery.mkdir(parents=True)
        wrapper = battery / "voltage_mon.sh"
        command = MODULE_PATH.with_suffix(".sh").read_text()
        wrapper.write_text(command.replace("/usr/bin/timeout 90 /usr/bin/python3", shlex.quote(sys.executable)))
        (battery / "voltage_mon.py").write_text(
            "import json, sys\n"
            "def main(): print(json.dumps(sys.argv[1:]))\n"
            "if __name__ == '__main__': main()\n"
            + ("" if legacy else "def schedule_enabled(): return True\n")
        )
        subprocess.run(
            ["/bin/bash", str(wrapper), *args], cwd=root, check=True, timeout=5,
            env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        log = (root / "tmp" / "battery" / "voltage_mon.log").read_text()
        return json.loads(log) if log else None

    def test_only_no_argument_wrapper_adds_scheduled(self):
        self.assertEqual(self.run_wrapper(), ["--scheduled"])
        for args in (["--no-notify"], ["--passive-only", "--no-sms"]):
            self.assertEqual(self.run_wrapper(*args), args)

    def test_old_module_ignoring_unknown_flags_cannot_run_scheduled_job(self):
        self.assertIsNone(self.run_wrapper(legacy=True))
        self.assertIsNone(self.run_wrapper("--scheduled", "--no-notify", legacy=True))
        self.assertEqual(self.run_wrapper("--no-notify", legacy=True), ["--no-notify"])


class SharedAcquireTests(unittest.TestCase):
    def test_absent_broker_never_falls_back_to_direct_can(self):
        path = SimpleNamespace(
            exists=lambda: False,
            __str__=lambda _self: "/run/van-telemetry/api.sock",
        )
        with mock.patch.object(voltage_mon, "BROKER_SOCKET", path):
            volts, status = voltage_mon.acquire()

        self.assertIsNone(volts)
        self.assertIn("direct CAN fallback withheld", status)

    def test_running_broker_is_authoritative(self):
        payload = {
            "available": True,
            "value": 12.55,
            "bus": "b-can",
            "acquisition": "wake_assisted",
            "source": "bcan.broadcast.0x46c",
            "quality": "verified",
            "detail": "broker result",
        }
        client = mock.Mock()
        client.request.return_value = (200, payload)
        broker_path = SimpleNamespace(
            exists=lambda: True,
            is_socket=lambda: True,
            __str__=lambda _self: "/run/van-telemetry/api.sock",
        )
        with (
            mock.patch.object(voltage_mon, "BROKER_SOCKET", broker_path),
            mock.patch.object(
                voltage_mon, "TelemetryClient", return_value=client
            ) as client_class,
        ):
            volts, status = voltage_mon.acquire()

        self.assertEqual(volts, 12.55)
        self.assertIn("wake-assisted B-CAN", status)
        client_class.assert_called_once_with(
            str(broker_path), timeout=30.0
        )
        client.request.assert_called_once_with(
            "POST",
            "/v1/acquisitions/battery.voltage",
            {"mode": "wake_if_asleep"},
        )

    def test_passive_only_never_requests_wake_mode(self):
        payload = {
            "available": False,
            "reason": "bus_asleep",
            "detail": "resolved c-can produced no passive traffic",
            "bus": "c-can",
            "acquisition": "passive",
        }
        client = mock.Mock()
        client.request.return_value = (200, payload)
        broker_path = SimpleNamespace(
            exists=lambda: True,
            is_socket=lambda: True,
            __str__=lambda _self: "/run/van-telemetry/api.sock",
        )
        with (
            mock.patch.object(voltage_mon, "BROKER_SOCKET", broker_path),
            mock.patch.object(voltage_mon, "TelemetryClient", return_value=client),
        ):
            voltage_mon.acquire(passive_only=True)

        client.request.assert_called_once_with(
            "POST",
            "/v1/acquisitions/battery.voltage",
            {"mode": "passive"},
        )

    def test_broker_socket_failure_does_not_bypass_owner(self):
        broker_path = SimpleNamespace(
            exists=lambda: True,
            is_socket=lambda: True,
            __str__=lambda _self: "/run/van-telemetry/api.sock",
        )
        client = mock.Mock()
        client.request.side_effect = OSError("connection refused")
        with (
            mock.patch.object(voltage_mon, "BROKER_SOCKET", broker_path),
            mock.patch.object(
                voltage_mon, "TelemetryClient", return_value=client
            ),
        ):
            volts, status = voltage_mon.acquire()

        self.assertIsNone(volts)
        self.assertIn("direct CAN fallback withheld", status)

    def test_unreachable_ntfy_does_not_skip_sampling_or_consume_alert_edge(self):
        with (
            mock.patch.object(voltage_mon.sys, "argv", ["voltage_mon.py"]),
            mock.patch.object(voltage_mon, "broker_vehicle_state", return_value=None),
            mock.patch.object(voltage_mon, "NTFY_VOLTAGE_URL", "https://ntfy.invalid/topic"),
            mock.patch.object(voltage_mon, "have_connectivity", return_value=False),
            mock.patch.object(voltage_mon, "acquire", return_value=(12.5, "ok")) as acquire,
            mock.patch.object(voltage_mon.bv, "append_csv"),
            mock.patch.object(voltage_mon, "maybe_alert") as maybe_alert,
            mock.patch.object(voltage_mon.os, "makedirs"),
            mock.patch("builtins.open", mock.mock_open()),
            mock.patch.object(voltage_mon.fcntl, "flock"),
            self.assertRaises(SystemExit),
        ):
            voltage_mon.main()

        acquire.assert_called_once_with(passive_only=False)
        maybe_alert.assert_called_once_with(12.5, mock.ANY, may_send=False)

    def test_no_notify_does_not_mutate_alert_state(self):
        with (
            mock.patch.object(
                voltage_mon.sys,
                "argv",
                ["voltage_mon.py", "--no-notify", "--passive-only"],
            ),
            mock.patch.object(voltage_mon, "broker_vehicle_state", return_value=None),
            mock.patch.object(voltage_mon, "acquire", return_value=(11.8, "ok")) as acquire,
            mock.patch.object(voltage_mon.bv, "append_csv"),
            mock.patch.object(voltage_mon, "maybe_alert") as maybe_alert,
            mock.patch.object(voltage_mon.os, "makedirs"),
            mock.patch("builtins.open", mock.mock_open()),
            mock.patch.object(voltage_mon.fcntl, "flock"),
            self.assertRaises(SystemExit),
        ):
            voltage_mon.main()

        acquire.assert_called_once_with(passive_only=True)
        maybe_alert.assert_not_called()

    def test_running_vehicle_skips_the_tick_without_sampling(self):
        with (
            mock.patch.object(voltage_mon.sys, "argv", ["voltage_mon.py"]),
            mock.patch.object(
                voltage_mon,
                "broker_vehicle_state",
                return_value={"state": "running", "running": True},
            ),
            mock.patch.object(voltage_mon, "acquire") as acquire,
            mock.patch.object(voltage_mon.bv, "append_csv") as append_csv,
            mock.patch.object(voltage_mon, "maybe_alert") as maybe_alert,
            mock.patch.object(voltage_mon, "have_connectivity") as connectivity,
            mock.patch.object(voltage_mon.os, "makedirs"),
            mock.patch("builtins.open", mock.mock_open()),
            mock.patch.object(voltage_mon.fcntl, "flock"),
        ):
            self.assertIsNone(voltage_mon.main())

        acquire.assert_not_called()
        append_csv.assert_not_called()
        maybe_alert.assert_not_called()
        connectivity.assert_not_called()

    def test_generic_unknown_status_keeps_legacy_post_after_one_get(self):
        acquisition = {
            "available": True,
            "value": 12.5,
            "bus": "b-can",
            "acquisition": "wake_assisted",
            "source": "bcan.broadcast.0x46c",
            "quality": "verified",
            "detail": "broker result",
        }
        client = mock.Mock()
        client.request.side_effect = (
            (
                200,
                {
                    "vehicle_state": {
                        "state": "unknown",
                        "running": None,
                        "confidence": "unknown",
                        "basis": "no_fresh_vehicle_evidence",
                    }
                },
            ),
            (200, acquisition),
        )
        broker_path = SimpleNamespace(
            exists=lambda: True,
            is_socket=lambda: True,
            __str__=lambda _self: "/run/van-telemetry/api.sock",
        )
        with (
            mock.patch.object(
                voltage_mon.sys, "argv", ["voltage_mon.py", "--no-notify"]
            ),
            mock.patch.object(voltage_mon, "BROKER_SOCKET", broker_path),
            mock.patch.object(
                voltage_mon, "TelemetryClient", return_value=client
            ) as client_class,
            mock.patch.object(voltage_mon.bv, "append_csv") as append_csv,
            mock.patch.object(voltage_mon.os, "makedirs"),
            mock.patch("builtins.open", mock.mock_open()),
            mock.patch.object(voltage_mon.fcntl, "flock"),
            self.assertRaises(SystemExit) as exited,
        ):
            voltage_mon.main()

        self.assertEqual(exited.exception.code, 0)
        self.assertEqual(
            client.request.call_args_list,
            [
                mock.call("GET", "/v1/status"),
                mock.call(
                    "POST",
                    "/v1/acquisitions/battery.voltage",
                    {"mode": "wake_if_asleep"},
                ),
            ],
        )
        self.assertEqual(
            client_class.call_args_list,
            [
                mock.call(str(broker_path), timeout=10.0),
                mock.call(str(broker_path), timeout=30.0),
            ],
        )
        append_csv.assert_called_once()

    def test_hardware_lifecycle_skips_before_post_notifications_or_csv(self):
        for basis in (
            CAN_ADAPTER_MISSING,
            CAN_ADAPTER_RECOVERING,
            CAN_ADAPTER_INITIALIZING,
        ):
            with self.subTest(basis=basis):
                client = mock.Mock()
                client.request.return_value = (
                    200,
                    {
                        "vehicle_state": {
                            "state": "unknown",
                            "running": None,
                            "confidence": "unavailable",
                            "basis": basis,
                        }
                    },
                )
                broker_path = SimpleNamespace(
                    is_socket=lambda: True,
                    __str__=lambda _self: "/run/van-telemetry/api.sock",
                )
                with (
                    mock.patch.object(voltage_mon.sys, "argv", ["voltage_mon.py"]),
                    mock.patch.object(voltage_mon, "BROKER_SOCKET", broker_path),
                    mock.patch.object(
                        voltage_mon, "TelemetryClient", return_value=client
                    ) as client_class,
                    mock.patch.object(voltage_mon.bv, "append_csv") as append_csv,
                    mock.patch.object(voltage_mon, "maybe_alert") as maybe_alert,
                    mock.patch.object(voltage_mon, "have_connectivity") as connectivity,
                    mock.patch.object(voltage_mon.os, "makedirs"),
                    mock.patch("builtins.open", mock.mock_open()),
                    mock.patch.object(voltage_mon.fcntl, "flock"),
                ):
                    self.assertIsNone(voltage_mon.main())

                client_class.assert_called_once_with(
                    str(broker_path), timeout=10.0
                )
                client.request.assert_called_once_with("GET", "/v1/status")
                append_csv.assert_not_called()
                maybe_alert.assert_not_called()
                connectivity.assert_not_called()


class VehicleRunningTests(unittest.TestCase):
    def _check(self, response=None, error=None, is_socket=True):
        client = mock.Mock()
        if error is not None:
            client.request.side_effect = error
        else:
            client.request.return_value = response
        broker_path = SimpleNamespace(
            is_socket=lambda: is_socket,
            __str__=lambda _self: "/run/van-telemetry/api.sock",
        )
        with (
            mock.patch.object(voltage_mon, "BROKER_SOCKET", broker_path),
            mock.patch.object(voltage_mon, "TelemetryClient", return_value=client),
        ):
            return voltage_mon.vehicle_running(), client

    def test_only_an_explicit_running_engine_counts(self):
        cases = (
            ({"vehicle_state": {"state": "running", "running": True}}, True),
            ({"vehicle_state": {"state": "asleep", "running": False}}, False),
            ({"vehicle_state": {"state": "unknown", "running": None}}, False),
            ({"vehicle_state": "running"}, False),
            ({}, False),
        )
        for payload, expected in cases:
            with self.subTest(payload=payload):
                running, client = self._check(response=(200, payload))
                self.assertIs(running, expected)
                client.request.assert_called_once_with("GET", "/v1/status")

    def test_unavailable_status_keeps_sampling(self):
        self.assertFalse(self._check(response=(503, {"vehicle_state": {"running": True}}))[0])
        self.assertFalse(self._check(error=OSError("connection refused"))[0])
        running, client = self._check(is_socket=False)
        self.assertFalse(running)
        client.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
