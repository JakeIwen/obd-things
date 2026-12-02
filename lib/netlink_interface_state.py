"""Read one SocketCAN link's :class:`~lib.canbus.InterfaceState` over rtnetlink.

``netlink_interface_state(channel)`` sends one ``RTM_GETLINK`` request for the
interface name and returns the value ``lib.canbus.interface_state`` derives from
``ip -details link show <channel>``, without starting a process. It is read-only:
the route socket it opens can only ask the kernel for link attributes, and it
opens no CAN socket.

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

Failures keep today's fail-closed outcomes. A kernel ``ENODEV`` answer is the
``ip`` path's nonzero exit, ``present=False``. Every reply this module cannot
classify (another kernel error, a truncated, malformed or unexpected message, a
reply for another interface, a socket error or the receive deadline) raises
:class:`LinkStateReadError`, an ``OSError``, which is what the ``ip`` path raises
when it cannot run ``ip``; no caller sees a new exception type.
"""

import errno
import itertools
import os
import socket
import struct
import time

from lib.canbus import CAN_FD_MTU, CLASSICAL_CAN_MTU, InterfaceState

# Linux values from include/uapi/linux/{netlink,rtnetlink,if_link,if}.h and
# include/uapi/linux/can/netlink.h. The socket module lacks most of them, and
# macOS (where the tests run) has no AF_NETLINK at all.
AF_NETLINK = 16
AF_UNSPEC = 0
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
IFLA_IFNAME = 3
IFLA_MTU = 4
IFLA_LINKINFO = 18
IFLA_EXT_MASK = 29
IFLA_INFO_KIND = 1
IFLA_INFO_DATA = 2
RTEXT_FILTER_VF = 1 << 0
RTEXT_FILTER_SKIP_STATS = 1 << 3
IFLA_CAN_BITTIMING = 1
IFLA_CAN_STATE = 4
IFLA_CAN_CTRLMODE = 5
IFLA_CAN_RESTART_MS = 6
IFLA_CAN_BITRATE_CONST = 13
CAN_CTRLMODE_LISTENONLY = 0x02
CAN_CTRLMODE_ONE_SHOT = 0x08
CAN_CTRLMODE_FD = 0x20
CAN_BITTIMING_SIZE = 32  # struct can_bittiming: eight __u32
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

# The kernel queues the RTM_NEWLINK reply before the request's sendto returns
# (rtnetlink handles a request synchronously in the sender's context), so the
# receive should never wait. The bound only stops an unexpected socket state
# from stalling the broker's 1 s collector cycle or a display receiver's 1 s
# route check; it is well under both. A sendto blocked on the kernel's rtnl
# lock is not bounded, exactly as the ``ip`` process it replaces was not.
DEFAULT_TIMEOUT_SECONDS = 0.5
# A CAN link's reply with statistics skipped is about 1 KiB; MSG_TRUNC still
# rejects anything larger rather than parsing part of it.
RECEIVE_BUFFER_BYTES = 32 * 1024

_SEQUENCE = itertools.count(1)


class LinkStateReadError(OSError):
    """The kernel's link reply could not be obtained or classified.

    Deliberately not a ``TimeoutError``: receive loops that treat a socket
    timeout as "no frame yet" must not swallow a failed link-state check.
    """


def netlink_interface_state(
    channel,
    *,
    timeout=DEFAULT_TIMEOUT_SECONDS,
    socket_factory=None,
    clock=time.monotonic,
):
    """Return ``channel``'s fail-closed :class:`InterfaceState` from one RTM_GETLINK.

    ``socket_factory`` returns an unbound route socket (the seam the tests use
    off Linux); ``clock`` drives the receive deadline.
    """
    name = _channel_bytes(channel)
    if not name or len(name) >= IFNAMSIZ:
        # The kernel rejects such names (IFLA_IFNAME is at most IFNAMSIZ-1),
        # and the ``ip`` path reports them as absent.
        return _absent(channel)
    sequence = next(_SEQUENCE) & 0xFFFFFFFF
    deadline = clock() + timeout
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
        reply = _receive_reply(sock, sequence, port_id, deadline, clock)
    finally:
        sock.close()
    if reply is None:
        return _absent(channel)
    return _link_state(channel, reply)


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
    # The same request iproute2's ll_link_get sends for a name: no index, the
    # VF/skip-stats filter, and the NUL-terminated IFLA_IFNAME.
    body = IFINFOMSG.pack(AF_UNSPEC, 0, 0, 0, 0)
    body += _attribute(
        IFLA_EXT_MASK, struct.pack("=I", RTEXT_FILTER_VF | RTEXT_FILTER_SKIP_STATS)
    )
    body += _attribute(IFLA_IFNAME, name + b"\0")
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
    """Return the RTM_NEWLINK payload for ``sequence``, or None for ENODEV."""
    link = None
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise LinkStateReadError(errno.ETIMEDOUT, "no complete RTM_GETLINK reply in time")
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
        for kind, msg_flags, seq, pid, payload in _messages(data):
            if seq != sequence or pid != port_id:
                continue  # another request's message
            if kind == NLMSG_ERROR:
                return _kernel_error(payload)
            if kind == NLMSG_DONE and link is not None:
                return link
            if kind != RTM_NEWLINK:
                raise _malformed(f"unexpected message type {kind}")
            if link is not None:
                raise _malformed("more than one link in a single-link reply")
            link = payload
            if not msg_flags & NLM_F_MULTI:
                return link


def _kernel_error(payload):
    if len(payload) < NLMSGERR_SIZE:
        raise _malformed("short NLMSG_ERROR")
    (code,) = struct.unpack_from("=i", payload)
    if code == -errno.ENODEV:
        return None
    if code < 0:
        raise LinkStateReadError(-code, f"kernel refused RTM_GETLINK: {os.strerror(-code)}")
    raise _malformed(f"NLMSG_ERROR {code} where a link was expected")


def _attributes(data):
    """Map attribute type to payload; the first of a repeated type wins, as in iproute2."""
    found = {}
    offset = 0
    while offset < len(data):
        if len(data) - offset < RTA_HDR.size:
            raise _malformed(f"{len(data) - offset} stray attribute bytes")
        length, kind = RTA_HDR.unpack_from(data, offset)
        if length < RTA_HDR.size or offset + length > len(data):
            raise _malformed(f"attribute length {length} at offset {offset}")
        found.setdefault(kind & ~NLA_F_NESTED, data[offset + RTA_HDR.size : offset + length])
        offset += _align(length)
    return found


def _u32(payload, what, size=4):
    if len(payload) < size:
        raise _malformed(f"{what} has {len(payload)} bytes, needs {size}")
    return struct.unpack_from("=I", payload)[0]


def _link_state(channel, payload):
    if len(payload) < IFINFOMSG.size:
        raise _malformed("short ifinfomsg")
    _family, _type, index, ifi_flags, _change = IFINFOMSG.unpack_from(payload)
    attrs = _attributes(payload[IFINFOMSG.size :])
    name = attrs.get(IFLA_IFNAME, b"").split(b"\0", 1)[0]
    if index <= 0 or name != os.fsencode(channel):
        raise LinkStateReadError(
            errno.EBADMSG, f"rtnetlink answered for {name!r} (index {index}), not {channel!r}"
        )
    mtu = _u32(attrs[IFLA_MTU], "IFLA_MTU") if IFLA_MTU in attrs else None
    can = _can_fields(attrs.get(IFLA_LINKINFO))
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
    return InterfaceState(
        channel=channel,
        present=True,
        up=bool(ifi_flags & IFF_UP),
        bitrate=can["bitrate"],
        listen_only=bool(ctrlmode & CAN_CTRLMODE_LISTENONLY),
        controller_state=can["state"],
        restart_ms=can["restart_ms"],
        fd_enabled=fd_enabled,
        one_shot=one_shot,
    )


def _can_fields(linkinfo):
    fields = {"ctrlmode": 0, "state": None, "bitrate": None, "restart_ms": None}
    if linkinfo is None:
        return fields
    info = _attributes(linkinfo)
    kind = info.get(IFLA_INFO_KIND, b"").split(b"\0", 1)[0]
    if kind != b"can" or IFLA_INFO_DATA not in info:
        return fields
    data = _attributes(info[IFLA_INFO_DATA])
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


__all__ = (
    "DEFAULT_TIMEOUT_SECONDS",
    "LinkStateReadError",
    "netlink_interface_state",
)
