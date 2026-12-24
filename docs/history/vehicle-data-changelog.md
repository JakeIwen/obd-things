# Vehicle-data changelog

Deployment notes and archived sections from `projects/vehicle_data/README.md`.
Relative links and above/below references in the older sections retain their
original source-file context.

### Estimated fuel rate and economy (2026-10-20/21)

New candidate metric `engine.fuel_rate` (C-CAN `0x2ED`, raw / 512 L/h × 1.131
to match the cluster, in gal/h). Drive page 1 shows trip economy in the Trip
tile, page 2 a Fuel rate tile with instant mpg, and History each trip's
economy plus a 7/30-day line, all marked `≈`. Deployed parked and asleep on
2026-10-20 (broker restart 19:00 MDT, no TX). On 2026-10-21 both windows
were found counting speed from drives recorded before the fuel rate existed,
so they would have read `partial_fuel_coverage` for 7 and 30 days. Each
window now starts at the first recorded fuel minute and says `since`;
redeployed 13:08 MDT, dashboard build `c6b0c4e25406`, TX unchanged. Replaying
the October 15 town drive gives 13.9 mpg at full rate (the cluster showed
13.9) and 14.0 at the five-second history cadence.

### Speeding colour and chime (2026-10-14)

Deployed dashboard build `6197d03e445a` to both port-8765 listeners. More than
15 % over a current cluster speed limit tints Speed (page 1) and the limit sign
(page 2) soft red; after five continuous seconds one Web Audio chime plays,
app-wide. It chimes again only after a different limit or a clear spell of at
least five seconds. Audio needs one tap after each page load.

`npm test`: 488 passed (six new rule tests), budgets passed, core 80,672 B.
Chromium check with synthetic records: not red at 63/55, red at 70/55,
one chime at 5 s, none by 12 s, another 5 s after the limit changed to 45, not
red with a stale limit, page-2 sign red. Script and screenshots under
`tmp/playwright/overspeed/`.

### ACC vehicle-ahead icon (2026-10-14)

Deployed dashboard build `58254ce6774b` to both port-8765 listeners. While the
cluster shows its vehicle-ahead icon (`acc.lead_vehicle`, adaptive engaged or
override only), a filled rear-view car sits above the gap bars on Speed (page 1)
and the ACC tile (page 2), and the readout's accessible name adds `vehicle
ahead`. Its space is reserved so the bars never shift; the status text is kept.

`npm test`: 482 passed; build budgets passed. Twenty-six Chromium checks passed
(icon on for engaged/override, off for ready, standby, no lead and an older
lead record) at 800×1096, 800×1280, 1280×800 and 390×844. Screenshots and the
check script are under `tmp/playwright/acc-lead-icon/`.

### ACC selected-distance display (2026-10-14)

Deployed dashboard build `95b0a09e5ec3` to both port-8765 listeners. A passive
four-bar `Gap n / 4` readout sits beside Speed on Drive page 1 and ACC set speed
on page 2. The lead-vehicle text remains separate; standby keeps the selected
gap and identifies the saved speed. Fixed cruise is labeled `Cruise` and shows
no gap. Both pages reject stale, disconnected, unverified or older-frame details.
Phone status text wraps without clipping the lead indication.

`dashboard-test-build` job `20261014T222542Z-70cb78a5`: 480 tests passed,
78,847-byte core, all bundle budgets passed. Twenty-two browser checks passed
across the bar counts and state/freshness cases, at 800×1096, 800×1280,
1280×800 and 390×844. Screenshots and verification scripts are under
`tmp/playwright/acc-distance-ui/`; test/build and HTTP evidence are under
`tmp/vehicle_data/acc-distance-ui/`.

Both listeners returned the new build, matching JS/CSS hashes, updated caveats
and working `/v1/snapshot` responses. Broker/listener PIDs, active state and
restart counts were unchanged. Assets were published before entry pages, with
old hashed assets retained for open tabs. Rollback files are in
`tmp/vehicle_data/acc-distance-ui/dashboard-before-20261014T222613Z.tar.gz`.
Browser scenarios used private in-memory fixtures; no synthetic readings were
sent to the broker. A natural-drive observation of the new UI remains separate
from this parked deployment check.

The same-day code-quality review produced build `07a042c4fe24`: non-string
ACC states are rejected, pure ACC validation/formatting share one module, and
each SVG bar owns its reactive hook. Behavior and structural fixes are separate
commits. Final job `20261014T223707Z-563a43e7` passed 481 tests; 23 browser checks
passed with unchanged valid-data layout. Follow-up evidence and the rollback
archive for `95b0a09e5ec3` are under `tmp/vehicle_data/acc-distance-ui-review/`.

### Fixes deployed during the dashboard build (2026-09-24 → 09-27)

- `lib/canbus.py`: `CCAN_SIG` no longer contains `0x41A` (B-CAN carries it at
  about 1 Hz, so B-CAN was identified as C-CAN and the auxiliary odometer
  failed `wrong_bus`), and `CANCH_DIAG_SIG` holds CAN-CH *responses* only
  (`18DAF1xx` for ABS/EPS/HALF/ORC), because the van's own F1 sweep puts
  forwarded `18DAxxF1` requests on C-CAN. Tests: `tests/test_canbus_identify.py`.
- `derived.ccan_0x1f7_shaft_ratio` is in the broker's `ACTIVE_DRIVE_SOURCES`;
  its absence latched `restoration_failed` on the first moving gear sample on
  2026-09-24. Every snapshot source is now covered by a regression test in
  `tests/test_vehicle_data.py`.
- Tire pair asymmetry counts only moving, freshly sent readings, opens on the
  latest pair and clears fast (false alarm of trip 59; see
  [`warnings-redesign.md`](../../projects/vehicle_data/dashboard/docs/warnings-redesign.md)). The card
  sentence comes from `early_warning._pair_summary`.
- The broker's `armed_owner` and route-derived `topology_usable` survive the
  scheduled `voltage_mon` status refresh; see "Scheduled status refresh and
  secondary-route resilience" below and the
  [2026-09-06 diagnosis](../../projects/ecu_mapping/findings/promaster_2022/2026-09-06_broker_topology_refresh_diagnosis.md).

Records below, down to the pre-migration heading, were moved verbatim from the README
on 2026-12-24. Statements of state ("current", "pending", "still requires") hold for
their own dates only; the README and the live host outrank them.

### O1 and O2 deployment records (2026-10-05/07)

Moved from `AGENTS.md`.

- O1 (`0c93cd2`) removed the stale "locally armed" descriptions from the
  Tailscale web unit and `van-dtc-batch.path`. On 2026-10-05, read-only Pi checks
  confirmed installed files byte-identical to master and `NeedDaemonReload=no`.
- O2 (`21523ec`) was deployed parked/asleep on 2026-10-05; broker instance
  `2026-10-05T12:10:03.822520Z`. Bounded GET workers leave every POST on the
  serving/main thread. Fable's cross-family review approved deployment.
  Matching wake-assisted battery reads reduced maximum in-command status
  latency from 7,821.107 ms to 20.590 ms; both sent exactly 75 B-CAN frames,
  no C/CH TX, and all status reads returned 200. Restart itself added no TX.
  All relevant units were active with zero restarts; final journals were clean
  and all three vehicle roles were healthy/listen-only with static counters.
  Retain the recorder's 20 s idle timeout and `voltage_mon` running skip:
  eight occupied POST slots can still starve GET admission, and GIL contention
  has not been isolated over a drive. The first natural drives (2026-10-07,
  trips 77-80, 96-236 snapshots each) recorded normally with clean journals
  apart from the known LAN `ConnectionResetError`. Rollback target if ever
  needed: `0c93cd2` via `python3 -m projects.vehicle_data.restart_broker`
  (parked and asleep). Raw latency evidence stays on the Pi in
  `tmp/vehicle_data/o2-concurrency/`.

The zero-behaviour refactor waves (audit items #1–#8) were deployed and
validated on four drives.

### Radar Service Drive Alignment deployment (2026-10-10/11)

Deployed 2026-10-10 19:08 MDT and, after a maintainability review restructured
the new modules, again 2026-10-11 16:18 and 17:01 MDT, each time with the van
asleep: guarded restart of the broker and both listeners, no CAN transmit
counter changed, all three vehicle roles listen-only/ERROR-ACTIVE, dashboard
build `fe8d2e31f1ca`. No listener has the opt-in flag yet, so the route answers
`radar_service_disabled` and the button is hidden. The build from before the
feature is kept at
`tmp/vehicle_data/dashboard-before-radar-service-20261010T1908.tar.gz`.

### Oil-life support check and activation (2026-10-02/03)

October 2 preparation passed 6 tests plus 6 subtests in job
`20261002T232716Z-96511136`. The agent's live attempt stopped at the host
privilege check (`no new privileges`, sudo unavailable) before arming or
transmission; the successful owner-shell check below supersedes that blocker
for live validation. This tool does not enable production polling.

The first owner-shell oil-life attempt (`20261002T233039010556Z`) was blocked
before arming by the broker display receiver's shared C-CAN lease. The support
tool now reserves `can_handoff.active_turn("c-can")` before the authoritative
role/channel locks and holds that scheduling turn through passive restoration
and lock release. Admission waits at most 1.25 seconds; this is not a request
retry or a lock bypass. Cooperating broker receivers yield without a service
restart. Regression job `20261003T002824Z-20e79287` passed 23 tests and 124
subtests across the support tool, handoff locks, and display receiver.

Owner-shell validation at `2026-10-03T00:30:15Z` succeeded: `62 21 85 52`
decoded to **82% oil life remaining**, with `restored_passive: true` and no
error. C-CAN TX rose by exactly one, all vehicle interfaces read back healthy
and passive, and the continuous display receiver resumed with unchanged
broker/recorder PIDs and zero restarts. No session-control, TesterPresent,
retry or reset was sent; the inherited session is not identified. Evidence:
`tmp/inventories/pcm/oil-life-support-20261003T003014137255Z.json` and the
[oil-life finding](../../projects/ecu_mapping/findings/promaster_2022/2026-09-22_gear_and_oil_life_offline.md).
The successful standalone check itself does not publish a dashboard value.

Implementation verification on October 3: **1,631 Python tests, 2,059 subtests
passed; 6 skipped** (`20261003T013845Z-1e242336`), including cadence, permit
isolation, invalid percentages/echoes, optional failures, stop/TTL retention,
restart persistence and the actual Service-card view-model. The separate
dashboard build passed **443 Node tests** (`20261003T013727Z-8f1f455d`). Build
`2c99f40ec884` was published atomically without deleting old hashed assets;
its index and updated oil-life caveat were read back over LAN HTTP. The prior
build is recoverable from `tmp/vehicle_data/dashboard-before-oil-life-20261003T0142.tar.gz`.

**Enabled, owner-verified 2026-10-03 at 01:47:39Z:** the owner ran the guarded
restart from a normal shell because the agent cannot elevate. The helper
checked fresh stopped/asleep state and idle healthy owners, restarted the
broker, then confirmed the new catalog/source and enabled active-drive policy.
Independent post-deployment API checks confirm the new metric, 60-second
engine-running policy, Service-card source availability and persistent
last-reading store with no storage error. All four broker/recorder/web services
are active with zero crash restarts. The recorder PID remained unchanged.

The vehicle was asleep, so the helper stayed idle and **no automatic oil-life
sample has been observed yet**. `engine_not_running`/no cached reading is
expected, not a deployment failure. All three CAN roles remained classical,
listen-only, ERROR-ACTIVE, `restart-ms 0`, with zero RX/TX errors. TX counters
stayed C/B/CH **127234/10846/0**, so activation added no CAN traffic. The first
automatic sample waits for the next qualified engine-running interval; no
special engine start or further command is needed for activation.

Recorded owner-shell activation command (already completed):

```bash
python3 /home/pi/dev/obd-things/tmp/vehicle_data/enable-oil-life.py --execute --confirm-parked-engine-off
```

### Cruise summaries validation and first reductions (2026-09-29, 2026-10-02)

Validation: 1,535 Python tests passed, 7 skipped, 1,374 subtests (named
`repo-tests` job `20260929T233425Z-5215d5af`); 443 dashboard tests passed, including
bundle budgets. The dashboard is built/deployed. Chromium at 800×1096 and
800×1280 verified the page-1 ACC footer with all ten tiles and no scroll; a
synthetic History summary rendered its coverage and uncertain attribution.
Core size is 84,628/92,160 B and the shared warning chunk 46,069/46,080 B.
Unit syntax passed `systemd-analyze verify`.

The backend history attachment has been live since the broker restart of
2026-10-02 02:25 MDT. The earlier blocker was an agent sandbox that refused sudo;
the guarded command, for future broker changes, is:

```bash
cd /home/pi/dev/obd-things && python3 -m projects.vehicle_data.restart_broker
```

It refuses while awake. No inhibit was ended, no helper request was changed,
and no CAN traffic was sent for this work. Trips 67, 70, 71 and 72 were reduced
on 2026-10-02 (trip 67 from 15 full chunks, 213,123,565 compressed bytes) and
appear under History with their coverage and cancel attribution.

### Display receiver deployment (2026-09-29)

Deployment on 2026-09-29 at about 23:07Z used the guarded asleep broker restart.
The receiver entered listen-only reception with zero frames while asleep; all
three vehicle roles remained healthy/listen-only, the spare stayed down, no
inhibit was present, and every CAN TX counter was unchanged. Final offline
validation: 1,523 Python tests passed, 7 skipped, 1,354 subtests; 440 dashboard
tests passed including bundle budgets.

### Broker, recorder and dashboard deployments (2026-08-21 to 2026-09-20)

Deployment verified September 20: an externally performed broker restart at
20:22:54 UTC activated durable retention. The live snapshot reports persistent
last-readings storage with no error, recovered VVT oil temperature and radar
history are displayed, and the LAN web listener advertises passive voltage
acquisition enabled. This agent did not perform the restart or any CAN work.

Removal of the DTC browser's arm-token requirement (September 20, commit
`84d95f3`): no DTC scan was run while implementing the change.

Pre-drive investigation, 2026-09-06: an
[offline reproduction](../../projects/ecu_mapping/findings/promaster_2022/2026-09-06_broker_topology_refresh_diagnosis.md)
identified a separate source of false recorder ownership loss. A scheduled
voltage acquisition refresh sets `topology.usable` from the role's
`passive_ready` flag; legitimate broker-owned armed mode therefore makes that
topology false even while the helper and running evidence remain valid. The
recorder then rejects the refreshed status. This classification defect is
reproduced but not yet repaired; it is distinct from the already-deployed
exception-recovery fix below. No service or CAN state changed during diagnosis.

Live validation, 2026-09-06 13:47 MDT: the parked, ignition-on/engine-off check
returned `7F 22 12` for `F45C` and `62 06 9F 60` (89.6 °F) for `069F`, with
no session change. Exactly two C-CAN requests were sent; all roles returned
exact passive/ERROR-ACTIVE with zero errors, no inhibit, and unchanged
B-CAN/CAN-CH TX counts. The preceding stationary engine-running capture
independently contains 13 matching `069F` pairs, 75.2–80.6 °F, at 5.046–6.077
second intervals. The VVT metric became unavailable immediately after its
owner stopped. The manual ownership handoff also live-validated recorder
recovery: all raw role streams finalized with zero detected drops, the
capture-set wrapper remained incomplete, and the same daemon returned to
waiting with zero restarts. No service change or new deployment was needed.
Full [support and recovery evidence](../../projects/ecu_mapping/findings/promaster_2022/2026-09-05_drive_inventory_oil_candidates.md#september-6-live-support-and-recorder-recovery)
completes the pending validation below; `F45C` remains excluded from polling.

Deployment update, 2026-09-05 02:42 MDT: `3cc8c4f` repaired capture-error
propagation and deployed the fixed optional `069F` profile, broker metric,
history entry, and explicitly labeled VVT temperature card. Broker and recorder
are active/enabled with zero restarts; recorder is waiting with no `candump`
child, collector/historian are advancing, and both web listeners are active.
All three roles remained exact passive/ERROR-ACTIVE without an inhibit, and
TX stayed at 38,567/1,246/0. The van was asleep, so this deployment sent no
CAN frame and does not establish direct no-session `069F` support. The bounded
`F45C`/`069F` parked checker is prepared but awaits ignition-on/engine-off.
Focused compute job `20260905T083650Z-daae21e3` passed 132 tests and 76
subtests, including real capture cleanup and optional temperature cadence /
failure isolation. A broader pass had 211 successes and seven known
Pi-sandbox read-only-lock-path failures; it is not a full-suite pass. A real
Firefox render check showed 204.8 °F for a synthetic fresh VVT sample and a
dash at 16-second staleness, with no 800-pixel portrait overflow. Those
synthetic values were confined to the isolated browser and never published to
the broker or historian.

Deployment update, 2026-08-31 01:22 MDT: commit `bc8c583` bounded the drive
recorder's broker-status recovery and is pushed to `origin/master`. The failed
unit's 46-restart start-limit was cleared after the broker reported the van
asleep, no current active owner, both helpers idle/listen-only, and all three
roles exact passive. The recorder is active with zero restarts and reports
`waiting for reviewed broker active-drive ownership`; it has no `candump`
child while parked. C-CAN/B-CAN/CAN-CH stayed listen-only, ERROR-ACTIVE, and
error-free with unchanged TX counts 36,802/2,485/0, so recovery sent no CAN
frame. Focused remote validation passed 23 tests; broader recorder validation
passed 39 tests and seven subtests. The bounded branch still awaits natural
exercise during a future broker-owned drive interval.

Deployment update, 2026-08-30 23:18 MDT: the vehicle-state precedence and
supplemental-cache repair are live. Both restart gates observed the van asleep,
helpers idle/listen-only with no PID or restoration fault, and all three roles
exact passive. The broker primed history/health/DTC products in 1.09 seconds
before serving, then completed its first scheduled minute refresh while every
five-second probe snapshot returned HTTP 200. A deliberately excessive
15-way burst returned 125/125 HTTP 200 responses: 50 snapshots and 25 each for
history, health, and DTCs. Snapshot maximum latency was 2.32 seconds under that
burst and there were no 503s after increasing the bounded Unix accept backlog;
ordinary dashboard concurrency is substantially lower. Broker, LAN, and
Tailscale services are active with zero restarts, collector/historian are
advancing without error, and the supplemental cache is `ready` without error.
C-CAN/B-CAN/CAN-CH remain listen-only, ERROR-ACTIVE, and error-free. TX counts
were unchanged at 36,802/2,485/0, so deployment transmitted nothing. Remote
focused validation passed 210 tests and 77 subtests with only the already-known
stale dashboard-copy assertion excluded.

Deployment update, 2026-08-30 20:58 MDT: the consume-time permit-expiry
repair and module-scoped DTC descriptions are live. The restart gate observed
zero RPM, cleared/idle C-CAN and B-CAN helpers, exact passive interfaces, and
no restoration fault; residual post-key-off traffic still classified the van
as awake. After restart, broker plus LAN/Tailscale listeners are active with
zero restarts, both helpers remain idle/listen-only without a PID or fault,
and the collector and five-second historian are advancing without error. All
three vehicle roles remain classical CAN, listen-only, `restart-ms 0`, and
ERROR-ACTIVE with zero error/drop counters. TX packet counts were unchanged at
23,779/2,480/0 for C-CAN/B-CAN/CAN-CH, so deployment transmitted nothing. Both
web endpoints return the new cache-only DTC catalog: 53 of 55 displayed
module/code pairs have reviewed meanings; the two unresolved pairs disclose
only their standardized failure subtype. Remote focused validation passed 94
tests and 56 subtests. The no-TX consume-expiry retry still requires its first
engine-running live validation.

Deployment update, 2026-08-30: the host-latency/helper-detail repair and tablet
layout are live. Deployment occurred with the vehicle passively confirmed
asleep; the broker, LAN/Tailscale listeners, and three-role recorder are active
with zero restarts. C-CAN, B-CAN, and CAN-CH remain exact classical CAN,
listen-only, `restart-ms 0`, and ERROR-ACTIVE; restart TX deltas were exactly
`0/0/0` and current RX/TX error counters are zero. Both active helpers are idle
with no PID or restoration fault, the recorder is waiting, and SQLite
maintenance completed before both web endpoints returned HTTP 200. The focused
helper suite passed 76 tests and 52 subtests; the broad portable suite passed
1,093 tests and 710 subtests with four skips and only the known stale dashboard
copy assertion deliberately deselected. A later engine-running/top-of-hour
interval is still required to live-validate the new no-TX skipped-cycle path.

Deployment update, 2026-08-28: commit `d14d90a` installed the fixed B-CAN ICS
helper, starred candidate odometer card, broker auxiliary supervision, and
armed-B-CAN recorder companion. `van-telemetry` and `van-drive-recorder` were
restarted while the vehicle was asleep; both are active/enabled with zero
restarts. Broker status reports `auxiliary_drive.enabled=true`, idle,
listen-only, no helper PID or restoration fault, and the catalog exposes only
candidate-quality `vehicle.odometer` from `ics.did.2001`. All three vehicle
roles read back classical, listen-only, ERROR-ACTIVE, `restart-ms 0`, with zero
errors/drops and no operation inhibit. The LAN listener served the new
`ODOMETER*` card and discrepancy disclosure. No new CAN frame was transmitted
during deployment; the raw-CAN production helper and recorder-companion path
still require their first qualified engine-running validation.

Deployment update, 2026-08-21: the tracked role-aware
`van-telemetry.service` is installed, enabled from `multi-user.target`, and
active. Passive commissioning resolved C-CAN as `can0` at 500 kbit/s, B-CAN as
`can1` at 125 kbit/s, and CAN CH as `can2` at 500 kbit/s. All three read back as
classical CAN, FD off, listen-only, `restart-ms 0`, and ERROR-ACTIVE; the
unconnected spare was `can3` and remained down. TX and error counters were
zero. Those netdev names are the observed commissioning snapshot only and must
still be re-resolved from serial plus `dev_id` after any USB/hub change.

The telemetry web path is active over the configured LAN/Tailscale access,
`/api/telemetry-summary` reports the service running, and the SQLite historian
is writing. LAN remains cache-only. The Tailscale listener advertises the
locally armed fixed DTC job boundary; `van-dtc-batch.path` is active and its
oneshot worker is inactive until an exact request is queued. The temporary
commissioning override was removed, so the normal service has active-drive
enabled; because the vehicle remained asleep, the helper stayed idle and TX
remained zero during this passive deployment check. This run validates the
passive reconciler, web path, and historian, not a DTC batch.

Stationary active-drive commissioning completed later on 2026-08-21. The
engine-running interval remained armed for 146.66 seconds and added 438 C-CAN
TX packets (2.99/s), matching the fixed two-PCM-plus-one-rotating-TPMS
scheduler. Twenty-nine consecutive historian snapshots each retained fresh
generator duty, PCM current torque, all four TPMS pressures, RPM, oil pressure,
coolant temperature, transmission-oil temperature, and zero vehicle speed.
Generator duty ranged 26.782–91.168%; the high initial value coincided with the
owner's routine house-battery DC-DC charger being enabled, and duty fell after
the owner switched that load off a few seconds into the run. This was an
intentional normal-load transition, not warning evidence. RPM ranged
748–1,506 and oil pressure 30.168–34.809 psi; the four pressure reads were
58.1/56.1/76.8/77.2 psi (FL/FR/RR/RL). B-CAN and CAN CH remained independently
listen-only and healthy with zero TX throughout. After engine-off, the helper
and exclusive owner cleared, C-CAN returned to classical 500 kbit/s, FD off,
listen-only, `restart-ms 0`, ERROR-ACTIVE, and its TX counter stopped at 438.
No CAN error, drop, bus-off, USB event, service warning, restoration inhibit,
or restart was observed. This validates the deployed dual-USBCANFD active
arm/read/restore path under stationary idle; loaded driving behavior remains a
separate evidence question.

A 2026-08-21 historian repair made nested logical-role status authoritative
during broker startup and stopped treating a pre-reconciliation kernel
`canN` name as a durable interface role. On the first post-restart ingest it
closed the existing false `can0/interface_role_absent` interval without
deleting the two original startup samples or earlier gap history. After two
history cycles, coverage reported `current`, active interface gaps were empty,
SQLite `quick_check` returned `ok`, all three logical roles remained healthy,
and CAN TX/error counters remained zero.

The 2026-08-21 advisory/diagnostic deployment added the receive-only USB
kobject monitor, persisted warning episodes and data-quality events, queued
ntfy delivery, ECU-estimated crankshaft power, the raw `0x1F7` plausibility
gate, and the fixed DTC worker boundary. Post-restart validation found and
fixed one empty-aggregate history query exposed by the newly registered power
metric. The final `/v1/history` response is current with ten bounded trends and
one prior stationary trip; `/v1/health` reports no active episode, no USB or
data-quality incident, zero pending/failed notification rows, and the ntfy sink
enabled without error. The USB monitor is running with both expected serials,
five learned ancestor hubs, and no observed event. All three vehicle roles
remain listen-only/ERROR-ACTIVE with zero errors; TX counters remain
438/0/0, unchanged from stationary commissioning. No DTC request or test
notification was sent during deployment.

A 2026-08-24 historian performance repair retained the five-second raw
snapshot, rollup, advisory, persistence, and notification cadence while adding
two partial SQLite indexes for the actual hot queries. One serves newest-fresh
metric lookup without walking every newer stale cache copy; the other covers
the complete observation identity used to deduplicate rollups. Before the
repair, a parked 25-second sample measured the broker at 42.48% average CPU
with repeated 80–99% one-core bursts and 63.82 KiB/s writes. After additive
index migration and restart, the same sample measured 9.59% average CPU, a
30% maximum one-second sample, 20.62 KiB/s writes, and zero I/O delay. Both web
listeners returned HTTP 200, historian state remained running without error,
SQLite `quick_check` returned `ok`, and query plans selected the new indexes.
No CAN acquisition behavior, evidence rule, sampling interval, or notification
latency was relaxed.

### Mileage and oil-change records deployment (2026-09-16)

Oil-life percentage remains explicitly unavailable: an AlfaOBD status label
was observed, but its exact current-vehicle DID/scale has not been established.
See the [service-dashboard evidence review](../../projects/ecu_mapping/findings/promaster_2022/2026-09-16_service_dashboard_evidence.md).

Deployment verified 2026-09-16 MDT: memory API and shared form are live on LAN
and Tailscale. Startup recovered 53,725.617 mi from the dated September 15 ICS
historian observation. Browser verification shows 53,725.6 mi with its date
and "not live", an enabled save form, and no fabricated oil-change entry.
Portrait 800x1280 and landscape 1280x800 have no horizontal overflow or JS
errors. Remote job `20260917T011211Z-857b3e15` passed 144 tests and 53 subtests;
final maintenance job `20260917T011318Z-105ecf05` passed 16 tests and 7 subtests.
Asleep deployment added no CAN TX; all roles stayed passive/error-free.

### Radar alignment dashboard deployment (2026-09-16, 2026-09-20)

**Parked read support verified 2026-09-16 MDT:** `22 08 45` returned exact
`62 08 45 00 01 65 91 00 01 6E C3`, elevation +0.091537° and azimuth
+0.093891° under the existing inferred scale, without a session change.
The scoped owner verified passive restoration; evidence is recorded in the
radar DID map and `tmp/radar/dashboard-support-20260917.txt`. The helper's
commissioning flag is now enabled. Its full running cadence still requires
validation during an owner-controlled engine-running interval.

Deployment verified 2026-09-16 MDT: broker and LAN/Tailscale listeners restarted
with idle helpers and verified passive roles. Both angle metrics and bounded
summaries are exposed by the live snapshot. The support read added exactly two
C-CAN TX packets (request plus FlowControl); the subsequent restart added none.
All vehicle roles remained listen-only/ERROR-ACTIVE with zero RX/TX errors.
Focused final remote job `20260917T004133Z-1d77e2d8` passed 79 tests and 55
subtests. The one-off parked reading was not injected as live dashboard data.

Activation verified September 20 via the live snapshot: the broker restarted
outside this managed session at 20:22:54 UTC. Retained radar summaries and
last readings are now exposed with no reported storage errors. This verifies
historical recovery, not a new active radar polling interval.

### Portable regression runs (2026-08-25, 2026-09-18)

Full portable regression on 2026-09-18 passed **1,168 tests, 4 skips, and
773 subtests** on m4mac (`van_compute` job `20260918T171501Z-05fe09a6`),
with no test-selection exclusions. On 2026-09-27 the former static
frontend's asset tests were removed with it; `test_base_listener_serves_no_dashboard_page`
now checks that `web.py` alone serves only JSON (404 with CSP for `/`), and
the dashboard is covered by `tests/test_web_v2.py` and the node suite
(`npm test`, wrapped by `tests/test_dashboard_v2_node.py`).

The latest portable regression run, including the scheduling handoff,
attempt-start cadence, and the drive-recorder constructor regression test,
passed 1,043 tests with 4 skips and 692 subtests (`van_compute` job
`20260825T211110Z-3a6a1c3c`); focused local wake/handoff/route/COP tests also
passed. The enabled `van-drive-recorder` service was reset and restarted after
that constructor fix and reached its expected
`waiting for reviewed broker active-drive ownership` state without opening a
CAN capture.

### COP wake trials and scheduling repair (2026-08-25)

This behavior was corrected after the first real button trial on 2026-08-25.
The dashboard posted ON/OFF at `00:47:29/32` and again at `00:47:33/39`.
The first interval ended at the old three-second marker threshold; the second
could perform only one preflight check before disarm. No CAN attempt occurred
(`wake_count=0`, `last_attempt_at=null`, C-CAN TX zero), and the old idle branch
then erased the transient block reason. The explicit-activation debounce, fast
pre-TX retry, persistent block fields, and transition journal above are the
direct remediation. A service restart with COP off was subsequently verified
to remain idle and leave C-CAN TX at zero.

A longer live run on 2026-08-25 then exposed unfair scheduling: the broker's
two receive-side C-CAN leases repeatedly coincided with each 15-second COP due
time. Successful transactions themselves took about seven seconds, and the old
completion-based schedule added another 15; shared-lock collisions and
five-second generic retries extended some success intervals to 33 seconds. The
per-role shared/exclusive scheduling handoff and attempt-start cadence described
above directly address both causes while preserving every authoritative lock
and fail-closed gate.

The first deployment replaced role-lock `can_busy`/five-second retries with
roughly 500 ms scheduling retries and brought successive success intervals down
to 15.522, 15.998, 16.561, 15.472, and 15.501 seconds. The final
writer-preference gate removed even that probabilistic retry: four consecutive
live attempts started 15.004, 15.003, and 15.005 seconds apart, completed
successfully 14.805, 14.774, and 14.903 seconds apart, and recorded no blocked
transition. No post-deployment authoritative role-lock collision occurred.
C-CAN returned after every attempt as classical listen-only, ONE-SHOT off,
`restart-ms 0`, ERROR-ACTIVE, with zero errors and no inhibit. The broker
collector remained running.

### Historical pre-migration deployment record

Everything below this heading describes the last verified single-PCAN
deployment and its dated capture evidence. It is intentionally preserved for
provenance and rollback comparison; it is not an installation recipe for the
permanent roles. The current deployment record above is authoritative; the
material below must not be restored as an operational recipe.

Last verified 2026-08-04:

Guarded PCM current crankshaft torque was deployed at 03:14 MDT. The broker
catalog and LAN dashboard expose `engine.crankshaft_torque` from fixed physical
DID `06DA` in lb-ft while preserving the approximately-one-hertz
`generator.field_duty` path. Two later complete drive captures contain 8,514
changing `06DA` positives from -67.28 through 269.88 Nm, paired one-for-one
with their physical requests. A torque-only failure remains isolated for that
epoch and cannot terminate generator/TPMS collection or the broker-owned raw
drive recorder.

The merged coordinated active-drive and generator-duty code is installed and
the broker has been restarted on it. Active-drive collection is enabled and
the LAN dashboard's `generator.field_duty` route is verified end-to-end. The
first live engine-running interval on 2026-07-30 sustained fresh approximately
one-hertz `01A1` observations, initially 72.083% and then 100.000%, while all
four TPMS positions and the allowlisted broadcasts continued to refresh.
PCAN remained ERROR-ACTIVE with zero TX/RX errors or drops throughout the
checked interval.

The tracked `van-drive-recorder.service` is also installed, enabled at boot,
and active. It was deployed receive-only during an ongoing drive with
overlapping temporary `candump` coverage, without restarting the broker or
reconfiguring `can0`. Its hardened campaign
`broker-drive-20260731T001704814083` began at
`2026-07-31T00:17:04.935569Z`; the manifest records
`candump -L -D -d -r 16777216 can0`. The compressed full stream continued to
grow after the overlap recorder stopped; its first ten-minute full and
priority rotations finalized and passed zstd verification. The stream
contained local PCM
`18DA10F1` requests, `18DAF110` positives, RF Hub `18DAC7F1` requests, and
`18DAF1C7` positives. No `DROPCOUNT` marker appeared. During the same check,
the LAN dashboard returned HTTP 200, generator duty remained fresh at
approximately one hertz (47.516%, 49.243%, then 59.494%), and every TPMS value
remained fresh. Interface RX/TX error and drop counters were zero; the
cumulative arbitration-lost counter was one before and after deployment and
did not increase.

The campaign finalized successfully at `2026-07-31T01:09:26.666381Z` after
52 minutes 22 seconds. Six full and priority rotations were complete, with
8,514,259 full-stream frames, 4,256,864 priority-stream frames, zero detected
socket drops, no leftover partials, and `full_stream_complete=true`. The final
chunk still contained exactly 121 PCM requests/positives and 121 RF Hub
requests/positives. The terminal reason was the intended
`tracked_id_absent`: the last `0x2EF` was followed by the configured 20-second
key-off tail.

The recorder's `can0: interface down` stderr line coincided with the broker's
expected restoration transition; `candump -D` remained alive and the campaign
completed normally. Broker status then reported `restoration_failed=false`,
no active inhibit, and a usable C-CAN pins-6/14 topology. `can0` read back UP,
500 kbit/s, listen-only, ERROR-ACTIVE, with zero RX/TX error and drop counters.
The recorder daemon returned automatically to its broker-owned-drive wait with
no child `candump` process. This proves clean finalization and automatic
rearming-to-wait; creation of the next timestamped campaign necessarily awaits
the next qualified engine-running interval.

Two later engine-running intervals then exercised that rearm path end to end.
Campaigns `broker-drive-20260731T012751675165` and
`broker-drive-20260731T030218233898` started without manual recorder action and
successfully finalized after 4,862.603 and 4,000.368 seconds. Together with the
first hardened campaign, all 22 full/priority rotations are complete:
32,555,907 full-stream frames, 16,273,335 priority-stream frames, zero detected
socket drops, and no leftover partial. This is direct multi-leg evidence that
the installed service automatically primes each subsequent drive.

The 2026-08-01/02 campaigns `broker-drive-20260801T225441745239` and
`broker-drive-20260802T014258086240` add 23,227,794 full-stream frames across
142.6 minutes, 16 verified chunks, and zero socket drops. Offline physical-wire
accounting found 8,514 complete scheduler cycles: every `01A1`, `06DA`, and RF
Hub request received its expected positive response, with 3.605 ms median and
9.203 ms maximum PCM response latency. The three one-hertz diagnostic reads
add six extended frames per second, conservatively below 0.2% of the 500-kbit/s
link. Full provenance and the failed zero-frame B-CAN attempt are recorded in
the
[`broker-drive poll validation`](../../projects/ecu_mapping/findings/promaster_2022/2026-08-04_broker_drive_poll_validation.md).

A machine-local `10-can0-passive-baseline.conf` drop-in performs a guarded
passive interface preflight before broker startup; it leaves an already-correct
interface untouched and otherwise uses the locked passive bring-up path.

- As of 2026-08-11, `van-telemetry.service` is enabled from
  `sys-subsystem-net-devices-can0.device`, not `multi-user.target`. It binds to
  that device unit, so an absent PCAN leaves the telemetry stack inactive
  without blocking boot or retrying, appearance of `can0` starts the broker,
  and removal of `can0` stops it.
- `van-telemetry-web.service` and the separate machine-local Tailscale web
  service are installed but are not enabled independently at boot. Starting
  the device-activated broker pulls both listeners in through its wanted-unit
  relationships.
- `van-drive-recorder.service` is installed, enabled, and running. It is
  independent of the broker's service lifetime, waits safely when the broker is
  unavailable or not armed, and restarts on recorder failure with bounded
  systemd backoff.
- Starting the broker also pulls in the LAN listener. The LAN listener is
  `PartOf=van-telemetry.service`, so a broker restart restarts the listener
  rather than leaving it detached. The machine-local deployment applies the
  same lifecycle relationship to the Tailscale listener and adds it to the
  broker's wanted units. A deliberate broker stop therefore stops both web
  listeners, while a later broker start restores the complete installed web
  stack.
- The live broker registry exposes all four verified TPMS wheel metrics.
  `tpms-logger.service` is enabled and running, but the merged process detects
  the live broker and yields without taking a CAN lock or opening a diagnostic
  socket. The broker's coordinated active-drive owner polls TPMS alongside
  `01A1` while the engine-running gate holds.
- The broker is available only through
  `/run/van-telemetry/api.sock`, owned by the unprivileged `pi` user/group.
- The tracked web unit remains loopback-only. A machine-local systemd drop-in
  at
  `/etc/systemd/system/van-telemetry-web.service.d/10-lan.conf`
  deliberately adds `--allow-remote-bind` and binds one selected Ethernet
  address. The address is operational host configuration and is not tracked.
- Trusted devices on the van LAN use `http://vanpi.lan:8765/`. The service is
  unauthenticated, so it must not be port-forwarded or exposed beyond a trusted
  network.
- Trusted tailnet devices use a second cache-only listener bound to vanpi's
  specific Tailscale address on port `8765`. It is a separate machine-local
  unit so the LAN endpoint remains available and neither listener needs a
  wildcard bind. Tailnet access remains subject to Tailscale policy; the
  dashboard itself does not add authentication.
- The live web services omit `--allow-acquisitions`. Historically this blocked
  voltage acquisition POSTs. On September 20 the owner requested passive reads
  enabled by default, implemented in the parser with `--cache-only` as opt-out.
  An externally performed restart at 20:22:54 UTC subsequently activated the
  default; the LAN snapshot now advertises acquisition enabled. GETs/streams
  remain cache-only and wake requests remain blocked.
