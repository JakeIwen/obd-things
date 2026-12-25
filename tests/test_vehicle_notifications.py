import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from projects.vehicle_data.notifications import NtfyAdvisoryNotificationSink


class NtfyAdvisoryNotificationSinkTests(unittest.TestCase):
    def payload(self, **updates):
        payload = {
            "advisory": True,
            "episode_id": 42,
            "category": "vehicle_health",
            "title": "Oil pressure below operating minimum",
            "state": "warning",
            "reason": "Two fresh post-grace observations were below 12 psi.",
            "evaluated_at": "2026-08-22T02:00:00+00:00",
            "assessment": {"severity": "critical"},
        }
        payload.update(updates)
        return payload

    def test_uses_fixed_argv_and_queue_aware_helper(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            return SimpleNamespace(returncode=0, stderr="")

        sink = NtfyAdvisoryNotificationSink(
            "van-telemetry",
            executable="/safe/ntfy-send",
            run=run,
        )
        sink.deliver(self.payload())

        argv, kwargs = calls[0]
        self.assertEqual(argv[0], "/safe/ntfy-send")
        self.assertIn("van-telemetry", argv)
        self.assertIn("max", argv)
        self.assertNotIn("shell", kwargs)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["env"]["VAN_NTFY_NETWORK_TIMEOUT"], "2")

    def test_rejects_nonwarning_payload_and_unsafe_topic(self):
        with self.assertRaises(ValueError):
            NtfyAdvisoryNotificationSink("../topic")
        sink = NtfyAdvisoryNotificationSink("van-telemetry", run=lambda *_a, **_k: None)
        with self.assertRaisesRegex(ValueError, "warning advisory"):
            sink.deliver(self.payload(state="normal"))

    def test_tiered_payload_uses_owner_message_and_tier_priority(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stderr="")

        sink = NtfyAdvisoryNotificationSink("van-telemetry", executable="/safe/ntfy-send", run=run)
        tiered = self.payload(
            title="Oil pressure critical",
            tier=0,
            group="oil",
            severity="critical",
            notification_kind="warning",
            assessment={
                "tier": 0,
                "severity": "critical",
                "current": {"value": 9.0, "unit": "psi"},
                "absolute_threshold": {"operator": "below", "value": 12.0, "unit": "psi"},
                "action": "Pull over and shut off.",
            },
        )
        sink.deliver(tiered)
        argv = calls[0]
        self.assertEqual(argv[argv.index("--priority") + 1], "urgent")
        self.assertEqual(argv[argv.index("--tags") + 1], "warning,car")
        self.assertTrue(argv[-1].startswith("9 psi, below the 12 psi minimum."))
        self.assertNotIn("Episode", argv[-1])
        self.assertNotIn("Advisory", argv[-1])

        sink.deliver({**tiered, "state": "normal", "notification_kind": "recovery"})
        argv = calls[1]
        self.assertEqual(argv[argv.index("--title") + 1], "Oil pressure normal")
        self.assertEqual(argv[argv.index("--priority") + 1], "default")
        self.assertEqual(argv[argv.index("--tags") + 1], "white_check_mark,car")

    def test_sink_conf_keeps_the_callers_network_limit_and_skips_the_flush(self):
        """The host conf sets a longer limit, which outlasted the kill and lost the alert."""
        with tempfile.TemporaryDirectory() as folder:
            host = Path(folder) / "ntfy-send.conf"
            host.write_text('NTFY_SERVER="http://host"\nNTFY_TIMEOUT="10"\n')
            calls = []
            sink = NtfyAdvisoryNotificationSink(
                "van-telemetry",
                run=lambda _argv, **kwargs: calls.append(kwargs) or SimpleNamespace(returncode=0, stderr=""),
            )
            sink.deliver(self.payload())
            # What ntfy-send does first, under its own shell options.
            shown = subprocess.run(
                ["bash", "-c", 'set -euo pipefail; . "$NTFY_SEND_CONF"; ntfy-flush; echo "$NTFY_SERVER $NTFY_TIMEOUT"'],
                env={**calls[0]["env"], "VAN_NTFY_HOST_CONF": str(host)},
                capture_output=True, text=True, check=True,
            )
        self.assertEqual(shown.stdout.split(), ["http://host", "2"])
        self.assertLess(2, calls[0]["timeout"])

    def test_nonzero_helper_exit_is_a_dispatch_failure(self):
        sink = NtfyAdvisoryNotificationSink(
            "van-telemetry",
            run=lambda *_args, **_kwargs: SimpleNamespace(
                returncode=2,
                stderr="configuration unavailable",
            ),
        )
        with self.assertRaisesRegex(RuntimeError, "exited 2"):
            sink.deliver(self.payload())


if __name__ == "__main__":
    unittest.main()
