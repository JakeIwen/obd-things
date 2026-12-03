"""Kernel and driver names ``ip`` prints verbatim cannot change what the ``canbus`` parser reads.

Each case replaces one printed name in a reply captured on the Pi and in the
``ip -details`` text captured with it, then requires the wrapper's answer to
equal the parser's reading of that text: either netlink answers with the same
value or the call falls through to ``ip``. Group 0's name, the one such name
that comes from the host, has the same test in
``tests/test_iproute2_link_print_config.py``.
"""

import ast
import inspect
import re
import struct
import unittest
from unittest import mock

from lib import canbus
from lib import netlink_interface_state as nl
from lib.iproute2_link_print_config import PARSER_KEYWORDS, SAFE_TOKEN, parser_inert_token
from tests.netlink_link_fixtures import ADVERSARIAL_NAMES, STANDARD_PRINT_CONFIG, _raw_attributes, edit_reply, replay_datagram
from tests.test_netlink_pi_replies import LINKS


def _string(value):
    return value + b"\0"


def _timing_name(value):
    # struct can_bittiming_const: char name[16], then the limits, kept as captured.
    return lambda old: value.ljust(16, b"\0") + old[16:]


# Each printed name: how to put a value in the reply, the regex locating it in
# ``ip``'s text, the captured values, and ordinary values that must still
# answer from netlink.
TOKENS = {
    "qdisc": (
        lambda v: {"top": {nl.IFLA_QDISC: _string(v)}},
        r"(?<= qdisc )\S+(?= state )",
        (b"pfifo_fast", b"noqueue", b"noop", b"fq_codel", b"mq"),
    ),
    "parent bus": (
        lambda v: {"top": {nl.IFLA_PARENT_DEV_BUS_NAME: _string(v)}},
        r"(?<= parentbus )\S+(?= )",
        (b"usb", b"pci", b"spi", b"platform"),
    ),
    "parent device": (
        lambda v: {"top": {nl.IFLA_PARENT_DEV_NAME: _string(v)}},
        r"(?<= parentdev )\S+(?= )",
        (b"1-1.4.2:1.0", b"spi0.0", b"0000:01:00.0", b"fe204000.spi"),
    ),
    "bit-timing constant name": (
        lambda v: {"can": {nl.IFLA_CAN_BITTIMING_CONST: _timing_name(v)}},
        r"(?<=\n\t  )\S+(?=: tseg1 )",
        (b"gs_usb", b"mcp251xfd", b"peak_usb", b"m_can", b"flexcan"),
    ),
    "data bit-timing constant name": (
        lambda v: {"can": {nl.IFLA_CAN_DATA_BITTIMING_CONST: _timing_name(v)}},
        r"(?<=\n\t  )\S+(?=: dtseg1 )",
        (b"gs_usb", b"mcp251xfd", b"rcar_canfd"),
    ),
}


def rendered(name, token, value):
    """The captured reply and ``ip`` text for ``name`` with ``token`` printed as ``value``."""
    edit, pattern, _ordinary = TOKENS[token]
    datagram = edit_reply(bytes.fromhex(LINKS[name]["reply_hex"]), **edit(value))
    text, count = re.subn(pattern, value.decode(), LINKS[name]["ip_details"])
    assert count == 1, (name, token)
    return datagram, text


def ip_parse(text, name):
    with mock.patch.object(canbus.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=text)):
        return canbus.interface_state(name)


def wrapper_read(datagram, text, name):
    """The wrapper's answer, and how many times it ran the ``ip`` reader (parsing ``text``)."""
    calls = []

    def ip_reader(channel):
        calls.append(channel)
        return ip_parse(text, channel)
    state = nl.interface_state_netlink_or_ip(
        name, ip_reader=ip_reader, socket_factory=lambda: replay_datagram(datagram), print_config=STANDARD_PRINT_CONFIG
    )
    return state, len(calls)


class PrintedNameTests(unittest.TestCase):
    def test_a_qdisc_named_can_is_read_by_ip_as_the_controller_state(self):
        # The reviewer's case: ip's parser takes "can state UP" from the header line.
        datagram, text = rendered("can0", "qdisc", b"can")
        self.assertEqual(ip_parse(text, "can0").controller_state, "UP")
        pure = nl.netlink_interface_state("can0", socket_factory=lambda: replay_datagram(datagram))
        self.assertEqual(pure.controller_state, "ERROR-ACTIVE")
        state, ip_runs = wrapper_read(datagram, text, "can0")
        self.assertEqual((state, ip_runs), (ip_parse(text, "can0"), 1))

    def test_every_adversarial_name_reads_as_ip_through_the_wrapper(self):
        for token in TOKENS:
            for name in LINKS:
                for value in ADVERSARIAL_NAMES:
                    with self.subTest(token=token, link=name, value=value):
                        datagram, text = rendered(name, token, value)
                        state, ip_runs = wrapper_read(datagram, text, name)
                        self.assertEqual(state, ip_parse(text, name))
                        self.assertIn(ip_runs, (0, 1))

    def test_ordinary_names_answer_from_netlink(self):
        for token, (_edit, _pattern, ordinary) in TOKENS.items():
            for name in LINKS:
                for value in ordinary:
                    with self.subTest(token=token, link=name, value=value):
                        datagram, text = rendered(name, token, value)
                        state, ip_runs = wrapper_read(datagram, text, name)
                        self.assertEqual((state, ip_runs), (ip_parse(text, name), 0))

    def test_names_outside_an_allowlist_fall_through(self):
        for token, value in (("qdisc", b"my_qdisc"), ("parent bus", b"weirdbus")):
            with self.subTest(token=token):
                datagram, text = rendered("can0", token, value)
                read = nl.read_netlink_link(
                    "can0", socket_factory=lambda: replay_datagram(datagram), print_config=STANDARD_PRINT_CONFIG
                )
                self.assertIsNotNone(read.fallback_reason)
                self.assertEqual(wrapper_read(datagram, text, "can0")[1], 1)


def _re_call_patterns(source):
    """The first argument node of every ``re.*`` call in ``source``."""
    return [
        node.args[0]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "re"
        and node.args
    ]


def _pattern_words_of(source):
    """The literal words of every regex ``source`` passes to the ``re`` module."""
    words = set()
    for pattern in _re_call_patterns(source):
        if not (isinstance(pattern, ast.Constant) and isinstance(pattern.value, str)):
            raise AssertionError(
                "an re.* call's pattern is not a plain string literal, so its words cannot be "
                "examined; review PARSER_KEYWORDS and the domain against it"
            )
        literal = re.sub(r"\[[^\]]*\]|\\.", " ", pattern.value)
        words.update(re.findall(r"[A-Za-z][A-Za-z-]*[A-Za-z]", literal))
    return words


def _pattern_words(function):
    return _pattern_words_of(inspect.getsource(function))


class TieToTheParserTests(unittest.TestCase):
    def test_parser_keywords_are_the_words_of_the_parser_patterns(self):
        # A new word in the regexes of canbus.parse_interface_state (the parser
        # interface_state hands ip's text to) or of interface_state itself must be
        # added to PARSER_KEYWORDS (and the domain reviewed) before this passes.
        words = _pattern_words(canbus.parse_interface_state) | _pattern_words(canbus.interface_state)
        self.assertEqual(words, {w.decode() for w in PARSER_KEYWORDS})

    def test_a_non_literal_parser_pattern_fails_the_tie(self):
        snippet = "def f(out):\n    return re.search(NEW_PATTERN, out)\n"
        with self.assertRaisesRegex(AssertionError, "review PARSER_KEYWORDS"):
            _pattern_words_of(snippet)
        self.assertEqual(_pattern_words_of("def f(out):\n    return re.search('mtu', out)\n"), {"mtu"})

    def test_allowlisted_names_are_inert_too(self):
        for name in sorted(nl.QDISC_NAMES | nl.PARENT_BUS_NAMES):
            with self.subTest(name=name):
                self.assertTrue(parser_inert_token(name))

    def test_inert_names(self):
        for value in (b"default", b"gs_usb", b"1-1.4.2:1.0", b"m_can", b"vxcan", b"rcar_canfd"):
            with self.subTest(value=value):
                self.assertTrue(parser_inert_token(value))
        for value in (b"", b"a b", b"<x>", b"can", b"x.can", b"state", b"bitrate5", b"mtu", b"restart-ms",
                      b"x:mtu72", b"canary"):
            with self.subTest(value=value):
                self.assertFalse(parser_inert_token(value))
        self.assertIsNone(SAFE_TOKEN.fullmatch(b"can state"))

    def test_timing_name_struct_is_kept(self):
        datagram, _text = rendered("can0", "bit-timing constant name", b"x")
        payload = datagram[nl.NLMSG_HDR.size :]
        top = nl._first_of_each(nl._attribute_items(payload[nl.IFINFOMSG.size :]))
        data = nl._attributes(nl._attributes(top[nl.IFLA_LINKINFO])[nl.IFLA_INFO_DATA])
        self.assertEqual(len(data[nl.IFLA_CAN_BITTIMING_CONST]), 48)
        self.assertEqual(struct.unpack_from("=I", data[nl.IFLA_CAN_BITTIMING_CONST], 16)[0], 1)


class RawAttributeWalkTests(unittest.TestCase):
    def test_corrupt_attribute_lengths_raise_instead_of_hanging(self):
        header = nl.RTA_HDR
        for name, data in (
            ("zero length", header.pack(0, 1) + b"\0" * 8),
            ("length below the header", header.pack(3, 1)),
            ("length past the end", header.pack(64, 1) + b"\0" * 4),
            ("stray trailing bytes", header.pack(4, 1) + b"\0\0"),
        ):
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    _raw_attributes(data)

    def test_well_formed_attributes_walk(self):
        data = nl.RTA_HDR.pack(6, 1) + b"ab" + b"\0\0" + nl.RTA_HDR.pack(4, 2)
        self.assertEqual(_raw_attributes(data), [(1, b"ab"), (2, b"")])


if __name__ == "__main__":
    unittest.main()
