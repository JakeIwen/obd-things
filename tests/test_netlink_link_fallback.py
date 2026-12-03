"""``interface_state_netlink_or_ip``: a netlink answer only inside its domain, else the ``ip`` path's own.

Every fall-through case must return exactly the object the ``ip`` reader
returned (or raise exactly what it raised), with the ``ip`` reader called once
on the calling thread; an in-domain read must never call it.
"""

import errno
import struct
import threading
import unittest
from dataclasses import replace
from unittest import mock

from lib import canbus
from lib import netlink_interface_state as nl
from lib.netlink_interface_state import interface_state_netlink_or_ip, read_netlink_link
from tests.netlink_link_fixtures import (
    DOWN_FLAGS,
    STANDARD_PRINT_CONFIG,
    FakeRouteSocket,
    Link,
    can_data,
    completed_ip,
    newlink,
    nlmsg,
    nlmsg_error,
)
# Imported as a module so its test classes are not collected twice.
from tests import test_netlink_interface_state as reader_tests

PASSIVE = Link()
# What the stand-in ``ip`` path returns: distinct from anything netlink would
# derive for PASSIVE, so a test can tell which path answered.
IP_ANSWER = canbus.InterfaceState("can0", True, False, 125000, False, "STOPPED", 100, True, True)


class IpSpy:
    def __init__(self, result=IP_ANSWER, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def __call__(self, channel):
        self.calls.append((channel, threading.get_ident()))
        if self.error is not None:
            raise self.error
        return self.result


def reply_for(link, **kwargs):
    return lambda seq, pid: newlink(link, seq, pid, **kwargs)


def u8(value):
    return bytes([value])


def u32(value):
    return struct.pack("=I", value)


def nested(*items):
    return b"".join(nl._attribute(kind, payload) for kind, payload in items)


def ip_state(link):
    with mock.patch.object(canbus.subprocess, "run", return_value=completed_ip(link)):
        return canbus.interface_state(link.name)


class FallThroughTests(unittest.TestCase):
    def assert_falls_through(self, *replies, channel="can0", socket_factory=None, **fake_kwargs):
        fake = FakeRouteSocket(*replies, **fake_kwargs)
        spy = IpSpy(replace(IP_ANSWER, channel=channel) if isinstance(channel, str) else IP_ANSWER)
        result = interface_state_netlink_or_ip(
            channel, ip_reader=spy, socket_factory=socket_factory or (lambda: fake), print_config=STANDARD_PRINT_CONFIG
        )
        self.assertIs(result, spy.result)
        self.assertEqual(spy.calls, [(channel, threading.get_ident())])
        return fake

    def assert_reply_falls_through(self, link):
        """The link reads cleanly as netlink but lies outside the domain."""
        read = read_netlink_link(
            link.name, socket_factory=lambda: FakeRouteSocket(reply_for(link)), print_config=STANDARD_PRINT_CONFIG
        )
        self.assertIsNotNone(read.fallback_reason)
        self.assert_falls_through(reply_for(link), channel=link.name)

    def test_receive_deadline(self):
        ticks = iter([0.0, 0.6])
        fake = FakeRouteSocket(reply_for(PASSIVE))
        spy = IpSpy()
        result = interface_state_netlink_or_ip(
            "can0", ip_reader=spy, socket_factory=lambda: fake, clock=lambda: next(ticks), print_config=STANDARD_PRINT_CONFIG
        )
        self.assertIs(result, IP_ANSWER)
        self.assertEqual(len(spy.calls), 1)
        self.assert_falls_through()  # no reply at all

    def test_socket_errors(self):
        for step in ("bind", "sendto"):
            with self.subTest(step):
                self.assert_falls_through(reply_for(PASSIVE), fail_on={step: OSError(errno.ENOBUFS, "x")})
        self.assert_falls_through(OSError(errno.ENOBUFS, "x"))

        def refuse():
            raise OSError(errno.EMFILE, "too many open files")
        self.assert_falls_through(socket_factory=refuse)

    def test_unexpected_exceptions_from_the_netlink_path(self):
        self.assert_falls_through(RuntimeError("bug"))
        self.assert_falls_through(ValueError("bug"))

        class BadName(FakeRouteSocket):
            def getsockname(self):
                return None
        self.assert_falls_through(socket_factory=lambda: BadName(reply_for(PASSIVE)))

    def test_kernel_errors_including_enodev(self):
        for code in (-errno.ENODEV, -errno.EPERM, -errno.ENOBUFS, 0, -(2**31), 2**31 - 1):
            with self.subTest(code=code):
                self.assert_falls_through(lambda seq, pid, code=code: nlmsg_error(code, seq, pid))
        self.assert_falls_through(lambda seq, pid: nlmsg(nl.NLMSG_ERROR, struct.pack("=i", -1), seq, pid))

    def test_malformed_and_truncated_replies(self):
        cases = {
            "truncated": (reply_for(PASSIVE), nl.MSG_TRUNC, (0, 0)),
            "longer than datagram": lambda seq, pid: newlink(PASSIVE, seq, pid)[:-8],
            "trailing bytes": lambda seq, pid: newlink(PASSIVE, seq, pid) + b"\0" * 6,
            "short ifinfomsg": lambda seq, pid: nlmsg(nl.RTM_NEWLINK, b"\0" * 8, seq, pid),
            "bad attribute": lambda seq, pid: nlmsg(
                nl.RTM_NEWLINK, nl.IFINFOMSG.pack(0, 280, 3, 1, 0) + struct.pack("=HH", 200, nl.IFLA_MTU), seq, pid
            ),
            "short ctrlmode": reply_for(
                replace(PASSIVE, ctrlmode=None, extra_data={nl.IFLA_CAN_CTRLMODE: b"\0" * 4})
            ),
            "another name": reply_for(PASSIVE, reply_name="can1"),
            "index zero": reply_for(replace(PASSIVE, index=0)),
            "another request": lambda seq, pid: newlink(PASSIVE, seq + 1, pid),
            "unexpected type": lambda seq, pid: nlmsg(nl.NLMSG_DONE, b"\0" * 4, seq, pid),
        }
        for label, reply in cases.items():
            with self.subTest(label):
                self.assert_falls_through(reply)

    def test_second_message_in_the_datagram(self):
        self.assert_falls_through(lambda seq, pid: newlink(PASSIVE, seq, pid) + newlink(PASSIVE, seq, pid))
        self.assert_falls_through(lambda seq, pid: newlink(PASSIVE, seq, pid) + nlmsg_error(0, seq, pid))

    def test_multipart_reply(self):
        done = lambda seq, pid: nlmsg(nl.NLMSG_DONE, struct.pack("=i", 0), seq, pid, nl.NLM_F_MULTI)
        self.assert_falls_through(reply_for(PASSIVE, flags=nl.NLM_F_MULTI), done)

    def test_names_outside_the_pattern_never_reach_netlink(self):
        # The wrapper catches every exception from the netlink path, so an
        # unwanted socket shows only in the factory's call count.
        opened = []

        def counting_socket():
            opened.append(True)
            return FakeRouteSocket(reply_for(PASSIVE))
        for name in ("dev", "help", "h", "up", "can", "can0x", "CAN0", "eth0", "vcan0", "if3",
                     "can0 ", " can0", "can-0", "can0\n", "can1234567890123", "", "can١"):
            with self.subTest(name=name):
                self.assert_falls_through(channel=name, socket_factory=counting_socket)
                self.assertEqual(opened, [])
        for value in (b"can0", None, 0):
            with self.subTest(value=value):
                self.assert_falls_through(channel=value, socket_factory=counting_socket)
                self.assertEqual(opened, [])

    def test_alias_and_alternative_names(self):
        self.assert_reply_falls_through(replace(PASSIVE, extra_top={nl.IFLA_IFALIAS: b"can <ONE-SHOT>\0"}))
        self.assert_reply_falls_through(replace(PASSIVE, extra_top={nl.IFLA_IFALIAS: b"x\0"}))
        self.assert_reply_falls_through(
            replace(PASSIVE, extra_top={nl.IFLA_PROP_LIST: nested((nl.IFLA_ALT_IFNAME, b"ccan\0"))})
        )
        self.assert_reply_falls_through(replace(PASSIVE, extra_top={nl.IFLA_ALT_IFNAME: b"ccan\0"}))

    def test_other_attributes_that_add_text_to_ip_output(self):
        cases = {
            "link": {nl.IFLA_LINK: u32(9)},
            "master": {nl.IFLA_MASTER: u32(9)},
            "link netnsid": {nl.IFLA_LINK_NETNSID: u32(1)},
            "new netnsid": {nl.IFLA_NEW_NETNSID: u32(1)},
            "new ifindex": {nl.IFLA_NEW_IFINDEX: u32(9)},
            "event": {nl.IFLA_EVENT: u32(1)},
            "protodown reason": {nl.IFLA_PROTO_DOWN_REASON: nested((2, u32(1)))},
            "protodown on": {nl.IFLA_PROTO_DOWN: u8(1)},
            "port name": {nl.IFLA_PHYS_PORT_NAME: b"p0\0"},
            "vf list": {nl.IFLA_VFINFO_LIST: b""},
            "group": {nl.IFLA_GROUP: u32(5)},
            "xdp attached": {nl.IFLA_XDP: nested((nl.IFLA_XDP_ATTACHED, u8(2)))},
            "parent dev with space": {nl.IFLA_PARENT_DEV_NAME: b"bitrate 5\0"},
            "parent bus unterminated": {nl.IFLA_PARENT_DEV_BUS_NAME: b"usb"},
            "repeated top attribute": {nl.IFLA_MTU: u32(72)},
        }
        for label, extra in cases.items():
            with self.subTest(label):
                self.assert_reply_falls_through(replace(PASSIVE, extra_top=extra))

    def test_qdisc_names_outside_the_kernel_list(self):
        # The reply's only qdisc attribute is replaced, so the name alone decides.
        for qdisc in ("<LISTEN-ONLY>", "can", "x.can", "my_qdisc", "teql0"):
            with self.subTest(qdisc):
                self.assert_reply_falls_through(replace(PASSIVE, qdisc=qdisc))

    def test_links_the_mapping_does_not_model(self):
        cases = {
            "ethernet type": replace(PASSIVE, ifi_type=1),
            "vcan kind": replace(PASSIVE, kind="vcan"),
            "no link info": replace(PASSIVE, kind=None),
            "can without data": replace(PASSIVE, has_data=False),
            "no state": replace(PASSIVE, state=None),
            "no ctrlmode": replace(PASSIVE, ctrlmode=None),
            "no restart-ms": replace(PASSIVE, restart_ms=None),
            "no mtu": replace(PASSIVE, mtu=None),
            "long bit timing": replace(
                PASSIVE, bitrate=None, extra_data={nl.IFLA_CAN_BITTIMING: struct.pack("=9I", 500000, *[1] * 8)}
            ),
            "ragged fixed bitrates": replace(PASSIVE, extra_data={nl.IFLA_CAN_BITRATE_CONST: b"\0" * 6}),
            "repeated CAN attribute": replace(PASSIVE, extra_data={nl.IFLA_CAN_STATE: u32(3)}),
            "data timing name with space": replace(
                PASSIVE, extra_data={nl.IFLA_CAN_DATA_BITTIMING_CONST: b"x y".ljust(16, b"\0") + bytes(32)}
            ),
            "data timing name unterminated": replace(
                PASSIVE, extra_data={nl.IFLA_CAN_DATA_BITTIMING_CONST: b"n" * 16 + bytes(32)}
            ),
        }
        for label, link in cases.items():
            with self.subTest(label):
                self.assert_reply_falls_through(link)

    def test_enslaved_can_link(self):
        def build(seq, pid):
            payload = nl.IFINFOMSG.pack(0, 280, 3, PASSIVE.flags, 0)
            info = nested((nl.IFLA_INFO_KIND, b"can\0"), (nl.IFLA_INFO_DATA, can_data(PASSIVE)),
                          (nl.IFLA_INFO_SLAVE_KIND, b"bond\0"))
            payload += nested((nl.IFLA_IFNAME, b"can0\0"), (nl.IFLA_MTU, u32(16)), (nl.IFLA_LINKINFO, info))
            return nlmsg(nl.RTM_NEWLINK, payload, seq, pid)
        self.assert_falls_through(build)

    def test_ip_errors_propagate_unchanged(self):
        error = OSError(errno.ENOENT, "No such file or directory: 'ip'")
        spy = IpSpy(error=error)
        with self.assertRaises(OSError) as raised:
            interface_state_netlink_or_ip("can0", ip_reader=spy, socket_factory=FakeRouteSocket, print_config=STANDARD_PRINT_CONFIG)
        self.assertIs(raised.exception, error)
        self.assertEqual(len(spy.calls), 1)

    def test_default_ip_reader_is_canbus_at_call_time(self):
        absent = replace(PASSIVE, name="can9")
        with mock.patch.object(canbus.subprocess, "run", return_value=completed_ip(absent, returncode=1)) as run:
            state = interface_state_netlink_or_ip(
                "can9",
                socket_factory=lambda: FakeRouteSocket(lambda seq, pid: nlmsg_error(-errno.ENODEV, seq, pid)),
                print_config=STANDARD_PRINT_CONFIG,
            )
        run.assert_called_once()
        self.assertEqual(state, canbus.InterfaceState("can9", False, False, None, False, None, None, None, None))


AF_INET = 2
AF_INET6 = 10
# One malformed child inside a nest whose own length, and the message's, are intact.
MALFORMED_CHILDREN = {
    "truncated child header": b"\x08\x00",
    "child length below 4": struct.pack("=HH", 2, 1) + bytes(4),
    "child length past the nest's end": struct.pack("=HH", 8, 1),
}


def linkinfo_reply(info):
    """A PASSIVE reply whose IFLA_LINKINFO payload is ``info``."""
    def build(seq, pid):
        payload = nl.IFINFOMSG.pack(0, nl.ARPHRD_CAN, 3, PASSIVE.flags, 0)
        payload += nested((nl.IFLA_IFNAME, b"can0\0"), (nl.IFLA_MTU, u32(16)), (nl.IFLA_LINKINFO, info))
        return nlmsg(nl.RTM_NEWLINK, payload, seq, pid)
    return build


def nest_cases(child):
    """Each nest the printer parses, with ``child`` as its children (or one family's)."""
    can_info = nested((nl.IFLA_INFO_KIND, b"can\0"), (nl.IFLA_INFO_DATA, can_data(PASSIVE)))
    return {
        "IFLA_AF_SPEC": reply_for(replace(PASSIVE, extra_top={nl.IFLA_AF_SPEC: child})),
        "IFLA_AF_SPEC AF_INET": reply_for(replace(PASSIVE, extra_top={nl.IFLA_AF_SPEC: nested((AF_INET, child))})),
        "IFLA_AF_SPEC AF_INET6": reply_for(replace(PASSIVE, extra_top={nl.IFLA_AF_SPEC: nested((AF_INET6, child))})),
        "IFLA_XDP": reply_for(replace(PASSIVE, extra_top={nl.IFLA_XDP: child})),
        "IFLA_LINKINFO": linkinfo_reply(can_info + child),
        "IFLA_INFO_DATA": linkinfo_reply(
            nested((nl.IFLA_INFO_KIND, b"can\0"), (nl.IFLA_INFO_DATA, can_data(PASSIVE) + child))
        ),
        "IFLA_CAN_TDC": reply_for(replace(PASSIVE, extra_data={nl.IFLA_CAN_TDC: child})),
        "IFLA_CAN_CTRLMODE_EXT": reply_for(replace(PASSIVE, extra_data={nl.IFLA_CAN_CTRLMODE_EXT: child})),
    }


class NestFramingTests(unittest.TestCase):
    """A malformed child in any nest the printer parses is a fault, answered by ``ip``."""

    assert_falls_through = FallThroughTests.assert_falls_through

    def test_well_formed_nests_answer_from_netlink(self):
        # The control: these replies are in the domain until a child is malformed.
        # An empty attribute of an unused type is a valid child at every level.
        child = nested((30, b""))
        for label, reply in nest_cases(child).items():
            with self.subTest(label):
                spy = IpSpy()
                state = interface_state_netlink_or_ip(
                    "can0", ip_reader=spy, socket_factory=lambda reply=reply: FakeRouteSocket(reply),
                    print_config=STANDARD_PRINT_CONFIG,
                )
                self.assertEqual(spy.calls, [])
                self.assertEqual(state, ip_state(PASSIVE))

    def test_a_malformed_child_falls_through(self):
        for shape, child in MALFORMED_CHILDREN.items():
            for label, reply in nest_cases(child).items():
                with self.subTest(nest=label, shape=shape):
                    self.assert_falls_through(reply)


class InDomainTests(unittest.TestCase):
    def answer(self, link):
        spy = IpSpy()
        fake = FakeRouteSocket(reply_for(link))
        state = interface_state_netlink_or_ip(
            link.name, ip_reader=spy, socket_factory=lambda: fake, print_config=STANDARD_PRINT_CONFIG
        )
        self.assertEqual(spy.calls, [])
        return state

    def test_in_domain_links_answer_from_netlink_without_ip(self):
        cases = {
            "passive ready": PASSIVE,
            "spare kept down": replace(PASSIVE, name="can4", flags=DOWN_FLAGS, state=4, bitrate=None, ctrlmode=0),
            "borrowed route, listen-only off": replace(PASSIVE, name="can2", bitrate=125000, ctrlmode=0),
            "fd": replace(PASSIVE, mtu=72, ctrlmode=nl.CAN_CTRLMODE_FD | 0x02),
            "bus-off": replace(PASSIVE, state=3, restart_ms=100),
            "fixed bitrates, timing unset": replace(PASSIVE, bitrate=None, bitrate_const=(125000,)),
            "empty alias": replace(PASSIVE, extra_top={nl.IFLA_IFALIAS: b"\0"}),
            "default group, protodown off, no xdp": replace(PASSIVE, extra_top={
                nl.IFLA_GROUP: u32(0), nl.IFLA_PROTO_DOWN: u8(0),
                nl.IFLA_XDP: nested((nl.IFLA_XDP_ATTACHED, u8(0))),
            }),
            "noqueue qdisc": replace(PASSIVE, qdisc="noqueue"),
            "usb parent": replace(PASSIVE, extra_top={
                nl.IFLA_PARENT_DEV_NAME: b"1-1.2:1.0\0", nl.IFLA_PARENT_DEV_BUS_NAME: b"usb\0",
            }),
            "highest name in pattern": replace(PASSIVE, name="can999999999999"),
        }
        for label, link in cases.items():
            with self.subTest(label):
                self.assertEqual(self.answer(link), ip_state(link))

    def test_every_parity_case_reads_as_ip_through_the_wrapper(self):
        # In or out of the domain, the wrapper's value equals the ip parser's.
        for label, link in reader_tests.ParityWithIpParserTests.CASES.items():
            with self.subTest(label), mock.patch.object(
                canbus.subprocess, "run", return_value=completed_ip(link)
            ):
                state = interface_state_netlink_or_ip(
                    link.name, socket_factory=lambda link=link: FakeRouteSocket(reply_for(link)), print_config=STANDARD_PRINT_CONFIG
                )
                self.assertEqual(state, canbus.interface_state(link.name))


if __name__ == "__main__":
    unittest.main()
