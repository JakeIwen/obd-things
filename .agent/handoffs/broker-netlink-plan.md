# Broker link reads over netlink: integration plan

tier: T3 (live telemetry broker on the Pi, wired to the vehicle's CAN buses, listen-only)
branch: `broker-netlink-links` (worktree `.claude/worktrees/broker-netlink-links`), not merged
last reviewed commit: code review `Verdict: ship` at 3c0eed2 after the rebase onto `a011e70` (Astra, 2026-12-02).
rebase: onto `origin/master` `a011e70` (2026-12-02), from `0112ec2` on `d3dc210`; every branch commit
kept its patch (`git range-diff` all `=`). Commit hashes cited in this note (review rounds,
`da0168e`, `e60408f`) are the pre-rebase ones.
The integration is built on this branch after da0168e (`broker.py` injects the wrapper into its
`PassiveInterfaceManager`). The broker has not been restarted with it; the on-Pi verification
below comes first.

## Objective and state

The telemetry broker starts `ip -details link show <channel>` many times per one-second
collector cycle and about once a second from each display receiver. Each launch is a fork and exec
on the Pi, and that CPU makes video playback stutter. This change replaces the reads that go
through the broker's `PassiveInterfaceManager` with one in-process `RTM_GETLINK` request each,
wherever that request provably gives the `ip` path's answer, and keeps the `ip` path everywhere
else.

Built and tested on this branch:

- `lib/netlink_interface_state.py`:
  - `interface_state_netlink_or_ip(channel)`: the reader the broker injects. It answers from
    netlink only inside a runtime-checked domain; otherwise it calls `canbus.interface_state(channel)`
    on the calling thread and returns or raises exactly what that does.
  - `read_netlink_link(channel)` / `netlink_interface_state(channel)`: the pure netlink read with no
    fallback, plus the fixed label naming why the wrapper would not use it. Only the comparison
    tool and tests call these.
- `lib/iproute2_link_print_config.py`: the per-call check of the host settings that change the
  text `ip` prints for an in-domain CAN link (group 0's name, a CAN link plugin); see the domain
  section.
- Tests: `tests/test_netlink_interface_state.py` (parity and protocol, with
  `tests/netlink_link_fixtures.py`, which renders one link both as kernel bytes and as `ip -details`
  text and also provides `FakeKernel`, answering both readers), `tests/test_netlink_link_fallback.py`
  (every fall-through case and the in-domain answers), `tests/test_netlink_link_consumers.py`
  (differential tests through the real manager, reconciler, availability latch and wake path),
  `tests/test_iproute2_link_print_config.py` (the host print settings), `tests/test_netlink_pi_replies.py`
  (the Pi's captured kernel replies), `tests/test_netlink_link_tokens.py` (printed names against the
  parser), `tests/test_link_state_compare.py`.
- `tools/link_state_compare.py`: the read-only live comparison for the Pi.

## The rule the design is judged by

The netlink path returns an answer only when every step succeeds inside a runtime-checked domain;
in every other case the same call returns or raises exactly what `canbus.interface_state(channel)`
returns or raises. No failure outcome and no `present=False` originates from netlink.

So, for every consumer, the value is either equal to what the `ip` path would have returned for
the same kernel state, or it is the `ip` path's own result. No consumer can see a new trigger for
reconciliation, availability latching or a wake. The rule is outcome identity, not "never
healthier": moving away from passive-ready is not conservative for every consumer (the spare must
read down, and the borrowed C-CAN display route beside an armed helper must read
`listen_only=False`), so the design does not rely on a direction at all.

Two limits of that rule, stated plainly:

- Parity is with a working reference reader. A call answered from netlink does not run `ip`, so
  it cannot reproduce a failure to fork or launch `ip` on that call (an `OSError` from a full
  process table, a missing binary, `ENOMEM`): where the `ip` path would have raised, such a call
  returns the kernel's state. Every netlink fault still falls through to `ip` and so reproduces
  whatever `ip` does then.
- The qualification is for one kernel and iproute2 pair: the Pi's kernel 6.12 (6.12.62+rpt-rpi-v8
  when last checked) with its iproute2 6.1.0; the print rules were also read against 6.15.0. A
  version change on either side needs the print paths requalified (Pi step 1) before the reader
  is trusted again. The domain is a denylist of what those versions print; an allowlist of
  attribute types is not part of the design.

Why in-domain values are equal: the netlink read sends the very request whose reply `ip` prints.
`ip -details link show can0` sends two `RTM_GETLINK` requests by name (6.1.0 and 6.15.0 source,
and `strace` on the Pi, iproute2 6.1.0). First, `ipaddr_list_flush_or_save` resolves the name
through `ll_name_to_index` → `ll_link_get` (`lib/ll_map.c`) on a socket of its own: `ifi_family`
0, `IFLA_EXT_MASK` = 9 (`RTEXT_FILTER_VF | RTEXT_FILTER_SKIP_STATS`), then `IFLA_IFNAME`; that
reply only fills the name cache. Then, because only a device was named, it calls
`iplink_get(name, ...)` (`ip/iplink.c`) on its main socket and prints that reply: `ifi_family`
`AF_PACKET` (0x11, `ipaddr_list_link`'s `preferred_family`), `IFLA_IFNAME`, then `IFLA_EXT_MASK`,
`NLM_F_REQUEST`. In 6.1.0 that mask is `RTEXT_FILTER_VF` (1); 6.15.0 differs only there, passing
`RTEXT_FILTER_VF` (while `filter.vfinfo` is set, the default) and adding
`RTEXT_FILTER_SKIP_STATS` without `-s`, so 9. The netlink read sends 6.1.0's printed request
byte for byte (Pi's version; the captured fixtures were taken with it). The kernel has no
`AF_PACKET` handler for `RTM_GETLINK`, so `rtnetlink_rcv_msg` answers with the `AF_UNSPEC` one:
`rtnl_getlink` → `rtnl_fill_ifinfo` (Linux 6.12 `net/core/rtnetlink.c`) and `can_fill_info`
(`drivers/net/can/dev/netlink.c`). The mask does change the reply: with `RTEXT_FILTER_SKIP_STATS` set, 6.12's
`inet6_fill_ifla6_attrs` (`net/ipv6/addrconf.c`) returns early whenever the device has an IPv6
record, so `IFLA_AF_SPEC` omits the IPv6 statistics, the token, the address-generation mode and
the optional RA MTU, and `rtnl_fill_ifinfo` leaves the per-VF statistics out of `IFLA_VFINFO_LIST`
(`IFLA_STATS` and `IFLA_STATS64` are sent whatever the mask). Parity on the Pi's iproute2 6.1.0
rests on the reader sending the same mask (1) as the request whose reply `ip` prints, not on
the two masks producing identical replies; under 6.15.0's mask (9) the reply would differ by those
attributes. `ip link show` without `-s` prints no statistics, and the domain neither reads nor refuses them,
so the domain is unaffected; the Pi's replies are 980 to 1020 bytes against the 32 KiB receive
bound. Differences can only come from how `ip` prints and how `canbus` parses; the module
mirrors the mapping field by field (its docstring), and the domain excludes every reply whose
printed text the mapping does not model.

## The runtime-checked domain

All of these must hold for a netlink answer; any failure, any exception (expected or not) from
the netlink path, or a kernel `ENODEV` sends the call to `ip`:

- Channel: a `str` matching `can[0-9]{1,12}` in full. Such a name is never an `ip` keyword or
  keyword prefix (`ip` matches keywords such as `help` by prefix), never `dev`, never an
  `if<N>` index name, and fits `IFNAMSIZ`. Anything else (including `dev`, which
  `lib/can_role_resolver.py` accepts as a primary name) goes to `ip` without a netlink request.
- Reply shape: the kernel datagram holds exactly one message, an `RTM_NEWLINK` without
  `NLM_F_MULTI`, with this request's sequence and port, a positive index and `IFLA_IFNAME` exactly
  the requested name plus its NUL (`rtnl_getlink` emits exactly that). Framing is checked at the
  top level and inside every nest the 6.1 and 6.15 printers parse for an in-domain link:
  `IFLA_LINKINFO` and the CAN `IFLA_INFO_DATA` (`print_linktype`), `IFLA_XDP` (`xdp_dump`),
  `IFLA_AF_SPEC` and each family's children (`print_af_spec` walks the families and parses
  `AF_INET6`'s; every family's are checked), and the CAN data's `IFLA_CAN_TDC` and
  `IFLA_CAN_CTRLMODE_EXT` (`can_print_tdc_opt`, `can_print_tdc_const_opt`,
  `can_print_ctrlmode_ext`); their children are leaves. `IFLA_PROP_LIST`, `IFLA_VFINFO_LIST`
  and `IFLA_PROTO_DOWN_REASON` are refused on presence. The printers' `RTA_OK` loops stop quietly
  at a malformed child; here it is a fault. A second message, a
  multipart reply, a message for another request, `MSG_TRUNC`, a malformed header or attribute
  (at any of those levels),
  an `NLMSG_ERROR` (any code; codes outside 1..4095 are malformed, never passed to
  `os.strerror`), the 0.5 s receive bound or a socket error are faults. Datagrams from a
  non-kernel sender are skipped, as iproute2's `rtnl_talk` does.
- Device: `ifi_type` is `ARPHRD_CAN`; `IFLA_LINKINFO` has `IFLA_INFO_KIND` exactly `can` and
  `IFLA_INFO_DATA`, and no slave kind or slave data; no attribute type repeats at the top level,
  in the link info or in the CAN data.
- Strict parsing of what the mapping reads: `IFLA_MTU` exactly 4 bytes; `IFLA_CAN_CTRLMODE` exactly 8,
  `IFLA_CAN_STATE` and `IFLA_CAN_RESTART_MS` exactly 4 and present (`can_fill_info` always sends
  them); `IFLA_CAN_BITTIMING` exactly 32 when present; `IFLA_CAN_BITRATE_CONST` a non-empty
  multiple of 4 when present.
- Free text `ip -details link show` would print (iproute2 6.1 and 6.15 `print_linkinfo`,
  `print_name_and_link`, `print_proto_down`, `print_linktype`, `xdp_dump`, `can_print_opt`,
  against the 6.12 `rtnl_fill_ifinfo`), each excluded or checked:
  - Refused when present: `IFLA_LINK` (`name@link` and an `M-DOWN` flag on line 1), `IFLA_MASTER`
    (`master <name>`), `IFLA_LINK_NETNSID` (`link-netns <name>`), `IFLA_NEW_NETNSID`,
    `IFLA_NEW_IFINDEX`, `IFLA_EVENT`, `IFLA_PROTO_DOWN_REASON` (`protodown_reason <names from the
    host's config>`), `IFLA_PHYS_PORT_NAME` (`portname <driver text>`), `IFLA_VFINFO_LIST`,
    `IFLA_PROP_LIST` and `IFLA_ALT_IFNAME` (`altname <name>`).
  - `IFLA_IFALIAS` absent or empty (`alias <text>`; the review's `can <ONE-SHOT>` case).
  - Names printed verbatim (`IFLA_QDISC`, `IFLA_PARENT_DEV_BUS_NAME`, `IFLA_PARENT_DEV_NAME`, the
    driver names in `IFLA_CAN_BITTIMING_CONST` and `IFLA_CAN_DATA_BITTIMING_CONST`, and group 0's
    name from the host): NUL-terminated (the timing structs exactly 48 bytes with the name ending
    within 16), and admitted only by the check in the table below.
  - `IFLA_GROUP` absent or 0 (the name printed for 0: host print settings below),
    `IFLA_PROTO_DOWN` absent or 0, `IFLA_XDP_ATTACHED` absent or 0.
  - Checked and harmless (numbers, hex or fixed tables): operstate, link mode, qlen, promiscuity,
    allmulti, min/max MTU, queue counts, GSO/GRO/TSO sizes, `link/can`, addresses, port and switch
    ids, `IFLA_AF_SPEC` (`addrgenmode` table), the CAN block's ctrlmode names (unknown bits print as
    hex), state names, berr-counter, restart-ms, bit timing, termination and TDC numbers.
    `ip link show` without `-s` prints no statistics or xstats; `IFLA_DEVLINK_PORT` and
    `IFLA_DPLL_PIN` are not printed.
- Printed names and the parser. A name of `[A-Za-z0-9_.:-]` (`SAFE_TOKEN`) cannot split the text
  or open or close a `<...>` group, but it can still start one of the parser's own patterns: a
  qdisc named `can` prints `qdisc can state UP`, and the parser's first `can [<...>] state NAME`
  match is then `UP`, not the CAN line's `ERROR-ACTIVE`. The parser's patterns
  (`lib/canbus.py` `parse_interface_state`, which `interface_state` hands `ip`'s text to) are: the last `<...>` on the header line (flags), the last
  `mtu N` on the header line, the first `bitrate N`, `restart-ms N`, `can <...>` and
  `can [<...>] state NAME` anywhere, and `LISTEN-ONLY` in any `<...>` group. Every printed name
  sits between fixed words, never beside another name, and the fixed word before it is never a
  pattern keyword, so a name can change a match only by starting a pattern itself. Each pattern
  starts at a word boundary with one of `can`, `state`, `bitrate`, `restart-ms`, `mtu`
  (`PARSER_KEYWORDS`, which a test derives from the parser's source); the header-line anchor
  `^N:` always matches the header line first, since it always carries the flags and `mtu`.
  `parser_inert_token` (`lib/iproute2_link_print_config.py`) therefore admits a `SAFE_TOKEN`
  holding none of those words at a word boundary. Per name:

  | Name | Printed (6.1 and 6.15) | Patterns it could pre-empt or alter | Check |
  | --- | --- | --- | --- |
  | Channel (`IFLA_IFNAME`) | header line, `N: can0: <flags>` | none (`can` then a digit) | must equal the requested `can[0-9]{1,12}` |
  | Qdisc | header line, `mtu N qdisc <id> state <OPER>` (or `mode`, `group`, `qlen` when those are absent) | `can [<...>] state NAME` (any id ending `can` at a word start), the last `mtu N`, the flags group | allowlist `QDISC_NAMES`: the 35 root qdisc ids Linux 6.12 registers (`net/sched`), a closed kernel set; the Pi prints `pfifo_fast` (up) and `noop` (down) |
  | Group 0's name | header line, `group <name> qlen N` | the flags group (last `<...>`), the last `mtu N` | `parser_inert_token`: the name is host configuration, an open set |
  | Parent bus | details line, `parentbus <name> parentdev` | first `bitrate N`, `restart-ms N`, `can <...>`, `can ... state`, when the real one is absent or later | allowlist `PARENT_BUS_NAMES` (`usb`, `pci`, `platform`, `spi`, `i2c`, `sdio`, `virtio`, `amba`), a closed kernel set of bus types; the Pi prints `usb` |
  | Parent device | details line, `parentdev <name> `, last before the end of the text (only refused attributes print after it) | as for the parent bus | `parser_inert_token`: the name's form depends on the bus (`1-1.4.2:1.0` on the Pi, `spi0.0`, PCI addresses) |
  | Bit-timing constant driver names | CAN lines, `\n\t  <name>: tseg1 ...` and `\n\t  <name>: dtseg1 ...`, after a line ending in a number or `]` | first `bitrate N` (a down link prints no bit timing, so the first would come after the name), `restart-ms N` | `parser_inert_token`: one name per driver, an open set; the Pi prints `gs_usb` |

  The allowlists' members also pass `parser_inert_token` (a test checks it), so every admitted
  name passes the mechanical check. The check refuses more than needed (`canary`, `x.mtu`),
  which only sends the call to `ip`.
- Host print settings, checked on every call by `lib/iproute2_link_print_config.py` (any
  uncertainty sends the call to `ip`):
  - Group 0's name. `print_linkinfo` prints `group <name>` on the header line from
    `rtnl_group_n2a`, and the `canbus` parser reads the last `<...>` on that line as the link
    flags, so a group named `<fleet>` reads `up=False` through `ip` and `up=True` through netlink.
    The name comes from one file: iproute2 6.1.0 reads only `/etc/iproute2/group`; 6.15.0 reads
    it and, only when its `fopen` fails with ENOENT, `/usr/share/iproute2/group`; neither reads a
    `group.d` directory. The last `0` line wins (entries are pushed onto the head of a hash
    bucket), else the built-in `default`; group 0 always has a name (only `ip -N` prints the
    number). Each call `lstat`s the file(s) and keys them by (device, inode, mode, size,
    mtime_ns, ctime_ns); a file is re-read when its key changes, through `O_NOFOLLOW` with
    `fstat` before and after the read, and its classification (never a link answer) is cached
    against that key unless it changed in the last two seconds. A netlink answer needs the
    effective name to pass `parser_inert_token` (as above); where 6.1 and 6.15 would read
    different files (the `/etc` file absent) the `/usr` file's name must pass too. Any other line shape than
    `<decimal or 0x-hex id> <name> [# comment]`, a NUL, a line `fgets` would split, a file over
    64 KiB, anything but a regular file (a symlink included), or any `lstat`, open or read error
    falls back.
  - The CAN printer. `print_linktype` prints the CAN block through `get_link_kind("can")`
    (`ip/iplink.c`), which first `dlopen`s `${IP_LIB_DIR:-LIBDIR/ip}/link_can.so`. A netlink
    answer needs `IP_LIB_DIR` absent from the environment `ip` would inherit and no
    `link_can.so` in `/usr/lib/ip` (upstream `LIBDIR`) or `/usr/lib/<multiarch>/ip` (Debian's).
  - Looked at and not host-dependent for an in-domain link: interface flags, operstate, link
    mode, `link/can`, addresses, the CAN block (fixed tables or numbers); colour (6.1 never
    colours by default; 6.15's default is a build option, `NO_COLOR` only turns it off, and
    `auto` needs a terminal, which `canbus`'s pipe is not, so only a build configured `always`
    would colour, a version change Pi step 1 catches); numeric output (only the `-N` flag).
    The other host-named text, `master <name>`, `name@link`, `link-netns <name>` (names under
    `/run/netns`) and `protodown_reason` (`/etc/iproute2/protodown_reasons.d`), comes only with
    attributes the domain refuses.

## Per-call fall-through: reason and cost

Each call falls through on its own. The reason is outcome identity at every consumer, not
availability: with a fall-through, a netlink fault can change no consumer's result, so it can
trigger nothing the `ip` path would not. A snapshot can mix netlink and `ip` answers across its
four roles; each answer equals the `ip` path's for its moment, which is what four separate `ip`
launches already give.

Cost: a netlink fault adds at most the receive bound (0.5 s, starting after `sendto` returns, so a
slow send never discards a queued reply) before today's `ip` launch. Socket open, bind and
`sendto` are not bounded; `sendto` blocked on the rtnl lock waits exactly as `ip` would, and `ip`
itself is unbounded today. Normally the reply is queued before the receive starts and nothing
waits. One new socket per call, no caching. The fall-through is silent at the call site; the
comparison tool reports it per sample (option, not proposed: a fallback counter in `/v1/status`).

## Call sites and how each changes

All manager reads go through one injected attribute,
`PassiveInterfaceManager.interface_state_reader` (`projects/vehicle_data/can_interfaces.py:108`,
`:116`). The integration (built on this branch) changes one line:

- `projects/vehicle_data/broker.py:3722` (in `main`): `PassiveInterfaceManager()` becomes
  `PassiveInterfaceManager(interface_state_reader=interface_state_netlink_or_ip)`.

Replaced (through the manager):

| Read | Path | Reads |
| --- | --- | --- |
| Reconcile readiness check | `broker.py:3550` → `can_runtime.py:397` → `status_snapshot` → `_role_status` | 4 per cycle (plus 4 at `:425` only when roles were reconciled) |
| Voltage acquire lease | `broker.py:3569` → `can_runtime.py:505` `manager.observe` | 1 per voltage acquisition (2 when wake mode falls to B-CAN) |
| Powertrain lease, when due | `broker.py:3570` → `can_runtime.py:714` `manager.observe` | 1 |
| Interface status refresh | `broker.py:2661` → `:2206` → `status_snapshot` | 4 per cycle |
| C-CAN display route check | `display_receiver.py:173` → `display_route.py:34` | about 1 per second |
| B-CAN companion route check | `compass_receiver.py:179-192` → `display_route.py:34` | about 1 per second, plus a forced check before each published update (`:112-117`) and before each fuel-tank tap of a `0x356` reading (`:134-144`, at most one a second while the check passes) |
| Display passive lease admission | `display_receiver.py:180`, `compass_receiver.py:215` → `display_route.py:15` `passive_display_route` → `can_interfaces.py:341` `manager.observe` → `_role_status` | 1 per successful admission: each receiver takes it when it enters or re-enters passive mode, including when USB drop recovery resumes the receivers (`usb_recovery.py:346`). It changes the expected read count, not any decision |

Left on the `ip` path:

- Inside each voltage acquisition: `SystemVoltageBackend.interface_state` (`sources.py:47-48`,
  read at `:135`) and `identify_bus` → `probe_ids` → `rx_errors` twice (`lib/canbus.py:192-222`):
  three `ip -details` launches (one state read, two counter reads). The powertrain read's
  identity probe (`can_runtime.py:714-723`, `identify_bus` only) launches two, its counter
  reads.
- `PassiveRoleReconciler`'s own reader (`can_runtime.py:147`, read at `:216`) and the
  verification reads in `configure_classical_listen_only` (`:96`) and `keep_interface_down`
  (`:116`), all under exclusive locks right before a link change.
- USB drop recovery (`usb_recovery.py`, `--enable-usb-drop-recovery`): `main` hands it the same
  manager, but it calls only `topology()` (`usb_recovery.py:304`); its link reads go through
  `bound_link.read_bound_state` (`canbus.bounded_link_details` and `canbus.parse_interface_state`).
  Its identity-probe child (`usb_recovery_probe.py`, `ProbeKind.IDENTITY`) also calls
  `canbus.identify_bus`, which normally takes two RX-error counter readings through
  `bounded_link_details` (`probe_ids` → `rx_errors`), two `ip` launches per attempt. These count
  when an `ip` launch measurement overlaps a recovery attempt.
- The B-CAN companion's armed-route checks (`compass_receiver.py:154-169`, `:198-205`) that do not
  go through `check_display_route`, every transmit-capable or restoring caller of
  `canbus.interface_state`, the tools, other processes that build their own manager
  (`drive_recorder.py:1548`, `restart_broker.py:163`, `tools/dtc_scan.py:184`,
  `tools/three_bus_capture.py:792`, `:990`), and the mutating `ip link set` calls.

## How each existing check is preserved

Each consumer reads the returned `InterfaceState` unchanged; only its source can differ.

- Freshness: no caching. Each call is a new request answered from the kernel's state when
  `rtnl_getlink` runs (inside the `sendto`), no older than the `ip` path's second request.
- Identity: a netlink answer is only for a reply whose `IFLA_IFNAME` is exactly the requested
  name and whose index is positive; a by-name lookup that resolved an altname returns another
  primary name and falls through. The callers' checks (`can_interfaces.py:228`,
  `display_route.py:30-35`, the topology re-resolution in the locks) are unchanged.
- Health fields, error counters, fail-closed branches: every value is the `ip` path's value, so
  the readiness ladder (`can_interfaces.py:237-313`), the reconciler's selection
  (`can_runtime.py:163-183`), the availability latch (`can_availability.py:55-143`), wake admission
  (`broker.py:2509-2540`) and the `wake_if_asleep` route (`can_runtime.py:635-645`) see what they
  see today. The differential tests prove this for each consumer named in the review.

## Exception and timeout mapping

| Case | `ip` path today | Wrapper |
| --- | --- | --- |
| In-domain reply | the parsed `ip` text | the equal netlink value; `ip` not launched |
| Interface missing (kernel `ENODEV`) | exit 1 → `present=False` | calls `ip`: its `present=False` |
| Name outside `can[0-9]{1,12}`, non-`str`, NUL | whatever `ip`/`subprocess` gives | calls `ip`, no netlink request |
| Other kernel error, malformed (top level or any nest the printer parses), truncated, multipart, extra message, timeout, socket error, any unexpected exception | n/a | calls `ip`: its result or exception, unchanged |
| Out-of-domain reply (alias, altname, group, and the rest above) | the parsed `ip` text | calls `ip` |
| Host print settings uncertain (group file unreadable, malformed or changing, unsafe group-0 name, CAN plugin or `IP_LIB_DIR`) | the parsed `ip` text | calls `ip` |
| `ip` cannot start (`OSError`) | raises | the same exception propagates |

## Tests

On the branch, all passing in `python3 run_tests.py`:

- Fall-through (`test_netlink_link_fallback.py`): each case returns the `ip` reader's object and
  calls it exactly once on the calling thread: deadline, socket open/bind/send/receive errors,
  unexpected exceptions, `NLMSG_ERROR` including `ENODEV` and the most-negative code, malformed and
  truncated replies, a malformed child (truncated header, length below 4, length past the
  nest's end) in each nest the printer parses with the message and nest lengths intact (the
  same replies well-formed answer from netlink), a second message, multipart, non-empty alias,
  altnames, names outside the
  pattern (including `dev`, `help`, `h`), every refused or checked attribute above, links the
  mapping does not model; an `OSError` from `ip` propagates as the same object. In-domain links
  (passive-ready, the spare down, the borrowed route with listen-only off, FD, bus-off, fixed
  bitrates, empty alias, group 0, USB parent) answer from netlink without `ip`, equal to `ip`'s
  parse; every parity case reads as `ip` through the wrapper.
- Printed names (`test_netlink_link_tokens.py`): each name kind (qdisc, parent bus, parent
  device, both bit-timing constant names) is replaced in each of the Pi's four captured replies
  and in the `ip` text captured with it by each of 21 names built from the parser's words (`can`,
  `x.can`, `vxcan`, `state`, `bitrate500000`, `restart-ms`, `LISTEN-ONLY`, `ONE-SHOT`, ...); the
  wrapper's answer equals the parser's reading of that text. Against a check of `SAFE_TOKEN`
  alone, every qdisc ending in `can` at a word start fails (netlink `ERROR-ACTIVE` or `STOPPED`,
  `ip` `UP` or `DOWN`). Ordinary names (`pfifo_fast`, `noqueue`, `noop`, `usb`, the Pi's parent
  devices, `gs_usb`) answer from netlink without `ip`; names outside an allowlist fall back;
  `PARSER_KEYWORDS` equals the words of the parser's regexes, read from its source; every
  allowlisted name passes `parser_inert_token`. Group 0's name has the same differential test in
  `test_iproute2_link_print_config.py`, and a qdisc test in `test_netlink_link_fallback.py`
  replaces the reply's only qdisc attribute rather than adding a second.
- Consumers (`test_netlink_link_consumers.py`), each run with the plain `ip` reader and with the
  wrapper whose netlink reads fail, compared whole: (a) stable generation and (b) startup plus a
  generation change, with C-CAN needing configure and the spare needing keep-down: identical
  reconcile results and configure/keep-down/topology calls; a failing netlink with ready `ip`
  state changes no link; (c) CAN-CH failing then recovering from a healthy parked state, with
  `ip` reporting it absent or healthy: identical snapshots, availability latch, wake-admission
  conflicts and admission; (d) `wake_if_asleep` with C-CAN failing, B-CAN silent, permissive gates
  and a wake spy: no wake when `ip`'s C-CAN sample succeeds, one wake only when `ip` also finds
  C-CAN unavailable. Against a no-fallback reader, five of these seven tests fail. The rig runs
  the real scheduling turns (`can_handoff.passive_turn`) against a private lock directory, and a
  test fails if any scenario opens or creates anything under the checkout's `tmp/locks`.
- Host print settings (`test_iproute2_link_print_config.py`): the Pi's captured can0 reply with
  `group <fleet>` rendered into the `ip` text returns `ip`'s parse (`up=False`, where netlink
  reads True); the Pi's group file (`0 default`) answers from netlink; the file changing between
  calls in one process (safe, unsafe by rename, safe by in-place rewrite) changes the answer each
  time; malformed, oversize, unreadable, symlinked, directory and FIFO group files, the 6.1/6.15
  file order, a CAN plugin in either directory and `IP_LIB_DIR` fall back; an unchanged settled
  file is read once; 200 repeated fallbacks of each kind leave at most one frozen verdict per path in the
  cache and no exception instance from either module beyond those alive before the test. Every
  netlink test injects its print settings, so none reads the host's
  iproute2 files.
- Reader (`test_netlink_interface_state.py`): parity cases including the spare and borrowed-route
  cases, the request pinned byte for byte to the one `ip` 6.1.0 prints from, protocol strictness, the receive bound starting after the send, and a Linux-only class
  reading `lo` and a missing name.

- Integration (`tests/test_vehicle_data.py` `test_main_uses_only_role_aware_runtime`): `main`
  constructs the manager exactly once, with `interface_state_reader` being the
  `interface_state_netlink_or_ip` function object itself, and hands the reconciler only the
  manager, so the reconciler keeps its own `ip` reader.

## On-Pi verification before any restart

All read-only; none opens a CAN socket or changes a link.

1. Versions: `ip -V`, `uname -r`, `python3 --version`. The print rules were checked for iproute2
   6.1.0 and 6.15.0 and kernel 6.12; another version needs `ip/ipaddress.c` `print_linkinfo`,
   `lib/utils.c` `print_name_and_link`, `ip/iplink_can.c` `can_print_opt`, `lib/rt_names.c`
   (the group file's paths and parse), `ip/iplink.c` `get_link_kind` and `rtnl_fill_ifinfo`
   rechecked against the domain and `lib/iproute2_link_print_config.py`.
2. Host print settings (what `lib/iproute2_link_print_config.py` checks):
   - `stat -c '%F %s' /etc/iproute2/group` shows a regular file, and `grep -v '^#'` on it shows
     `0 default` (blank lines aside); `ls -l /usr/share/iproute2/group` for the record (6.15 reads
     it only without the `/etc` file). `ip -details link show can0` prints `group default`.
   - `grep -aoE '/usr/lib[[:alnum:]/_.-]*' "$(command -v ip)" | sort -u` shows the plugin
     directory compiled into `ip` (`LIBDIR/ip`); it must be one of the module's
     `HOST_PATHS.plugin_dirs` (`python3 -c 'from lib.iproute2_link_print_config import HOST_PATHS;
     print(HOST_PATHS)'` from the checkout), and holds no `link_can.so`.
     `systemctl show -p Environment van-telemetry.service` shows no `IP_LIB_DIR`.
   - `python3 -c 'from lib.iproute2_link_print_config import HOST_LINK_PRINT_CONFIG as c;
     print(c.problem())'` prints `None`.
3. From a checkout of this branch (a worktree, never the broker's live checkout):
   `python3 -m unittest tests.test_netlink_interface_state tests.test_netlink_link_fallback
   tests.test_netlink_pi_replies tests.test_iproute2_link_print_config
   tests.test_link_state_compare` (the real-kernel class runs there), then
   `python3 -m tools.link_state_compare can0 can1 can2 can3 --repeat 60 --interval 1`.
   Acceptance needs both lines: `MATCH (240/240 samples agree)`, and `broker reader:` showing
   every sample of the passive-ready links and the down spare answered from netlink
   (`240/240 from netlink` for these four). A run that matches while answering from `ip` is a
   failed acceptance, not a pass: the reader would then save nothing, and the cause (a domain
   check refusing real replies) must be found and fixed first. Any `ip (<label>)` sample must be
   explained before a restart. Run it parked with the roles passive-ready and the spare down,
   and, if a drive is happening anyway, once while a helper holds a role armed.
   Why this is required: the first Pi run (2026-12-02, kernel 6.12.62+rpt-rpi-v8, commit
   e60408f) gave `MATCH (120/120)` but `broker reader: 0/120 from netlink`, every sample
   labelled `index move`. Six `IFLA_*` constants after `IFLA_IF_NETNSID` were one too high
   (the header's `IFLA_TARGET_NETNSID` alias had been counted as a value), so `IFLA_MIN_MTU` (50)
   was refused as `IFLA_NEW_IFINDEX`. `tests/test_netlink_pi_replies.py` now replays those
   kernel replies (`tests/fixtures/pi_can_link_replies.json`) and requires a netlink answer
   equal to the captured `ip -details` text.
4. Baseline for the after-comparison, under a recorded workload (vehicle state, which display
   receivers are running, collector interval, voltage and powertrain acquisitions in the window):
   - CPU: `cat /sys/fs/cgroup/system.slice/van-telemetry.service/cpu.stat` at the start and end
     of a 60 s window; the `usage_usec` delta (and `user_usec`/`system_usec`) includes the `ip`
     children, which main-PID utime and stime do not.
   - `ip -details` launches by the broker's cgroup over the same window, for example
     `sudo execsnoop-bpfcc -n ip` filtered to the service's PIDs, or `sudo bpftrace` on
     `execve` with `cgroup` matching the unit, counted by argv.

## Restart and rollback (describe only; nobody runs these from this plan)

Restart only through the guarded path, parked: `python3 -m projects.vehicle_data.restart_broker`
from `/home/pi/dev/obd-things` after master is fast-forwarded there. Acceptance after the restart,
under a workload comparable to the baseline:

- Every role in `/v1/status` reports the same configuration and readiness as before: `channel`,
  `resolution`, `passive_ready`, `safe`, `reason`, and in `actual` the fields `present`, `up`,
  `bitrate`, `fd_enabled`, `one_shot`, `listen_only`, `controller_state` and `restart_ms`.
  Counters such as `actual.rx_packets` advance with traffic and are not compared. The journal
  shows no new errors.
- `ip -details link show` launches drop by the replaced reads: about eight per collector cycle,
  one per voltage acquisition's lease, one per powertrain lease, and the display route checks.
  The launches that remain are the left-on-`ip` reads above: three per voltage acquisition, two
  per powertrain identity probe, the reconciler only when a role is not ready, and the
  configure/keep-down verifications. The comparison is per workload, not "zero launches".
- The cgroup `usage_usec` rate falls against the baseline.

Rollback: revert the integration commit on master and restart the same guarded way; the reader
module can stay, since nothing else calls it.

## What cannot be verified off the Pi

- Any CAN attribute from the real driver beyond the four captured replies, the reply size of other
  adapters (the Pi's are 980 to 1020 bytes, bounded at 32 KiB by `MSG_TRUNC`), whether live
  replies stay inside the domain, the armed and bus-off states, a USB unplug during a read, and
  behaviour under the Pi's load. The local Linux VM (kernel 6.1, iproute2 6.1.0) matched for
  `lo`, `eth0` and a missing name with the reader's earlier request (`ifi_family` 0, mask 9),
  which verified the socket protocol and `ENODEV`, not the CAN mapping. The reader has not yet
  sent its current request (`AF_PACKET`, mask 1) to a real kernel; Pi step 3's real-kernel class
  and comparison do. The captured fixtures are replies to a request with the same attributes and
  mask (the fixture's `_about`).
- The CPU saving (the VM measured about 500 µs of CPU per `ip` read against about 18 µs per
  netlink read; the Pi's fork and exec cost more).

## Options seen, not part of this change

- Each cycle reads the same four links twice (reconcile check and status refresh). Reusing the
  first snapshot halves those reads at the cost of a status as old as the voltage acquisition.
- The voltage backend's `interface_state` and `rx_errors` could take the same wrapper; they sit
  inside the identity probe, so that is its own change.
- `drive_recorder.py:1548` builds its own manager; giving it the wrapper is the same one-line
  change under that service's restart rules.

## Sources read for the mapping and the domain

- iproute2 v6.1.0 and v6.15.0 (git.kernel.org): `ip/ipaddress.c` (`print_linkinfo`,
  `print_link_flags`, `print_linktype`, `print_proto_down`, `print_af_spec`, `print_queuelen`,
  `ipaddr_link_get`), `lib/utils.c` (`print_name_and_link`), `lib/rt_names.c`
  (`fread_id_name`, `rtnl_hash_initialize`, `rtnl_group_initialize`, `rtnl_group_n2a`,
  `protodown_reason_n2a`), `ip/iplink.c` (`get_link_kind`), `ip/ip.c` (`get_ip_lib_dir`, option
  parsing), `lib/color.c`, `Makefile` and `configure` (`CONFDIR`, `CONF_ETC_DIR`,
  `CONF_USR_DIR`, `LIBDIR`, `CONF_COLOR`), `ip/iplink_xdp.c` (`xdp_dump`), `ip/iplink_can.c`
  (`can_print_opt`, `print_ctrlmode`), `lib/ll_map.c`, `lib/libnetlink.c`, and the bundled uapi
  headers (`if_link.h`, `rtnetlink.h`, `netlink.h`, `can/netlink.h`); Debian's packaging
  (`debian/rules`, tags `debian/6.1.0-3` and `master`), which sets no iproute2 directories of its
  own beyond `NETNS_RUN_DIR=/run/netns`.
- Linux v6.12: `net/core/rtnetlink.c` (`rtnl_fill_ifinfo`, `nla_put_iflink`, `nla_put_ifalias`,
  `rtnl_fill_proto_down`, `rtnl_getlink`, `rtnl_dev_get`), `drivers/net/can/dev/netlink.c`
  (`can_fill_info`), `include/uapi/linux/can/netlink.h`.
