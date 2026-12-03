import errno
import shutil
import socket
import struct
import sys
import unittest
from dataclasses import replace
from unittest import mock

from lib import canbus
from lib import netlink_interface_state as nl
from lib.netlink_interface_state import LinkStateReadError, netlink_interface_state
from tests.netlink_link_fixtures import (
    DOWN_FLAGS,
    IFF_LOWER_UP,
    IFF_NOARP,
    IFF_RUNNING,
    UP_FLAGS,
    FakeRouteSocket,
    Link,
    completed_ip,
    newlink,
    nlmsg,
    nlmsg_error,
)

PASSIVE = Link()


def read(*replies, channel="can0", **kwargs):
    fake = FakeRouteSocket(*replies, **kwargs)
    return netlink_interface_state(channel, socket_factory=lambda: fake), fake


def reply_for(link, **kwargs):
    return lambda seq, pid: newlink(link, seq, pid, **kwargs)


def ip_state(link):
    with mock.patch.object(canbus.subprocess, "run", return_value=completed_ip(link)):
        return canbus.interface_state(link.name)


class ParityWithIpParserTests(unittest.TestCase):
    """The same kernel link must give the same InterfaceState through both readers."""

    CASES = {
        "passive classical": PASSIVE,
        "fd mtu and flag": replace(PASSIVE, mtu=72, ctrlmode=nl.CAN_CTRLMODE_FD | 0x02),
        "fd flag with classical mtu": replace(PASSIVE, ctrlmode=nl.CAN_CTRLMODE_FD),
        "one-shot armed": replace(PASSIVE, ctrlmode=nl.CAN_CTRLMODE_ONE_SHOT),
        "armed, no control modes": replace(PASSIVE, ctrlmode=0),
        "down and never configured": replace(
            PASSIVE, flags=DOWN_FLAGS, state=4, bitrate=None, ctrlmode=0
        ),
        "down keeping listen-only": replace(PASSIVE, flags=DOWN_FLAGS, state=4),
        "bus-off with restart": replace(PASSIVE, state=3, restart_ms=100),
        "unknown controller state": replace(PASSIVE, state=9),
        "unknown control-mode bits": replace(PASSIVE, ctrlmode=0x802),
        "every named control mode": replace(PASSIVE, ctrlmode=0x7FF),
        "fixed bitrates, timing known": replace(PASSIVE, bitrate_const=(125000, 500000)),
        "fixed bitrates, timing unset": replace(PASSIVE, bitrate=None, bitrate_const=(125000,)),
        "no CAN state attribute": replace(PASSIVE, state=None),
        "no ctrlmode attribute": replace(PASSIVE, ctrlmode=None),
        "no restart attribute": replace(PASSIVE, restart_ms=None),
        "can kind without info data": replace(PASSIVE, has_data=False),
        "no mtu attribute": replace(PASSIVE, mtu=None),
        "non-CAN link": replace(PASSIVE, name="eth0", mtu=1500, kind=None),
        "virtual can kind": replace(PASSIVE, name="vcan0", kind="vcan", mtu=72),
        "up without carrier": replace(PASSIVE, flags=UP_FLAGS & ~(IFF_RUNNING | IFF_LOWER_UP)),
        "carrier without admin up": replace(PASSIVE, flags=IFF_NOARP | IFF_LOWER_UP),
        # Per-consumer cases: the spare must read down, and the borrowed
        # display route beside an armed helper must read listen_only False.
        "spare kept down": replace(PASSIVE, name="can4", flags=DOWN_FLAGS, state=4, bitrate=None, ctrlmode=0),
        "spare down keeping listen-only": replace(PASSIVE, name="can4", flags=DOWN_FLAGS, state=4),
        "borrowed route beside an armed helper": replace(PASSIVE, name="can2", bitrate=125000, ctrlmode=0),
    }

    def test_each_link_reads_the_same_as_ip_details(self):
        for label, link in self.CASES.items():
            with self.subTest(label):
                state, fake = read(reply_for(link), channel=link.name)
                self.assertEqual(state, ip_state(link))
                self.assertTrue(fake.closed)

    def test_passive_link_fields(self):
        state, _fake = read(reply_for(PASSIVE))
        self.assertEqual(
            state,
            canbus.InterfaceState("can0", True, True, 500000, True, "ERROR-ACTIVE", 0, False, False),
        )

    def test_up_is_the_admin_flag_not_lower_up(self):
        no_carrier, _ = read(reply_for(replace(PASSIVE, flags=nl.IFF_UP | IFF_NOARP)))
        carrier_only, _ = read(reply_for(replace(PASSIVE, flags=IFF_LOWER_UP | IFF_NOARP)))
        self.assertIs(no_carrier.up, True)
        self.assertIs(carrier_only.up, False)

    def test_fixed_bitrate_without_timing_reads_zero_like_ip(self):
        state, _ = read(reply_for(replace(PASSIVE, bitrate=None, bitrate_const=(125000,))))
        self.assertEqual(state.bitrate, 0)

    def test_unconfigured_bitrate_is_none(self):
        state, _ = read(reply_for(replace(PASSIVE, bitrate=None)))
        self.assertIsNone(state.bitrate)

    def test_ctrlmode_mask_is_ignored(self):
        masked = replace(
            PASSIVE,
            ctrlmode=None,
            extra_data={nl.IFLA_CAN_CTRLMODE: struct.pack("=II", 0xFFFFFFFF, 0)},
        )
        state, _ = read(reply_for(masked))
        self.assertEqual((state.listen_only, state.one_shot), (False, False))

    def test_first_of_a_repeated_attribute_wins(self):
        duplicate = replace(
            PASSIVE, extra_data={nl.IFLA_CAN_STATE: struct.pack("=I", 3)}
        )
        state, _ = read(reply_for(duplicate))
        self.assertEqual(state.controller_state, "ERROR-ACTIVE")


class RequestTests(unittest.TestCase):
    def test_request_names_the_interface_and_asks_once(self):
        _state, fake = read(reply_for(PASSIVE))
        self.assertEqual(len(fake.sent), 1)
        data, address = fake.sent[0]
        length, kind, flags, seq, pid = nl.NLMSG_HDR.unpack_from(data)
        self.assertEqual((length, kind, flags, pid, address), (len(data), nl.RTM_GETLINK, nl.NLM_F_REQUEST, 0, (0, 0)))
        # The request ip 6.1 prints from (strace on the Pi): RTM_GETLINK,
        # NLM_F_REQUEST, family AF_PACKET (0x11), IFLA_IFNAME "can0" then
        # IFLA_EXT_MASK 1, byte for byte.
        expected = (
            struct.pack("=IHHII", 52, 18, 0x01, seq, 0)
            + struct.pack("=BxHiII", 0x11, 0, 0, 0, 0)
            + struct.pack("=HH", 9, 3) + b"can0\0" + bytes(3)
            + struct.pack("=HHI", 8, 29, 1)
        )
        self.assertEqual(data, expected)
        self.assertEqual(fake.bound, (0, 0))

    def test_sequence_numbers_differ_between_reads(self):
        _a, first = read(reply_for(PASSIVE))
        _b, second = read(reply_for(PASSIVE))
        self.assertNotEqual(first.sequence, second.sequence)

    def test_receive_is_bounded_by_the_timeout(self):
        _state, fake = read(reply_for(PASSIVE))
        self.assertTrue(all(0 < value <= nl.DEFAULT_TIMEOUT_SECONDS for value in fake.timeouts))


class AbsentAndArgumentTests(unittest.TestCase):
    def test_enodev_is_absent_like_a_failed_ip_command(self):
        state, fake = read(lambda seq, pid: nlmsg_error(-errno.ENODEV, seq, pid), channel="can9")
        self.assertEqual(state, canbus.InterfaceState("can9", False, False, None, False, None, None, None, None))
        failed = completed_ip(replace(PASSIVE, name="can9"), returncode=1)
        with mock.patch.object(canbus.subprocess, "run", return_value=failed):
            self.assertEqual(state, canbus.interface_state("can9"))
        self.assertTrue(fake.closed)

    def test_names_the_kernel_cannot_hold_are_absent_without_a_request(self):
        opened = []

        def counting_socket():
            opened.append(True)
            return FakeRouteSocket(reply_for(PASSIVE))
        for name in ("", "x" * 16):
            with self.subTest(name=name):
                state = netlink_interface_state(name, socket_factory=counting_socket)
                self.assertIs(state.present, False)
                self.assertEqual(opened, [])

    def test_argument_errors_match_subprocess(self):
        with self.assertRaises(ValueError):
            netlink_interface_state("can\0", socket_factory=FakeRouteSocket)
        with self.assertRaises(TypeError):
            netlink_interface_state(b"can0", socket_factory=FakeRouteSocket)


class FailClosedTests(unittest.TestCase):
    def assert_read_error(self, *replies, code=None, **kwargs):
        fake = FakeRouteSocket(*replies, **kwargs)
        with self.assertRaises(LinkStateReadError) as raised:
            netlink_interface_state("can0", socket_factory=lambda: fake)
        self.assertIsInstance(raised.exception, OSError)
        self.assertNotIsInstance(raised.exception, TimeoutError)
        if code is not None:
            self.assertEqual(raised.exception.errno, code)
        self.assertTrue(fake.closed)
        return raised.exception

    def test_other_kernel_errors_raise_with_their_errno(self):
        self.assert_read_error(lambda seq, pid: nlmsg_error(-errno.EPERM, seq, pid), code=errno.EPERM)

    def test_ack_without_a_link_raises(self):
        self.assert_read_error(lambda seq, pid: nlmsg_error(0, seq, pid), code=errno.EBADMSG)

    def test_short_error_message_raises(self):
        self.assert_read_error(
            lambda seq, pid: nlmsg(nl.NLMSG_ERROR, struct.pack("=i", -errno.ENODEV), seq, pid),
            code=errno.EBADMSG,
        )

    def test_truncated_datagram_raises(self):
        self.assert_read_error((reply_for(PASSIVE), nl.MSG_TRUNC, (0, 0)), code=errno.EMSGSIZE)

    def test_message_longer_than_datagram_raises(self):
        self.assert_read_error(lambda seq, pid: newlink(PASSIVE, seq, pid)[:-8], code=errno.EBADMSG)

    def test_trailing_bytes_raise(self):
        self.assert_read_error(lambda seq, pid: newlink(PASSIVE, seq, pid) + b"\0" * 6, code=errno.EBADMSG)

    def test_malformed_attribute_raises(self):
        def build(seq, pid):
            body = nl.IFINFOMSG.pack(0, 280, 3, UP_FLAGS, 0) + struct.pack("=HH", 200, nl.IFLA_MTU)
            return nlmsg(nl.RTM_NEWLINK, body, seq, pid)
        self.assert_read_error(build, code=errno.EBADMSG)

    def test_short_ifinfomsg_raises(self):
        self.assert_read_error(lambda seq, pid: nlmsg(nl.RTM_NEWLINK, b"\0" * 8, seq, pid))

    def test_short_can_attribute_raises(self):
        short = replace(PASSIVE, ctrlmode=None, extra_data={nl.IFLA_CAN_CTRLMODE: b"\0" * 4})
        self.assert_read_error(reply_for(short), code=errno.EBADMSG)
        short_timing = replace(PASSIVE, bitrate=None, extra_data={nl.IFLA_CAN_BITTIMING: b"\0" * 4})
        self.assert_read_error(reply_for(short_timing), code=errno.EBADMSG)

    def test_reply_for_another_interface_raises(self):
        self.assert_read_error(reply_for(PASSIVE, reply_name="can1"), code=errno.EBADMSG)

    def test_unexpected_message_type_raises(self):
        self.assert_read_error(lambda seq, pid: nlmsg(nl.NLMSG_DONE, b"\0" * 4, seq, pid))

    def test_no_reply_raises_a_timeout_error_that_is_not_a_socket_timeout(self):
        self.assert_read_error(code=errno.ETIMEDOUT)

    def test_receive_deadline_covers_repeated_non_kernel_datagrams(self):
        ticks = iter([0.0, 0.1, 0.2, 0.3, 0.4, 0.6])
        foreign = (reply_for(PASSIVE), 0, (999, 0))
        fake = FakeRouteSocket(*([foreign] * 10))
        with self.assertRaises(LinkStateReadError) as raised:
            netlink_interface_state("can0", socket_factory=lambda: fake, clock=lambda: next(ticks))
        self.assertEqual(raised.exception.errno, errno.ETIMEDOUT)

    def test_receive_deadline_starts_after_the_send(self):
        now = [0.0]

        class SlowSend(FakeRouteSocket):
            def sendto(self, data, address):
                super().sendto(data, address)
                now[0] += 10.0  # a send blocked far longer than the receive bound

        fake = SlowSend(reply_for(PASSIVE))
        state = netlink_interface_state("can0", socket_factory=lambda: fake, clock=lambda: now[0])
        self.assertEqual(state, ip_state(PASSIVE))

    def test_socket_errors_are_read_errors(self):
        for step in ("bind", "sendto"):
            with self.subTest(step):
                self.assert_read_error(
                    reply_for(PASSIVE), fail_on={step: OSError(errno.ENOBUFS, "no buffers")}, code=errno.ENOBUFS
                )
        self.assert_read_error(OSError(errno.ENOBUFS, "no buffers"), code=errno.ENOBUFS)

    def test_socket_that_cannot_open_is_a_read_error(self):
        def refuse():
            raise OSError(errno.EMFILE, "too many open files")
        with self.assertRaises(LinkStateReadError) as raised:
            netlink_interface_state("can0", socket_factory=refuse)
        self.assertEqual(raised.exception.errno, errno.EMFILE)

    def test_more_than_one_link_in_a_multipart_reply_raises(self):
        def build(seq, pid):
            return newlink(PASSIVE, seq, pid, nl.NLM_F_MULTI) + newlink(PASSIVE, seq, pid, nl.NLM_F_MULTI)
        self.assert_read_error(build, code=errno.EBADMSG)

    def test_multipart_link_raises(self):
        # rtnl_getlink answers one link without NLM_F_MULTI; a dump-shaped
        # reply is not the answer to this request.
        self.assert_read_error(
            lambda seq, pid: newlink(PASSIVE, seq, pid, nl.NLM_F_MULTI), code=errno.EBADMSG
        )
        done = lambda seq, pid: nlmsg(nl.NLMSG_DONE, struct.pack("=i", 0), seq, pid, nl.NLM_F_MULTI)
        self.assert_read_error(
            lambda seq, pid: newlink(PASSIVE, seq, pid, nl.NLM_F_MULTI) + done(seq, pid), code=errno.EBADMSG
        )

    def test_a_second_message_in_the_datagram_raises(self):
        for second in (
            lambda seq, pid: newlink(PASSIVE, seq, pid),
            lambda seq, pid: nlmsg_error(-errno.ENODEV, seq, pid),
            lambda seq, pid: nlmsg(nl.NLMSG_DONE, struct.pack("=i", 0), seq, pid),
        ):
            with self.subTest(second=second):
                self.assert_read_error(
                    lambda seq, pid, second=second: newlink(PASSIVE, seq, pid) + second(seq, pid),
                    code=errno.EBADMSG,
                )

    def test_kernel_codes_outside_the_errno_range_raise_a_read_error(self):
        # The most negative 32-bit value would make os.strerror raise
        # OverflowError, which the display loops do not catch.
        for code in (-(2**31), -(nl.MAX_ERRNO + 1), 2**31 - 1):
            with self.subTest(code=code):
                self.assert_read_error(lambda seq, pid, code=code: nlmsg_error(code, seq, pid), code=errno.EBADMSG)


class MessageMatchingTests(unittest.TestCase):
    def test_kernel_messages_for_another_request_raise(self):
        # The socket is new and its port unique, so the kernel has nothing
        # else to send it; anything else is not the reply to this request.
        for build in (
            lambda seq, pid: newlink(replace(PASSIVE, flags=DOWN_FLAGS), seq - 1, pid),
            lambda seq, pid: nlmsg_error(-errno.ENODEV, seq, pid + 1),
        ):
            fake = FakeRouteSocket(build, reply_for(PASSIVE))
            with self.subTest(build=build), self.assertRaises(LinkStateReadError) as raised:
                netlink_interface_state("can0", socket_factory=lambda fake=fake: fake)
            self.assertEqual(raised.exception.errno, errno.EBADMSG)

    def test_messages_from_a_non_kernel_sender_are_skipped(self):
        foreign = (lambda seq, pid: nlmsg_error(-errno.ENODEV, seq, pid), 0, (999, 0))
        state, _ = read(foreign, reply_for(PASSIVE))
        self.assertIs(state.present, True)

    def test_unpadded_final_attribute_is_accepted(self):
        def build(seq, pid):
            body = nl.IFINFOMSG.pack(0, 280, 3, UP_FLAGS, 0)
            body += nl._attribute(nl.IFLA_MTU, struct.pack("=I", 16))
            body += struct.pack("=HH", 9, nl.IFLA_IFNAME) + b"can0\0"
            return nlmsg(nl.RTM_NEWLINK, body, seq, pid)
        state, _ = read(build)
        self.assertEqual((state.present, state.fd_enabled), (True, False))


@unittest.skipUnless(sys.platform.startswith("linux") and hasattr(socket, "AF_NETLINK"),
                     "needs a Linux kernel with AF_NETLINK route sockets")
class RealNetlinkTests(unittest.TestCase):
    """Read-only kernel reads; they open a route socket and nothing else."""

    def test_missing_interface_is_absent(self):
        self.assertIs(netlink_interface_state("nlnotthere0").present, False)

    @unittest.skipUnless(shutil.which("ip"), "needs iproute2's ip for the comparison")
    def test_loopback_matches_ip_details(self):
        self.assertEqual(netlink_interface_state("lo"), canbus.interface_state("lo"))


if __name__ == "__main__":
    unittest.main()
