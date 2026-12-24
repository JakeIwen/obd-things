# projects/radar — 2022 Promaster ACC radar (Bosch DASM / MRR1evo14F)

Reverse-engineering + alignment work for the forward-looking ACC/FCW radar. Its former
**vertical-misalignment fault (DTC C1418-78, ≈ −1.26° elevation)** was repaired in June.
An owner-reported October collision and new alignment drift are under investigation;
current ACC engagement does not establish correct alignment or FCW performance.
See the [October 8 saved-log analysis](findings/2026-10-08_post_collision_alignment.md):
horizontal drift began October 3 evening locally, vertical estimates later reached
−3.300°, and raw frames confirm adaptive engagement above 3° vertical and 1.3°
horizontal. The owner identifies the collision as October 1 evening Central;
the reported drive/short-drive/long-parking sequence closely matches trips 71–73,
with the large horizontal change on the next recorded drive after parking.
Exact impact timing remains unverified. The October 8 parked non-clearing scan
returned C1418-78 status `08` (confirmed history, no active/pending bit), unchanged
from September 24, and no horizontal-misalignment DTC. All 15 supported modules
answered and restored passive; PCM was skipped. Physical mounting inspection
remains the next diagnostic step; successful engagement and a parked scan do
not validate alignment during driving. See the same finding for exact evidence.
After the owner bent the bracket back, the October 11 drive (trip 87) returned
azimuth from −1.410° to −0.068° while elevation stayed at −3.766°. On the next
drive (trip 88) elevation held for another 50 minutes, then moved to about
−0.99° within ten minutes and ended at −0.948°. Either axis settles within
minutes once it starts; elevation waited 110 recorded minutes to start. The
vertical reading is still about 1.1° from its pre-collision value; see the
finding's "October 11 follow-up".

> **Start with [`docs/AGENT_HANDOFF.md`](docs/AGENT_HANDOFF.md)** for the resolved fault, ruled-out
> list, and `0x0251` evidence, but obey its 2026-08-20 topology warning: its PCAN/`can0` commands
> document the completed legacy campaign and are not current dual-USBCANFD instructions. Also read
> [`docs/oem/`](docs/oem/) (authoritative — trust over inference) and the repo-root
> [`README.md`](../../README.md) (current bus ownership + RESEARCH-FIRST method).

## ✅ RESOLVED (2026-06-27) — see `findings/adjustment_1_results_3.md`
C1418-78 is **cleared and ACC/FCW works again.** Path that fixed it: a **physical nudge** (~1.3°) brought
the −1.26° boresight back inside the radar's auto-align window (drive #1: −1.26°→+0.28°), then the **DIY
**Sign convention (owner-reported, corrected 2026-11-16):** that nudge **aimed the radar up by
about 1°**, and the stored elevation estimate moved from −1.26° up through zero. So a **positive
`0845` elevation means the radar is aimed higher than its calibration and is corrected by tilting it
down**; negative means aimed low, tilt up. The October 10 record of a downward tilt was wrong: it
did not account for the mount's pivot axis. The November 15 spacers were added on that wrong rule
and aimed the radar further up (see the October 8 finding's November follow-up). The dashboard's radar views print this
reading beside the elevation value (`dashboard/src/radarAim.js`). No left/right mapping has been
established for azimuth. Continued:
Service Drive Alignment** — `radar_acc_sda_drive.py --arm` started routine `0x0251`, held the session with
`3E`, and we drove steady ~40 mph ~17 min. The routine's **progress counter** (status byte[2], 0–100%) hit
100% and committed: DTC `0x8F`→`0x0E` (testFailed + warning cleared), held on the next drive. **Pure-UDS,
local, no wiTECH / no shop.** Below is the original investigation (kept for context).

## Original conclusion (kept for context — superseded by RESOLVED above)
The historical radar estimate was ≈ **−1.26°** alongside DTC C1418-78 and ACC/FCW off. The OEM fix is a
**dynamic "Service Drive Alignment" (SDA), NOT a static mirror** (that premise was a Giulia doc, ruled
out). The radar self-aligns small deviations while driving but only within a **limited window**; −1.26°
was historically interpreted as beyond it (a 2-hr highway drive did not move it).
October evidence does not support using that observation to establish a numerical
capture window or firmware shutoff threshold. The repair sequence was to re-seat/level the mount
to get back inside the window, then the SDA finishes it. **Van = home → no shop.** Full detail + decoded
DIDs in `findings/radar_acc_did_findings.md` and `docs/oem/`.

## Maintained runtime

**Service Drive Alignment from the dashboard (2026-10-10, not yet run on the vehicle).**
After the October collision the owner asked for a self-run SDA. Routine `0x0251` can now be
started, watched and stopped from the telemetry dashboard (System → Radar alignment → Drive
calibration…) on a listener started with `--enable-radar-service-alignment`. It runs inside the
broker's engine-running C-CAN helper with fixed frames, starts only with the van stationary, and
repeats the June 27 sequence. Design, gates and tests are in the vehicle-data README section
"Radar Service Drive Alignment from the dashboard"; code is
`projects/vehicle_data/radar_service_alignment.py`. The deleted `radar_acc_sda_drive.py` is not
restored. The first run is the on-vehicle validation: review
`tmp/radar/service_alignment/*.jsonl` and the drive recorder's C-CAN capture afterwards, and record
the `31 01`/`31 02` reply shapes in `findings/did_map.md`. The OEM order still applies: inspect
mounting before calibrating.

**Reference points on the dashboard (2026-10-12).** The System radar card can be zeroed at the
current `0845` angles and then shows the change since that point; every earlier reference stays
selectable, and each completed Service Drive Alignment saves the first angles read after it. This
is display bookkeeping kept on the Pi (`projects/vehicle_data/radar_reference.py`). It sends
nothing to the radar and does not change what the radar reports or how it is calibrated. Contract:
vehicle-data README section "Radar alignment reference points".

The telemetry dashboard now has an always-visible alignment panel backed by
`projects/vehicle_data/radar_alignment.py` (2026-09-16). It displays candidate
stored `0845` elevation/azimuth and trailing one/five/thirty-minute sample averages and the signed change over the current drive.
The +/-1 degree band is an approximate monitoring reference, not a verified
firmware trip threshold; the signed microdegree scaling remains inferred.
The instantaneous `0841` pitch signal is not used for this band.

The fixed no-session `0845` read was commissioned parked on 2026-09-16 MDT:
elevation +0.091537°, azimuth +0.093891°, exact response and passive restoration.
The helper reads no more often than once per ten seconds during qualified
engine-running intervals. September 21 drive evidence, analyzed September 22,
contains 85 complete replies in two sampled chunks at 10.107–11.149-second
request intervals alongside PCM telemetry. See the
[dashboard/ACC mapping outlook](findings/2026-09-22_acc_and_dashboard_mapping_outlook.md)
for provenance, remaining dashboard gaps, and the read-only ACC settings plan.
Set speed, selected gap, engagement state and the lead-vehicle icon were
mapped separately from alignment in the September 27–28 owner-referenced
drives. The [October 14 owner video](findings/2026-10-14_acc_distance_video.md)
independently confirms all four distance bars with and without a lead icon;
the existing telemetry decoder needs no correction. That finding includes
the byte table, video/CAN timing limits and regression fixture. Actual lead
range and relative speed remain unmapped. Unlike the historical
viewer, it does not change diagnostic session or send TesterPresent. See the
[radar deployment record](../../docs/history/vehicle-data-changelog.md#radar-alignment-dashboard-deployment-2026-09-16-2026-09-20)
and the DID map for provenance.

`radar_acc_live.py` is the only maintained radar-specific executable. Direct
mode is dry-run by default. Its gated live mode uses the shared scoped route
owner: it resolves C-CAN from USB identity, arms only while it owns the logical
role and channel, and restores the exact passive state. It is parked-only and
changes to session `03`, so every printed vehicle/session/routine confirmation
is mandatory. `--follow [csv]` is bus-free and only tails an existing historical
CSV; it neither starts a logger nor proves the file is fresh.

| script | what | writes |
|---|---|---|
| `radar_acc_live.py` | dry-run-first bounded parked direct view, or bus-free historical CSV follow | — |

The former baseline/drive logger, cron supervisor, DID hunt, perturbation
monitor, and both `0x0251` actuation scripts were retired and deleted after the
fault was resolved. Their filenames remain in dated findings solely to identify
how the evidence was produced. Do not recreate them from git history as a
current alignment workflow.

Generic discovery tools (`tools/did_sweep.py`, `routine_scan.py`, `uds_send.py`, `signal_correlate.py`)
live at the repo root and take the module key `radar_acc`.

## Subdirs
- `docs/` — `AGENT_HANDOFF.md` (read first), `radar_acc_handoff.md` (original investigation),
  `radar_acc_alfaobd_bugreport.md` (AlfaOBD mis-mapping evidence).
  - `docs/oem/` — **OEM / authoritative sources** (FCA STAR TSB for C1418-78, etc.); trust over our
    inferred findings. The TSB says C1418-78 is a seating/bumper-contact fault → fix mechanics, then calibrate.
- `findings/` — `did_map.md` (**canonical map of all 56 DIDs + sessions/security/routines/DTCs**),
  `radar_acc_did_findings.md` (narrative/analysis: angle scaling, 0x0251 mechanics, drive results),
  plus promoted captures (`radar_acc_did_sweep.txt`/`.log`, `sda_20260627_225708.csv`).

**Safety:** the dedicated radar actuators no longer exist. Generic gated
`tools/uds_send.py` can still construct arbitrary authorized payloads; that
capability is not authorization to repeat alignment. Read the root README's
Safety & liability section before any live diagnostic use.
