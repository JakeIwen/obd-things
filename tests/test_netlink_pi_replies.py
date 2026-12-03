"""Real kernel replies from the van's Pi: the pure read answers each from netlink, equal to ``ip``.

The fixture holds each reply datagram exactly as the Pi's kernel sent it and
the ``ip -details`` text captured in the same session. These tie the module's
attribute numbers to a real kernel: a wrong enum value shows up as a reply
falling outside the domain or an attribute read from the wrong slot.
"""

import json
import struct
import unittest
from pathlib import Path
from unittest import mock

from lib import canbus
from lib import netlink_interface_state as nl
from tests.netlink_link_fixtures import STANDARD_PRINT_CONFIG, FakeRouteSocket

FIXTURE = Path(__file__).with_name("fixtures") / "pi_can_link_replies.json"
LINKS = json.loads(FIXTURE.read_text())["links"]


def replayed(name):
    """A route socket replaying the captured datagram with this request's sequence and port."""
    data = bytearray(bytes.fromhex(LINKS[name]["reply_hex"]))

    def build(seq, pid):
        struct.pack_into("=II", data, 8, seq, pid)
        return bytes(data)
    return FakeRouteSocket(build)


def ip_state(name):
    completed = mock.Mock(returncode=0, stdout=LINKS[name]["ip_details"])
    with mock.patch.object(canbus.subprocess, "run", return_value=completed):
        return canbus.interface_state(name)


class PiReplyTests(unittest.TestCase):
    def test_each_reply_is_answered_from_netlink_and_equals_ip(self):
        self.assertEqual(sorted(LINKS), ["can0", "can1", "can2", "can3"])
        for name in LINKS:
            with self.subTest(name):
                read = nl.read_netlink_link(
                    name, socket_factory=lambda name=name: replayed(name), print_config=STANDARD_PRINT_CONFIG
                )
                self.assertIsNone(read.fallback_reason)
                self.assertEqual(read.state, ip_state(name))

    def test_wrapper_uses_netlink_for_each_reply(self):
        def no_ip(_name):
            raise AssertionError("ip must not run for an in-domain reply")
        for name in LINKS:
            with self.subTest(name):
                state = nl.interface_state_netlink_or_ip(
                    name, ip_reader=no_ip, socket_factory=lambda name=name: replayed(name), print_config=STANDARD_PRINT_CONFIG
                )
                self.assertEqual(state, ip_state(name))

    def test_states_are_the_parked_roles_and_the_down_spare(self):
        ready = canbus.InterfaceState("can0", True, True, 500000, True, "ERROR-ACTIVE", 0, False, False)
        self.assertEqual(ip_state("can0"), ready)
        self.assertEqual(ip_state("can1").bitrate, 125000)
        spare = ip_state("can3")
        self.assertEqual((spare.up, spare.bitrate, spare.controller_state), (False, None, "STOPPED"))

    def test_replies_to_the_printing_request_fit_the_receive_buffer(self):
        # Captured with ip's printed request (IFLA_EXT_MASK 1, statistics
        # included); MSG_TRUNC refuses anything past the buffer.
        for name, link in LINKS.items():
            with self.subTest(name):
                self.assertLess(len(bytes.fromhex(link["reply_hex"])), nl.RECEIVE_BUFFER_BYTES // 16)

    def test_attribute_numbers_match_the_kernel(self):
        # Each constant the domain reads, located in a real reply by its value.
        payload = bytes.fromhex(LINKS["can0"]["reply_hex"])[nl.NLMSG_HDR.size :]
        top = nl._first_of_each(nl._attribute_items(payload[nl.IFINFOMSG.size :]))
        self.assertEqual(top[nl.IFLA_IFNAME], b"can0\0")
        self.assertEqual(top[nl.IFLA_MTU], struct.pack("=I", 16))
        self.assertEqual(top[nl.IFLA_QDISC], b"pfifo_fast\0")
        self.assertEqual(top[nl.IFLA_GROUP], bytes(4))
        self.assertEqual(top[nl.IFLA_PROTO_DOWN], b"\0")
        self.assertEqual(top[nl.IFLA_PARENT_DEV_BUS_NAME], b"usb\0")
        self.assertRegex(top[nl.IFLA_PARENT_DEV_NAME], rb"^1-[0-9.]+:1\.0\0$")
        xdp = nl._attributes(top[nl.IFLA_XDP])
        self.assertEqual(xdp[nl.IFLA_XDP_ATTACHED], b"\0")
        for absent in (nl.IFLA_NEW_IFINDEX, nl.IFLA_PROP_LIST, nl.IFLA_ALT_IFNAME, nl.IFLA_PROTO_DOWN_REASON,
                       nl.IFLA_IFALIAS, nl.IFLA_MASTER, nl.IFLA_LINK, nl.IFLA_PHYS_PORT_NAME):
            self.assertNotIn(absent, top)
        info = nl._first_of_each(nl._attribute_items(top[nl.IFLA_LINKINFO]))
        self.assertEqual(info[nl.IFLA_INFO_KIND], b"can\0")
        data = nl._first_of_each(nl._attribute_items(info[nl.IFLA_INFO_DATA]))
        self.assertEqual(struct.unpack("=I", data[nl.IFLA_CAN_STATE])[0], 0)
        self.assertEqual(struct.unpack("=II", data[nl.IFLA_CAN_CTRLMODE])[1], nl.CAN_CTRLMODE_LISTENONLY)
        self.assertEqual(struct.unpack_from("=I", data[nl.IFLA_CAN_BITTIMING])[0], 500000)
        for const in (nl.IFLA_CAN_BITTIMING_CONST, nl.IFLA_CAN_DATA_BITTIMING_CONST):
            self.assertEqual(data[const][:16].split(b"\0")[0], b"gs_usb")


if __name__ == "__main__":
    unittest.main()
