"""Read one SocketCAN link's :class:`~lib.canbus.InterfaceState` over rtnetlink.

Two entry points:

- ``interface_state_netlink_or_ip(channel)`` is the reader a caller injects in
  place of ``lib.canbus.interface_state``. It answers from one in-process
  ``RTM_GETLINK`` only when every step succeeds inside a runtime-checked domain
  (below); in every other case it calls ``canbus.interface_state(channel)`` on
  the calling thread and returns or raises exactly what that ``ip`` path does.
  No failure outcome and no ``present=False`` originates from netlink, so a
  consumer sees either a value provably equal to the ``ip`` path's or the
  ``ip`` path's own result.
- ``netlink_interface_state(channel)`` / ``read_netlink_link(channel)`` are the
  pure netlink read, with no fallback. The live comparison tool uses them; the
  broker should not.

The netlink read is read-only: the route socket can only ask the kernel for
link attributes, and no CAN socket is opened.

Each field follows what iproute2 prints and the ``canbus`` regexes then match
(iproute2 6.1 and 6.15 print these identically: ``ip/ipaddress.c``
``print_link_flags``/``print_linkinfo``/``print_linktype`` and
``ip/iplink_can.c`` ``can_print_opt``/``print_ctrlmode``):

- ``up``: ``IFF_UP`` in ``ifi_flags``. ``ip`` prints the token ``UP`` for
  ``IFF_UP`` and ``LOWER_UP`` for ``IFF_LOWER_UP``; the parser splits on commas,
  so only ``IFF_UP`` counts.
- ``fd_enabled``: ``IFLA_MTU`` 72, or the ``FD`` control-mode flag, is True;
  otherwise MTU 16 is False and anything else (no MTU) is None.
- ``controller_state``: ``IFLA_CAN_STATE`` named as ``ip`` names it, values
  past the known enum printed as ``UNKNOWN``; None without the attribute.
- ``bitrate``: ``IFLA_CAN_BITTIMING``'s first field, which ``ip`` prints only
  without ``IFLA_CAN_BITRATE_CONST``; with that attribute ``ip`` prints the
  bit-timing bitrate, or 0 when the kernel sent no bit timing. None otherwise
  (the kernel omits bit timing while the bitrate is unset).
- ``restart_ms``: ``IFLA_CAN_RESTART_MS`` (printed with ``%u``).
- ``listen_only`` / ``one_shot``: the ``flags`` word of ``IFLA_CAN_CTRLMODE``
  (not its ``mask``). ``one_shot`` is False without the flag only when
  ``IFLA_CAN_STATE`` is present, matching the parser's dependence on the
  ``state`` text.

The CAN fields are read only when ``IFLA_INFO_KIND`` is exactly ``can`` and the
link carries ``IFLA_INFO_DATA``; ``ip`` prints CAN options only then.

The domain in which the wrapper takes the netlink answer exists because the
``canbus`` parser reads free text: it takes the last ``<...>`` group on the
first line as the link flags and the last ``mtu N`` there, the first ``can
<...>``, ``bitrate N``, ``state`` and ``restart-ms N`` anywhere, and
``LISTEN-ONLY`` in any ``<...>`` group. Anything in a reply that makes ``ip``
print text the kernel attributes alone do not determine, or that the mapping
above does not model, sends the call to ``ip``. Kernel and driver names ``ip``
prints verbatim are admitted only when they cannot start or alter one of those
matches: the qdisc and the parent bus from allowlists of kernel names, the
parent device and the bit-timing constants' driver names through
:func:`~lib.iproute2_link_print_config.parser_inert_token` (a qdisc named
``can`` followed by ``state UP`` is what the parser would otherwise read as
the controller state). :func:`_domain_problem` lists
each rule and the iproute2 print it guards; the host settings that also shape
that text (the group-0 name and a CAN link plugin) are checked per call by
:mod:`lib.iproute2_link_print_config`.

Failures of the pure read: a kernel ``ENODEV`` answer is ``present=False``,
the ``ip`` path's nonzero exit. Every reply that cannot be classified (another
kernel error, a truncated, malformed or unexpected message, a reply for
another interface, a socket error or the receive deadline) raises
:class:`LinkStateReadError`, an ``OSError``.
"""

import errno
import itertools
import os
import re
import socket
import struct
import time
from dataclasses import dataclass

from lib import canbus
from lib.canbus import CAN_FD_MTU, CLASSICAL_CAN_MTU, InterfaceState
from lib.iproute2_link_print_config import HOST_LINK_PRINT_CONFIG, parser_inert_token

# Linux values from include/uapi/linux/{netlink,rtnetlink,if_link,if,
# if_arp}.h and include/uapi/linux/can/netlink.h. In if_link.h's IFLA enum,
# IFLA_TARGET_NETNSID is an alias of IFLA_IF_NETNSID (46) and takes no value
# of its own, so IFLA_CARRIER_UP_COUNT is 47. tests/fixtures/
# pi_can_link_replies.json (real kernel replies) checks these against a kernel. The socket module lacks most
# of them, and macOS (where the tests run) has no AF_NETLINK at all.
AF_NETLINK = 16
AF_PACKET = 17
NETLINK_ROUTE = 0
NLMSG_HDR = struct.Struct("=IHHII")  # len, type, flags, seq, pid
NLMSG_ERROR = 2
NLMSG_DONE = 3
NLM_F_REQUEST = 0x01
NLM_F_MULTI = 0x02
RTM_NEWLINK = 16
RTM_GETLINK = 18
IFINFOMSG = struct.Struct("=BxHiII")  # family, type, index, flags, change
RTA_HDR = struct.Struct("=HH")  # len, type
NLA_F_NESTED = 0x8000
IFF_UP = 0x1
IFNAMSIZ = 16
ARPHRD_CAN = 280
MAX_ERRNO = 4095  # include/linux/err.h; a larger code is not an errno
IFLA_IFNAME = 3
IFLA_MTU = 4
IFLA_LINK = 5
IFLA_QDISC = 6
IFLA_MASTER = 10
IFLA_LINKINFO = 18
IFLA_IFALIAS = 20
IFLA_VFINFO_LIST = 22
IFLA_AF_SPEC = 26
IFLA_GROUP = 27
IFLA_EXT_MASK = 29
IFLA_LINK_NETNSID = 37
IFLA_PHYS_PORT_NAME = 38
IFLA_PROTO_DOWN = 39
IFLA_XDP = 43
IFLA_EVENT = 44
IFLA_NEW_NETNSID = 45
IFLA_NEW_IFINDEX = 49
IFLA_PROP_LIST = 52
IFLA_ALT_IFNAME = 53
IFLA_PROTO_DOWN_REASON = 55
IFLA_PARENT_DEV_NAME = 56
IFLA_PARENT_DEV_BUS_NAME = 57
IFLA_XDP_ATTACHED = 2
IFLA_INFO_KIND = 1
IFLA_INFO_DATA = 2
IFLA_INFO_SLAVE_KIND = 4
IFLA_INFO_SLAVE_DATA = 5
RTEXT_FILTER_VF = 1 << 0
IFLA_CAN_BITTIMING = 1
IFLA_CAN_BITTIMING_CONST = 2
IFLA_CAN_STATE = 4
IFLA_CAN_CTRLMODE = 5
IFLA_CAN_RESTART_MS = 6
IFLA_CAN_DATA_BITTIMING_CONST = 10
IFLA_CAN_BITRATE_CONST = 13
IFLA_CAN_TDC = 16
IFLA_CAN_CTRLMODE_EXT = 17
CAN_CTRLMODE_LISTENONLY = 0x02
CAN_CTRLMODE_ONE_SHOT = 0x08
CAN_CTRLMODE_FD = 0x20
CAN_BITTIMING_SIZE = 32  # struct can_bittiming: eight __u32
CAN_BITTIMING_CONST_SIZE = 48  # struct can_bittiming_const: char name[16] + eight __u32
CAN_CTRLMODE_SIZE = 8  # struct can_ctrlmode: __u32 mask, __u32 flags
NLMSGERR_SIZE = 20  # struct nlmsgerr: int error + the echoed nlmsghdr
# Indexed by enum can_state; iproute2's can_state_names.
CAN_STATE_NAMES = (
    "ERROR-ACTIVE",
    "ERROR-WARNING",
    "ERROR-PASSIVE",
    "BUS-OFF",
    "STOPPED",
    "SLEEPING",
)
# Linux include/linux/socket.h; socket.MSG_TRUNC is 0x10 on macOS.
MSG_TRUNC = 0x20

# Names the wrapper sends over netlink. ``can`` plus digits is never an ``ip``
# keyword or keyword prefix (``ip`` matches keywords such as ``help`` by
# prefix), never an ``if<N>`` index name, and fits IFNAMSIZ. Every other name
# goes to ``ip``.
NETLINK_CHANNEL = re.compile(r"can[0-9]{1,12}")

# The kernel queues the RTM_NEWLINK reply before the request's sendto returns
# (rtnetlink handles a request synchronously in the sender's context), so the
# receive should never wait. The bound, which starts after sendto returns,
# only stops an unexpected socket state from stalling the caller; the wrapper
# then runs ``ip``. A sendto blocked on the kernel's rtnl lock is not bounded,
# exactly as the ``ip`` process is not.
DEFAULT_TIMEOUT_SECONDS = 0.5
# A CAN link's reply, statistics included, is about 1 KiB (980 to 1020 bytes
# on the Pi); MSG_TRUNC still rejects anything larger rather than parsing
# part of it.
RECEIVE_BUFFER_BYTES = 32 * 1024

_SEQUENCE = itertools.count(1)


class LinkStateReadError(OSError):
    """The kernel's link reply could not be obtained or classified.

    Deliberately not a ``TimeoutError``: receive loops that treat a socket
    timeout as "no frame yet" must not swallow a failed link-state check.
    """


@dataclass(frozen=True)
class NetlinkLinkRead:
    """One pure netlink read and whether the wrapper would answer from it.

    ``fallback_reason`` is None when the read is inside the domain; otherwise
    it is a fixed label (no interface data) naming why ``ip`` would answer.
    """

    state: InterfaceState
    fallback_reason: str | None


def interface_state_netlink_or_ip(
    channel,
    *,
    ip_reader=None,
    timeout=DEFAULT_TIMEOUT_SECONDS,
    socket_factory=None,
    clock=time.monotonic,
    print_config=None,
):
    """Return ``channel``'s state from netlink inside the domain, else from ``ip``.

    ``ip_reader`` defaults to ``canbus.interface_state``, looked up per call;
    it runs on the calling thread and its result or exception passes through
    unchanged. ``socket_factory``, ``clock`` and ``print_config`` are the
    netlink read's seams (see :func:`read_netlink_link`).
    """
    if _channel_in_domain(channel):
        try:
            read = read_netlink_link(
                channel,
                timeout=timeout,
                socket_factory=socket_factory,
                clock=clock,
                print_config=print_config,
            )
        except Exception:
            # Any netlink fault, expected or not, is answered by ``ip`` so the
            # caller sees today's outcome rather than a new failure.
            read = None
        if read is not None and read.fallback_reason is None:
            return read.state
    return (ip_reader or canbus.interface_state)(channel)


def netlink_interface_state(
    channel,
    *,
    timeout=DEFAULT_TIMEOUT_SECONDS,
    socket_factory=None,
    clock=time.monotonic,
):
    """Return ``channel``'s fail-closed :class:`InterfaceState` from one RTM_GETLINK."""
    return _read_link(channel, timeout, socket_factory, clock).state


def read_netlink_link(
    channel,
    *,
    timeout=DEFAULT_TIMEOUT_SECONDS,
    socket_factory=None,
    clock=time.monotonic,
    print_config=None,
):
    """Return a :class:`NetlinkLinkRead` from one RTM_GETLINK, without fallback.

    ``socket_factory`` returns an unbound route socket (the seam the tests use
    off Linux); ``clock`` drives the receive deadline. ``print_config`` (an
    object with ``problem()``, default this host's
    :data:`~lib.iproute2_link_print_config.HOST_LINK_PRINT_CONFIG`) is asked,
    for an in-domain reply, whether the host's ``ip`` would print the text the
    mapping assumes.
    """
    read = _read_link(channel, timeout, socket_factory, clock)
    if read.fallback_reason is None:
        config = HOST_LINK_PRINT_CONFIG if print_config is None else print_config
        reason = config.problem()
        if reason is not None:
            return NetlinkLinkRead(read.state, reason)
    return read


def _read_link(channel, timeout, socket_factory, clock):
    name = _channel_bytes(channel)
    name_problem = None if _channel_in_domain(channel) else "name outside can<digits>"
    if not name or len(name) >= IFNAMSIZ:
        # The kernel rejects such names (IFLA_IFNAME is at most IFNAMSIZ-1),
        # and the ``ip`` path reports them as absent.
        return NetlinkLinkRead(_absent(channel), name_problem)
    sequence = next(_SEQUENCE) & 0xFFFFFFFF
    try:
        sock = (socket_factory or _open_route_socket)()
    except OSError as exc:
        raise _wrapped(exc, "cannot open an rtnetlink socket") from exc
    try:
        try:
            sock.bind((0, 0))
            port_id = sock.getsockname()[0]
            sock.sendto(_getlink_request(name, sequence), (0, 0))
        except OSError as exc:
            raise _wrapped(exc, "cannot send RTM_GETLINK") from exc
        # The bound covers the wait for the reply only, so a slow send cannot
        # discard a reply the kernel has already queued.
        reply = _receive_reply(sock, sequence, port_id, clock() + timeout, clock)
    finally:
        sock.close()
    if reply is None:
        return NetlinkLinkRead(_absent(channel), name_problem or "kernel answered ENODEV")
    state, problem = _link_state(channel, reply)
    return NetlinkLinkRead(state, name_problem or problem)


def _channel_in_domain(channel):
    return isinstance(channel, str) and NETLINK_CHANNEL.fullmatch(channel) is not None


def _channel_bytes(channel):
    # Same argument errors subprocess.run gives the ``ip`` path for these.
    if not isinstance(channel, str):
        raise TypeError(f"interface name must be str, not {type(channel).__name__}")
    name = os.fsencode(channel)
    if b"\0" in name:
        raise ValueError("embedded null byte")
    return name


def _absent(channel):
    return InterfaceState(channel, False, False, None, False, None, None, None, None)


def _wrapped(exc, what):
    code = exc.errno if isinstance(exc, OSError) and exc.errno else errno.EIO
    return LinkStateReadError(code, f"{what}: {type(exc).__name__}: {exc}")


def _open_route_socket():
    family = getattr(socket, "AF_NETLINK", None)
    if family is None:
        raise LinkStateReadError(errno.EAFNOSUPPORT, "AF_NETLINK is unavailable here")
    return socket.socket(family, socket.SOCK_RAW, NETLINK_ROUTE)


def _align(length):
    return (length + 3) & ~3


def _attribute(kind, payload):
    length = RTA_HDR.size + len(payload)
    return RTA_HDR.pack(length, kind) + payload + b"\0" * (_align(length) - length)


def _getlink_request(name, sequence):
    # The request whose reply ``ip -details link show <name>`` prints, as
    # iproute2 6.1's iplink_get sends it (seen in strace on the Pi): family
    # AF_PACKET (ipaddr_list_link's preferred_family), no index, the
    # NUL-terminated IFLA_IFNAME, then IFLA_EXT_MASK RTEXT_FILTER_VF. The
    # kernel has no AF_PACKET RTM_GETLINK handler and answers it with the
    # AF_UNSPEC one, rtnl_getlink.
    body = IFINFOMSG.pack(AF_PACKET, 0, 0, 0, 0)
    body += _attribute(IFLA_IFNAME, name + b"\0")
    body += _attribute(IFLA_EXT_MASK, struct.pack("=I", RTEXT_FILTER_VF))
    return NLMSG_HDR.pack(NLMSG_HDR.size + len(body), RTM_GETLINK, NLM_F_REQUEST, sequence, 0) + body


def _malformed(detail):
    return LinkStateReadError(errno.EBADMSG, f"malformed rtnetlink reply: {detail}")


def _messages(data):
    """List (type, flags, seq, pid, payload) per message, validating the whole datagram first."""
    messages = []
    offset = 0
    while len(data) - offset >= NLMSG_HDR.size:
        length, kind, flags, seq, pid = NLMSG_HDR.unpack_from(data, offset)
        if length < NLMSG_HDR.size or offset + length > len(data):
            raise _malformed(f"message length {length} at offset {offset}")
        messages.append((kind, flags, seq, pid, data[offset + NLMSG_HDR.size : offset + length]))
        offset = min(offset + _align(length), len(data))
    if offset != len(data):
        raise _malformed(f"{len(data) - offset} trailing bytes")
    return messages


def _receive_reply(sock, sequence, port_id, deadline, clock):
    """Return the RTM_NEWLINK payload for ``sequence``, or None for ENODEV.

    Linux answers a single-link RTM_GETLINK (``rtnl_getlink``) with exactly one
    non-multipart RTM_NEWLINK, or one NLMSG_ERROR, in a datagram of its own on
    this fresh socket. Any other kernel datagram is refused.
    """
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise LinkStateReadError(errno.ETIMEDOUT, "no RTM_GETLINK reply in time")
        try:
            sock.settimeout(remaining)
            data, _ancillary, flags, address = sock.recvmsg(RECEIVE_BUFFER_BYTES)
        except socket.timeout as exc:
            raise LinkStateReadError(errno.ETIMEDOUT, "no RTM_GETLINK reply in time") from exc
        except OSError as exc:
            raise _wrapped(exc, "cannot receive the RTM_GETLINK reply") from exc
        if flags & MSG_TRUNC:
            raise LinkStateReadError(errno.EMSGSIZE, "truncated rtnetlink reply")
        if not address or address[0] != 0:
            continue  # not from the kernel; iproute2's rtnl_talk skips these too
        messages = _messages(data)
        if len(messages) != 1:
            raise _malformed(f"{len(messages)} messages where exactly one was expected")
        kind, msg_flags, seq, pid, payload = messages[0]
        if seq != sequence or pid != port_id:
            raise _malformed("reply for another request")
        if kind == NLMSG_ERROR:
            return _kernel_error(payload)
        if kind != RTM_NEWLINK:
            raise _malformed(f"unexpected message type {kind}")
        if msg_flags & NLM_F_MULTI:
            raise _malformed("multipart reply to a single-link request")
        return payload


def _kernel_error(payload):
    if len(payload) < NLMSGERR_SIZE:
        raise _malformed("short NLMSG_ERROR")
    (code,) = struct.unpack_from("=i", payload)
    if code == -errno.ENODEV:
        return None
    if -MAX_ERRNO <= code < 0:
        raise LinkStateReadError(-code, f"kernel refused RTM_GETLINK: {os.strerror(-code)}")
    raise _malformed(f"NLMSG_ERROR {code} where a link was expected")


def _attribute_items(data):
    """List (type, payload) per attribute, in order, with the nested flag masked."""
    items = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < RTA_HDR.size:
            raise _malformed(f"{len(data) - offset} stray attribute bytes")
        length, kind = RTA_HDR.unpack_from(data, offset)
        if length < RTA_HDR.size or offset + length > len(data):
            raise _malformed(f"attribute length {length} at offset {offset}")
        items.append((kind & ~NLA_F_NESTED, data[offset + RTA_HDR.size : offset + length]))
        offset += _align(length)
    return items


def _first_of_each(items):
    """Map type to payload; the first of a repeated type wins, as in iproute2."""
    found = {}
    for kind, payload in items:
        found.setdefault(kind, payload)
    return found


def _attributes(data):
    return _first_of_each(_attribute_items(data))


def _u32(payload, what, size=4):
    if len(payload) < size:
        raise _malformed(f"{what} has {len(payload)} bytes, needs {size}")
    return struct.unpack_from("=I", payload)[0]


@dataclass(frozen=True)
class _LinkReply:
    """The parsed parts of one RTM_NEWLINK that the mapping and domain read."""

    ifi_type: int
    ifi_flags: int
    top: list
    info: list
    data: list


def _parse_reply(channel, payload):
    if len(payload) < IFINFOMSG.size:
        raise _malformed("short ifinfomsg")
    _family, ifi_type, index, ifi_flags, _change = IFINFOMSG.unpack_from(payload)
    top = _attribute_items(payload[IFINFOMSG.size :])
    name = _first_of_each(top).get(IFLA_IFNAME, b"").split(b"\0", 1)[0]
    if index <= 0 or name != os.fsencode(channel):
        raise LinkStateReadError(
            errno.EBADMSG, f"rtnetlink answered for {name!r} (index {index}), not {channel!r}"
        )
    linkinfo = _first_of_each(top).get(IFLA_LINKINFO)
    info = [] if linkinfo is None else _attribute_items(linkinfo)
    kind = _first_of_each(info).get(IFLA_INFO_KIND, b"").split(b"\0", 1)[0]
    info_data = _first_of_each(info).get(IFLA_INFO_DATA)
    data = _attribute_items(info_data) if kind == b"can" and info_data is not None else []
    _walk_nests(top, _PRINTED_TOP_NESTS)
    _walk_nests(data, _PRINTED_CAN_NESTS)
    return _LinkReply(ifi_type, ifi_flags, top, info, data)


# The nests iproute2 6.1 and 6.15 parse when printing an in-domain link, each
# walked for framing before the reply is admitted, so a malformed child is a
# fault that goes to ``ip`` even where the printer's RTA_OK loop would stop at
# it quietly. _parse_reply walks IFLA_LINKINFO and the CAN IFLA_INFO_DATA
# itself; IFLA_PROP_LIST, IFLA_VFINFO_LIST and IFLA_PROTO_DOWN_REASON are
# refused on presence. A spec maps an attribute type (or _EVERY, any type) to
# the spec of its children; _LEAVES means the children are not nests.
_EVERY = object()
_LEAVES = {}
_PRINTED_TOP_NESTS = {
    IFLA_XDP: _LEAVES,  # xdp_dump: parse_rtattr_nested
    # print_af_spec: parse_rtattr_one_nested(AF_INET6) walks the families,
    # then parse_rtattr_nested reads AF_INET6's children. Every family's
    # children are walked, not only AF_INET6's.
    IFLA_AF_SPEC: {_EVERY: _LEAVES},
}
_PRINTED_CAN_NESTS = {
    IFLA_CAN_TDC: _LEAVES,  # can_print_tdc_opt, can_print_tdc_const_opt
    IFLA_CAN_CTRLMODE_EXT: _LEAVES,  # can_print_ctrlmode_ext
}


def _walk_nests(items, spec):
    """Check the framing of every nest ``spec`` names, recursively; raise on a malformed child."""
    for kind, payload in items:
        children = spec.get(kind, spec.get(_EVERY))
        if children is not None:
            _walk_nests(_attribute_items(payload), children)


def _link_state(channel, payload):
    """Return (InterfaceState, fallback reason or None) for one RTM_NEWLINK payload."""
    reply = _parse_reply(channel, payload)
    attrs = _first_of_each(reply.top)
    mtu = _u32(attrs[IFLA_MTU], "IFLA_MTU") if IFLA_MTU in attrs else None
    can = _can_fields(_first_of_each(reply.data))
    ctrlmode = can["ctrlmode"]
    fd_enabled = (
        True
        if mtu == CAN_FD_MTU or ctrlmode & CAN_CTRLMODE_FD
        else False if mtu == CLASSICAL_CAN_MTU else None
    )
    one_shot = (
        True
        if ctrlmode & CAN_CTRLMODE_ONE_SHOT
        else False if can["state"] is not None else None
    )
    state = InterfaceState(
        channel=channel,
        present=True,
        up=bool(reply.ifi_flags & IFF_UP),
        bitrate=can["bitrate"],
        listen_only=bool(ctrlmode & CAN_CTRLMODE_LISTENONLY),
        controller_state=can["state"],
        restart_ms=can["restart_ms"],
        fd_enabled=fd_enabled,
        one_shot=one_shot,
    )
    return state, _domain_problem(channel, reply)


def _can_fields(data):
    fields = {"ctrlmode": 0, "state": None, "bitrate": None, "restart_ms": None}
    if IFLA_CAN_CTRLMODE in data:
        # struct can_ctrlmode is {mask, flags}; ip prints the flags word.
        payload = data[IFLA_CAN_CTRLMODE]
        _u32(payload, "IFLA_CAN_CTRLMODE", CAN_CTRLMODE_SIZE)
        fields["ctrlmode"] = struct.unpack_from("=I", payload, 4)[0]
    if IFLA_CAN_STATE in data:
        state = _u32(data[IFLA_CAN_STATE], "IFLA_CAN_STATE")
        fields["state"] = CAN_STATE_NAMES[state] if state < len(CAN_STATE_NAMES) else "UNKNOWN"
    if IFLA_CAN_RESTART_MS in data:
        fields["restart_ms"] = _u32(data[IFLA_CAN_RESTART_MS], "IFLA_CAN_RESTART_MS")
    timing = data.get(IFLA_CAN_BITTIMING)
    timing_rate = None if timing is None else _u32(timing, "IFLA_CAN_BITTIMING", CAN_BITTIMING_SIZE)
    if IFLA_CAN_BITRATE_CONST in data:
        fields["bitrate"] = 0 if timing_rate is None else timing_rate
    else:
        fields["bitrate"] = timing_rate
    return fields


# Top-level attributes whose presence alone sends the call to ``ip``, with the
# iproute2 print (ip/ipaddress.c print_linkinfo, lib/utils.c
# print_name_and_link) that would add text the mapping does not model.
_REFUSED_TOP = {
    IFLA_LINK: "link to another device",  # "<name>@<link>" and M-DOWN on line 1
    IFLA_MASTER: "has a master device",  # "master <name>" on line 1
    IFLA_LINK_NETNSID: "link in another namespace",  # "link-netns <name>"
    IFLA_NEW_NETNSID: "namespace move",  # "new-netns <name>"
    IFLA_NEW_IFINDEX: "index move",
    IFLA_EVENT: "link event",  # "event <name>" on line 1
    IFLA_PROTO_DOWN_REASON: "protodown reason",  # "protodown_reason <names from config>"
    IFLA_PHYS_PORT_NAME: "port name",  # "portname <driver text>"
    IFLA_VFINFO_LIST: "virtual functions",  # "vf ..." lines
    IFLA_PROP_LIST: "alternative names",  # "altname <name>" lines
    IFLA_ALT_IFNAME: "alternative names",
}
# Root qdisc ids Linux 6.12 registers (``Qdisc_ops.id`` in net/sched/sch_*.c).
# ``ingress`` and ``clsact`` are never a root qdisc, and ``teql`` names its
# qdisc after its device, so those are left out.
QDISC_NAMES = frozenset({
    b"bfifo", b"blackhole", b"cake", b"cbs", b"choke", b"codel", b"drr", b"etf",
    b"ets", b"fq", b"fq_codel", b"fq_pie", b"gred", b"hfsc", b"hhf", b"htb", b"mq",
    b"mqprio", b"multiq", b"netem", b"noop", b"noqueue", b"pfifo", b"pfifo_fast",
    b"pfifo_head_drop", b"pie", b"plug", b"prio", b"qfq", b"red", b"sfb", b"sfq",
    b"skbprio", b"taprio", b"tbf",
})
# Bus types (``struct bus_type`` names) a CAN controller's parent device sits on.
PARENT_BUS_NAMES = frozenset({b"amba", b"i2c", b"pci", b"platform", b"sdio", b"spi", b"usb", b"virtio"})
# Kernel and driver names ``ip`` prints verbatim, each with the check that
# keeps the ``canbus`` parser's reading of the text unchanged. A closed kernel
# vocabulary is an allowlist (each member also passes parser_inert_token,
# which tests/test_netlink_link_tokens.py checks); an open one must pass
# parser_inert_token. The plan's domain section has the per-name table.
_TOKEN_TOP = {
    IFLA_QDISC: ("qdisc name", QDISC_NAMES.__contains__),  # "qdisc <id> state ..." on line 1
    IFLA_PARENT_DEV_BUS_NAME: ("parent bus name", PARENT_BUS_NAMES.__contains__),  # "parentbus <name>"
    IFLA_PARENT_DEV_NAME: ("parent device name", parser_inert_token),  # "parentdev <name>"
}
# Driver names inside the CAN data: can_print_opt prints "\n\t  <name>: tseg1 ...".
_TOKEN_CAN = {
    IFLA_CAN_BITTIMING_CONST: "bit-timing constant name",
    IFLA_CAN_DATA_BITTIMING_CONST: "data bit-timing constant name",
}
# CAN attributes the mapping reads, with the exact size the kernel sends.
_REQUIRED_CAN = {
    IFLA_CAN_CTRLMODE: CAN_CTRLMODE_SIZE,
    IFLA_CAN_STATE: 4,
    IFLA_CAN_RESTART_MS: 4,
}


def _domain_problem(channel, reply):
    """Return why ``ip`` must answer for this reply, or None when netlink may."""
    for items in (reply.top, reply.info, reply.data):
        kinds = [kind for kind, _payload in items]
        if len(kinds) != len(set(kinds)):
            return "repeated attribute"
    top = _first_of_each(reply.top)
    return (
        _top_problem(channel, reply.ifi_type, top)
        or _info_problem(_first_of_each(reply.info))
        or _can_problem(_first_of_each(reply.data))
    )


def _top_problem(channel, ifi_type, top):
    if ifi_type != ARPHRD_CAN:
        return "not a CAN device type"
    if top.get(IFLA_IFNAME) != os.fsencode(channel) + b"\0":
        return "interface name attribute"
    if len(top.get(IFLA_MTU, b"")) != 4:
        return "MTU attribute"
    for kind, label in _REFUSED_TOP.items():
        if kind in top:
            return label
    if top.get(IFLA_IFALIAS, b"").strip(b"\0"):
        return "interface alias set"  # "alias <text>"
    for kind, (label, admitted) in _TOKEN_TOP.items():
        if kind in top:
            text = _string_payload(top[kind])
            if text is None or not admitted(text):
                return label
    if top.get(IFLA_GROUP, bytes(4)) != bytes(4):
        # Group names come from the host's iproute2 group file; only group 0's
        # name is validated (lib.iproute2_link_print_config).
        return "link group"
    if top.get(IFLA_PROTO_DOWN, b"\0") != b"\0":
        return "protodown"  # "protodown on"
    xdp = _attributes(top[IFLA_XDP]) if IFLA_XDP in top else {}
    if xdp.get(IFLA_XDP_ATTACHED, b"\0") != b"\0":
        return "XDP program attached"  # "xdp" and "prog/xdp id ... name ..."
    return None


def _info_problem(info):
    if info.get(IFLA_INFO_KIND) != b"can\0" or IFLA_INFO_DATA not in info:
        return "not a configured can link"
    if IFLA_INFO_SLAVE_KIND in info or IFLA_INFO_SLAVE_DATA in info:
        return "enslaved link"  # "<kind>_slave ..."
    return None


def _can_problem(data):
    for kind, size in _REQUIRED_CAN.items():
        if len(data.get(kind, b"")) != size:
            return "CAN attribute missing or malformed"
    if IFLA_CAN_BITTIMING in data and len(data[IFLA_CAN_BITTIMING]) != CAN_BITTIMING_SIZE:
        return "CAN attribute missing or malformed"
    rates = data.get(IFLA_CAN_BITRATE_CONST)
    if rates is not None and (not rates or len(rates) % 4):
        return "CAN attribute missing or malformed"
    for kind, label in _TOKEN_CAN.items():
        # char name[16] leads the struct; ip prints it with %s, so it must end
        # within those 16 bytes. Bytes after its NUL are never printed.
        if kind in data:
            text, nul, _rest = data[kind][:16].partition(b"\0")
            if (
                len(data[kind]) != CAN_BITTIMING_CONST_SIZE
                or not nul
                or not parser_inert_token(text)
            ):
                return label
    return None


def _string_payload(payload):
    """The text of a NUL-terminated string attribute (NUL padding allowed), else None."""
    text, nul, rest = payload.partition(b"\0")
    return text if nul and not rest.strip(b"\0") else None


__all__ = (
    "DEFAULT_TIMEOUT_SECONDS",
    "LinkStateReadError",
    "NETLINK_CHANNEL",
    "NetlinkLinkRead",
    "PARENT_BUS_NAMES",
    "QDISC_NAMES",
    "interface_state_netlink_or_ip",
    "netlink_interface_state",
    "read_netlink_link",
)
