# obd-things — agent instructions and knowledge index

This file is the Codex entry point for the repository. Treat tracked documentation as the
durable memory of the project: verify it before experimenting, and update it when new facts are
established. Do not leave important findings only in chat/session memory or code comments.

## Local private context

If `AGENTS.secret.md` exists beside this file, read it after this file whenever a task involves
machine-specific infrastructure, private owner resources, secret locations, local network access, or
offline compute workers. It is an intentionally untracked local companion; never stage, commit, quote,
or promote its private contents into tracked documentation. Tracked agent files may reference a
same-directory `AGENTS.secret.md` when private context is necessary, but must remain complete and safe
when that file is absent.

## Start every task here

1. Read `git status` and preserve all existing work. A dirty worktree may be an in-progress handoff,
   not disposable output; inspect the current status/diff rather than assuming a clean tree.
2. Read the root `README.md` for hardware topology, safety boundaries, data conventions, and the
   research-first workflow.
3. Read `docs/bus-map.md` before any CAN reverse-engineering. It is the master map for physical bus
   parameters, verified broadcast frames/decodes, wake/sleep behavior, and the UDS module summary.
4. Read the target project's `projects/<name>/README.md` before changing that project. These are
   handoff documents, not generic introductions. Follow any deeper handoff they name; radar work, for
   example, starts with `projects/radar/docs/AGENT_HANDOFF.md` and its ruled-out list.
5. For UDS addressing, use `lib/modules.py` as the executable source of truth. DID namespaces are
   per ECU; keep them in the relevant project map and never merge them into a global DID list.
6. Read `docs/agent-context.md` when planning diagnostics, operating live services, handling AlfaOBD
   data, or working outside a single well-documented project. It holds the cross-project constraints
   and environment facts.

For remaining dashboard mappings and live ACC settings, the September 22
[mapping assessment](projects/radar/findings/2026-09-22_acc_and_dashboard_mapping_outlook.md)
distinguishes unpopulated raw cluster inputs from unresolved signal decodes.
Radar alignment polling is validated. ACC set speed/state/gap and the lead
icon were subsequently mapped in the September 27–28 owner-referenced drives.
The [October 14 video validation](projects/radar/findings/2026-10-14_acc_distance_video.md)
confirms all four bars in both engaged families of `0x5A0` (indices 6–9 with
the lead icon, 10–13 without). The existing decoder is correct; 15 reviewed
video/raw-frame cases live in `tests/fixtures/acc_distance_video.json`, tested
through the public decoder by `tests/test_acc_video_reference.py`. Lead range
and relative speed remain unresolved. Related-platform DBCs are candidates only.

For the owner-reported October 1 collision and subsequent radar drift, start
with the [October 8 investigation](projects/radar/findings/2026-10-08_post_collision_alignment.md).
Raw replies and adaptive-engagement frames contradict treating the inferred
±1° reference as a firmware cutoff. The October 8 parked DTC scan returned
C1418-78 status `08` (history only); it does not validate physical alignment.
The successful 15-module scan reserved the existing cooperative handoffs before
calling the unchanged batch worker; the continuous display observers otherwise
hold shared C-CAN and B-CAN leases (B-CAN-targeting exclusive tools need `can_handoff.active_turn('b-can')`;
see the compass display contract). Verify current permissions before handing off a
command, and preserve every worker-side state, identity and restoration gate.

## Telemetry dashboard (one app, port 8765)

The repository has exactly one telemetry dashboard: the Preact app in
`projects/vehicle_data/dashboard/` (built into the gitignored `dist/`), served on port 8765 by
`projects/vehicle_data/web_v2.py` in `van-telemetry-web.service` (LAN via a machine-local drop-in)
and `van-telemetry-web-tailscale.service` (Tailscale, guarded DTC jobs).
The units (including the machine-local LAN drop-in) and the broker's drive helpers
(`drive_helper_launch.py`) run the vehicle_data programs as modules (`python3 -m
projects.vehicle_data.web_v2`), so module names must stay. `web.py` is `web_v2`'s base
class and provides the `/v1` JSON API. The MacBook-managed Van Dashboard reads
`http://192.168.6.103:8765/v1/snapshot`, so `/v1` routes must keep working. Start with
`projects/vehicle_data/README.md` section "Telemetry dashboard" and
`projects/vehicle_data/dashboard/docs/design.md`.
A frontend-only deploy (the dashboard build, no unit restart) may run at any time, including
while the van is on or being driven (owner authorization, 2026-11-14): it sends nothing on CAN
and restarts no service. Web-unit and broker restarts keep their own rules.

Dashboard screenshots always show realistic dummy data that showcases the features in view
(owner rule, 2026-10-21), whether they go in a README, a doc, a finding, a handoff or a report
to the owner. They never show the dashes of a parked van. Fill every visible tile with
values that agree with each other (instant mpg is speed ÷ fuel rate, power matches torque × RPM).
`dashboard/tools/demo_data.mjs` holds the scene and its consistency check.
`node --experimental-websocket tools/shoot.mjs --demo <url> <outdir>` (from `dashboard/`)
applies it before shooting each view. Extend the scene when a feature it doesn't cover is in view.
The tracked README set comes from a Playwright pair instead: `tools/demo_capture.mjs` writes the
setup (every non-GET request aborted, every data route answered from `demo_views.mjs`,
`demo_events.mjs` and `demo_assistant.mjs`, clock pinned) and `tools/readme_shots.playwright.js`
takes all 19 images. vanpi takes them with no Mac session: `node tools/readme_shots.mjs
[--only 01,05]` (from `dashboard/`; needs `npm ci`, the broker socket and internet for Roboto)
runs the pair in the system Chromium against a scratch build of the checkout, in the time zone and
locale the committed set shows. It refuses the capture if the listener saw a write or any data
route but the snapshot. It also stops when a page has no snapshot one settle period after loading:
a busy Pi (a backup, a compute job) starves Chromium, and the fixed waits would shoot pages half
loaded, so run it again when `uptime` is calm. Otherwise the shots and `capture.json` replace
`tmp/readme_screens/`. Look
at every image, then `--promote` copies them into `screenshots/` and refreshes their manifest
entries (`tools/screenshot_manifest.mjs`; the set's `captured_on` and `build` move only with all
19). Captions and `capture_method` stay hand-written. A Mac session can still run the pair in
browser_clean, in the Mac's own time zone and locale (their headers give the order). Retake all 19
when the capture host or browser changes, so the gallery isn't mixed. Both harnesses seed the
Drive sparklines with `tools/demo_sparklines.mjs`. `--only` replaces the whole `tmp/readme_screens/` folder, so run a full retake last, never before an `--only` run.
Caption every such image as illustrative demo data, and list tracked ones in
`dashboard/screenshots/manifest.json` (`tests/test_dashboard_screenshot_manifest.py` checks each
entry against its image). They are never drive evidence, and never show the full VIN or a real
location.
Dashboard colour tokens live in `dashboard/src/styles/palette.css`, `light.css` and `night.css`; `src/theme.js`, `theme.helpers.js`, `theme.config.js` and `sunTimes.js` own the persisted theme, Denver sun schedule and temporary DIM override.
Dashboard warning state/headings live in `dashboard/src/warningContext.js`;
formatted cards are lazy in `dashboard/src/app/warningCards.js`, and System
vehicle-state text lives in `dashboard/src/views/systemVehicle.helpers.js`.
ACC presentation on both Drive pages shares `dashboard/src/accDisplay.js`
and its pure `accDisplay.helpers.js` model, state vocabulary and text formatters.
Details must be verified, current
and timestamp-matched to the state from the same `0x5A0` observation.
Speeding colour and chime: `dashboard/src/overspeed.helpers.js` (pure rule),
`overspeed.js` (shared signal and app-wide chime effect) and `chime.js` (Web Audio).
`components/AccDistance.jsx` and `styles/acc-distance.css` render the selected
one-to-four-bar gap and, above it, the cluster's vehicle-ahead car icon; they are
display-only. Page 1's speed-limit sign between the Speed numeral and that gap readout is
`dashboard/src/views/SpeedLimitSign.jsx` with `styles/speed-limit-sign.css`.

Light telltales use `lighting.json` (shared source/field/metric contract),
`lighting.py` (fixed passive decoder and metric definitions), and the existing
C-CAN `display_receiver.py`; `display_contract.py` shares its fixed ID/DLC/source
allowlist with the broker without importing receive-thread ownership code.
Dashboard rendering is shared by both lazy Drive pages through
`dashboard/src/views/DriveFooter.jsx` (pager and compact icon-only lights),
`dashboard/src/components/LightIndicators.jsx`, its pure state helper and
`dashboard/src/styles/lighting.css`. `metric_types.py` owns the metric/source
dataclasses; `metrics.py` re-exports them and remains the public registry.

`projects/vehicle_data/broker_cli.py` owns the broker's arguments and defaults
(`broker.py` re-exports `build_parser` and the default paths).

Broker pure internals are split into `projects/vehicle_data/status_view.py`
(snapshot-only status builders), `vehicle_state.py` (passive evidence conclusions),
`wake_state.py` (pure parked-wake admission), and `helper_events.py`
(bus-parameterized status-event validation). `can_availability.py` latches
adapter evidence gaps without probing; `can_availability.json` is its shared
broker/dashboard vocabulary. Locks, clocks,
component calls and all helper/CAN lifecycle effects remain in `broker.py`.
`tests/test_broker_pure.py` pins status bytes and directly tests the bus-specific
helper contracts. `tests/broker_pure_oracle.py` captures generated helper/state
cases against whichever checkout `--repo-root` selects; compare old/new output
rather than keeping a frozen broker implementation in the permanent tests.

`projects/vehicle_data/restart_broker.py` (run `s restart_broker`) is the only sanctioned broker
restart: parked-only by default, `--while-running` for a restart with the van on. The latter
needs the broker's drive-helper hold, whose shared contract (path, timings, state vocabulary,
request validation) is `projects/vehicle_data/helper_hold.py`; the route exists only on the
broker's local socket. `helper_hold_control.py` is the broker's runtime side of the hold (its
lock, record and event, the supervisors' `StopWhenAny` stop condition, the request handling and
the `claimed_run` launch-claim cleanup); blocked-reason writes, supervisor stops and radar
admission stay in `broker.py`. The unit sets `KillMode=control-group`/`TimeoutStopSec=40` (a
crashed broker's helpers still get SIGTERM and the full timeout to restore; `mixed` would SIGKILL
them as soon as the broker exits); check with
`systemctl show -p KillMode,TimeoutStopUSec van-telemetry.service`. At startup the broker
assesses each vehicle role once, at its first conclusive reconciliation outcome (failed,
unavailable or busy outcomes stay pending), and inhibits (`vehicle-data-armed-at-startup-<role>`)
any role it finds armed with no owner, the trace a helper killed mid-restoration leaves. "No
owner" means no participating lock holder at observation time (the reconciler held the role and
channel locks); it does not rule out manual or out-of-tree activity. The fault is latched in
memory first, and no helper is admitted until its inhibit is on disk. The pure decision is
`projects/vehicle_data/armed_at_startup.py`. A person inspects the adapter, restores listen-only
and ends the inhibit. Costs, the 404 rule for a
broker without the hold control and the rolling-deploy hazard are in the vehicle-data README
section "Restarting the broker".

`projects/vehicle_data/helper_startup_grant.py` owns the private startup pipe
contract shared by the supervisor and both drive helpers. A `ready` event carries an
optional `capabilities` list only when the launch arguments asked for one (an older
supervisor accepts only the legacy keys). The helper waits
inside its protected session before any CAN ownership or interface effects;
the supervisor records every grant attempt before writing it. Only a reaped,
explicitly cancelled child that was never granted permission can omit its final
restoration event without triggering an inhibit. A child's own no-mutation
final remains valid. Post-grant missing or failed restoration retains the wildcard inhibit.
See the [startup cancellation finding](projects/vehicle_data/docs/2026-11-13_helper_startup_cancellation.md)
for evidence, compatibility, verification and activation status.

Radar Service Drive Alignment (routine `0x0251`) can be started from the dashboard
since 2026-10-10. It is actuation, opt-in per web listener
(`--enable-radar-service-alignment`), and had not been run on the vehicle when
written; the vehicle-data README section "Radar Service Drive Alignment from the
dashboard" is the contract. Where things live: `radar_service_transport.py`
(everything the feature can send: the five fixed frames and their replies, on
the `0845` poller's socket); `radar_service_alignment.py` (the contract shared
by helper and broker: event fields and limits, command line format; and the
helper's run state machine and stdin reader) with `radar_service_alignment.json`
(states, end reasons, path and request bodies shared with the dashboard);
`radar_drive_steps.py` (the radar part of a helper cycle: fresh evidence, gates
and permits for every radar send); `radar_service_control.py` (broker side:
helper flag and command pipe, run record, event validation, run log under
`tmp/radar/service_alignment/`); the web relay in `web.py`; and
`dashboard/src/dialogs/RadarCalibration{.jsx,.helpers.js}`. The run state is
not in `/v1/status`. `vehicle_speed.speed_mph` reads the already-decoded, bounded
vehicle-speed observation for service alignment and the drive DTC read
(`radar_service_alignment._speed_mph` is an alias of it).
`ServiceAlignment.run_attempted` is true once any run was created in the helper epoch;
`CommandReader.pending()` sees a queued command without consuming it.
`tests/radar_service_support.py` holds the scripted radar.
`RadarAlignmentPoller.receive_reply` skips up to four identifiable late DTC
answers in the first reply of 0845 and service-alignment exchanges, within the
original deadline; it never sends.

Shared pieces added with it (2026-10-11): `active_session_gates.py` holds the
C-CAN active-drive session's gates and the `SessionOutcome` both drive helpers
return (the B-CAN helper's own gates differ on purpose and stay in
`bcan_auxiliary.py`); `dashboard/src/dialogs/modalDialog.js` is the open/close
and focus behaviour of every dialog; `TelemetryWebHandler._read_json` in
`web.py` is the one JSON body reader for the listener's POST routes.

Radar alignment reference points (2026-10-12): the System radar card can show the
`0845` angles as the change since a saved point ("zero"). It is display
bookkeeping kept on the Pi; nothing reaches the radar. The vehicle-data README
section "Radar alignment reference points" is the contract. Where things live:
`radar_reference.py` (the points, their file `radar-references.json` beside the
reading history, and the local API) with `radar_reference.json` (path, sources
and request bodies shared with the dashboard); `RadarServiceControl` owns the
instance and hands it each completed run, whose first later reading becomes a
point; `dashboard/src/radarReference.js` (the request and wording shared by the
card and the dialog) and `dashboard/src/dialogs/RadarReference{.jsx,.helpers.js}`.
Shared pieces added with it: `http_common.exact_json` (exact request-body
check); `TelemetryWebHandler._owner_record_refused` in `web.py` (the same-origin
JSON gate for owner records, used by the oil-change and reference routes);
`dashboard/src/radarAim.js` now also declares the radar axes and the angle
format; `dashboard/src/dialogs/useController.js` creates a dialog's controller
once per mount; `dashboard/src/jsonReply.js` reads a fetch reply that must be one
JSON object.

`projects/vehicle_data/pcm_drive_step.py` schedules the optional oil-life and
barometric reads. One failed read disables that metric for the helper epoch.
The active session owns the gates and cleanup, and gives each read its own
transmit permit. `barometric_pressure.py` owns the metric and launch capability,
and `pcm_electrical.py` owns the fixed wire profile. The dashboard's
`src/pressureAltitude.helpers.js` converts the reading.
`components/PressureAltitude.jsx` renders it beside the compass in the shared
Drive footer.

Oil-life telemetry is enabled (owner activation 2026-10-03):
`engine.oil_life_remaining` is PCM DID `2185`, unsigned percent, polled at
most once per minute during qualified engine-running intervals. The Service
card retains dated readings after shutdown; service records never reset the
PCM. The helper's `--enable-oil-life` broker handshake protects rolling
deployments. See the vehicle-data README and the September 22 gear/oil-life
finding for validation, test and deployment evidence; do not inject the
manual 82% support-check result as a new live observation.

## Code layout

Offline fuel-consumption catalog research lives in
`projects/ecu_mapping/fuel_catalog.py` (`fuel-catalog-leads` compute task).
Its raw-preserving reports do not establish vehicle support; see the
October 12 fuel-economy finding linked from the ecu-mapping README.
The fuel-rate source is now the C-CAN `0x2ED` broadcast (strong candidate,
nominal `raw/512` L/h); start with the
[October 14 cluster-video finding](projects/ecu_mapping/findings/promaster_2022/2026-10-14_fuel_rate_cluster_video.md).
Since 2026-10-20 it is telemetry metric `engine.fuel_rate` (candidate, gal/h,
pump-matched ×1.18 in `lib/broadcast_signals.FUEL_RATE` since 2026-11-19, ×1.131 to
match the cluster before; see the [fuel-level finding](projects/ecu_mapping/findings/promaster_2022/2026-11-15_fuel_level_0x356.md)). `fuel_economy.py`
owns the metric definition and the estimated trip and 7/30-day economy added
to the history response; `history/running_totals.py` sums engine-running
samples per trip or window; `dashboard/src/fuelEconomy.helpers.js` formats the
Drive and History figures.
Compass direction is B-CAN `0x088`, DLC 5, byte3 bits 5–3 (N/NE/E/SE/S/SW/W/NW);
see the [owner route video](projects/ecu_mapping/findings/promaster_2022/2026-10-14_compass_direction_video.md)
and [compass display contract](projects/vehicle_data/docs/compass-display.md).
`compass.py`/`compass.json` own the decoder, metric and shared labels;
`compass_receiver.py` receives continuously on the B-CAN (a shared passive lease when the
auxiliary helper is not armed, a borrowed route beside it while it is; `display_route.py` holds the
lease admission and route check it shares with the C-CAN `display_receiver.py`), and
`display_receivers.py` coordinates it with the C-CAN receiver, including the B-CAN pause the broker
takes before claiming the auxiliary helper.
`display_contract.py` shares display metric definitions and pure callback
validation; locks and cache mutation remain in the broker. The source announces
changes only: retain the original receipt time, expire freshness after ten
seconds, and keep stale/restored letters slightly dimmed as the owner requested.
Frontend `compass.js`, `components/Compass.jsx` and `styles/compass.css` render
letters at the Drive footer right; `styles/night.css` owns the stronger Dim palette.
Fuel tank level is B-CAN `0x356` byte 0, percent (candidate; see the
[November 15 finding](projects/ecu_mapping/findings/promaster_2022/2026-11-15_fuel_level_0x356.md)).
`fuel_level.py`/`fuel_level.json` own its decoder, metric `fuel.tank_level` and contract; it rides the
same companion receiver as the compass, parked or driving (`bcan_companion.py` merges the two frame sets and decoders;
a decoder returning `None` means "understood, no value", which keeps the reading instead of ending
live evidence). Distance to empty (`fuel.range`, miles) is B-CAN `0x760` bytes 4-5 and has its own
`fuel_range.py`/`fuel_range.json` beside it; `bcan_companion.py` throttles both periodic readings. The
dashboard shows both in the page-2 fuel tile sub-line via `src/fuelLevel.js`.
Intake air temperature (`0x417`) and A/C high-side pressure (`0x41B`) are optional C-CAN broadcast
candidates (`engine.intake_air_temperature`, `hvac.ac_high_side_pressure`): decoders in
`lib/broadcast_signals.py`, registry rows in `projects/vehicle_data/intake_ac_metrics.py`, never part
of snapshot completeness, and read by the active-drive helper only when the broker sets
`VAN_TELEMETRY_INTAKE_AC_BROADCASTS=1` in its environment (an old broker rejects unknown sources and
would terminate the helper; an environment variable, unlike a flag, is ignored by an old helper). Page-2 tiles "Intake air" and "A/C high side" show them.
The fuel gauge that keeps counting below the van's 0 % (owner request 2026-11-19; contract in the
vehicle-data README section "Fuel gauge below empty") lives in `fuel_floor.json` /
`fuel_floor_contract.py` (every constant, shared with the dashboard), `fuel_floor_model.py` (pure
candidate, episode and floor rules), `fuel_floor_store.py` (the broker-owned `fuel-floor.json` record
beside `maintenance.json`: bounded queue, drain worker thread, throttled writes, reader copy, the
local `/v1/fuel-floor` routes) and `fuel_floor.py` (owner CLI `list|set|restore`). Receive and
publication threads only queue: `observe_fuel_tank_reading` (raw 0 included, from the companion
receiver's `tank_tap` fed by `receive_display_frames(observe=...)` after the route check) and
`_note_fuel_rate` (paired with its own snapshot's rpm); it exposes
`status.fuel_floor`, which the Drive page 2 tile reads through `dashboard/src/fuelFloor.helpers.js`.
`tools/candump_arrays.py` (`candump-id-arrays` compute task) saves finalized
candump logs as per-identifier numpy arrays for offline reference syncs.
`lib.reports.require_distinct_output` protects evidence inputs from report
destination aliases in the fuel and lighting research CLIs.
`projects/vehicle_data/pcm_support_profiles.py` owns the fixed temperature,
oil-life, barometric-pressure and injector support plans/decoders; `pcm_temperature_support.py`
retains the guarded parked CLI and all CAN ownership/restoration effects.

Old import paths remain as shims, so existing imports keep working.

- `projects/vehicle_data/historian.py` → facade over `history/`; `early_warning.py` → shim over
  `warning_engine/`; `api.py` → shim over `api_server.py`/`api_client.py`; broker status and
  helper-event logic live in `status_view.py`, `vehicle_state.py`, `helper_events.py`.
  Historian activity/regime decisions live in `history/trip_activity.py`.
- Bounded interface-history lookups live in `history/interface_queries.py`;
  additive query indexes are installed by `history/schema.py::_create_query_indexes`.
  `tools/telemetry_history_profile.py` (`telemetry-history-profile` compute task)
  profiles a finalized saved SQLite backup without live access. See the
  [broker CPU investigation](projects/vehicle_data/docs/broker-cpu.md) for evidence
  and current activation status.
- Shared helpers: `lib/candump_io.py`, `lib/capture_pipeline.py` (passive capture engine),
  `lib/broadcast_signals.py` (fixed broadcast decodes and frame IDs), `lib/reports.py`,
  `lib/cli_gates.py`, `lib/uds_session.py`, `lib/diagnostic_preflight.py`, `lib/timeutil.py`.
  `lib/netlink_interface_state.py`: `interface_state_netlink_or_ip` answers from one in-process
  `RTM_GETLINK` only inside a runtime-checked domain and otherwise returns or raises exactly what
  `canbus.interface_state` (`ip`) does; `read_netlink_link` is the pure read. The broker's
  `PassiveInterfaceManager` (built in `broker.py` `main`) reads through the wrapper; the broker's
  reconciler, its voltage backend and every other process keep `ip`. Only
  `tools/link_state_compare.py` and tests call the pure read. `lib/iproute2_link_print_config.py` is the per-call check of the host settings that change
  `ip`'s text for a CAN link (group 0's name from the iproute2 group file, a `link_can.so`
  plugin or `IP_LIB_DIR`); the wrapper answers from netlink only when it reports none. Its
  `parser_inert_token` is the one check that a name `ip` prints verbatim (group 0's name, a parent
  device, a CAN driver name) cannot start one of the `canbus` parser's patterns. `python3 -m tools.link_state_compare` compares `ip` with the pure read read-only on live
  interfaces. Measured effect and rollback: "Netlink link-state reads" in the
  [broker CPU investigation](projects/vehicle_data/docs/broker-cpu.md); the reviewed plan is in
  git history (`git log -- .agent/handoffs/broker-netlink-plan.md`).
- For future refactors, run the old-tree/new-tree output scripts in `tests/*_oracle.py`:
  - `tests/gate_oracle.py` records every `--execute`/`--confirm-*` path of 16 tools (882 runs,
    CAN/ADB/process boundaries replaced by a sentinel); compare two runs with `--compare OLD NEW`.
  - The others cover the capture pipeline, broker status/events, active-route effects and the
    advisory lifecycle.
  - Use `tools/warning_replay.py` against an exported history for evaluator changes. `lib/uds.py`, the safety core and the
  protected DDL (`history/schema.py::_create_schema`) were deliberately left unchanged.
  - A read-only history export for replays is at vanpi
    `tmp/vehicle_data/warning_replay/export-20261003.sqlite3`. It has no opened episodes, so pair
    it with the advisory lifecycle oracle.
- Running the tests on the Mac:
  - System Python lacks `can-isotp` and pytest, so use an isolated venv with both
    plus `numpy` (required by the signal-correlate tests). Install `cantools` for
    the optional signal-field cross-checks. Verify the venv still has its packages;
    shared scratch environments may be removed by another session.
  - Point `TMPDIR` at a path that isn't a symlink. The `test_required_mount_*` tests fail under
    macOS's symlinked `/var/folders` temp dir.
  - Gate and oracle runs need `tmp/` and `tmp/ecu_mapping/` in the checkout.
    For byte-identical gate captures, keep the interpreter and venv outside both
    target roots: the gate harness redirects module constants beneath a repo's
    `tmp/`, including interpreter paths if the runtime itself lives there.
- Deliberately not done:
  - Moving `active_drive` onto `acquire_active_bus_route`. It would change the lock order,
    parent/child role ownership, restore revalidation and the `ip` argv, so it needs its own
    design and on-vehicle validation.
  - Collapsing `projects/battery/*_voltage.py`. They use different transports.
  - Deriving the `format.js` unit tables from the catalog. It would change rendering.
- Known gate inconsistencies, left as they are by owner decision:
  - `dtc_batch.py` writes `job.json` before taking its non-blocking lock, so refused runs stay
    auditable.
  - `routine_scan` checks the session before the dry run; `did_sweep` checks it after
    `--execute`.
  - `ecu_discover` accepts session bytes 0x80–0xFF.
  - `live_data` and `ignition_triggered_passive_capture` exit 1 on a gate failure; the other
    tools exit 2.
  - The `alfaobd_controller` subcommands `observe`/`wait` and the campaign/catalog `audit`
    subcommands are ungated.
- Keep the recorder's 20 s idle timeout and `voltage_mon` running skip. After [O2](docs/history/vehicle-data-changelog.md#o1-and-o2-deployment-records-2026-10-0507)
  (`21523ec`) eight occupied POST slots can starve GETs and drive tests have not isolated GIL contention.
  `projects/battery/voltage_mon.sh` with no args requires the [Van Dashboard opt-in](projects/vehicle_data/README.md#existing-voltage-monitor)
  in `voltage_mon.py`. The passive collector in `projects/vehicle_data/can_runtime.py` checks B-CAN voltage only when C-CAN is silent.
- Low-battery pushes on the `NTFY_VOLTAGE_URL` topic have two producers, `voltage_mon.py` and the live broker (from passive
  readings, schedule on or off). `projects/battery/voltage_alerts.py` owns their shared limits, state file and alert lock;
  in `projects/vehicle_data/`, `passive_voltage.py` is the pure rule for which snapshots count and `voltage_notifier.py` the
  worker thread and ntfy helper launch, fed by `insights.py` after the vehicle rules. Contract:
  [vehicle-data README](projects/vehicle_data/README.md#low-battery-alerts-from-passive-readings).

## MacBook-managed `~/scripts` tree

`/home/pi/scripts` (equivalently `~/scripts`) is managed from Jacob's MacBook,
which pushes updates into that directory on vanpi. Treat the entire tree as
read-only deployment output on this machine.

- Do not create, edit, delete, format, or copy files under `/home/pi/scripts`,
  including `python-automation/` and `van-dashboard-preview/`.
- Read-only inspection is allowed when diagnosing the deployed dashboard.
- For dashboard changes, give the dashboard agent precise integration
  instructions or work in the authoritative MacBook source tree after its
  location is provided; never patch the vanpi deployment copy as the source of
  truth.
- Do not install or restart dashboard services based on a locally modified
  `~/scripts` file. A MacBook-managed deployment or explicit owner-directed
  emergency procedure must own that change.

Local edits can be overwritten by the next MacBook push and can create a
misleading split between deployed files and their authoritative source.

## Safe automated suite

`python3 run_tests.py` is the complete offline gate (Python 3.11+, Node 20+,
npm and Git): isolated dependency setup, full pytest including dashboard Node
tests, installed layout tests/scan and a scratch dashboard build. `repo-tests` still accepts
pytest filters and prepares dependencies, but omits the layout/build phases.
See [backend verification](docs/backend-layout.md) for setup, boundaries and
coverage limits. No test command authorizes vehicle or service activity.

On vanpi, the route depends on whether a Mac worker is up (a Pi-local compute suite job always
fails for sandbox reasons that say nothing about the change set):

1. Run `/home/pi/van_compute/scripts/van_compute.py available | jq .available`. `true` means a
   Mac worker heartbeat is under 45 s old, the same lease the broker uses to keep work off the Pi.
2. `true`: submit `/home/pi/van_compute/scripts/pi_compute.py run repo-full-suite --wait 60`
   (`repo-dashboard-suite` for the dashboard gate). It snapshots `/home/pi/dev/obd-things`
   unless given `--source-root <checkout>`, which a worktree needs. On a wait timeout use
   `pi_compute.py wait <id>` with the job's `id` field instead of resubmitting. Withdraw a
   suite job you no longer need with `pi_compute.py cancel <id>`, or submit with
   `--wait 60 --cancel-on-timeout` when you will not come back for it; a cancelled job shows
   `"state": "cancelled"` and `wait` exits 4 (van-compute release `7dff8425…` and later,
   2026-11-15).
3. `false`, or the job's `status` shows `"placement": "pi-local"`: cancel that job
   (`pi_compute.py cancel <id>`; a suite job on the Pi cannot pass), then run the suite
   directly from the checkout, outside the sandbox, below the telemetry broker's CPU and I/O priority:
   `nice -n 10 ionice -c2 -n7 python3 run_tests.py` (add `--dashboard` for the dashboard
   gate). Go no lower: at `nice -n 15 ionice -c3` and a load average of 18 a sub-second test
   child missed its 20 s hang guard, and the suite has about 70 such guards. The run needs
   the Pi's internet only when pip's or npm's user cache lacks a pinned package.

Below the full suite, the same rule holds for anything that installs packages or runs Node.
The Pi's SD-card root is the bottleneck: with many sessions open, the small writes of venv,
pip and npm setup pushed iowait to 25–46 % and the load average past 20 (2026-11-24). On
vanpi, while `available` is `true`:

- Any `run_tests.py` profile, filtered or not, goes to its compute task, because every profile
  builds a venv, pip-installs and runs `npm ci` before pytest. A filtered run is
  `pi_compute.py run repo-tests --arg tests/test_x.py --arg=-k --arg=<expr> --wait 1200 --stdout`
  (one `--arg` per pytest argument, `--arg=` for those starting with a dash). On vanpi with a
  Mac worker up, `run_tests.py` itself refuses (exit 3) and prints that command; `--local`
  runs it here anyway. Arguments the job can't reproduce (a path outside the checkout,
  `--lf`/`--sw` and other cache-state options, report files such as `--junitxml`) get a
  refusal that names them instead; use `--local` for those. Every Pi-local run, `--local` or Mac down, lowers itself to
  `nice 10`/`ionice -c2 -n7`.
- Dashboard npm and Node work (`npm ci`, `npm test`, `node --test`, `npm run build`, esbuild)
  goes to `pi_compute.py run dashboard-test-build --wait 900`: a pinned install without
  lifecycle scripts, the Node regressions and a build. That covers verification only: the task returns
  its build as a result and never writes the served `dist/`, so a frontend deploy (and anything
  else that must install or write live files here) still builds on the Pi, by its own procedure. Pytest modules that start Node
  (`DASHBOARD_PYTEST_TARGETS` in `run_tests.py`) need that install, so they go through
  `repo-tests` too.
- Plain `python3 -m pytest` on a few Python test files with no Node stays on the Pi, at
  `nice -n 10 ionice -c2 -n7`: it writes almost nothing and starts at once, while a
  `repo-tests` job spends about a minute on setup before pytest begins. Send it to
  `repo-tests` when it would take longer here than a `repo-tests` job's floor of about 100 s.
- The notes gate stays direct, as below. Codegen that runs through npm gets a compute task
  in `.van-compute.json` before it becomes routine; none exists in this repository yet.

When `available` is `false`, or a job lands `pi-local`, all of this runs here at that priority.
The measurements behind the split are in [backend verification](docs/backend-layout.md) section
"Targeted runs on vanpi".

A direct full run on vanpi takes 15–25 minutes, depending on what else the Pi is doing
(five passing runs on 2026-11-15; [backend verification](docs/backend-layout.md) section "Pi-local
placement" has the measurements). Don't start two suites at once on the Pi; check `uptime`
first.

Scoped gate **dashboard** (the global Code shape rule on scoped gates governs its use):

- Command: `python3 run_tests.py --dashboard`; on vanpi, compute task `repo-dashboard-suite`
  or the direct run, by the vanpi route above. It runs the same preparation,
  pytest over `DASHBOARD_PYTEST_TARGETS` (every test module that reads the dashboard,
  including `test_backend_contracts.py`'s package.json launch-target scan), the layout step
  and the scratch build.
- Covers: `projects/vehicle_data/dashboard/**` (`DASHBOARD_SCOPE` in `run_tests.py`).
- Excludes: `.py`, `.sh`, `.service`, `.socket` and `.timer` files anywhere in that folder
  (`DASHBOARD_EXCLUDED_SUFFIXES`), which repo-wide guards outside the gate scan. The gate's
  own runner and declaration
  (`run_tests.py`, `tests/test_run_tests.py`, this paragraph, the `repo-dashboard-suite`
  entry in `.van-compute.json`) lie outside its scope, so changing them runs the whole suite.
- Correctness: `tests/test_run_tests.py` fails when a test module names the dashboard
  folder without being listed. A new indirect reader (one that reaches dashboard files
  through a scan or helper, as `test_backend_contracts.py` does) must be added by hand.

Scoped gate **notes** (owner decision 2026-11-15: amending a finding or a doc does not run the
suite, which is expensive and reads none of these files):

- Command: `python3 -m pytest tests/test_notes_gate.py -q` from the repo root, run directly on
  any host with pytest. It takes seconds and needs no compute job.
- Covers: Markdown under `projects/*/findings/` and the root `docs/` (`NOTES_SCOPE` in that test).
- Excludes: every other file type in those folders (the JSON, CSV and logs beside a finding are
  fixtures and evidence that tests read), and Markdown elsewhere: `AGENTS.md` (the layout checker
  and contract tests read its Contracts table), README files and the dashboard's own docs.
- Correctness: the test fails when a Python test module's code names a Markdown file in scope
  (docstrings excepted). It is a text tripwire: a test that reaches these files through a helper
  must be caught by hand, and then the file leaves the scope or the gate runs that test.
- Without Git data (a compute source snapshot) the test lists the snapshot's own files, so
  every task that runs it (`repo-full-suite`, `repo-tests`) must carry `docs` and every
  `projects/*/findings` folder; `test_suite_tasks_carry_every_note_folder` checks that.
- The gate's declaration and test (`tests/test_notes_gate.py`, this paragraph) lie outside its
  scope.

Direct runs in one checkout serialize on `tmp/run_tests.lock`.

The three suite tasks declare the van-compute task cache `"cache": "obd-things-tests"`
(van-compute release `269b68d6…` and later, 2026-11-14): npm downloads persist per worker.
The cache is untrusted, evictable at any time and shared by every slot on a host, so nothing
may depend on its contents: npm verifies each tarball against the lockfile's integrity hashes.
The venv is always per run. When `XDG_CACHE_HOME` is set, as in these jobs, `run_tests.py` also
keeps pip's cache per run unless `PIP_CACHE_DIR` is already set, because `requirements-test.txt`
has ranges and no hashes; sharing pip's cache would need hash-locked requirements. With no
`XDG_CACHE_HOME` (a direct run from a shell) pip and npm use their per-user caches.

The three suite tasks pass only on a Mac worker (verified 2026-11-15). A job is placed
on the Pi only when every Mac lease has lapsed, and nothing forces Pi placement. There it
mounts the source read-only, so `run_tests.py` refuses it at once (exit 2, a setup error that
points here). It could not pass anyway: the sandbox has no network for pip and npm and caps
each process at 768 MiB of address space, which crashes `npm ci` and esbuild. Making it pass
is not planned, because the direct run above already passes on the Pi; see
[backend verification](docs/backend-layout.md) section "Pi-local placement".

A van-compute release without task caches fails any job that declares one, so
drop these declarations before rolling van-compute back. Clear the Pi copy with
`cd /home/pi/van_compute/current && /home/pi/van_compute/venv/bin/python -m van_compute.task_cache
clear obd-things-dde5f99d3c6fed63/obd-things-tests`; the Mac copy needs a Mac session.

The repo-owned checker has no `layout` baseline and is advisory.
`tests/test_backend_contracts.py` independently enforces library direction,
selected pure imports, declared launch targets and compute entry packaging.
Never rebaseline as part of a feature or to pass the suite.

Automatic USB drop recovery (`--enable-usb-drop-recovery`, in the installed broker unit since the owner-approved activation of 2026-11-23; remove the flag to switch it off) clears the broker's own two restoration latches at most once per boot; the [contract](projects/vehicle_data/docs/usb-drop-recovery.md) covers eligibility, bootstrap limits, install, verification and rollback. In `projects/vehicle_data/`, `usb_recovery.py` captures grant/armed/latch evidence and owns the collector transaction; `usb_recovery_contract.py`, `usb_recovery_model.py` and `usb_recovery_record.py` own vocabulary, pure decisions and durable bounded records respectively. `service_cgroup.py` checks for surviving privileged submitters, `lib/netdev_instance.py` identifies a netdev instance and USB enumeration, and `bound_link.py` checks the root-owned, digest-pinned installed `usb_recovery_link/vanpi-can-link-by-index` and verifies its index-addressed listen-only/down requests. `usb_recovery_probe_client.py` bounds the receive-only `usb_recovery_probe.py` child for each identity and RPM observation; it shares direct-child kill/reap with the link setter in `usb_recovery_child.py`. `usb_recovery_log.py` writes best-effort journal lines off the collector thread. Only `usb_recovery_link/install.sh install` updates the installed copy. `lib.can_operation_state.end_inhibits_if_exactly` compares the entire same-boot inhibit set and ends matching records under the writer lock. Other callers looking for a logical inhibit use `inhibit_is_for` to include a writer's lock-timeout wildcard.

vanpi's USB 2.0 block for the disk hub chain (2026-11-22) lives in
`projects/vehicle_data/usb2_block/`: the watcher program (the only writer) with its unit, and
`install.sh` (`status|install|uninstall`). The installed copies under `/etc` and
`/usr/local/sbin` are root-owned copies, so a change here takes effect only through
`install.sh install`. It keeps port 2 of the Pi's onboard USB 2.0 hub off so a fault in the disk
hub chain cannot take the CAN adapters' hub down with it; contract, evidence and undo are in
`docs/agent-context.md` section "USB 2.0 block for the disk hub chain".
`tests/test_usb2_disk_hub_off.py` runs the watcher against a scratch sysfs tree.

`projects/vehicle_data/recorder_storage.py` is the drive recorder's free-space gate: it waits out a
full EXFAT disk (state `storage_low`) and sends one alert; `van-drive-recorder-failed.service`
alerts when systemd gives up. `disk_fill_alerts.py` alerts at every GB below 16 GB free and names what
grew. Floors and recovery: vehicle-data README section "Low disk space".
`recording_retention.py` deletes the oldest automatic drive recordings above 42 GB, except cited ones and
an hour per month; [`docs/data-archive.md`](docs/data-archive.md) section "Drive recording retention" is the
contract. A recording that is evidence must be named in full in a tracked file (or in
`docs/recording-retention-pins.md`) to be safe.
`ntfy-sink.conf` makes the host's `ntfy-send` honour the caller's network limit (`notifications.py`).

`projects/vehicle_data/van_scan_cache.py` validates the harvested van-scan cache;
`dtc_cache_validation.py` holds what it shares with the parked-cache validator,
`parked_dtc_cache.py` (`DtcCacheValidationError`, `HEX_BYTE`, `timestamp_or_none`).
`advisory_dispatch.py` holds the notification dispatcher and sink protocol; `insights.py`
uses both modules and re-exports their names. The
dashboard's three-source diagnostic-code merge is `dashboard/src/views/dtcSources.helpers.js`.

Custom early warnings (owner request 2026-11-17) are the owner's threshold rules, defined in time
(hold, longest time between recordings, floor of separate readings) and evaluated as revision
`owner-threshold-v2`; `projects/vehicle_data/docs/custom-warnings.md` is the contract, with the
zero-saved-rules deploy precondition and the rollback. Where things live: `custom_warnings.json` with
`custom_warning_contract.py` (fields, limits, cap, form defaults, routes; shared with the dashboard),
`custom_warnings.py` (catalog, validation, evaluation, advice; holds are timed in `RuleHolds` on the
broker's monotonic clock, passed as `recording_clock` through `insights.ingest_snapshot`),
`custom_warning_file.py` (the rules file: tolerant read, one durable write per operation, removed
ids), `history/custom_rule_queries.py` (the one-recording readings query, a historian mixin).
`tests/custom_rule_history.py` is the real-historian fixture the custom-rule tests share. The plan
for the Add Early Warning form is `.agent/handoffs/early-warning-form.md`.

Ignored diagnostic codes (owner request 2026-11-16) are an owner record, display bookkeeping
that never clears a code or changes `/v1/diagnostics/dtcs`: `dtc_ignore.py` with `dtc_ignore.json`
(route, actions, the 500-code limit, note limits in characters and bytes, the audit-log bound;
shared with the dashboard), file `dtc-ignores.json` beside `maintenance.json`, served by the
broker and carried in `web_v2.build_summary` as `dtc_ignores`. A code's identity is
`(module_key, fca_display)`. The vehicle-data README section "Ignored diagnostic codes" is the
contract; `tests/test_dtc_ignore.py` covers it. Dashboard side: `src/dtcIgnore.js` and
`dtcIgnore.helpers.js` (the request and wording), `src/views/dtcCodes.helpers.js` (the Modules
filter and the Ignored group), `src/components/CodesCard.jsx` and `CodeList.jsx` (the card and
its accordion rows; `CodeList` takes `slots` for extra row actions and an extra row line).
`src/components/MultiSelect.jsx`, `Popover.jsx`, `Listbox.jsx` and `multiSelect.helpers.js` are
the reusable picker primitives (an empty selection means no filter; the popover opens in the
page flow because `.card` clips overlays).

DTC research ("research with AI" on every code, owner request 2026-11-16) is a Claude-only
partial milestone: Codex stays unavailable until its CLI's tool list can be verified web-only.
Start with `projects/vehicle_data/docs/dtc-research.md` (contract, deploy and activation runbook,
rollback) and the workstream note `.agent/handoffs/dtc-research.md` (decisions, threat model,
what is unverified). The advisor process owns the routes under `/v1/assistant/` (same
access-code gate as the warning chat), the records, the durable admission ledger and
reconciliation (`dtc_research*.py`, `research_worker_client.py`); the web-capable CLI runs only
in `van-telemetry-research.service` (`dtc_research_worker.py`, `research_runner.py`,
`research_cli*.py`, `research_attempts.py`, `research_memory.py`, `research_volume.py`,
`research_worker_facts.py`: the background CLI-identity hash and DNS lookups that keep the
worker's `/status` within about a second and hold the 300 s DNS freshness rule), from
research-owned pinned CLI copies, on a fixed-size volume, with no home directory, LAN, broker
or CAN access. `research_runner.Runner.guarded_run` is the only launch path;
`dtc_research_prompt.py` owns the VIN mask applied to every outgoing prompt; `model_cli_lock.py`
and `assistant_slot.py` keep a warning-chat CLI and a research CLI from running together.
`assistant_http.py` is both services' JSON reply on their Unix sockets (a caller that leaves is
one log line, never a traceback).
`dtc_research.json` is the vocabulary shared with the dashboard (`src/dtcResearch.helpers.js`,
`dialogs/DtcResearch{.jsx,.helpers.js}`, `components/ModelPicker.jsx`, `src/markdownLite.js`
with `components/MarkdownView.jsx` for model text, `src/assistantAccess.js` for the access code
both dialogs share). Research is offered on the dashboard only while the owner's research sign-in exists and
`research_cli_policy.json` records measured memory peaks for the installed Claude copy (measured
and activated for 2.1.325 on 2026-11-17; a different copy needs measuring again).

Promotional API credits for research (2026-11-18; deployed and live-checked 2026-11-19): research turns
bill an owner-installed Anthropic model API key first and fall back to the subscription; the contract (billing choice, ledger, balance
view, off switch, expiry, rollback procedure) is `projects/vehicle_data/docs/dtc-research.md`
section "Promotional API credits". Where things live: `api_credits.json` / `api_credits_contract.py`
(the one copy of `until`, the verified grant table, reasons, codes, routes, paths and limits; the
dashboard imports the JSON); worker side `api_credits.py` (pure: key reader, billing choice,
failure classifier, spend tally), `api_credits_ledger.py` (the durable ledger and latches),
`research_credits.py` (policy flag, key, ledger and the per-launch plan the runner settles; policy
flag `claude.api_credits.enabled` in `research_cli_policy.json`); advisor side
`dtc_research_launch.py` (the reserved/sent launch shape the fallback sends outside the manager lock), `dtc_research_fallback.py` (the counted subscription relaunch, cancel intent, pending fallback),
`dtc_research_pause.py` (rollback pause file, `drained`, admin routes), `dtc_research_admin.py`
(owner CLI for them), `api_credits_snapshot.py` (the Mac's balance snapshot, a disclosed copy of
`~/config/shared/promo-api/credits.py` `validate()`), `api_credits_view.py` (the pure view behind
`GET /v1/assistant/research/credits`), `dtc_research_log.py` (the advisor's one JSON log line);
`dtc_research_signin.py api-key` installs the key and `research_volume.mount_problem` is the mount
check both of its writers use; `lib.reports.atomic_json(fsync_dir=True)` makes a rename durable.
Dashboard: `src/apiCredits.js` (poller), `apiCredits.helpers.js` (text and model),
`components/ApiCreditsCard.jsx` and `styles/api-credits.css`. The admin routes are answered only on
the advisor's own socket and are never relayed.

Assistant pairing PIN (owner request 2026-11-17): a paired browser shows a one-time 6-digit PIN
(5 min, single use) that a new device types to receive the access code. `assistant_pairing.py`
with `assistant_pairing.json` (routes, limits, states shared with the dashboard) holds the PINs,
limits and the relay allowlist; `POST /v1/assistant/pairing/redeem` is the only assistant route
relayed without the code. `assistant_http.read_json_body` is the advisor's one request-body
reader. Dashboard: `src/assistantAccess.js` (strings, pure helpers), `src/assistantPairing.js`
(requests, PIN entry and panel controllers), `components/AssistantPairing.jsx` (PIN field) and
`components/PairAnotherDevice.jsx`, styled by `styles/assistant-pairing.css`. Contract:
`projects/vehicle_data/docs/warning-chat.md` section "Pairing another device".

Drive pages (2026-11-16): `src/tileHeat.helpers.js` holds the heat ranges (`TILE_HEAT`, alternator
field yellow → orange → red from 60 to 100 %, `--heat-*` tokens) that `components/Tile.jsx` mixes
for the numeral and `components/Sparkline.jsx` lays along the line's value axis above the range's
start (`src/sparkline.helpers.js` splits the line there); `src/paletteTokens.js` reads CSS tokens
for code that mixes colours itself. These are display rules, not warnings. `styles/drive-page1.css`
has page 1's RPM-over-Power stack and `styles/drive-radar.css` page 2's radar tile note.
`radar_alignment.py` records `parked` beside `drive` on each radar row (first value of a new
drive minus the last value before the park, absent when there is no earlier reading);
`src/radarAim.js` holds the shared parked-change text and tooltip. `src/fuelLevel.js` formats
page 2's Fuel tank tile. The sparklines are seeded once per page load (2026-11-17) from
`GET /v1/history/recent`: `history_recent.py` with `history_recent.json` (path, 15-minute window,
60-second buckets and the sparkline metric list, shared with the dashboard; `SPARK_METRICS` in
`src/app/rings.js` is derived from it) builds the product inside the broker's supplemental refresh
and serves it from memory. Its query ends at the last whole minute, never later: `metric_series`
rolls up every minute before its `end`. `src/historySeed.helpers.js` places the points by their age
on the Pi's clock and joins adjacent minutes; `src/app/historySeed.js` is the one-shot fetch. The
strokes use the `--spark-line` and `--heat-*` tokens.
Tapping a sparkline tile, a History trend or the Parked battery graph (owner request 2026-11-23)
opens the full chart dialog: spans 15 min (the browser ring, live; only for ring metrics) to 7 d
(history). `GET /v1/history/series?metric=&span=` serves the history spans from memory:
`history_series.py` with `history_series.json` (path, spans, buckets, refresh cadence). Metrics are
`history_recent.METRICS` plus `insights.history_metrics`. The products are computed in the broker's
supplemental refresh on the recorder thread, after its insert, each span only when its bucket
advances. The vehicle-data README section "History series route" is the contract. Dashboard:
`dialogs/Chart.jsx`, `components/ChartTarget.jsx` (the tap target outside tiles),
`src/chart.helpers.js` (ticks, model, request), `src/chartDraw.js` (canvas painter),
`styles/chart.css`; demo replies `tools/demo_series.mjs`.
`MIN_SPAN` lives in `src/sparkline.helpers.js` for both. Every `.tile__label` is
`components/TileLabel.jsx`: 21 px, shrunk toward 14 px only when the title would not fit on one
line (`src/tileLabel.helpers.js`, tokens in `styles/tile-label.css`).

The hourly drive DTC read (radar and BCM, one `19 02 8F` frame each, no flow control) is
enabled: the broker flag `--enable-drive-dtc-reads` is off by default, and
`projects/vehicle_data/systemd/van-telemetry.service` has passed it since `0b20684` (2026-12-13).
Its contract, gates, cadence, storage, dashboard rule, activation and rollback are in
[`projects/vehicle_data/docs/drive-dtc-read.md`](projects/vehicle_data/docs/drive-dtc-read.md).
Where things live: `drive_dtc.json` / `drive_dtc_contract.py` (vocabulary, timing, schedule,
frame parser, event validator); `drive_dtc_transport.py` (the only code that builds or sends
the two frames); `drive_dtc_watch.py` (receive-only foreign-tester watch);
`drive_dtc_steps.py` (the helper's per-cycle step and both hours);
`drive_dtc_launch.py` (what `active_drive.py` imports: arguments and the step, loading the
contract only when DTC arguments are present); `drive_dtc_budget.py` (the broker's durable launch budget);
`drive_dtc_control.py` (broker capability, cadence check, results writer); `drive_reads.py`
(validated `drive_reads` block of the DTC response); `dtc_response_fit.py` (keeps that
response under the transport limit by shedding the drive block, then the van block).

Automatic resume after a scan-tool stand-down (owner request 2026-11-23) is enabled: the broker flag
`--enable-scan-tool-resume` is off by default, and `projects/vehicle_data/systemd/van-telemetry.service`
passes it (owner go-ahead 2026-12-25). It has not been checked on the vehicle with a scan tool
connected. The contract, numbers, activation and rollback are in
[`projects/vehicle_data/docs/scan-tool-pause.md`](projects/vehicle_data/docs/scan-tool-pause.md).
Where things live in `projects/vehicle_data/`: `tester_request_filters.py` (the C-CAN tester-request
kernel filters, shared with `drive_dtc_watch.py`); `scan_tool_pause.py` with `scan_tool_pause.json`
(pure rules; every name and number, shared with the dashboard); `scan_tool_watch.py` (the
receive-only watch, no send path); `scan_tool_pause_control.py` (the broker's state machine, journal
lines and `active_drive.scan_tool_pause` status object, called from the collector thread). Tests:
`tests/test_scan_tool_pause.py` (replays `tests/fixtures/scan_tool_incident_20261123.json`),
`test_scan_tool_watch.py`, `test_scan_tool_pause_control.py` and `test_broker_scan_tool_pause.py`.
Dashboard: `dashboard/src/scanToolPause.helpers.js` (the Broker card's "Scan tool pause" row, built
from the JSON) and the `scan_tool_connected` wording in `src/views/system.helpers.js`.

## Backend ownership and dependency direction

`projects/vehicle_data/van_scan_pi_requests.py` owns the passive harvester’s fixed Pi request tables;
`van_scan_harvest.py` classifies captured exchanges using them.

Keep `lib/`, `tools/`, `live_data/` and `projects/` as the checkout packages.
`lib/signal_search_contract.py` owns the offline search bounds, evidence labels,
field record and legacy geometry shared by correlation and benchmarking.
`tools/signal_benchmark_policy.py` owns pure per-case validation/evaluation;
`tools/can_signal_benchmark.py` keeps manifest/report file access, provenance,
aggregation and the CLI. Original public imports remain available.

Records and pure decisions belong with their domain and must not import the
runtime, transports or storage they describe. Existing safety/lease/restore
owners keep their ordered effects. Public module entry paths and the `/v1` API
are compatibility contracts; grouping a filename prefix alone is insufficient.

## Contracts

Paths below are supported even when a caller is disabled. Python commands use
`python3 -m` from this checkout; compute workers package the source cohorts in
`.van-compute.json`. Keep wrappers until every supported host and rollback
caller has retired, with owner/callers/retirement stated in the wrapper header.

| Path | Caller | Owner |
| --- | --- | --- |
| `projects/vehicle_data/usb_recovery_link/vanpi-can-link-by-index` | bound_link via the root-owned installed copy | One index-only passive bring-up or down; install.sh manages the copy |
| `projects/vehicle_data/broker.py` | van-telemetry.service | Telemetry runtime and ordered CAN lifecycle |
| `projects/vehicle_data/web_v2.py` | Both van-telemetry-web listeners | Dashboard static serving and web.py /v1 API |
| `projects/vehicle_data/restart_broker.py` | Owner/agent CLI (`s restart_broker`) | Guarded `van-telemetry.service` restart: parked by default, `--while-running` through the helper hold |
| `projects/vehicle_data/drive_recorder.py` | van-drive-recorder.service | Receive-only broker drive recording |
| `projects/vehicle_data/recording_retention.py` | van-recording-retention.service | Drive recording size cap: the only deleter of recordings |
| `projects/vehicle_data/disk_fill_alerts.py` | van-disk-fill-alert.service | Free-space alerts for the recording disk |
| `projects/vehicle_data/active_drive.py` | Broker drive_helper_launch | C-CAN active-drive helper |
| `projects/vehicle_data/bcan_auxiliary.py` | Broker drive_helper_launch | B-CAN auxiliary helper |
| `projects/vehicle_data/cop_can_wake.py` | van-cop-can-wake.service | Fixed wake supervisor |
| `projects/vehicle_data/warning_chat.py` | van-telemetry-advisor.service | Advisory chat worker |
| `projects/vehicle_data/fuel_floor.py` | Owner CLI (`python3 -m projects.vehicle_data.fuel_floor list\|set\|restore`) | Below-empty fuel gauge floor, over the broker's local socket (the broker is the only writer) |
| `projects/vehicle_data/dtc_research_admin.py` | Owner CLI (research rollback procedure) | Pause, resume and `drained` on the advisor's local admin routes |
| `projects/vehicle_data/dtc_research_worker.py` | van-telemetry-research.service | DTC research worker: the only launcher of research CLIs |
| `projects/vehicle_data/van_scan_harvest.py` | van-scan-harvest.service | Completed-capture DTC harvest |
| `projects/vehicle_data/cruise_harvest.py` | van-cruise-harvest.service | Completed-capture cruise harvest |
| `projects/vehicle_data/cruise_summary.py` | cruise-summary-reduce compute task | Offline cruise summary |
| `projects/ecu_mapping/vonstar_service.py` | vonstar.service | Fixed-action vehicle-access API |
| `projects/ecu_mapping/rke_front_unlock.py` | vonstar.service preflight | Reviewed access operation |
| `projects/ecu_mapping/bcan_drive_recorder.py` | promaster-bcan-recorder.service | B-CAN recorder |
| `projects/ecu_mapping/fuel_catalog.py` | fuel-catalog-leads compute task | Offline catalog inventory |
| `projects/ecu_mapping/lighting_reference.py` | lighting-owner-reference compute task | Offline light reference comparison |
| `projects/ecu_mapping/canch_validation.py` | canch-fixed-candidate-validation compute task | Offline frozen-candidate checks |
| `projects/tpms/drive_sniff.py` | tpms-drivesniff.service | RF Hub sniffer |
| `projects/tpms/tpms_logger.py` | tpms-logger.service | RF Hub logger |
| `lib/can_handoff.py` | vonstar.service preflight | Cooperative role fairness |
| `lib/can_wake.py` | vonstar and van-cop-can-wake preflight | Fixed wake profiles and restoration |
| `tools/ignition_triggered_passive_capture.py` | promaster-mapping-drive.service | Gated passive capture |
| `tools/dtc_batch_request.py` | van-dtc-batch.service | Batch request worker |
| `tools/compute_retention.py` | obd-compute-retention.service and owner CLI | Thin adapter to the installed van-compute policy |
| `python3 -m tests.signal_benchmark_oracle` | Offline refactor verification against a selected checkout | Benchmark CLI/field preservation fixtures |
| `run_tests.py` | repo-full-suite, repo-dashboard-suite and repo-tests compute tasks; offline developer verification | Fail-fast Python/Node/layout/scratch-build gate |
| `tools/dashboard_build.py` | dashboard-test-build compute task | Scratch dashboard tests/build |
| `tools/telemetry_history_profile.py` | telemetry-history-profile compute task | Bounded offline history, fuel-economy and warning profiles from finalized SQLite backups |
| `tools/can_signal_benchmark.py` | Owner CLI and offline benchmark recipes | Benchmark file/provenance orchestration; pure rules in signal_benchmark_policy |
| `tools/can_timeseries_correlate.py` | CAN timeseries compute tasks | Offline scalar correlation |
| `tools/candump_diagnostic_wire.py` | Diagnostic wire compute tasks | Offline ISO-TP extraction |
| `tools/alfaobd_decode.py` | alfaobd-debug-decode compute task | Offline debug decode |
| `tools/alfaobd_gauge_join.py` | alfaobd-gauge-join compute task | Offline gauge/wire join |
| `tools/alfaobd_apk_db.py` | alfaobd-apk-extract compute task | Offline SQLite extraction |
| `tools/alfaobd_dat.py` | alfaobd-dat inventory/compare tasks | Offline cache records |
| `tools/alfaobd_gauges.py` | alfaobd-gauge-inventory compute task | Offline gauge inventory |
| `tools/alfaobd_catalog.py` | alfaobd-catalog-export compute task | Offline catalog export |
| `tools/alfaobd_java_arrays.py` | alfaobd-java-array-inventory task | Offline array inventory |
| `tools/dex_field_usage.py` | dex-field-usage compute task | Offline DEX field inventory |
| `tools/can_cross_bus_speed.py` | CAN cross-bus compute tasks | Offline speed correlation |
| `tools/can_event_window.py` | can-event-window compute task | Offline bounded frame windows |
| `tools/gear_ratio_lookup.py` | gear-ratio-lookup compute task | Offline ratio lookup |
| `tools/can_gear_ratio_analyze.py` | can-gear-ratio-analyze task | Offline ratio analysis |
| `tools/fca_hsql_decode.py` | fuel-fca-hsql-query compute task | Offline HSQL query |
| `tools/candump_arrays.py` | candump-id-arrays compute task | Offline per-identifier arrays |
| `projects/vehicle_data/dashboard/tools/build.mjs` | npm build/watch | Dashboard build owner |
| `projects/vehicle_data/dashboard/tools/measure.mjs` | npm measure | Browser measurement entry |
| `projects/vehicle_data/dashboard/test/` | npm test and Python suite | Dashboard regression fixtures |

## Running scripts (modules from the repo root, 2026-10-12)

No script carries a `sys.path` bootstrap. Run every vehicle/research program as a module from the repo root
(`cd /home/pi/dev/obd-things && python3 -m tools.dtc_scan --help`; `projects/x/y.py` is
`projects.x.y`). Running one by path fails with `No module named 'lib'`. Import siblings through
their package (`from projects.battery import bcan_voltage`), never by bare name. systemd units use
`-m` with `WorkingDirectory=/home/pi/dev/obd-things`, which `tests/test_service_units_start_modules.py`
enforces; code that starts another script passes `-m` and `cwd=REPO`. Compute tasks still name a
script path: both workers put the job's source root on `PYTHONPATH`.
A script that needs the repo root derives it itself, after its imports:
`REPO = Path(__file__).resolve().parents[N]` (N is its depth below the root). There is
deliberately no shared root module, so compute source bundles stay self-contained.
The standalone verification launchers `run_tests.py` and
`checks/check_layout.py` use the documented file commands in
[backend verification](docs/backend-layout.md); neither repairs `sys.path`.

## Data locations (imposed 2026-07-08; do not resurrect `dumps/` directories)

The offline CAN report CLI is `tools/can_workbench_report.py`; start with
`tools/can_workbench/README.md` for its manifest, pinned adapter contracts, and
verification record. It generates self-contained HTML plus JSON under this
checkout's `tmp/can_workbench/`, using saved inputs only. Field selections remain
investigation-local and do not replace the bus map or verified signal catalogue.
No dashboard/service integration or live CAN access is part of this component.

All machine-written output goes under `tmp/`, which is gitignored wholesale. Nothing a tool writes is
committed in place.

- `tmp/captures/` — raw candump logs and condition-named bus reference captures (`ccan/`, `bcan/`,
  and their `events/` subdirectories)
- `tmp/inventories/` — per-module identity, DTC, checkpointed DID, and routine reports
- `tmp/sweeps/` — completed DID compatibility text and `tools/signal_correlate.py` output
- `tmp/locks/` — advisory logical-role and resolved-channel lock files for participating CAN tools
- `tmp/<project>/` — project logger/tool output such as `tmp/radar/`, `tmp/battery/`, and `tmp/tpms/`

Cold, large, or completed machine evidence may live in the matching tree under
`/mnt/EXFAT512/obd-things/tmp/`. Read [`docs/data-archive.md`](docs/data-archive.md) before treating
a local symlink as missing data; compute history stays local. Verify the mount is the expected
writable EXFAT volume before relying on an archived path. Keep active locks, current service state,
small inventories, benchmark inputs, and artifacts requiring guaranteed access on the Pi.

Committing data is deliberate promotion: move selected evidence into
`projects/<project>/findings/`, beside the analysis that cites it, then commit it there. A file's
location answers whether it is intended to be tracked. New tools must default output under `tmp/` and
may offer an `--out-dir`-style override. See `README.md` section "Data convention" for the rationale.

## Keep durable knowledge synchronized

When verifying a new fact, update its canonical map in the same change and include provenance:

- broadcast frame, decode, or wake/sleep behavior → `docs/bus-map.md`
- ECU addressing, bus, or addressing note → `lib/modules.py`
- DID/service/routine behavior → the relevant project DID map or handoff
- operational campaign state or next step → the relevant project `README.md`

Do not re-derive facts already recorded in these sources. Prefer correcting the canonical source over
adding a competing summary elsewhere.

## Vehicle and live-system safety

- Default to passive/listen-only CAN work. Treat transmission, routines, IO control, coding, DTC
  clearing, and service changes as actuation; follow the root README's safety gates and obtain any
  owner authorization it requires.
- Before manual bus work, inspect the current broker and TPMS service state and
  coordinate the exact logical role in scope. Shared passive observers may
  coexist; stop only a non-cooperating owner or a process blocking the required
  exclusive role/channel lease, never an owner merely because another bus is
  in use. As of 2026-08-21 the role-aware `van-telemetry` unit is installed,
  enabled, and active as the normal passive reconciler/broker. Its active-drive
  feature is enabled, but commissioning occurred with the vehicle asleep, so no
  helper ran and no active CAN path was exercised. The installed
  `tpms-logger` unit matches the tracked role-aware fallback but remains
  disabled/inactive and has not been live-validated; do not start it without
  following its deployment handoff. Read `projects/tpms/README.md` section
  "TPMS logger and telemetry ownership" first because services and campaigns
  evolve.
- C-CAN RF Hub wake traffic can also wake BCM accessory rails and boot the dashcam. Account for this
  observer effect when interpreting parked captures; details live in `docs/bus-map.md`.
- Do not expose the full VIN in tracked output. Use the `OBD_VIN` environment variable where tools
  require it and mask the unique serial in committed material. Raw gitignored logs may contain it.
- Exact live hardware/service state is temporal. Inspect the interface, service, cron, and repository
  state before acting; do not rely solely on an older handoff date.
- Never modify or disable the user's crontab, cron daemon, or unrelated background services without
  explicit permission. Stopping an active participating CAN service for manual
  bus work is the documented exception; restarting or changing enablement still
  follows that service's current deployment handoff.

## Working preferences

- Work research-first at major diagnostic forks: check repo and local OEM resources, search current
  OEM procedures/TSBs and relevant tool behavior, and ask what hardware/access the user has before
  beginning low-level reverse-engineering.
- The van is the user's full-time home and office. Prefer in-place DIY work and tools the user can run;
  shop/dealer drop-off is effectively unavailable unless the user explicitly reconsiders it.

## Claude transition notes

`CLAUDE.md` points here so there is one canonical set of agent rules. Claude's `.claude/settings.local.json` contains historical local permission entries,
not project knowledge or authorization for Codex. Do not interpret those entries as permission to run
vehicle-affecting commands.
