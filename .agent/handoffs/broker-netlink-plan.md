# Broker link reads over netlink: integration plan

tier: T3 (live telemetry broker on the Pi, wired to the vehicle's CAN buses, listen-only)
branch: `broker-netlink-links` (worktree `.claude/worktrees/broker-netlink-links`), not merged
last reviewed commit: none; this plan is awaiting its plan review

## Objective and state

The telemetry broker starts `ip -details link show <channel>` about nine times per one-second
collector cycle, plus once a second from each display receiver. Each launch is a fork and exec on
the Pi, and that CPU makes video playback stutter. This change replaces those read-only launches,
in the broker only, with one in-process `RTM_GETLINK` request per read.

Built and tested on this branch (nothing wired in):

- `lib/netlink_interface_state.py`: `netlink_interface_state(channel)` returns the same
  `canbus.InterfaceState` that `canbus.interface_state(channel)` derives from `ip`.
- `tests/test_netlink_interface_state.py` with `tests/netlink_link_fixtures.py`: each test case
  describes one kernel link once and renders it both as kernel netlink bytes and as `ip -details`
  text, and requires both readers to return the same value. Error mapping, message matching and
  the receive bound are covered through the public function and an injected socket.
- `tools/link_state_compare.py`: the read-only live comparison for the Pi.

## The rule the design is judged by

The netlink reader must never report a healthier link than the `ip` path would for the same
kernel state, and every failure must keep today's outcome class: not ready, no link change, no
new exception type at any call site. "Healthier" means any field closer to the passive-ready
policy (`up`, the role's bitrate, `fd_enabled is False`, `one_shot is False`, `listen_only`,
`ERROR-ACTIVE`, `restart_ms == 0`, `present`).

Why the values match by construction: both readers end in the same kernel function. `ip`
resolves the name with an `RTM_GETLINK` by `IFLA_IFNAME` (iproute2 `lib/ll_map.c`
`ll_link_get`), then fetches the link with an `RTM_GETLINK` by index (`ip/ipaddress.c`
`ipaddr_link_get`). The new reader sends the first of those requests (same `IFLA_EXT_MASK`) and
reads the reply directly. Both are answered by `rtnl_getlink` → `rtnl_fill_ifinfo` (Linux
`net/core/rtnetlink.c`; `linkwatch_sync_dev` runs for both) and `can_fill_info`
(`drivers/net/can/dev/netlink.c`). Differences can only come from how `ip` prints and how
`canbus` parses, which the module mirrors field by field (its docstring lists the rules; sources
below).

## Call sites and how each changes

All broker reads go through one injected attribute, `PassiveInterfaceManager.interface_state_reader`
(`projects/vehicle_data/can_interfaces.py:108`, `:116`). The integration changes one line:

- `projects/vehicle_data/broker.py:3555`: `PassiveInterfaceManager()` becomes
  `PassiveInterfaceManager(interface_state_reader=netlink_interface_state)` (import from
  `lib.netlink_interface_state`).

That one object serves every broker read on the cadence:

| Read | Path | Reads per call |
| --- | --- | --- |
| Reconcile readiness check | `broker.py:3395` → `can_runtime.py:397` `reconcile_if_needed` → `can_interfaces.py:315` `status_snapshot` → `_role_status` `:210` | 4 (and `:425` again only when a role was reconciled) |
| Voltage acquire | `broker.py:3412` → `can_runtime.py:505` `manager.observe` → `can_interfaces.py:369` | 1 |
| Powertrain read, when due | `broker.py:3413` → `can_runtime.py:714` `manager.observe` | 1 |
| Interface status refresh | `broker.py:2573` → `:2119` → `can_runtime.py:647-648` → `status_snapshot` | 4 |
| C-CAN and B-CAN display route checks | `broker.py:3650` `DisplayReceivers(interface_manager, …)` → `display_route.py:34` | 1 per receiver per second |

Left on the `ip` path, deliberately:

- `PassiveRoleReconciler` keeps its own default reader (`can_runtime.py:147`, `:155`, read at
  `:216`). It reads only for a role that is not ready, under exclusive locks, right before it may
  configure the link, and `configure_classical_listen_only` (`can_runtime.py:50`, verification
  read `:96`) and `keep_interface_down` (`:102`, `:116`) verify their own `ip link set` with
  `canbus.interface_state`. Moving these saves no steady-state CPU and touches the mutation path.
- `canbus.interface_state` itself is unchanged, so every transmit-capable or restoring caller
  (`active_drive.py`, `bcan_auxiliary.py`, `can_wake.py`, `can_runtime_route.py`,
  `tpms_logger.py`, `restore_interface_state` at `lib/canbus.py:254-280`), the tools, and the
  other processes that build their own manager (`drive_recorder.py:1548`, `restart_broker.py:163`,
  `tools/dtc_scan.py:184`, `tools/three_bus_capture.py:792`, `:990`) keep the `ip` reader.
- The mutating `ip link set` calls (`lib/canbus.py:146-165`, `can_runtime.py:68-110`) and the
  recorders' `-statistics` readers (`drive_recorder.py:463`, `capture_pipeline.py:383`) are out
  of scope.

## Seam and injection

The manager's `interface_state_reader=` keyword stays the seam; its signature and default do not
change, and every existing test that injects a lambda (`tests/test_vehicle_data_can_runtime.py`,
`tests/test_bcan_companion_passive.py`, the display tests) is untouched. The reader's own seam is
`socket_factory=` (and `clock=` for the deadline), which the new tests use on macOS, where there
is no `AF_NETLINK`. `tests/test_canbus.py` keeps patching `canbus.subprocess.run`, because
`canbus.interface_state` keeps its `ip` implementation; no existing test moves.

## How each existing check is preserved

Each check reads the returned `InterfaceState` and is unchanged; what changes is only where the
value comes from.

- Freshness: no caching. Every call is one new request on a new socket, answered from the
  kernel's state at the moment `rtnl_getlink` runs (inside the `sendto`), which is no older than
  the `ip` path's second request. Snapshot timestamps (`can_interfaces.py:329` `generated_at`)
  and the topology generation (`:330`) are computed as today.
- Identity: the reader requests by name and rejects a reply whose `IFLA_IFNAME` differs from the
  requested name or whose index is not positive (it raises; it never returns another link's
  state). The callers' own checks stay: `state.channel != channel` (`can_interfaces.py:228`,
  `display_route.py:35`), the USB topology re-resolution inside the locks
  (`can_interfaces.py:358-366`, `can_runtime.py:205-213`), and the display route's
  serial/dev_id check (`display_route.py:30-33`). The `ip` path resolves name to index and then
  reads by index, so a rename or re-enumeration between its two requests could return another
  netdev's details; the single by-name request cannot.
- Health fields: the readiness ladder `can_interfaces.py:237-313`, the reconciler's
  `already_ready` test (`can_runtime.py:263-271`) and the display health test
  (`display_route.py:35-40`) read the same nine fields, which the parity tests hold equal.
- Error counters: `InterfaceState` carries none. The receive counter for the deaf-adapter watch
  is `read_rx_packets` (`can_interfaces.py:59-65`, sysfs, unchanged), read at `:224-227` only
  after a valid state. `rx_errors()` (`lib/canbus.py:170`, the `ip` berr-counter) is used only by
  `probe_ids` inside `identify_bus`, not by the readiness path, and is unchanged.
- Fail-closed: see the mapping below; every case lands in an existing not-ready branch.

## Exception and timeout mapping

| Case | `ip` path today | Netlink reader | Result at the broker call sites |
| --- | --- | --- | --- |
| Interface missing (kernel `ENODEV`) | `ip` exits 1 → `present=False` | `present=False`, all fields unproved | Same as today |
| Name empty or 16+ bytes | `ip` exits 1 → `present=False` | `present=False`, no request sent | Same as today |
| Other kernel error (`EPERM`, `ENOBUFS`, …) | `ip` exits nonzero → `present=False` (or, for a transient error, its `if_nametoindex` fallback may succeed) | `LinkStateReadError` (an `OSError`) with that errno | Not ready, see below |
| Truncated datagram (`MSG_TRUNC`), malformed header or attribute, short `ifinfomsg`/`nlmsgerr`/CAN attribute, trailing bytes, unexpected message type, a second link in one reply, an ACK with no link | `ip` exits nonzero (`Truncated message`, `malformed message`) → `present=False`; for attribute faults `ip` parses leniently and prints part of the link | `LinkStateReadError` | Not ready |
| Reply for another name or index ≤ 0 | not checked; `ip` prints that link | `LinkStateReadError` | Not ready |
| Socket cannot open, bind, send or receive | `ip` exits nonzero (`Cannot open netlink socket`); a failure to start `ip` raises `OSError` | `LinkStateReadError` carrying the errno | Not ready |
| No reply by the deadline | `ip` has no timeout and would hang the caller | `LinkStateReadError(ETIMEDOUT)` after 0.5 s; not a `TimeoutError` subclass | Not ready |
| Non-`str` name / embedded NUL | `TypeError` (bytes are accepted) / `ValueError` from `subprocess` | `TypeError` (bytes refused) / `ValueError` | Channels are resolver `str`s |

Every caller already handles `OSError` from `canbus.interface_state`, so `LinkStateReadError`
reaches only existing branches:

- `_role_status` (`can_interfaces.py:209-216`) catches every exception →
  `reason="interface_state_unavailable"`, not ready, not safe; `observe` then raises
  `PassiveInterfaceUnavailable` (`:369-375`). `present=False` gives `interface_disappeared`
  (`:237-242`), also not ready. Only the reason text differs.
- `check_display_route` (`display_route.py:34`) lets the error propagate to the receivers' loops,
  which catch `(OSError, RuntimeError, ValueError, KeyError)` and wait
  (`display_receiver.py:227-230`, `compass_receiver.py:225-228`), the same handling as the
  `RuntimeError` a `present=False` state raises at `display_route.py:40`. `valid()` is called
  outside the receive loop's `except socket.timeout` (`display_receiver.py:76-83`), and the
  error class is deliberately not a `TimeoutError` so that it could not be swallowed there.
- `reconcile_if_needed` never sees reader errors (`_role_status` contains them); its own
  `(OSError, RuntimeError, ValueError)` catch (`can_runtime.py:396-402`) stays.
- One advisory side effect, the same as today's `OSError` path: a role whose state read failed
  has no `rx_packets`, so `ReceiveSilenceWatch` restarts that role's silence baseline
  (`receive_watch.py:51-70`). The role is already not ready in that cycle.

Timeout choice: 0.5 s. rtnetlink answers inside the request's `sendto`, so the reply is queued
before the receive starts and the receive never waits in normal operation. The bound exists only
so an unexpected socket state cannot stall the 1 s collector cycle or a display receiver's 1 s
route check; 0.5 s is half of either and far above any scheduling delay for queued data. A
`sendto` blocked on the kernel's rtnl lock (for example during a USB netdev unregister) is not
bounded, exactly as the `ip` process was not.

## When netlink is unavailable

No per-call fallback to `ip`. The broker selects the netlink reader at construction; the unit only
runs on the Pi (Linux, `AF_NETLINK` present). A per-call fallback would mask a reader bug as a
mix of `ip` and netlink answers within one snapshot, double the work exactly when the kernel is
struggling, and give two code paths to reason about for freshness and identity. A reader failure
instead shows as `interface_state_unavailable` in `/v1/status`, which is visible and fail-closed.
If the reader ever needs to be switched off, the rollback below restores the `ip` reader. (Option,
not proposed: a broker CLI flag choosing the reader. It would need a unit change, which is its own
T3 change.)

## Tests

Already on the branch: `tests/test_netlink_interface_state.py` (parity cases for passive, FD,
one-shot, down/unconfigured, bus-off, unknown state and control-mode bits, fixed-bitrate
controllers with and without bit timing, missing CAN attributes, `can` kind without data, no
MTU, non-CAN and `vcan` links, UP versus LOWER_UP; the error, matching, multipart, alignment,
deadline and request-format cases; a Linux-only real-kernel class reading `lo` and a missing
name, skipped elsewhere with its reason) and `tests/test_link_state_compare.py`.

To add with the integration:

- In `tests/test_vehicle_data.py` `test_main_uses_only_role_aware_runtime` (`:1361`), assert the
  patched `PassiveInterfaceManager` was constructed with
  `interface_state_reader=netlink_interface_state`.
- A broker-level test that a `LinkStateReadError` from the injected reader yields
  `interface_state_unavailable` for that role and no reconciler configure call, beside the
  existing `test_vehicle_data_can_runtime.py` reader-injection tests.
- A display-route test that a reader raising `LinkStateReadError` stops the passive route the
  same way an unhealthy state does.

The whole suite (`python3 run_tests.py`, on a Mac worker per AGENTS.md) runs before the review
and again before the restart.

## On-Pi verification before any restart

All read-only; none opens a CAN socket or changes a link.

1. Note the versions: `ip -V`, `uname -r`, `python3 --version`. The print rules were checked
   identical in iproute2 6.1.0 and 6.15.0; another version needs its `ip/iplink_can.c`
   `can_print_opt` and `ip/ipaddress.c` `print_link_flags`/`print_linkinfo` rechecked.
2. Confirm no free text can fool the `ip` parser on these links:
   `cat /sys/class/net/can*/ifalias` should print empty lines, and `ip -details link show`
   should list no `altname` for can0-can3.
3. From a checkout of this branch (a worktree, never the broker's live checkout):
   `python3 -m unittest tests.test_netlink_interface_state tests.test_link_state_compare` (the
   real-kernel class runs there), then
   `python3 -m tools.link_state_compare can0 can1 can2 can3 --repeat 60 --interval 1`,
   expecting `MATCH (240/240 samples agree)`. Run it in each state available without an owner
   action: parked with all roles passive-ready and the spare down; and, if a drive is happening
   anyway, once while a helper holds a role armed (listen-only off), which exercises the armed
   fields. A transient `DIFFERENT` sample needs a rerun; a repeated one is a hold.
4. Record the broker's CPU baseline for the after-comparison: utime+stime from
   `/proc/$(systemctl show -p MainPID --value van-telemetry.service)/stat` over 60 s, and the
   `ip` launch rate (for example `sudo execsnoop-bpfcc -n ip` for 30 s if installed).

## Restart and rollback (describe only; nobody runs these from this plan)

Restart only through the guarded path, parked: `python3 -m projects.vehicle_data.restart_broker`
from `/home/pi/dev/obd-things` after master is fast-forwarded there (the parked guard refuses
while the van is running; `--while-running` needs the helper hold and is not proposed). After the
restart: every role in `/v1/status` reports the same readiness and `actual` fields as the
pre-restart snapshot, the journal shows no new errors, the broker's CPU over 60 s drops against
the baseline, and `ip -details` launches from the broker's cgroup stop apart from reconciliation.
Rollback: revert the integration commit on master and restart the same guarded way; the reader
module can stay, since nothing else calls it.

## What cannot be verified off the Pi

- Any CAN attribute from a real driver. The local Linux VM (Debian bookworm, kernel
  6.1.0-cloud, iproute2 6.1.0, Python 3.11.2) has no CAN modules; there the real-kernel tests
  and the comparison matched for `lo`, `eth0` and a missing name, which verifies the socket
  protocol, sequence/port matching and `ENODEV`, not the CAN mapping.
- The Pi kernel's (6.12 rpt) driver for the USBCANFD adapters: whether it reports
  `IFLA_CAN_BITRATE_CONST`, `IFLA_CAN_CTRLMODE_EXT`, TDC or termination attributes, and the reply
  size (assumed about 1 KiB, bounded at 32 KiB by `MSG_TRUNC`).
- The armed and bus-off states, a USB unplug during a read, and behaviour under the Pi's load.
- The CPU saving on the Pi (the VM measured about 500 µs of CPU per `ip` read against about
  18 µs per netlink read; the Pi's fork and exec cost more).

## Divergences that remain, and their direction

- Free text: the `ip` parser matches `listen_only` in any `<...>` group and takes the first
  `can <...>` group and first `bitrate`, so an `ifalias` or altname containing such text can
  change its answer (`print_linkinfo` prints the alias after the CAN block). The netlink reader
  reads only the kernel attributes. In one crafted case (control-mode flags 0 and an alias
  holding `can <ONE-SHOT>`) the `ip` path would be less healthy than the netlink one. Step 2 of
  the Pi verification rules this out for the current links.
- Name resolution: `ip` also accepts altnames and `if<N>` index names; the netlink reader looks
  up the primary name only, so such names read as absent (less healthy).
- Errors: kernel errors other than `ENODEV`, malformed replies and timeouts raise instead of
  returning `present=False` (both not ready; reason text differs, table above).

## Options seen, not part of this change

- Each collector cycle reads the same four links twice: once in the reconcile readiness check
  (`broker.py:3395`) and once in the status refresh (`broker.py:2573` → `:2119`), with the voltage
  acquire between them. Reusing the first snapshot would halve the reads; its freshness cost is
  that the published status would be as old as the voltage acquire (up to `probe_seconds` plus
  lock waits) and would miss a link change during that acquire.
- `drive_recorder.py:1548` builds its own manager in `van-drive-recorder.service`; giving it the
  netlink reader is the same one-line change under that service's own restart rules.
- `rx_errors()` could read `IFLA_CAN_BERR_COUNTER` the same way; it is probe-only today.

## Sources read for the mapping

- iproute2 v6.1.0 and v6.15.0 (git.kernel.org): `ip/iplink_can.c` (`can_print_opt`,
  `print_ctrlmode`, `print_flag`, `can_state_names`, `can_print_ctrlmode_ext`: supported modes
  are JSON-only), `ip/ipaddress.c` (`print_link_flags`, `print_linkinfo`, `print_linktype`,
  `ipaddr_link_get`), `lib/ll_map.c` (`ll_name_to_index`, `ll_link_get`), `lib/libnetlink.c`
  (`parse_rtattr_flags`: first repeat wins, `NLA_F_NESTED` masked; `__rtnl_talk_iov`: pid/seq
  skip, truncated and malformed handling), and the bundled `include/uapi/linux/{netlink,
  rtnetlink,if_link,if}.h` and `can/netlink.h`.
- Linux v6.12: `drivers/net/can/dev/netlink.c` `can_fill_info` (bit timing only when the bitrate
  is set; state, control mode and restart-ms always), `net/core/rtnetlink.c` `rtnl_getlink`,
  `rtnl_dev_get`, `rtnl_valid_getlink_req`, the `IFLA_IFNAME` policy (`IFNAMSIZ-1`), and
  `include/uapi/linux/can/netlink.h` (`struct can_ctrlmode {mask, flags}`, `struct
  can_bittiming`, `enum can_state`, `CAN_CTRLMODE_*`, `IFLA_CAN_*`).
