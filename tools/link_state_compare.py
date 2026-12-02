"""Compare the ``ip -details`` and rtnetlink link-state readers on live interfaces.

Read-only: for each interface it runs ``lib.canbus.interface_state`` (one
``ip -details link show``) and the pure netlink read
``lib.netlink_interface_state.read_netlink_link`` (one RTM_GETLINK on a route
socket, no fallback), prints the compared fields, and ends with ``MATCH`` or
``MISMATCH``. It also counts, per sample, whether the broker's reader
``interface_state_netlink_or_ip`` would have answered from netlink or fallen
through to ``ip`` (and the fixed reason label). It opens no CAN socket,
changes no link and sends nothing on any bus. Output holds only interface
names, the compared fields and those labels.

    python3 -m tools.link_state_compare [NAME ...] [--repeat N] [--interval S]

Exit status: 0 when every sample matched, 1 on any mismatch or reader error,
2 for bad arguments.
"""

import argparse
import math
import re
import sys
import time
from dataclasses import fields

from lib import canbus
from lib.netlink_interface_state import read_netlink_link

DEFAULT_INTERFACES = ("can0", "can1", "can2", "can3")
COMPARED_FIELDS = tuple(item.name for item in fields(canbus.InterfaceState))
_INTERFACE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,15}")


def _interface_name(value):
    if not _INTERFACE_NAME.fullmatch(value):
        raise argparse.ArgumentTypeError(f"not an interface name: {value!r}")
    return value


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("interfaces", nargs="*", type=_interface_name, default=list(DEFAULT_INTERFACES))
    parser.add_argument("--repeat", type=int, default=1, help="samples per interface (default 1)")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between samples (default 1)")
    return parser


def _read(reader, name):
    """Return (state, None) or (None, error label); the label omits the message."""
    try:
        return reader(name), None
    except Exception as exc:
        errno_text = f" errno {exc.errno}" if isinstance(exc, OSError) and exc.errno else ""
        return None, f"error {type(exc).__name__}{errno_text}"


def compare_once(names, *, ip_reader, netlink_reader, out):
    """Print one sample per interface; return (disagreed or failed, wrapper answers from netlink)."""
    failures = 0
    from_netlink = 0
    for name in names:
        ip_state, ip_error = _read(ip_reader, name)
        nl_read, nl_error = _read(netlink_reader, name)
        nl_state = None if nl_read is None else nl_read.state
        same = ip_error is None and nl_error is None and ip_state == nl_state
        failures += not same
        print(f"{name}: {'same' if same else 'DIFFERENT'}", file=out)
        source = "ip (netlink error)" if nl_read is None else (
            "netlink" if nl_read.fallback_reason is None else f"ip ({nl_read.fallback_reason})"
        )
        from_netlink += source == "netlink"
        print(f"  broker reader would answer from: {source}", file=out)
        for label, error in (("ip -details", ip_error), ("netlink", nl_error)):
            if error is not None:
                print(f"  {label}: {error}", file=out)
        if ip_error is not None or nl_error is not None:
            continue
        print(f"  {'field':<17} {'ip -details':<16} {'netlink':<16}", file=out)
        for field_name in COMPARED_FIELDS:
            left = repr(getattr(ip_state, field_name))
            right = repr(getattr(nl_state, field_name))
            mark = "" if left == right else "  <-- differs"
            print(f"  {field_name:<17} {left:<16} {right:<16}{mark}", file=out)
    return failures, from_netlink


def main(argv=None, *, ip_reader=canbus.interface_state, netlink_reader=read_netlink_link,
         out=sys.stdout, sleep=time.sleep):
    args = build_parser().parse_args(argv)
    if args.repeat < 1 or not math.isfinite(args.interval) or args.interval < 0:
        print("--repeat must be at least 1 and --interval finite and not negative", file=sys.stderr)
        return 2
    failures = 0
    from_netlink = 0
    for sample in range(1, args.repeat + 1):
        if sample > 1:
            sleep(args.interval)
        print(f"sample {sample}/{args.repeat}", file=out)
        failed, answered = compare_once(
            args.interfaces, ip_reader=ip_reader, netlink_reader=netlink_reader, out=out
        )
        failures += failed
        from_netlink += answered
    total = args.repeat * len(args.interfaces)
    print(f"broker reader: {from_netlink}/{total} from netlink, {total - from_netlink} from ip", file=out)
    print(f"{'MATCH' if not failures else 'MISMATCH'} ({total - failures}/{total} samples agree)", file=out)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
