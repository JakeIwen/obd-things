import errno
import io
import unittest
from dataclasses import replace

from lib import canbus
from lib.netlink_interface_state import LinkStateReadError, NetlinkLinkRead, read_netlink_link
from tools import link_state_compare

READY = canbus.InterfaceState("can0", True, True, 500000, True, "ERROR-ACTIVE", 0, False, False)


def states(**overrides):
    return lambda name: replace(READY, channel=name, **overrides)


def reads(fallback_reason=None, **overrides):
    return lambda name: NetlinkLinkRead(replace(READY, channel=name, **overrides), fallback_reason)


def run(argv, *, ip_reader=states(), netlink_reader=reads()):
    out = io.StringIO()
    sleeps = []
    code = link_state_compare.main(
        argv, ip_reader=ip_reader, netlink_reader=netlink_reader, out=out, sleep=sleeps.append
    )
    return code, out.getvalue(), sleeps


class LinkStateCompareTests(unittest.TestCase):
    def test_agreeing_readers_match_on_the_default_interfaces(self):
        code, text, sleeps = run([])
        self.assertEqual(code, 0)
        self.assertEqual(text.splitlines()[-1], "MATCH (4/4 samples agree)")
        for name in ("can0", "can1", "can2", "can3"):
            self.assertIn(f"{name}: same", text)
        self.assertEqual(sleeps, [])

    def test_one_differing_field_is_a_mismatch_and_is_marked(self):
        code, text, _ = run(["can1"], netlink_reader=reads(listen_only=False))
        self.assertEqual(code, 1)
        self.assertTrue(text.splitlines()[-1].startswith("MISMATCH"))
        marked = [line for line in text.splitlines() if "differs" in line]
        self.assertEqual(len(marked), 1)
        self.assertIn("listen_only", marked[0])

    def test_a_reader_error_is_a_mismatch_without_its_message(self):
        def broken(_name):
            raise LinkStateReadError(errno.ETIMEDOUT, "private detail")
        code, text, _ = run(["can0"], netlink_reader=broken)
        self.assertEqual(code, 1)
        self.assertIn(f"error LinkStateReadError errno {errno.ETIMEDOUT}", text)
        self.assertNotIn("private detail", text)

    def test_repeats_sleep_between_samples_and_catch_a_transient_difference(self):
        calls = iter([READY, READY, replace(READY, controller_state="ERROR-WARNING")])
        code, text, sleeps = run(
            ["can0", "--repeat", "3", "--interval", "0.5"],
            netlink_reader=lambda _name: NetlinkLinkRead(next(calls), None),
        )
        self.assertEqual(code, 1)
        self.assertEqual(sleeps, [0.5, 0.5])
        self.assertEqual(text.splitlines()[-1], "MISMATCH (2/3 samples agree)")

    def test_bad_arguments_exit_2(self):
        with self.assertRaises(SystemExit) as raised:
            run(["can0;reboot"])
        self.assertEqual(raised.exception.code, 2)
        code, _text, _ = run(["--repeat", "0"])
        self.assertEqual(code, 2)

    def test_non_finite_or_negative_intervals_exit_2_before_any_read(self):
        # The tool reports reader exceptions as samples, so a read shows only
        # in the readers' call counts.
        reads = []

        def counting(name):
            reads.append(name)
            return READY
        for interval in ("nan", "inf", "-inf", "-1", "-0.5"):
            with self.subTest(interval=interval):
                code, text, sleeps = run(
                    ["can0", "--repeat", "2", f"--interval={interval}"], ip_reader=counting, netlink_reader=counting
                )
                self.assertEqual((code, text, sleeps, reads), (2, "", [], []))

    def test_counts_where_the_broker_reader_would_answer(self):
        def mixed(name):
            return NetlinkLinkRead(replace(READY, channel=name), None if name == "can0" else "interface alias set")
        code, text, _ = run(["can0", "can1", "--repeat", "2"], netlink_reader=mixed)
        self.assertEqual(code, 0)
        self.assertIn("can1: same\n  broker reader would answer from: ip (interface alias set)", text)
        self.assertIn("can0: same\n  broker reader would answer from: netlink", text)
        self.assertEqual(text.splitlines()[-2], "broker reader: 2/4 from netlink, 2 from ip")
        self.assertEqual(text.splitlines()[-1], "MATCH (4/4 samples agree)")

    def test_a_netlink_error_counts_as_an_ip_answer(self):
        def broken(_name):
            raise LinkStateReadError(errno.ETIMEDOUT, "timed out")
        _code, text, _ = run(["can0"], netlink_reader=broken)
        self.assertIn("broker reader would answer from: ip (netlink error)", text)
        self.assertEqual(text.splitlines()[-2], "broker reader: 0/1 from netlink, 1 from ip")

    def test_default_netlink_reader_is_the_pure_read_not_the_wrapper(self):
        self.assertIs(link_state_compare.main.__kwdefaults__["netlink_reader"], read_netlink_link)


if __name__ == "__main__":
    unittest.main()
