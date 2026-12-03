"""One link description rendered two ways: kernel RTM_NEWLINK bytes and ``ip -details`` text.

The text follows iproute2's print order and formats (``ip/ipaddress.c``
``print_linkinfo``/``print_link_flags``/``print_linktype`` and ``ip/iplink_can.c``
``can_print_opt``/``print_ctrlmode``, identical in 6.1 and 6.15) closely enough
for the regexes of ``lib.canbus.parse_interface_state`` (``interface_state``'s parser), so a test can feed the same link
to both readers and require the same ``InterfaceState``.
"""

import errno
import struct
import subprocess
import threading
from dataclasses import dataclass, field

from lib import netlink_interface_state as nl

IFF_BROADCAST = 0x2
IFF_RUNNING = 0x40
IFF_NOARP = 0x80
IFF_MULTICAST = 0x1000
IFF_LOWER_UP = 0x10000
IFF_ECHO = 0x40000
# print_link_flags order; RUNNING is never printed by name.
LINK_FLAG_NAMES = (
    (0x8, "LOOPBACK"), (IFF_BROADCAST, "BROADCAST"), (0x10, "POINTOPOINT"),
    (IFF_MULTICAST, "MULTICAST"), (IFF_NOARP, "NOARP"), (0x200, "ALLMULTI"),
    (0x100, "PROMISC"), (0x400, "MASTER"), (0x800, "SLAVE"), (0x4, "DEBUG"),
    (0x8000, "DYNAMIC"), (0x4000, "AUTOMEDIA"), (0x2000, "PORTSEL"),
    (0x20, "NOTRAILERS"), (nl.IFF_UP, "UP"), (IFF_LOWER_UP, "LOWER_UP"),
    (0x20000, "DORMANT"), (IFF_ECHO, "ECHO"),
)
# print_ctrlmode order.
CTRLMODE_NAMES = (
    (0x01, "LOOPBACK"), (0x02, "LISTEN-ONLY"), (0x04, "TRIPLE-SAMPLING"),
    (0x08, "ONE-SHOT"), (0x10, "BERR-REPORTING"), (0x20, "FD"),
    (0x80, "FD-NON-ISO"), (0x40, "PRESUME-ACK"), (0x100, "CC-LEN8-DLC"),
    (0x200, "TDC-AUTO"), (0x400, "TDC-MANUAL"),
)
UP_FLAGS = nl.IFF_UP | IFF_RUNNING | IFF_LOWER_UP | IFF_NOARP | IFF_ECHO
DOWN_FLAGS = IFF_NOARP | IFF_ECHO
IFLA_QDISC = 6
IFLA_OPERSTATE = 16
IFLA_CAN_BITTIMING_CONST = 2
IFLA_CAN_CLOCK = 3
IFLA_CAN_BERR_COUNTER = 8
IFLA_CAN_BITRATE_MAX = 15


@dataclass(frozen=True)
class Link:
    """A link as the kernel reports it. ``None`` omits the attribute."""

    name: str = "can0"
    index: int = 3
    flags: int = UP_FLAGS
    mtu: int | None = 16
    kind: str | None = "can"
    has_data: bool = True
    ctrlmode: int | None = nl.CAN_CTRLMODE_LISTENONLY
    state: int | None = 0
    restart_ms: int | None = 0
    bitrate: int | None = 500000
    bitrate_const: tuple[int, ...] | None = None
    extra_data: dict = field(default_factory=dict)
    # Further top-level attributes, type -> payload, appended after the rest.
    extra_top: dict = field(default_factory=dict)
    ifi_type: int = nl.ARPHRD_CAN
    qdisc: str = "pfifo_fast"


def u32(value):
    return struct.pack("=I", value)


def attr(kind, payload, *, nested=False):
    return nl._attribute(kind | (nl.NLA_F_NESTED if nested else 0), payload)


def can_data(link):
    """IFLA_INFO_DATA in can_fill_info's order (drivers/net/can/dev/netlink.c)."""
    out = b""
    if link.bitrate is not None:
        timing = struct.pack("=8I", link.bitrate, 875, 125, 6, 7, 2, 1, 1)
        out += attr(nl.IFLA_CAN_BITTIMING, timing)
    out += attr(IFLA_CAN_BITTIMING_CONST, b"gs_usb".ljust(16, b"\0") + bytes(32))
    out += attr(IFLA_CAN_CLOCK, u32(48_000_000))
    if link.state is not None:
        out += attr(nl.IFLA_CAN_STATE, u32(link.state))
    if link.ctrlmode is not None:
        out += attr(nl.IFLA_CAN_CTRLMODE, struct.pack("=II", 0, link.ctrlmode))
    if link.restart_ms is not None:
        out += attr(nl.IFLA_CAN_RESTART_MS, u32(link.restart_ms))
    out += attr(IFLA_CAN_BERR_COUNTER, struct.pack("=HH", 0, 0))
    if link.bitrate_const is not None:
        out += attr(nl.IFLA_CAN_BITRATE_CONST, b"".join(u32(v) for v in link.bitrate_const))
    out += attr(IFLA_CAN_BITRATE_MAX, u32(1_000_000))
    for kind, payload in link.extra_data.items():
        out += attr(kind, payload)
    return out


def link_payload(link, *, reply_name=None):
    """The RTM_NEWLINK body: ifinfomsg plus attributes."""
    name = (reply_name if reply_name is not None else link.name).encode()
    out = nl.IFINFOMSG.pack(0, link.ifi_type, link.index, link.flags, 0)
    out += attr(nl.IFLA_IFNAME, name + b"\0")
    if link.mtu is not None:
        out += attr(nl.IFLA_MTU, u32(link.mtu))
    out += attr(IFLA_QDISC, link.qdisc.encode() + b"\0")
    out += attr(IFLA_OPERSTATE, bytes([6 if link.flags & nl.IFF_UP else 2]))
    if link.kind is not None:
        info = attr(nl.IFLA_INFO_KIND, link.kind.encode() + b"\0")
        if link.has_data:
            info += attr(nl.IFLA_INFO_DATA, can_data(link), nested=True)
        out += attr(nl.IFLA_LINKINFO, info, nested=True)
    for kind, payload in link.extra_top.items():
        out += attr(kind, payload)
    return out


def nlmsg(kind, payload, seq, pid, flags=0):
    return nl.NLMSG_HDR.pack(nl.NLMSG_HDR.size + len(payload), kind, flags, seq, pid) + payload + (
        b"\0" * (nl._align(len(payload)) - len(payload))
    )


def newlink(link, seq, pid, flags=0, **kwargs):
    return nlmsg(nl.RTM_NEWLINK, link_payload(link, **kwargs), seq, pid, flags)


def nlmsg_error(code, seq, pid):
    echoed = nl.NLMSG_HDR.pack(40, nl.RTM_GETLINK, nl.NLM_F_REQUEST, seq, pid)
    return nlmsg(nl.NLMSG_ERROR, struct.pack("=i", code) + echoed, seq, pid)


def _names(value, table):
    names = []
    for bit, name in table:
        if value & bit:
            value &= ~bit
            names.append(name)
    if value:
        names.append(f"{value:x}")
    return names


def ip_details_text(link):
    """``ip -details link show`` output for ``link`` (stdout, no colour)."""
    flags = link.flags
    tokens = ["NO-CARRIER"] if flags & nl.IFF_UP and not flags & IFF_RUNNING else []
    tokens += _names(flags & ~IFF_RUNNING, LINK_FLAG_NAMES)
    text = f"{link.index}: {link.name}: <{','.join(tokens)}> "
    if link.mtu is not None:
        text += f"mtu {link.mtu} "
    state = "UP" if flags & nl.IFF_UP else "DOWN"
    text += f"qdisc {link.qdisc} state {state} mode DEFAULT group default qlen 10"
    text += "\n    link/can  promiscuity 0 allmulti 0 minmtu 0 maxmtu 0 "
    if link.kind is not None:
        text += f"\n    {link.kind} "
        if link.kind == "can" and link.has_data:
            text += _can_text(link)
    text += "numtxqueues 1 numrxqueues 1 gso_max_size 65536 gso_max_segs 65535 "
    return text + "parentbus usb parentdev 1-1.2:1.0 \n"


def _can_text(link):
    text = ""
    if link.ctrlmode:
        text += "<" + ",".join(_names(link.ctrlmode, CTRLMODE_NAMES)) + "> "
    if link.state is not None:
        names = ("ERROR-ACTIVE", "ERROR-WARNING", "ERROR-PASSIVE", "BUS-OFF", "STOPPED", "SLEEPING")
        text += f"state {names[link.state] if link.state < len(names) else 'UNKNOWN'} "
    text += "(berr-counter tx 0 rx 0) "
    if link.restart_ms is not None:
        text += f"restart-ms {link.restart_ms} "
    if link.bitrate is not None and link.bitrate_const is None:
        text += f"\n\t  bitrate {link.bitrate} sample-point 0.875"
        text += "\n\t  tq 125 prop-seg 6 phase-seg1 7 phase-seg2 2 sjw 1 brp 1"
    if link.bitrate_const is None:
        text += "\n\t  gs_usb: tseg1 0..0 tseg2 0..0 sjw 1..0 brp 0..0 brp_inc 0"
    else:
        shown = link.bitrate if link.bitrate is not None else 0
        values = ", ".join(f"{v:8d}" for v in link.bitrate_const)
        text += f"\n\t  bitrate {shown}\n\t      [{values} ]"
    return text + "\n\t  clock 48000000 "


# Free-text names built from the ``canbus`` parser's pattern words, for
# differential tests that put each where ``ip`` prints a kernel, driver or
# host name. Each fits a 15-character bit-timing constant name.
ADVERSARIAL_NAMES = (
    b"can", b"x.can", b"x-can", b"x:can", b"1-1.4:can", b"vxcan", b"m_can",
    b"state", b"can:state", b"bitrate", b"mtu", b"restart-ms", b"LISTEN-ONLY",
    b"ONE-SHOT", b"FD", b"UP", b"bitrate500000", b"mtu72", b"restart-ms100",
    b"can0", b"16",
)


def _raw_attributes(data):
    """(type with its flags, payload) per attribute, for re-encoding a captured reply."""
    items = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < nl.RTA_HDR.size:
            raise ValueError(f"{len(data) - offset} stray attribute bytes")
        length, kind = nl.RTA_HDR.unpack_from(data, offset)
        if length < nl.RTA_HDR.size or offset + length > len(data):
            raise ValueError(f"attribute length {length} at offset {offset}")
        items.append((kind, data[offset + nl.RTA_HDR.size : offset + length]))
        offset += nl._align(length)
    return items


def _reencode(items, replacements):
    return b"".join(
        nl._attribute(kind, replacements.get(kind & ~nl.NLA_F_NESTED, lambda payload: payload)(payload))
        for kind, payload in items
    )


def edit_reply(datagram, *, top=None, can=None):
    """A captured RTM_NEWLINK datagram with some attribute payloads replaced, re-framed.

    ``top`` and ``can`` map a top-level or CAN data attribute type to a new
    payload, or to a function of the old payload; every other attribute
    (order, flags, bytes) is kept, and the outer lengths are recomputed.
    """
    header, payload = datagram[: nl.NLMSG_HDR.size], datagram[nl.NLMSG_HDR.size :]
    ifinfo, rest = payload[: nl.IFINFOMSG.size], payload[nl.IFINFOMSG.size :]

    def edits(table):
        return {kind: (new if callable(new) else lambda _old, new=new: new) for kind, new in (table or {}).items()}
    can_edits = edits(can)
    top_edits = edits(top)
    if can_edits:
        def edit_info(info):
            return _reencode(_raw_attributes(info), {nl.IFLA_INFO_DATA: lambda data: _reencode(_raw_attributes(data), can_edits)})
        top_edits[nl.IFLA_LINKINFO] = edit_info
    body = ifinfo + _reencode(_raw_attributes(rest), top_edits)
    _length, kind, flags, seq, pid = nl.NLMSG_HDR.unpack_from(header)
    return nl.NLMSG_HDR.pack(nl.NLMSG_HDR.size + len(body), kind, flags, seq, pid) + body


def replay_datagram(datagram):
    """A route socket answering with ``datagram``, given this request's sequence and port."""
    data = bytearray(datagram)

    def build(seq, pid):
        struct.pack_into("=II", data, 8, seq, pid)
        return bytes(data)
    return FakeRouteSocket(build)


def completed_ip(link, returncode=0):
    return subprocess.CompletedProcess(
        ["ip", "-details", "link", "show", link.name], returncode, ip_details_text(link), ""
    )


class FixedPrintConfig:
    """A stand-in for the host's iproute2 print settings with a fixed verdict.

    Every netlink test passes one, so no test reads the real host's iproute2
    files; ``tests/test_iproute2_link_print_config.py`` tests the real check.
    """

    def __init__(self, problem=None):
        self._problem = problem
        self.calls = 0

    def problem(self):
        self.calls += 1
        return self._problem


# A host whose ``ip`` prints group 0 as ``default`` with its built-in CAN printer.
STANDARD_PRINT_CONFIG = FixedPrintConfig()


class FakeRouteSocket:
    """A route socket whose replies are built from the request it was sent.

    Each reply is ``fn(seq, pid) -> bytes`` (a datagram from the kernel), a
    ``(fn, msg_flags, address)`` tuple, or an exception to raise from recvmsg.
    Running out of replies behaves like a receive timeout.
    """

    def __init__(self, *replies, port_id=4242, fail_on=None):
        self.replies = list(replies)
        self.port_id = port_id
        self.fail_on = fail_on or {}
        self.sent = []
        self.timeouts = []
        self.closed = False
        self.sequence = None

    def _maybe_fail(self, step):
        if step in self.fail_on:
            raise self.fail_on[step]

    def bind(self, address):
        self._maybe_fail("bind")
        self.bound = address

    def getsockname(self):
        return (self.port_id, 0)

    def sendto(self, data, address):
        self._maybe_fail("sendto")
        self.sent.append((data, address))
        self.sequence = nl.NLMSG_HDR.unpack_from(data)[3]

    def settimeout(self, value):
        self.timeouts.append(value)

    def recvmsg(self, size):
        if not self.replies:
            raise TimeoutError("timed out")
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        build, flags, address = item if isinstance(item, tuple) else (item, 0, (0, 0))
        data = build(self.sequence, self.port_id)
        return data[:size], [], flags, address

    def close(self):
        self.closed = True


class FakeKernel:
    """Links answered both ways: route-socket replies and ``ip -details`` runs.

    ``links`` maps a name to a :class:`Link`; a missing name is no such device
    (ENODEV over netlink, exit 1 from ``ip``). Names in ``netlink_faults`` get
    a route socket whose reply never arrives. Mutate both between reads to
    change the kernel. Each ``ip`` run is recorded with the thread it ran on.
    """

    def __init__(self, links, *, netlink_faults=()):
        self.links = dict(links)
        self.netlink_faults = set(netlink_faults)
        self.ip_runs = []
        self.netlink_reads = []

    def socket_factory(self):
        return _KernelSocket(self)

    def run(self, argv, **_kwargs):
        name = argv[-1]
        self.ip_runs.append((name, threading.get_ident()))
        link = self.links.get(name)
        if link is None:
            return subprocess.CompletedProcess(argv, 1, "", f'Device "{name}" does not exist.\n')
        return subprocess.CompletedProcess(argv, 0, ip_details_text(link), "")


class _KernelSocket(FakeRouteSocket):
    def __init__(self, kernel):
        super().__init__()
        self.kernel = kernel

    def sendto(self, data, address):
        super().sendto(data, address)
        body = data[nl.NLMSG_HDR.size + nl.IFINFOMSG.size :]
        name = nl._attributes(body)[nl.IFLA_IFNAME].rstrip(b"\0").decode()
        self.kernel.netlink_reads.append(name)
        if name in self.kernel.netlink_faults:
            return
        link = self.kernel.links.get(name)
        if link is None:
            self.replies.append(lambda seq, pid: nlmsg_error(-errno.ENODEV, seq, pid))
        else:
            self.replies.append(lambda seq, pid: newlink(link, seq, pid))
