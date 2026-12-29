# Promaster bus map — master reference

2022 Ram Promaster (VIN 3C6LRVDG4NE######). Verified facts, explicit candidates, and remaining
unknowns are labeled with their confidence/provenance below. This is the single place to learn
what is already mapped on each bus before starting new reverse-engineering.

> **Maintenance rule:** when you verify a new broadcast frame, decode, or wake behavior, add it
> here **in the same change** — with its provenance (which capture/finding proved it) and a
> confidence note. A fact that lives only in a session's memory or a code constant is a fact the
> next agent can't find. Module *addressing* is the exception: its source of truth is
> `lib/modules.py` (tools execute it, so it can't silently drift) — this doc only summarizes it.

Provenance shorthand: capture logs live under `tmp/captures/` (bus-state reference captures
`ccan/`, `bcan/`, each with a `wake_from_*` set in `events/`). Committed evidence lives in
`projects/<x>/findings/`.

---

## Physical buses

| bus | rate | where | access | notes |
|---|---|---|---|---|
| **C-CAN / HS-CAN** | 500 kbit/s | OBD pins **6/14** | permanent Board A CAN1 role through the **SGW bypass** internal-C-CAN tap | Powertrain + diagnostics. The bypass is why UDS reaches gated modules; legislated OBD-II Mode 01 PIDs do not route through it. Historical PCAN work on this same pair remains valid provenance, not the current interface-selection method. |
| **B-CAN / CAN IHS** | **125 kbit/s, live-verified** | DLC pins **3/11** (OEM: CAN IHS +/−) | permanent Board A CAN2 role through the B-CAN leg of the labeled pigtail | Comfort/body effects and the signature set were captured listen-only with zero RX errors on 2026-07-20 using the former PCAN workflow. The owner confirmed the pigtail directly selects the documented pair; the DIY yellow adapter has never been used on this van. AlfaOBD independently renders catalog adapter `6` as `MS-CAN BLUE`; a 2026-07-21 pass verified four of its eight 29-bit diagnostic targets and left four unresolved. [Evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_bcan_live_ecu_discovery.md). |
| **CAN CH / second high-speed CAN** | **500 kbit/s, live-verified** | DLC pins **12/13** (OEM: CAN CH +/−) | permanent Board B CAN1 role through the grey 12/13 adapter | A 2026-07-25 passive PCAN capture at 500 kbit/s had zero TX/RX errors while AlfaOBD independently completed identification/DTC reads from installed ABS (`0x28`), EPS (`0x30`), HALF (`0x31`), and ORC (`0xC0`). That PCAN/grey-adapter setup is historical provenance for this permanent role. Addresses `0x26` PAM and `0xA0` park assist remain configured absent/unverified. [Evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-25_canch_live_verification.md). |

### Installed dual-USBCANFD role map

The permanent three-tap installation uses two dual-channel can-module.com
USBCANFD adapters (`gs_usb`, USB VID:PID `1d50:606f`). Linux `canN` numbers are
enumeration order and are **not** an identity. Resolve each channel by the
adapter USB serial plus `dev_id`:

| logical role | adapter serial | `dev_id` / connector | vehicle pair | policy |
|---|---|---|---|---|
| C-CAN | `207C3384413250013` | `0` / CAN1 | 6/14 | classical CAN, 500 kbit/s, listen-only by default |
| B-CAN | `207C3384413250013` | `1` / CAN2 | 3/11 | classical CAN, 125 kbit/s, listen-only by default |
| CAN CH | `207E33A4413250013` | `0` / CAN1 | 12/13 | classical CAN, 500 kbit/s, listen-only by default |
| unused spare | `207E33A4413250013` | `1` / CAN2 | none | keep down |

All four red on-board termination jumpers are removed: the three taps join
already-terminated vehicle networks and the unused channel adds no terminator.
Although the adapters support CAN FD, all three exposed ProMaster buses above
are configured as **classical CAN with FD off**. The product insert supplied by
the owner established the connector/pin conventions; the exact four
serial/`dev_id` identities were re-read from vanpi sysfs on 2026-08-20. During
the 2026-08-21 live commissioning they resolved as C-CAN `can0`, B-CAN `can1`,
CAN CH `can2`, and spare `can3`, but software must not save or infer that
ordering after a USB/hub reset. The executable role
specifications live in `lib/vehicle_can_roles.py`; the fail-closed resolver is
`lib/can_role_resolver.py`, and the broker's passive role manager is
`projects/vehicle_data/can_interfaces.py`.

The installed, enabled, and active dual-USBCANFD vehicle-data reconciler brings
the three vehicle roles up as **classical CAN, FD off, passive (listen-only),
restart-ms 0**. Its 2026-08-21 passive readback verified C-CAN at 500 kbit/s,
B-CAN at 125 kbit/s, and CAN CH at 500 kbit/s, all ERROR-ACTIVE, while the spare
remained down; TX and error counters were zero. The normal active-drive feature
was then enabled, but the vehicle remained asleep, so no helper ran and TX
remained zero. That commissioning therefore validates passive routing and link
policy, not an active diagnostic interval. Current service details are tracked
in `projects/vehicle_data/README.md`.

The single-PCAN bring-up script is retired and removed; do not recreate its
fixed-interface or cable-switching workflow on these permanent roles. The
broker's guarded active-drive helper is currently the reviewed armer for its
resolved C-CAN role. Generic live inventory tools use a separate scoped
role-aware armer and restore before returning; there is no command that leaves
a bus armed. The multi-module DTC planner/importer itself remains CAN-free and
cannot run a live scan.

The DLC pin names above come from local OEM diagram `2022_VF_EN_18-000-000`, revision 2064:
`/home/pi/dev/ram_2022_GAS/diagrams/systems/data_link_connector.html`. That source establishes
physical topology, not bitrate. Its companion CAN C/CH/IHS topology diagrams identify attached
modules. The labeled pigtail plus the 2026-07-20 passive captures tie CAN IHS/B-CAN to pins
3/11 at 125 kbit/s; the 2026-07-25 grey-adapter capture independently ties CAN CH to pins
12/13 at 500 kbit/s.

[AlfaOBD's current hardware guide](https://alfaobd.com/) independently identifies pins 12/13 as
the second high-speed CAN bus for 2022+ ProMaster and describes the supported PowerNet/CUSW layout
as high-speed CAN on 6/14 plus middle-speed CAN on 3/11. Its
[vehicle table](https://www.alfaobd.com/supported_cars.html) specifically assigns the grey
second-high-speed adapter to `RAM PRO MASTER (VF) 2022+`, rather than the yellow adapter used by
pre-2022 VF. This is strong diagnostic-tool-vendor provenance for bus class and adapter routing.
The 3/11 rate is independently live-verified at 125 kbit/s, and the later 12/13 capture independently
established 500 kbit/s plus four installed diagnostic endpoints.

The exact-vehicle OEM `COMMUNICATION / CAN BUS DESCRIPTION` at
`/home/pi/dev/ram_2022_GAS/data_pages/article/63088/guid/na-cr22vf-GUID-4C3C4E91-36D8-4B2A-A666-DF07A5921AF8_html.html`
explicitly calls CAN-C **500K** and CAN-B **50K**. Its layout uses additional branch labels
(`C-1` through `C-8` and `BH`) while the DLC diagram says CAN C/CH/IHS. The document's 50K statement
therefore describes a differently named internal branch or conflicts with the exposed DLC branch; it
does **not** override the live 125-kbit/s measurement on pins 3/11. The related-platform 50-kbit/s lead
is retained as historical research context, not as the current survey plan, in
[`2026-07-19_related_platform_bus_leads.md`](../projects/ecu_mapping/findings/promaster_2022/2026-07-19_related_platform_bus_leads.md).

---

## UDS modules (addressing → `lib/modules.py` is source of truth)

29-bit ISO-TP normal-fixed unless noted. This table adds the bus + operational quirks the
registry can't hold; keep the addresses in sync with `lib/modules.py`.

| key | module | bus | TX → RX | quirks |
|---|---|---|---|---|
| `radar_acc` | Bosch ACC radar (DASM / MRR1evo) | C-CAN | `18DA2AF1` → `18DAF12A` | ACKs our frames even with ignition cut mid-sweep. Speed only via DID `0x1002` (no OBD PIDs behind SGW). |
| `pcm` | Powertrain Control Module (3.6L Pentastar) | C-CAN | `18DA10F1` → `18DAF110` | Fixed-DLC-8 padded `10 92 → 50 92`, then `1A 87 → 5A 87` containing `68532157AI`, was independently verified while idling on 2026-07-21. AlfaOBD repeated the positive `50 92` ignition-on/engine-off on 2026-07-22; the identical Alfa profile/setup timed out while ignition was asleep and succeeded after rearm. The 2026-07-26 simultaneous Plots/wire campaign mapped eleven runtime DIDs, including oil pressure `022A`, coolant `011D`, and signed current torque `06DA`. A 2026-07-30 direct follow-up returned `62 01 A1 80 00` twice for padded physical `22 01A1` with no explicit session change; this is generator field-command duty at `u16be x 100 / 32768`, not current or temperature. |
| `rf_hub` | RF Hub (Continental) — TPMS/RKE | C-CAN | `18DAC7F1` → `18DAF1C7` | **Answers with ignition OFF** (battery-powered RKE receiver). |
| `tcm` | ZF 948TE transmission controller | C-CAN | `18DA18F1` → `18DAF118` | Live identity on 2026-07-19: `F187=46342086`, `F194/F132=68532161AF`, `F192=ES11-1065 D`. The 2026-09-24 passive in-vehicle-client observation found UDS `22 211B–2132`, `2136–213E`, and `026B` (100 B) positive; `211F–212E`/`213B–213E` are learned clutch-fill/adaptation values ([evidence](../projects/ecu_mapping/findings/promaster_2022/2026-09-24_in_vehicle_f1_scan.md#tcm-0x18--per-ecu-results)). |
| `shifter` | SILATECH electronic shifter | C-CAN | `18DA1FF1` → `18DAF11F` | Live identity on 2026-07-19: `F187=P7FK46LXHAD`, `F188/F194=AGSM637FCA`. |
| `bcm_ccan` | Body Control Module, C-CAN endpoint | C-CAN | `18DA40F1` → `18DAF140` | Live identity on 2026-07-19: `F187=68524831AF`, `F192=BC637M.0001`; actuation remains power-mode gated. |
| `cluster` | Marelli Instrument Panel Cluster (IPC) | C-CAN | `18DA60F1` → `18DAF160` | Live identity on 2026-07-19: `F187=68517084AD`, `F192=50019990002`. FCA's [NHTSA Part 573 filing](https://downloads.regulations.gov/NHTSA-2023-0046-0001/attachment_1.pdf) identifies `68517084AD` as the Marelli IPC. |
| `telematics` | Global Telematics Box Module (TBM2) | C-CAN | `18DAC6F1` → `18DAF1C6` | Live identity on 2026-07-19: `F132=68510377AC`, `F192=TBM200A11P`. The TBM string, exact-part [Mopar catalog supersession](https://www.moparpartsgiant.com/parts/mopar-module-telematics~68647858aa.html), and exact-vehicle local OEM TBM2 procedure make the role high-confidence. Moderate-confidence leading candidate for the [in-vehicle F1 diagnostic client](#in-vehicle-f1-diagnostic-client-not-the-pi): it is the only registered module that client never queries. |
| `ics_bcan` | Integrated Center Stack customer-interface panel | B-CAN | `18DA85F1` → `18DAF185` | Live identity on 2026-07-21: `F1A5=0032701720`, `F187=7DN08LXFAB`; exact APK subtype match plus exact-vehicle OEM CAN-IHS role. |
| `uconnect_bcan` | Uconnect radio/display module | B-CAN | `18DA87F1` → `18DAF187` | Live identity on 2026-07-21: `F1A5=0024701A19`, `F187=60986318`; exact global APK UCONNECT subtype/address match plus Radio/DSM DTC families. |
| `climate_bcan` | Electronic Climate Control / HVAC module | B-CAN | `18DA98F1` → `18DAF198` | Live identity on 2026-07-21: `F1A5=000A702520`, `F187=68516124AE`; AlfaOBD routing plus exact-vehicle HVAC DTC evidence. |
| `emcm2_bcan` | EMCM2 center-stack menu/volume controls | B-CAN | `18DAD9F1` → `18DAF1D9` | Live identity on 2026-07-21: `F1A5=0066708320`, `F187=7DN14LXHAF`; exact APK subtype match plus exact-vehicle OEM CAN-IHS role. |
| `abs_canch` | ABS/ESC | CAN CH | `18DA28F1` → `18DAF128` | Live grey-adapter identity on 2026-07-25: `F1A5=0006501520`, `F187=68516283AD`; C1200 was history/intermittent and last test passed. The same F1A0-embedded identity was read passively via C-CAN→gateway on 2026-09-24 ([routing](#c-can--can-ch-diagnostic-routing)). |
| `eps_canch` | Electric Power Steering (ZF/TRW) | CAN CH | `18DA30F1` → `18DAF130` | Live grey-adapter identity on 2026-07-25: `F1A5=0002507919`, `F187=68509191AD`; no faults reported. The same F1A0-embedded identity was read passively via C-CAN→gateway on 2026-09-24 ([routing](#c-can--can-ch-diagnostic-routing)). |
| `half_canch` | HALF driver-assistance / forward-camera module | CAN CH | `18DA31F1` → `18DAF131` | Live grey-adapter identity on 2026-07-25: `F1A5=001E502920`, `F187=68567254AA`. The same F1A0-embedded identity was read passively via C-CAN→gateway on 2026-09-24 ([routing](#c-can--can-ch-diagnostic-routing)). |
| `orc_canch` | Occupant Restraint Controller / airbag | CAN CH | `18DAC0F1` → `18DAF1C0` | Live grey-adapter identity on 2026-07-25: `F1A5=001A507720`, `F187=68518674AC`; no faults reported. The same F1A0-embedded identity was read passively via C-CAN→gateway on 2026-09-24 ([routing](#c-can--can-ch-diagnostic-routing)). |

Four B-CAN diagnostic endpoints are now registered from exact physical request/response captures.
This does **not** validate the previously listed `0x75C`, `0x760`, `0x762`, `0x764`, `0x768`, and
`0x7C0` guesses: those are fixed-payload 1–2 Hz application broadcasts, not an ISO-TP family, and
the one observed `0x7B8` frame contained ASCII `3231`. The earlier 111-second AlfaOBD RF Hub
capture had no B-CAN diagnostic exchange because that session addressed RFH and BCM through their
29-bit C-CAN endpoints. Do not infer an 11-bit `+8` pair without an actual exchange. See the
[`B-CAN pair verification`](../projects/ecu_mapping/findings/promaster_2022/2026-07-20_bcan_pair_verification.md)
and the subsequent [`live B-CAN discovery`](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_bcan_live_ecu_discovery.md).

The maintained AlfaOBD-derived B-CAN profile remains
`18DA{4A,62,65,6A,85,87,98,D9}F1`, with corresponding `18DAF1xx` responses. Addresses `85`,
`87`, `98`, and `D9` answered both F1A5 and F187 on 2026-07-21. Addresses `4A`, `62`, `65`, and
`6A` timed out to both reads and remain unresolved/possibly optional, not proven absent. Dry-run
the bounded set from the repository root with `python3 -m tools.ecu_discover --profile promaster88-bcan`; a live rerun is
active diagnostic traffic and still requires the profile-specific confirmation and normal safety
gates. [Catalog/UI evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_alfaobd_apk_catalog.md#adapter-routing-recovered-from-the-live-application-selector).

A later simultaneous AlfaOBD/PCAN observation corroborated the branch routing: time-aligned
`0x85/87/98/D9` exchanges appeared on the pins-3/11 B-CAN capture, while a BCM `0x40` status sweep
inside the same capture window produced no `18DA40F1/18DAF140` B-CAN frame. The standard BCM
profile therefore used C-CAN in this setup while adapter-6 profiles used B-CAN. The same observation
yielded status-DID candidates but rejected the selected Climate profile's gauge labels/scales for
the installed unmatched subtype. [Evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_alfaobd_live_status_correlation.md).

> **PCM legacy-session requirement:** `0x10` was independently verified from the PCAN tap on
> 2026-07-21. While parked with the engine idling, fixed-DLC-8 zero-padded
> `18DA10F1 -> 18DAF110` traffic produced exact `10 92 -> 50 92`, followed by a positive
> multi-frame `1A 87 -> 5A 87` identity containing `68532157AI`; FCA's official J2534 report maps
> that part to a 2022 VF 3.6L PCM calibration. A 2026-07-22 AlfaOBD follow-up repeated `50 92` with
> ignition on and the engine off, then collected positive legacy status/live-data reads. The same
> app/profile timed out while ignition was asleep and succeeded after rearm, so engine running is
> not required. Fixed-DLC-8 padding remains part of the known-good recipe; do not infer ordinary
> default-session `22` support. See
> [`2026-07-22 C-CAN live correlation`](../projects/ecu_mapping/findings/promaster_2022/2026-07-22_ccan_alfaobd_live_correlation.md#pcm-engine-off-legacy-session-result).

> **Narrow PCM `01A1` direct-read result:** the legacy-session warning above
> remains valid for the broader profile. It does not justify adding `10 92` to
> the generator-duty reader. On 2026-07-30, two fixed-DLC-8 zero-padded
> `18DA10F1#032201A100000000` requests each received the exact single-frame
> response `62 01 A1 80 00` without an explicit session change. The inherited
> session was not positively identified, so this proves the supported
> no-session-change recipe for this DID, not a global default-session claim.
> The production path must report `session_required` and stop if the direct
> request is rejected; session control remains disabled. See
> [`2026-07-30 direct-read evidence`](../projects/ecu_mapping/findings/promaster_2022/2026-07-30_pcm_generator_duty_direct_read.md).

> **PCM FlowControl must also be 8-byte padded (2026-09-24 passive evidence):** the in-vehicle
> client described below sent an unpadded 3-byte `30 00 00` FlowControl. The PCM answered every
> multi-frame read with a first frame and then sent nothing more. The Pi's 8-byte zero-padded
> FlowControl completed `1A 87` on 2026-08-30. Other responders completed after the same unpadded
> FlowControl. The client also found default/inherited-session positives at PCM `22 0137`, `0320`,
> `1FCC–1FD8` (243-byte first frames), and `1FD9` (515 B), plus KWP `21 01–07`. Their bodies have
> not yet been read.

### In-vehicle F1 diagnostic client (not the Pi)

**Verified 2026-09-24 from passive captures; identity unresolved.** An in-vehicle diagnostic
client uses tester source address `F1` (`18DA<tgt>F1` → `18DAF1<tgt>`), exactly like the Pi and
AlfaOBD. It runs a read-only identity sweep (`22 F132/F100/F1A0`) and `19 02 0D` DTC passes over
every registered module except `telematics`. It also queries 25 absent/optional addresses and runs
a PCM job (`1A 87`, KWP `18 00 FF 00`, KWP `21 01–07`, and `22` DIDs) plus a TCM `22 211B–213E` /
`026B` job. It was seen on 2026-08-31 UTC in three windows and on 2026-09-24 from
21:12:17–21:27:08Z. On 2026-09-24 the Pi's C-CAN role was listen-only, and the owner confirmed that
no external scan tool was connected.

- **Attachment:** direct on C-CAN and B-CAN. Its FlowControl follows each first frame within
  about one frame time on both buses. B-CAN exchanges never appear on C-CAN.
- **Timing:** across 87 captures it never overlapped Pi polling. It starts only after `F1` traffic
  has been quiet (92 s before the 2026-09-24 run; 309 s and 5–6 s before 2026-08-31 runs) and
  aborts within 1–2 s after the Pi resumes. Quiet alone does not trigger it: 2026-08-30 had about
  98 minutes of engine-running quiet without a scan. The trigger is scheduled or conditional.
- **Identity:** the leading guess is TBM2 telematics `0xC6`, moderate confidence, because it is
  the only registered module the client never queried. The alternative is SGW `0xCB`, which the
  client did query and which stayed silent.
- **Consequence:** during a period with no Pi polling, `F1` diagnostic traffic that the broker
  did not originate is this client. Do not attribute it to a Pi tool, AlfaOBD, or a fault.
  Passive DID/DTC correlations must exclude or explicitly label these windows.

Evidence, per-ECU results, and follow-ups:
[`2026-09-24 in-vehicle F1 scan`](../projects/ecu_mapping/findings/promaster_2022/2026-09-24_in_vehicle_f1_scan.md).

### C-CAN → CAN-CH diagnostic routing

**Verified 2026-09-24 from simultaneous C-CAN and CAN-CH captures.** Physical requests for CAN-CH
targets (`0x26 0x28 0x30 0x31 0xA0 0xC0`) sent on C-CAN are forwarded frame by frame to CAN-CH, a
median 0.31 ms later (range 0.23–2.78 ms, 51 exchanges). On CAN-CH, a gateway substitutes its own
FlowControl `30 00 0A` (STmin 10 ms). ECU replies (`18DAF1xx` on CAN-CH) are **copied back onto
C-CAN re-addressed as `18DAF2xx`** (target byte `F2`). An `18DAF2xx` frame on C-CAN is therefore a
gateway copy of a CAN-CH reply, not another tester. This establishes that a C-CAN tester can reach
the CAN-CH modules through the vehicle gateway. The Pi has not used this path. Direct access on
the permanent CAN-CH role remains the documented route.

---

## C-CAN broadcast frames (passive-readable)

| id | field | decode | meaning | when present | confidence |
|---|---|---|---|---|---|
| `0x73E`, DLC 4 | byte0 bits 1 / 2 | `bool(B0 & 0x02)` / `bool(B0 & 0x04)` | **green lights / blue high-beam telltales**. Independent booleans; about 4 Hz plus changes. | ignition ON, parked engine-off reference | **owner-referenced manual settings**, two complete off/low/high/low/off cycles, 357/357 scored frames. Owner confirms no AUTO setting; parking-only, flash-to-pass and live driving remain untested. [October 12 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-10-12_light_indicators.md). |
| `0x2EF` | payload | unresolved / mode-dependent | **not an approved voltage source.** Historical `FF 11` / `0F 15` payloads happened to track ignition/engine state, but live `FF 21` disproved the former low-13-bit `/400` interpretation. Retain only the presence meaning below until multiplexing is mapped. | **ignition ON / running only** | voltage interpretation withdrawn 2026-07-25 |
| `0x2EF` | presence | — | **ignition-on gate** — its presence = key-on; tpms-logger uses it as the drive/park gate | ignition ON | verified (frame-count gates failed; presence gate works) |
| `0x41A` | byte0 | `4.0 + raw × 0.05 V` | **system voltage** — C-CAN analogue of 0x46C, readable in a parked wake | any awake C-CAN incl. parked wake | **verified** against BCM +30/ADC status and a controlled charger transition |
| `0x41D` | byte2 | `raw × 4 kPa` | **engine oil pressure**. Byte-for-byte raw mirror of Alfa-associated PCM DID `022A`; engine-off zero, start rise, hot idle, and loaded 196–560 kPa behavior agree with the exact-vehicle mechanical context. Telemetry converts the canonical kPa value to psi. | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**. Idle: 733/733 samples, R² 0.9998047. Loaded drive: 1,351/1,356, R² 0.9995118 and 0.294 raw-count timing RMSE; [idle evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-26_pcm_plots_idle_mapping.md), [loaded evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_pcm_plots_loaded_drive_mapping.md) |
| `0x2ED` | byte0 | `raw - 40 °C` | **engine coolant temperature**. Exactly related to Alfa-associated PCM DID `011D`, whose own raw form is byte - 64 °C. Telemetry converts the canonical °C value to °F. | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**. Idle R² effectively 1.0; loaded drive 1,351/1,356 samples, R² 0.9999295 and 0.047 raw-count timing RMSE; same evidence |
| `0x2ED` | `((b4 & 7) << 13) \| (b5 << 5) \| (b6 >> 3)` (Motorola, DBC start 34, 16 bits) | nominal `raw / 512 L/h` | **instantaneous fuel rate**. Exactly zero during overrun fuel cut, nonzero at idle (cold 2.0–2.6, warm about 1.4–1.8 L/h), r 0.984 with rpm × torque. The cluster's fuel is about `1.13 × raw/512`: a reset Trip B average over an idle-heavy town drive fits 1.131 (RMS 0.04 mpg), and the highway instant-mpg video fits 1.128. A fixed +1 L/h offset is ruled out. Adjacent bits were always zero, so the field width may be larger. Published since 2026-10-20 as `engine.fuel_rate` in gal/h; since 2026-11-19 telemetry uses `1.18 × raw/512` to match fuel pumped (the cluster's own figure is about 1.131; `lib/broadcast_signals.FUEL_RATE_CLUSTER_FACTOR`). | running, 20 Hz | **strong candidate; receive-only telemetry allowlisted (candidate quality)**; owner cluster-video and Trip B references; absolute accuracy unverified; [2026-10-14 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-10-14_fuel_rate_cluster_video.md) |
| `0x0FC` | bytes0–1 BE u16 | `(raw & 0xFFFC) / 4 rpm` | **engine speed**. Alfa-associated PCM DID `01D5` is raw rpm; loaded-drive correlation gives `DID_raw = 0.250008 × unmasked_broadcast_raw - 0.052`, consistent with the exact `/4` decode over 716–4,236 rpm. The decoder conservatively masks the low two bits following the related-platform field layout; the loaded fit's 2.88 rpm timing residual cannot independently identify those two bits. | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**, 1,351/1,356 samples, R² 0.9999794; [2026-07-27 loaded-drive evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_pcm_plots_loaded_drive_mapping.md) |
| `0x0F0` | bytes3–4 BE u16, upper 11 bits | `(raw >> 5) - 500 Nm` | **maximum engine torque requested by the transmission**. Exact Alfa gauge/DID association is TCM `101F`; this is an allowed/request ceiling, not measured output. | ignition ON / running | **observed Alfa scale**, 236 samples, R² 0.99999986 and 0.061 DID-raw-count timing RMSE; [TCM loaded-drive evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_tcm_plots_loaded_drive_mapping.md) |
| `0x100` | bytes0–1, 13-bit Motorola field (`byte0[4:0]`, then byte1) | strong physical candidate: `raw × 0.125 - 512 Nm` | **engine-torque-related quantity, semantic stage unresolved**. The packed scale is strongly supported by the loaded range and a -106 ms comparison to signed PCM DID `06DA`: `DID Nm = 1.00201 × candidate Nm + 7.118`, R² 0.98257, 10.89 Nm affine RMSE. A 2,014-sample blind TCM `1018` actual-torque regime pass then disproved interchangeability: the field's affine slope/intercept and error changed materially across idle, pull, cruise, lift, and overrun, with overrun R² only 0.63031. The paired `101A` torque-without-TCU-requests comparator also failed, including overrun R² 0.58459. Do not publish it as actual torque or derive power from it. | ignition ON / running | strong packed-field/scale candidate, exact torque stage unresolved; both `1018` and `101A` identities rejected by blind regimes; [idle](../projects/ecu_mapping/findings/promaster_2022/2026-07-26_pcm_plots_idle_mapping.md), [loaded drive](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_pcm_plots_loaded_drive_mapping.md), [blind regime benchmark](../projects/ecu_mapping/findings/promaster_2022/2026-07-28_signal_field_engine_benchmark.md) |
| `0x100` | `((b1 & 0x03) << 11) \| (b2 << 3) \| (b3 >> 5)` (`u13be@9`) | **candidate** `raw × 0.125 - 500 Nm` | newly isolated **current-engine-torque candidate**, distinct from the rejected bytes0–1 field. Against exact PCM `06DA`, 2,400-sample discovery and temporal-validation slices reached R² 0.997877 and 0.998924; an independent 1,783-sample drive slice reached R² 0.996981, all at full coverage. On the independent slice the frozen physical formula had 5.233 Nm RMSE, 2.25 Nm p95 absolute error, and 0.127 Nm absolute mean bias; isolated timing/semantic discrepancies reached 92.69 Nm. Preserve as candidate-only pending a predeclared whole-leg proxy gate or independent semantic authority; do not silently replace the guarded `06DA` source. | ignition ON / running | strong replicated candidate, not yet telemetry-promoted; [2026-08-04 drive validation](../projects/ecu_mapping/findings/promaster_2022/2026-08-04_broker_drive_poll_validation.md) |
| `0x100` | bytes3–4 BE u16, upper 11 bits | `(raw >> 5) - 500 Nm` | **TCM target crankshaft torque**. Exact Alfa gauge/DID association is `101B`. This is a commanded target, not measured output; telemetry labels it explicitly and converts Nm to lb-ft. | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**. Initial 169-sample fit R² 0.99998794; independent blind whole-leg recovery used 2,011/2,014 samples, rank 2, R² 0.99950626, and an essentially unit raw slope; [TCM loaded-drive evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_tcm_plots_loaded_drive_mapping.md), [blind benchmark](../projects/ecu_mapping/findings/promaster_2022/2026-07-28_signal_field_engine_benchmark.md) |
| `0x1F4` | bytes0–1, 13-bit Motorola field (`byte0[4:0]`, then byte1) | related-platform definition is `raw × 0.25 - 500 Nm` | **ADAS engine-torque request**, not a current-engine-torque telemetry source. A current comma.ai Stellantis DBC calls this frame `DAS_3` and this field `ENGINE_TORQUE_REQUEST`; that explains its high loaded-drive covariance with PCM DID `06DA` without making it the measured current torque. | ignition ON / running | related-platform semantic lead plus exact-vehicle covariance; no telemetry promotion; [loaded evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_pcm_plots_loaded_drive_mapping.md), [related-platform DBC](https://github.com/commaai/opendbc/blob/c3e6dca2e43d0620c7c31be1872823ed9d0c2c92/opendbc/dbc/generator/chrysler/_stellantis_common.dbc#L78-L80) |
| `0x1EF` | bytes0–5 action body; byte6 low nibble counter; byte7 CRC | ordinary `42 00 00 00 00 00`; action bodies: lock-all `42 04 00 00 10 10`, front-unlock `42 04 00 00 11 E0`, rear/cargo-unlock `42 04 00 00 11 F0`; counter `0..15`; CRC-8/SAE-J1850 over bytes0–6 | **fob-result lock/unlock application-command mapping.** One action body replaces one ordinary 50 Hz frame. All three actions repeated with different counters/CRCs across three additional complete controlled cycles. A driver-door-open failed-lock control produced no lock-all application frame, while closing the door and succeeding immediately produced one. CRC/counter are error/freshness protection, not cryptographic authentication. A separately authorized one-frame `front-unlock` replay with a live next counter and fresh CRC unlocked the front doors without a fob press, then restored passive state cleanly. | any awake C-CAN during controlled parked fob events/wake | front-unlock application actuation live-verified on this van; all three action bodies independently repeated; exact sender attribution strongly OEM-consistent but not electrically proven; [2026-08-26/27 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-08-26_rfh_lock_unlock_can.md) |
| `0x4B1` | byte0 bit0 | `0=closed`, `1=open` in one driver-door trial | **driver-door-correlated candidate** — exact open/close edges; another door must be tested before calling it driver-exclusive | ignition ON | controlled candidate, [2026-07-22 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-22_ccan_alfaobd_live_correlation.md#passive-driver-door-candidates) |
| `0x419` | byte2 | `0x77=closed`, `0x97=open` in the same trial | second exact **door-correlated candidate**; the `0xE0` XOR may combine several states | ignition ON | controlled candidate, same evidence |
| `0x1FA` | byte3 bit1 | `0=released`, `1=held` | strongest high-rate binary **service-brake-correlated candidate** | ignition ON | one controlled hold/release; repeat and parking-brake discriminator pending |
| `0x0FA` | byte0 | `0x40` released; `0x48` transition; `0x4C` held | high-rate brake state/pressure candidate; exact two-bit split unresolved | ignition ON | one controlled hold/release, [2026-07-22 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-22_ccan_alfaobd_live_correlation.md#passive-service-brake-candidates) |
| `0x10F` | bytes1-3 | zero released; nonzero/varying held | high-rate analogue pedal/pressure candidate; scaling unresolved | ignition ON | one controlled hold/release, same evidence |
| `0x1F1` | byte0 bit1 + byte2 | binary bit and varying analogue field | corroborating service-brake candidate; unrelated byte0 bits also drift | ignition ON | one controlled hold/release, same evidence |
| `0x417` | byte4 | `0x60` released; mostly `0x40`, with `0x20` excursions, held | propagated brake state/load candidate, not a stable enum yet | ignition ON | one controlled hold/release, same evidence |
| `0x417` | bytes2–3 BE u16 and adjacent packed views | scaling withdrawn | **unresolved thermal/state field, not a verified temperature source.** The development leg covaried with both TCM `04FE` oil and `0301` chip temperature, but two independent blind drives failed the oil hypothesis: the exact bytes2–3 view fell below the first leg's reported top 100 and reached only R² 0.44824 with a negative slope on the second. The first blind leg retained a stronger chip-temperature association (R² 0.89384), but the second reproduced only R² 0.55372 at rank 27 with materially different affine scaling. The prior `raw / 64 - 2 °C` decode does not transfer across legs. | ignition ON / running | both gearbox-oil identity and the provisional chip-temperature association rejected by independent replication; no telemetry promotion; [packed-field benchmark](../projects/ecu_mapping/findings/promaster_2022/2026-07-28_signal_field_engine_benchmark.md) |
| `0x417` | 8 bits: byte2 bits 4–0 + byte3 bits 7–5 (`((bytes2–3 BE word) >> 5) & 0xFF`) | `field − 40 °C` | **intake air temperature**: mirrors PCM DID `0123` (u8 − 64) with slope 1.000, held-out RMSE 0.08 °C, next-best frame 15× worse (night leg, field 46–56). Width: the 2026-11-19 screen of warm captures (July 27, August 19) saw field 62–100 (22–60 °C; heat soak 31–36 °C at 90 °C coolant) with 61 smooth 63↔64 crossings, which shows at least 7 bits (a 6-bit field would wrap at 64). The 8-bit geometry is proposed (the usual byte-aligned layout); the maximum seen, 100, never exercises the eighth bit, and no raw value above 100 has been observed. byte3 bits 4–0 and byte4 are other fields. 10 Hz | engine running | **telemetry candidate** `engine.intake_air_temperature` (°F, passive, optional; read by the active-drive snapshot under the broker's launch handshake and always by the in-process passive reader; `lib/broadcast_signals.INTAKE_AIR_TEMPERATURE`); [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) correction section |
| `0x5A8` | byte3 | `0x56 -> 0x76 -> 0x56` | low-rate propagated service-brake candidate | ignition ON | one controlled hold/release, same evidence |
| `0x5A8` | 4 bits: byte3 bits 2–0 + byte4 bit 7 | field 1–7 = gear 1–7; 0 or 13 = 0; 14 = 1 (probably reverse) | **PCM estimated gear** (DID `06E3`), about 1.1 Hz | engine running | candidate: exact on 99.4 % / 99.8 % of samples fitted on one leg and checked on the other (chance 28 % / 51 %); [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) |
| `0x41B` | 9 bits: byte0 bits 7–0 + byte1 bit 7 (`(b0 << 1) | (b1 >> 7)`) | ≈ `9.9 × field + 6 kPa` | **A/C high-side pressure**, mirrors PCM DID `0329` (u8 × 14 kPa); same raw as B-CAN `0x3E2`. 10 Hz. Fitted only over 238–420 kPa (field 23–42, night drive; held-out 4.5 kPa = the DID's own step); the scale above that is extrapolated and its error there is unmeasured (no reference covers it; the ±3 % applies only to the fitted range). Width: the 2026-11-19 screen saw field 47–155 (about 470–1540 kPa) in July and August with smooth crossings of 64 and 128, which shows at least 8 bits (a 6-bit field would wrap at 64). The 9-bit geometry is proposed; the maximum seen, 155, never exercises the ninth bit. byte1 bits 6–0 and bytes 4–5 are other fields | engine running | **telemetry candidate** `hvac.ac_high_side_pressure` (psi, same gating as `0x417`; `lib/broadcast_signals.AC_HIGH_SIDE_PRESSURE`); [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) correction section |
| `0x412`, DLC 5 | byte3 bits 7–2 | ≈ `0.076 × field + 0.09 V` | **accelerator pedal candidate**: tracks PCM DID `040E` (pedal sensor 1 voltage) to 0.055 V held-out, 15× coarser than the DID; `0x736`, `0x1F0` and `0x0FB` also track the pedal | engine running | medium candidate; [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) |
| `0x0FB` | 10 bits from MSB-first position 18 (byte2 bits 5–0 + byte3 bits 7–4) | ≈ `field − 496 Nm` | **engine torque candidate**: tracks PCM DID `06DA` (s16 × 0.04 Nm) to 6–9 Nm held-out, as well as the `0x100` `u13be@9` candidate (fitted 0.1235 × raw − 493). 100 Hz | engine running | medium candidate, timing-limited; [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) |
| `0x5BE` | byte2 | `0x00 -> 0x18 -> 0x00` | low-rate propagated service-brake candidate | ignition ON | one controlled hold/release, same evidence |
| `0x0E0` | byte0 | raw mph; `0` = no limit shown | **cluster traffic-sign speed limit**. DLC 4, 10 Hz. Holds the previous trip's value at wake and reads `0` at key-off. Only multiples of 5 from 20 to 65 mph have been seen. The same byte is on CAN-CH and B-CAN (`0x0E0` is also in the B-CAN signature set); telemetry uses the C-CAN copy. `0x380` byte0 (`(raw − 1) × 2` km/h) leads it by 13–36 ms and is probably the camera's native value (Tier 1). | ignition ON | **owner-referenced, telemetry allowlisted** as `vehicle.speed_limit` (`verified`; `0` never published). 4/4 owner-noted changes in the captured window matched exactly in value and minute (45→30, →45, →55, 55→45); replicated plausible range on three 2026-09-24 drives; [2026-09-27 owner-referenced drive](../projects/radar/findings/2026-09-27_acc_speed_limit_owner_reference.md) |
| `0x5A0` | byte3 / byte2 | byte3 raw mph; byte2 = `round(mph × 1.609344)` km/h | **ACC set speed** in the cluster ACC frame (DLC 8, 1 Hz plus on change). Byte3 is `0` in ready before the first SET. The state and the graphic index of the same frame have their own rows below. | ignition ON | **owner-referenced, telemetry allowlisted** as `acc.set_speed` (`verified`; published only while the state is 1/2/4/5, byte3 > 0 and byte2 agrees within 1 km/h). The owner-noted SET to 61 and five +1 presses to 66 matched value and timing; km/h pairs held on every frame of three 2026-09-24 drives. [owner-referenced drive](../projects/radar/findings/2026-09-27_acc_speed_limit_owner_reference.md), [2026-09-24 passive mapping](../projects/radar/findings/2026-09-25_acc_passive_mapping.md) |
| `0x5A0` | `((byte6 & 1) << 2) \| (byte7 >> 6)` | 0 off, 1 ready, 2 engaged, 4 accelerator override, 5 standby | **ACC / cruise state** shown by the cluster, for adaptive and fixed-speed cruise alike. Raw 3 lasts 80–240 ms while cancelling or switching off; 6 and 7 have not been seen. | ignition ON | **owner-referenced, telemetry allowlisted** as `acc.state` (`verified`; raw 3, 6 and 7 never published). Every state matched an owner-noted event on the 2026-09-28 drive (ACC off and on, set, gas override, cancel, resume) and the behaviour of four earlier drives; [2026-09-28 owner-referenced drive](../projects/radar/findings/2026-09-28_acc_owner_reference_drive.md) |
| `0x5A0` | byte6 >> 2 | graphic index; byte1 popup = `0x34 + index` when a new display is announced | **cruise mode, following distance and lead-vehicle icon.** Adaptive runs of four, offset + 1 = distance bars 1–4: ready 2–5, engaged with a lead vehicle 6–9, engaged without 10–13, standby 14–17, override without a lead vehicle 23–26, override with one 37–40. Fixed-speed cruise: standby 27, ready 28, engaged 29, override 32. Off is 1, or 31 after fixed cruise. Indices 18–22, 30 and 33–36 have not been seen. Popups `0x46` (brake or CANC cancel) and `0x4A` (accelerator override) are separate codes. | ignition ON | **owner-referenced, telemetry allowlisted** as `acc.mode`, `acc.follow_distance` and `acc.lead_vehicle` (`verified`; published only for a listed state and index pair). The owner-noted bars 1 → 4 → 1 matched six presses; both owner-noted lead-vehicle episodes matched to the second; the fixed-cruise indices appear only in the owner-noted regular-cruise episode (one episode). Lead-vehicle range and relative speed are not in this frame; [2026-09-28 owner-referenced drive](../projects/radar/findings/2026-09-28_acc_owner_reference_drive.md) |
| `0x2FA` | byte0 bits 0, 1, 3–7; byte1 bit7 | `1` while pressed | **cruise steering-wheel buttons**: byte0 bit0 ACC on/off, bit1 fixed-speed cruise on/off, bit3 RES, bit4 SET−, bit5 SET+, bit6 Distance Decrease, bit7 CANC; byte1 bit7 Distance Increase. DLC 4, 50 Hz; byte1 bits 3:0 counter, byte1 bits 6:4 constant `011`, byte2 CRC-8/SAE-J1850 over bytes 0–1 (held on 440,072/440,072 frames of the 2026-09-28 drive and 107,557/107,557 of 2026-09-27), byte3 constant `0x0E`. byte0 bit2 has never been set. The distance buttons stop at one and four bars. Identical frames on CAN-CH. | ignition ON | **owner-referenced**; not a telemetry metric. SET+ matched the owner's presses on 2026-09-27; every other button matched an owner-noted press and its effect in `0x5A0` on 2026-09-28; [2026-09-27 owner-referenced drive](../projects/radar/findings/2026-09-27_acc_speed_limit_owner_reference.md), [2026-09-28 owner-referenced drive](../projects/radar/findings/2026-09-28_acc_owner_reference_drive.md) |

| `0x101` | `((b0 & 1) << 11) \| (b1 << 3) \| (b2 >> 5)` | `raw / 16 km/h` | **instantaneous vehicle speed**, not an odometer accumulator. Exact current-TCM `F40D`/Alfa evidence resolves the former `/16`-versus-`/32` ambiguity; telemetry converts km/h to mph. | ignition ON; moving value while driving | **observed Alfa scale; receive-only telemetry allowlisted**. Initial 169-sample fit R² 0.9993655; independent blind whole-leg recovery used 2,014 samples, full coverage, rank 3, and R² 0.99992924; [TCM loaded-drive evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_tcm_plots_loaded_drive_mapping.md), [blind benchmark](../projects/ecu_mapping/findings/promaster_2022/2026-07-28_signal_field_engine_benchmark.md) |
| `0x101` | `((b2 & 3) << 6) \| (b3 >> 2)` | raw | braking/deceleration-like field; correlated with braking magnitude and near zero at steady speed. Not yet ground-truthed. | driving | candidate, same 2026-07-19 analysis |
| `0x101` | byte6 low nibble; byte7 | counter `0..15`; CRC-8/SAE-J1850 over bytes0–6 | rolling frame counter and checksum. CRC matched every one of 224,137 continuation frames. | ignition ON | verified in the 2026-07-19 continuation capture |
| `0x0EE` | bytes[0:2] BE u16 | `raw / 128 km/h` | independent higher-resolution vehicle-speed field corroborating `0x101`; the current-TCM `F40D` reference resolves its former `/128`-versus-`/256` ambiguity | ignition ON / driving | observed Alfa scale, 169 samples, R² 0.9990360 and 0.198 km/h affine RMSE; [TCM loaded-drive evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_tcm_plots_loaded_drive_mapping.md) |
| `0x1F7` | packed 17-bit field: byte0 bit0, then bytes1–2 BE | `raw / 32 rpm` | **transmission output-shaft speed**, exact-linked to TCM DID `2103` and its labeled Alfa gauge. The diagnostic window stayed below the 16-bit boundary; the continuation leg crossed it and mechanically validated byte0 bit0 as the high bit. | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**, 169 exact DID samples plus high-bit continuation; R² 0.99999578 below the boundary; [TCM loaded-drive evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_tcm_plots_loaded_drive_mapping.md) |
| `0x1F7` | byte3 signed i8 | `0.375 × raw + 57 °C` | **transmission/gearbox oil temperature**, exact-linked to installed-TCM DID `04FE`; telemetry converts the canonical °C value to °F | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**. Independent narrow and broad thermal legs repeatedly held fixed-formula RMSE below 0.89 °C. The predeclared hot-soak counterexample added 1,217 paired oil/chip cycles across 62–82 °C oil, with 1,164 consecutive cycles separated by at least 3 °C. The unchanged formula produced 0.838 °C oil RMSE versus 13.106 °C chip RMSE, and oil-minus-chip R² margin 0.207, passing every frozen identity/scale gate. No overheat threshold is inferred. [mapping evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-29_tcm_oil_temperature_candidate.md) |
| `0x1F7` | bytes4–5 BE u16 | `raw / 2 rpm` | **transmission turbine/input speed**, exact-linked to TCM DID `2102` and its labeled Alfa gauge | ignition ON / running | **observed Alfa scale; receive-only telemetry allowlisted**. Initial 248-sample fit R² 0.99999024; independent blind whole-leg recovery used 2,014 samples, full coverage, rank 4, R² 0.99996705, and the expected approximately `×2` raw relationship; [loaded evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_tcm_plots_loaded_drive_mapping.md), [blind benchmark](../projects/ecu_mapping/findings/promaster_2022/2026-07-28_signal_field_engine_benchmark.md) |
| signature set | — | — | C-CAN identity guard: `0x100 101 103 104 10F 110 116 0EA 0EE 0FA 0FE` (+ `2EF`). `0x41A` was removed on 2026-09-24 because B-CAN also carries it (~1 Hz while driving), which misidentified B-CAN as C-CAN; see `lib/canbus.py` `CCAN_SIG` | high-rate, ignition-on & in parked wakes | used by `classify_bus()` |

**ACC distance video validation (October 14):** the owner's cluster video
independently confirms all four bars for engaged indices 6–9 with a lead-car
icon and 10–13 without. It also confirms standby at one/four bars and
no-lead override at four. The existing mapping is unchanged; a lead-icon
change does not change the selected gap. See the
[video finding](../projects/radar/findings/2026-10-14_acc_distance_video.md)
for the exact frames, hashes, 15 regression samples and a transition-boundary
timing caveat. The cluster's post-cancel "ACC Ready" wording corresponds to
raw state 5 (`standby`), distinct from initial raw state 1 (`ready`).

**Display capture timing (September 29):** during the historian trip-67 ACC
observation gap, the recorder still received 263 `0x5A0` frames in
00:01:35.582237Z–00:05:22.578330Z with maximum spacing 1.003830 s. A stale
broker display therefore does not establish that the cluster stopped sending.
The broker now has a separate continuous, kernel-filtered receiver for
`0x5A0`/`0x0E0`. Measured on the first drives after the change (2026-10-01 and 2026-10-02, historian trips 70, 71 and 72, `tools/acc_freshness_audit.py`): `acc.state` was fresh in 100 % of running snapshots on all three (203, 226 and 57 snapshots), against 44.6 % on trip 67. During the armed helper interval every sample had age 0 s. `acc.set_speed` reads lower (56 %, 67 %, 0 %) only because it is not published while ACC is off.
See the [capture audit](../projects/radar/findings/2026-09-28_acc_owner_reference_drive.md#september-29-capture-reliability-audit).

**Rejected direct numbered-gear interpretation (October 2):** C-CAN `0x1F4`,
DLC 8, byte 4's upper nibble (Motorola start 39, length 4) is not the current
gear number. Across a complete independent recording it stayed `7` for all
14,301 eligible shaft-ratio pairs, including repeated second/third/fourth
ratios. The original highway chunk also has 6,548 pairs with nibble `8` but
median ratio 0.699 (seventh, not eighth). This disproves the September 22
two-second lead; the field's meaning remains unresolved. The established
`1F7` shaft decodes are unaffected. No gear/PRND telemetry promotion.
[Full-recording evidence](../projects/ecu_mapping/findings/promaster_2022/2026-09-22_gear_and_oil_life_offline.md#october-2-full-recording-check-reject-this-direct-gear-enum).

**Exact-vehicle sliding-door exception:** the sliding-door ajar circuit has
been modified to permanently report closed. No factory CAN/BCM value may be
presented as proof that the sliding door is physically closed. Consumers must
report its physical ajar state as unavailable/sensor-bypassed unless a separate
independent sensor is installed.

Telemetry applies the exact-vehicle P0711 rationality criterion to each raw
`0x1F7` byte-3 temperature before snapshot aggregation: a change greater than
10 °C within less than 1.0 second is excluded. The comparison state survives
bounded snapshot boundaries, and the rejected level cannot become the next
baseline while uninterrupted raw frames keep it quarantined. The last good
temperature remains cached; output- and turbine-speed fields from the same
frame remain usable. A one-second-or-longer observation gap begins a new
evidence window because the strict OEM timing criterion can no longer place the
change. Rejections are persisted separately as non-notifying data-quality
incidents; they are not temperature samples, overheat warnings, CAN inhibits,
or permission for any transmission.

During the controlled brake hold, the already-known `0x41A` voltage byte fell from `0xA0` to
`0x9E/0x9C` and recovered after release. That is a secondary voltage/load effect consistent with
the brake lamps, not a second meaning for the voltage byte. Cadence-driven changes in `0x412` and
`0x73A` were likewise rejected rather than promoted as door fields.

The exact `0x41A` scale was established on 2026-07-25 while the starter-battery charger moved from
charge to maintenance. Raw byte0 stepped `BE -> BC -> BA -> ... -> B0`, which the affine decode
maps to `13.50 -> 13.40 -> 13.30 -> ... -> 12.80 V`. AlfaOBD BCM Status independently showed
13.50 V at the charged endpoint, then a fresh snapshot showed 12.70 V (+30) / 12.80 V (ADC) while
the broadcast was at `AE`/`B0`. The former `/14.2` divisor omitted the 4 V offset and therefore
under-reported progressively as voltage fell.

---

## CAN-CH broadcast frames (passive-readable)

The 2026-07-25 grey-adapter capture contained 2,740,037 frames over about 24 minutes at 500 kbit/s
with the PCAN continuously listen-only and its error counters at zero. CAN-CH carries some identifiers
also seen on ordinary C-CAN, so bitrate or one shared identifier cannot identify the branch.

| id set | meaning | confidence |
|---|---|---|
| `0x0DA 0x0DC 0x0F1 0x106 0x10E 0x117 0x1F6` | high-rate CAN-CH identity guard. All seven occurred about 100 Hz in the grey capture and were absent from the same campaign's pins-6/14 reference capture. `identify_bus()` requires at least three together. | verified for awake CAN-CH; [evidence](../projects/ecu_mapping/findings/promaster_2022/2026-07-25_canch_live_verification.md) |
| `0x0EE`, DLC 8 | Four unsigned 13-bit Motorola fields at start bits `7/10/29/32` are **wheel-speed candidates**. Frozen `raw /16 km/h` checks on three further complete drives give RMSE 0.237–0.628 km/h against aggregate speed, 100% matching at scored timestamps, and no observed all-ones values or >100 ms stream gaps. Physical corner assignments remain unverified. | exploratory only; no telemetry/alert promotion; [October 8 fixed-formula evidence](../projects/ecu_mapping/findings/promaster_2022/2026-10-08_canch_wheel_speed_candidates.md) |
| `0x0DC`, DLC 8 | **Engine speed**: 13 bits from MSB-first position 3 (byte0 bits 4–0 + byte1), `field rpm` (fitted slope 0.9997), 100 Hz. Tracks PCM DID `01D5` to 13–34 rpm held-out across legs, the same timing-limited error as C-CAN `0x0FC`. | candidate, one drive; [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) |
| `0x0DE`, DLC 6 | **Steering-response field**, Motorola `u14be@5`: owner-controlled counterclockwise movement increases it; clockwise decreases it. The Giorgio `raw ×0.1 −716.8°` candidate gives about 152° across the owner's roughly 160° total sweep; exact scaling and centered zero remain unverified. Its proposed rate `u12be@19 ×0.5 −1000` tracks angle derivative at r 0.985–0.990 in three drives. This stream stops about 19 seconds before speed in the observed shutdown tails. | physical steering response/direction verified; angular calibration and separate rate units remain candidates; [October 8 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-10-08_canch_wheel_speed_candidates.md) |
| `0x0FA`, DLC 8, byte 0 bit 3 | **Service-brake press/release feedback:** 1 during owner pedal presses, 0 after release. Three controlled ignition-on/engine-off cycles reproduced three 2.33–2.57 s pulses, ending foot-off/zero, with parking brake unchanged. Bit 2 also followed the presses but its pressure-threshold interpretation is unverified. | verified controlled pedal response on CAN-CH; not hydraulic pressure or an ABS/automated-braking state; [October 8 parked evidence](../projects/ecu_mapping/findings/promaster_2022/2026-10-08_canch_wheel_speed_candidates.md) |
| `18DA28F1/F128`, `18DA30F1/F130`, `18DA31F1/F131`, `18DAC0F1/F1C0` | physical AlfaOBD exchanges with installed ABS, EPS, HALF, and ORC. On CAN-CH, any captured member is decisive CAN-CH evidence. **Caveat (2026-09-24):** the request side `18DAxxF1` also appears on C-CAN when a C-CAN tester addresses these modules through the gateway, and replies are copied to C-CAN as `18DAF2xx`. Only the `18DAF1xx` reply ID is CAN-CH-exclusive. | verified; [routing evidence](../projects/ecu_mapping/findings/promaster_2022/2026-09-24_in_vehicle_f1_scan.md) |

A silent 500-kbit/s interface cannot be distinguished passively between C-CAN and CAN-CH. Do not
probe, wake, or switch bitrate merely to identify grey. Current live code routes by the permanent
USB serial/`dev_id` role map and verifies the matching same-boot role/pair record under ownership;
signatures and bitrate are secondary validation, never routing authority. CAN-CH has no wake profile.

---

## B-CAN broadcast frames (passive-readable)

| id | field | decode | meaning | confidence |
|---|---|---|---|---|
| `0x088`, DLC 5 | byte3 bits 5–3 | `(b3 >> 3) & 7`: 0 N, 1 NE, 2 E, 3 SE, 4 S, 5 SW, 6 W, 7 NW; observed family `00 00 03 (C0 + index×8) 00` | **compass direction announcement**, event-driven. Four owner-video-referenced left turns match N → W → S → E → N; gaps up to 325.508 s. No periodic refresh, numeric bearing, sender identity or validity flags established. | **owner-route-referenced; telemetry allowlisted** as `vehicle.compass_direction` in the observed payload family. 92 matching-family frames over two drives; actual receipt times expire after ten seconds and stale letters remain dimmed. Receive-only beside the existing B-CAN auxiliary owner. [October 14 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-10-14_compass_direction_video.md) |
| `0x356`, DLC 8 | byte0 | unsigned percent (`0x63` = 99); raw 0 at key-off/wake is no value, > 100 invalid | **fuel tank level**, 4 Hz. Fell 98 → 48 over the 2026-11-15 drive (Spearman −0.99), linear against `0x2ED` fuel burned and consistent with the owner's 13.56 gal fill; the gallons-per-percent scale disagrees 15–20 % between the two. Bytes 1–7 near-constant. See [finding](../projects/ecu_mapping/findings/promaster_2022/2026-11-15_fuel_level_0x356.md). | **candidate** PCM DID `0227` (AlfaOBD "Fuel Level Percent") is a different calibration: ≈ 0.856 × byte0 + 10.2 over 37 → 18 % ([2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md)). |
| `0x3E2`, DLC 8 | byte0; 9 bits from MSB-first position 10 (byte1 bits 5–0 + byte2 bits 7–5); 14 bits from position 41 | `byte0 − 40 °C`; ≈ `9.9 × field + 6 kPa`; `field / 64 km/h` | **coolant temperature** (PCM `011D`, held-out 0.08 °C), **A/C high-side pressure** (PCM `0329`, same raw as C-CAN `0x41B`; the proposed 9-bit position-10 field matches `0x41B` within one count on 95 % of paired August 19 frames, the 6-bit position-13 view does not extend past 630 kPa), **vehicle speed** (PCM `1737`, 0.2 km/h). 10 Hz while the engine runs. With the engine off the pressure field carries non-pressure values (128, 133, 511 seen), so it is not a pressure source there and is **not** used for telemetry; use C-CAN `0x41B` | candidates, one drive plus the 2026-11-19 width screen; [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) |
| `0x3E6`, DLC 8 | 14 bits from MSB-first position 26 | `8 × field + 3 rpm` | **engine speed** (PCM `01D5`), 10 Hz | candidate, held-out 15–20 rpm across legs (timing-limited); [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) |
| `0x46C` | bytes[4:5] BE, **low 13 bits** (`& 0x1FFF`) | `/ 400` (≈ 0.0025 V/LSB) | **system voltage** — byte[4] HIGH bits are STATUS FLAGS (bit6=0x4000 seen → phantom ~53 V if unmasked). Verified across engine ON→OFF (14.24 V charging → 12.48–12.80 V resting). ~2 Hz. Parked-battery source. | **verified** (mask + sane-range-filtered in `bcan_voltage.py`) |
| `0x46C` | former lock interpretation withdrawn | values previously compared as `..53 00` / `..52 C0` are inside the verified voltage word or its status/load context | **not a lock-state source.** Three controlled repeat cycles produced multiple `...53 C0`, `...53 80`, `...13 80`, and `...13 C0` variants that did not uniquely distinguish the front/cargo states. Retain only the verified voltage decode above. | lock interpretation withdrawn 2026-08-27 |
| `0x5B2` | former byte3 lock interpretation withdrawn | `0x10` persisted through locked, front-only, and all-unlocked states; later `0x0C` followed the driver-door close/final-lock interval | **not a verified lock-state source.** Keep raw only until a separately controlled meaning exists. | lock interpretation withdrawn 2026-08-27 |
| `0x5E2` | byte1 | `0x02` all locked; `0x06` front unlocked/cargo locked; `0x00` front and cargo unlocked | **verified front/cargo lock-domain feedback.** An independent receive-only session repeated the complete `02 → 06 → 00 → 02` sequence three times with physical owner confirmation and different `0x1EF` counters/CRCs. During a driver-door-open failed-lock control it remained `00` and no lock-all application frame appeared; after the door was latched, the successful lock returned it to `02`. Do not expand these domains into individual driver/passenger/sliding/rear lock booleans. | **verified on this van**, [2026-08-26/27 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-08-26_rfh_lock_unlock_can.md) |
| `0x760` | DBC/cantools Motorola `u17be@8` in the DLC-6 payload | whole kilometres; miles = `raw × 0.621371192237334` | **ICS-local accumulated-distance copy, not authoritative dash mileage.** Against 302 exact ICS `22 2001` responses, the frozen relationship is `DID_tenths_km = 10 × passive_raw`: 174 time-near matches had 0 raw-count p95 error and 0.172 raw-count mean absolute error; the only nonzero mismatch was one 1 km update step. A sparse chronological holdout retained only 0-or-1-km timing differences. The end-of-drive dash remained about 11.6 mi above the passive/ICS projection, consistent with the earlier 11.1 mi absolute offset. | **strong replicated candidate for starred/local odometer only; absolute baseline unresolved**, [2026-08-30 evidence](../projects/ecu_mapping/findings/promaster_2022/2026-08-30_three_bus_drive_odometer_validation.md) |
| `0x760`, DLC 6 (same frame) | bytes 4-5 | `(b4 << 3) \| (b5 >> 5)`, unsigned 11 bits, miles; raw `0x7FF` = no value (wake/key-off, `FFF15C8EFFE0`); low 5 bits of b5 always 0 | **distance to empty**, 1 Hz. Fell 281 to 126 over the 2026-11-15 drive while the tank level fell 99 to 49 %; read 262 at the post-fill wake and 261 running, against the owner's 260 mi cluster reading. See [finding](../projects/ecu_mapping/findings/promaster_2022/2026-11-15_fuel_level_0x356.md). | **candidate** (one owner-confirmed point) |
| `0x082` | ASCII multiplex | — | user's OWN gear ("running_van_no_internet"), **not factory** — ignore | verified (owner-added) |
| signature set | — | — | B-CAN identity guard: `0x46C 0A0 0E0 2EA 3DC 3DE 3E0 3E2 3E4 3E6 354 356` | used by `classify_bus()` |

The independent September 4 drive replicated the B-CAN `0x760` distance
candidate above without changing its field or formula: 446 of 482 ICS
references matched within 100 ms (92.5% coverage), 435 were exact, and 11
differed by one kilometre at an update boundary. The prior absolute dash offset
remains unresolved, so this strengthens only the starred ICS-local candidate.
See the [September 5 review](../projects/ecu_mapping/findings/promaster_2022/2026-09-05_drive_inventory_oil_candidates.md).

---

## Wake / sleep semantics (load-bearing — read before parked work)

- **CAN-CH wake is intentionally unmapped.** Never reuse the C-CAN RFH poke or B-CAN `0x7FF`
  burst on pins 12/13.
- **Door events:** One door-open capture recorded zero B-CAN frames. The two 10 s
  `tmp/captures/{ccan,bcan}/events/wake_from_sliding_door_open.log` recordings checked
  offline on 2026-12-29 show voltage on both buses. C-CAN had 100 `0x41A` frames
  (12.6–12.7 V) and B-CAN had 20 `0x46C` frames (12.48–12.64 V). Both logs start
  after wake. They establish neither prior silence nor that opening a door alone wakes either bus.
- **B-CAN wake:** a **key-fob UNLOCK wakes it (~95 s window)**. Ignition/engine wakes it too. A guarded test TX-woke silent B-CAN with 75 standard `0x7FF` DLC-0 attempts at 20 ms spacing. Verified 2026-06-26; captures in `tmp/captures/bcan/events/wake_from_*`. The current `lib/can_wake.py` `b-can` profile preserves that exact bounded method only after permanent-role, pair, same-boot topology, lock, inhibit, silence, and passive-state gates. It requires a post-wake B-CAN signature plus sane verified `0x46C` voltage before returning, and the opt-in scheduled monitor publishes that sample only after exact passive restoration. The first permanent-role run on 2026-08-24 sent exactly 75 B-CAN frames, returned 12.32 V, restored ERROR-ACTIVE/listen-only with zero errors, and was followed by temporary C-CAN broadcast/`0x41A` activity. No accessory-rail/dashcam effect was checked. B-CAN remains preferable because it avoids the explicit RFH accessory wake, but its actual energy advantage is not quantified and cross-network activity means it must not be assumed to affect only one ECU branch.
- **C-CAN wake — the Pi CAN wake it, but only with an *addressed* poke (verified 2026-07-08, twice):**
  - A raw `0x7FF` broadcast burst @500k does **NOT** wake a parked C-CAN (verified 2026-07-07 — ~490 frames drew only a lone 0x200). Selective wake: junk broadcast frames aren't a wake reason.
  - But **a single addressed UDS read to `rf_hub`** (KL30-powered / always-awake RKE receiver) **wakes the full C-CAN broadcast schedule**: confirmed-asleep bus (0 frames/3 s) → one `22` read → ~17.5k frames/15 s incl. **`0x41A` @10 Hz (~12.8 V)** → re-sleeps **~30 s** after traffic stops (shorter than B-CAN's ~95 s). A diag exchange with an awake KL30 module is what triggers the gateway's network-management wake.
  - **Consequence:** the physical wake method can obtain parked voltage from the C-CAN tap (wake-poke RF Hub → passive `0x41A` read); it also explains why the former single-adapter B-CAN-vs-C-CAN conflict was unnecessary. This is evidence about vehicle behavior, not authorization to wake a permanent role.
  - **Historical implementation evidence:** `ccan_voltage.py --wake` was live-tested 2026-07-08 (one `22 F190` read to RF Hub → raw `0x41A=B0`, correctly decoded as **12.80 V**). The fixed-channel CLI remains retired. On the permanent `gs_usb` role, ordinary automatic retransmission of that first sleeping-bus request produced a valid response but left the controller ERROR-WARNING, and link down/up did not clear its transmit error state; the global restoration inhibit correctly latched and exact Board A USB reset recovered both roles. The maintained `c-can` profile therefore uses controller ONE-SHOT plus a short fixed series of physical RFH `22 FEFF` SingleFrames. `FEFF` is the compact DID explicitly recorded positive after the saved engine window ended; its four data bytes make `62 FEFF <4 bytes>` the largest response that still fits one ISO-TP SingleFrame. The payload is never logged. This wake needs neither a multi-frame VIN response nor FlowControl. Once C-CAN signatures appear, the same exclusive owner switches ONE-SHOT off and performs one normally acknowledged `22 FEFF` validation read. Fresh `0x2EF` ignition presence or `0x0FC >= 400 rpm` refuses every send. COP ALERT's separate supervisor is its intended consumer and restores passive state between fixed 15-second parked refreshes.
  - **Permanent-role validation (2026-08-24):** from a passively proven silent C-CAN, ten ONE-SHOT `22 FEFF` attempts produced full C-CAN signatures; the under-lock switch to normal retry then returned the exact positive `62 FEFF` SingleFrame. The complete transaction added eleven TX packets, returned listen-only/ONE-SHOT-off/`restart-ms 0`/ERROR-ACTIVE, left every CAN error counter at zero, and created no inhibit. The temporary validation marker was separate from the dashboard marker, so no COP lights or notifications were triggered.
  - **Vonstar aggregate-state validation (2026-08-27 local):** two independent passive three-second preflights proved both C-CAN and B-CAN silent before separate runs. Each fixed C-CAN wake plus one no-retry BCM `22 0130` read exposed three identical B-CAN `5E2#00020000` frames during a 2.5-second passive sample, correctly returning owner-confirmed all-locked state. Both BCM responses were exact `62 0130 AC`. Each C-CAN TX delta was exactly 12 (ten ONE-SHOT wake attempts, one wake validation, one BCM read); B-CAN/CAN-CH TX stayed unchanged. Every role restored exact passive/error-free state with no inhibit. This verifies repeatability across two silent-start cycles in the all-locked domain, not every sleep cycle or lock domain.
  - **Historical low-level implementation (2026-07-09):** `lib/canbus.py`
    formerly included `detect_bus()`, `tx_wake_burst()`, `poke_wake()`, and
    `wake()`. Those fixed-channel wake helpers were removed during the
    permanent-role migration. The maintained low-level API retains passive
    `identify_bus()` and the `CCAN_SIG`/`BCAN_SIG` evidence sets; it neither
    resolves USB identity nor confers ownership. Current callers must first own
    and revalidate the exact logical role/channel, and no maintained voltage or
    recorder path uses these signatures to transmit or hunt among ephemeral
    `canN` devices.
- **Current shared implementation:** both fixed profiles take the logical-role lock and freshly
  resolved-channel lock exclusively, revalidate USB identity and the same-boot role/pair record,
  require an exact classical-CAN passive baseline, honor all same-boot inhibits and caller state
  gates, arm with explicit `restart-ms 0` and the profile's fixed ONE-SHOT policy, validate their
  role-specific wake evidence, then restore and verify the captured listen-only, ONE-SHOT-off,
  `restart-ms 0` state before returning. A failed or
  unprovable restore latches a wildcard same-boot inhibit. Passive observers or active-drive
  ownership win contention; wake returns `can_busy` and never stops them. No public caller supplies
  a `canN`, bitrate, pair, identifier, payload, burst count, cadence, or restoration setting.
  The installed `gs_usb` controllers reject automatic bus-off restart but support ONE-SHOT; both
  facts were live-confirmed on the unconnected spare. B-CAN keeps ONE-SHOT off because its verified
  burst is promptly acknowledged. C-CAN fixes ONE-SHOT on to prevent sleeping-RFH retransmission
  from accumulating an unrecoverable warning state. Ordinary active diagnostics and every passive
  baseline explicitly set ONE-SHOT off.
- **TX side effect (GOTCHA):** the rf_hub wake-poke also wakes the BCM → **switched accessory rails power up** (dash USB / dashcam boots), following the ~30–60 s awake window. Verified 2026-07-08. Owner has OK'd unprompted parked TX; just account for the side effect when reading evidence (an unexplained parked dashcam boot may be our own diag traffic — or a free bus-wake detector). tpms-logger is zero-TX in idle by design.
- **Remote-unlock status:** BCM diagnostic actuation remains power-mode gated (`7F..22` key-off even with the network awake), but the separate internal application-message path is live-verified at C-CAN `0x1EF`. On 2026-08-26, after controlled fob mapping and independent front-unlock replication, one separately authorized counter-current/CRC-correct `front-unlock` frame unlocked the front doors without a fob press. The composite used the fixed RF-Hub wake under uninterrupted exact C-CAN ownership and restored classical listen-only/ERROR-ACTIVE state with zero errors and no inhibit. This proves the narrow front-unlock mechanism, not permission for arbitrary/automatic access control. See the [2026-08-26 finding](../projects/ecu_mapping/findings/promaster_2022/2026-08-26_rfh_lock_unlock_can.md).

---

## Per-module DID maps (per-ECU — do NOT merge into one list)

DID namespaces are **per-ECU**: the radar's `0x0845` and any other module's `0x0845` are
unrelated. Each module keeps its own canonical map next to its analysis:

- **radar_acc** → [`projects/radar/findings/did_map.md`](../projects/radar/findings/did_map.md) — canonical 56-DID map (sessions, security, routines, DTCs, angle scaling). Full sweep: `projects/radar/findings/radar_acc_did_sweep.txt`.
- **rf_hub** → [`projects/tpms/README.md`](../projects/tpms/README.md) — TPMS/RKE DID map inline (pressure `31D0-31D3`, sensor-ID `31CB-31CE`, snapshot/extended-data DIDs, the verified wheel↔slot table). Full sweep: `projects/tpms/findings/rf_hub_did_sweep.txt`.
- **tcm / shifter / bcm_ccan / cluster / telematics / pcm** → [`2026-07-21 candidate DID inventory`](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_candidate_did_inventory.md) for complete inherited-session `F100-F1FF` results and BCM candidate/page inventories; [`2026-07-22 C-CAN AlfaOBD correlation`](../projects/ecu_mapping/findings/promaster_2022/2026-07-22_ccan_alfaobd_live_correlation.md) for installed runtime-profile aliases, bounded cluster/TCM/PCM polling sets, controlled BCM `0130/0152` door and `0132/0150` brake groups, and the engine-off PCM legacy-session result. The complete BCM session-03 `4000-40FF` page found only default-visible `40A1`, `40A2`, `40AA` and session-gated `40A3`, `40A6`; no other session-only positive appeared. Keep these namespaces separate; Alfa-rendered labels/scaling remain candidates unless controlled state or an exact decoder verifies them.
- **cluster live data** → [`2026-07-24 singleton correlation`](../projects/ecu_mapping/findings/promaster_2022/2026-07-24_cluster_singleton_correlation.md) independently discriminates AlfaOBD labels `Engine speed`, `Vehicle speed`, `Actual Gear`, `Battery Voltage (+30)`, and `Outside temperature` to cluster DIDs `1000`, `1002`, `0107`, `1004`, and `1005`. Battery `1004` supports AlfaOBD's `raw x 0.1 V` rendering over observed raw values `0x76-0x79`; speed scale, the non-P gear enum, the temperature formula, and independent physical voltage remain unverified. A direct Alfa-closed comparison produced identical responses after positively acknowledged `10 01` and `10 03`, proving default session suffices and extended session adds no access for this set. A separate no-session pass also succeeded, but its inherited session was not positively identified. The [`2026-07-25 idling logger shakedown`](../projects/ecu_mapping/findings/promaster_2022/2026-07-25_cluster_idle_logger_shakedown.md) added 623 nonzero `1000` samples: raw `2936..6136` fell from an initial high, warm-up-like value to a stable band near `3000` while `1002=00` and `0107=00`. The subsequent [`DID 1000 broadcast correlation`](../projects/ecu_mapping/findings/promaster_2022/2026-07-26_cluster_did1000_broadcast_correlation.md) exact-linked those 623 samples and ranked `0x0FC` bytes 0–1 (`u16be`) first with full coverage, R² 0.9998896, a unit-slope fit, and 6.42 raw-count RMSE. The loaded PCM campaign now independently establishes the physical `0x0FC / 4 rpm` scale; cluster `1000` mirrors the same broadcast raw value.
- **PCM live data** → [`2026-07-26 simultaneous Plots/wire mapping`](../projects/ecu_mapping/findings/promaster_2022/2026-07-26_pcm_plots_idle_mapping.md) maps the current-vehicle Alfa profile's eleven-item idle polling cycle to PCM DIDs `022A`, `011D`, `0413`, `0188`, `0227`, `01A1`, `019B`, `019E`, `019C`, `06DA`, and `069E`. The [`2026-07-27 loaded-drive mapping`](../projects/ecu_mapping/findings/promaster_2022/2026-07-27_pcm_plots_loaded_drive_mapping.md) adds exact `01D5` engine rpm, loaded signed `06DA x 0.04 Nm`, and `069F - 64 °C` VVT-oil-temperature evidence. Passive `0x41D` byte2 x4 kPa, `0x2ED` byte0 -40 °C, and `0x0FC` u16be /4 rpm are allowlisted engine-oil-pressure, coolant-temperature, and engine-speed sources. The [`2026-07-30 generator-duty direct read`](../projects/ecu_mapping/findings/promaster_2022/2026-07-30_pcm_generator_duty_direct_read.md) qualifies the narrowly guarded `generator.field_duty` source `pcm.did.01a1`: physical padded `22 01A1`, exact `62 01A1 <u16be>`, and `% = raw x 100 / 32768`, with no explicit session change. The broker implementation keeps that path engine-running-only, immutable, and separate from a generic DID API. Passive torque remains unresolved; the PCM profile's legacy `21 18` transmission-temperature and `21 62` turbine-speed rows returned `7F 21 31` throughout the drive and must not be used.
- **PCM live data (2026-11-18)** → [2026-11-18 reference drive](../projects/ecu_mapping/findings/promaster_2022/2026-11-18_pcm_plots_reference_drive.md) ties 19 AlfaOBD Plots labels to PCM DIDs with exact decodes (`0123`, `0174`, `06DA`, `040E`, `022A`, `011D`, `0329`, `067C`, `0125`, `1737`, `06E3`, `0127`, `0227`, `01CA`, `0234`, `02BB`, `02BD`, `0109`, `01D5`) and records which have passive carriers.
- **tcm / pcm (2026-09-24 in-vehicle-client addendum)** → [`2026-09-24 in-vehicle F1 scan`](../projects/ecu_mapping/findings/promaster_2022/2026-09-24_in_vehicle_f1_scan.md) records TCM `22 211B–213E` and `026B` positives, with catalog clutch-fill/adaptation decodes for `211F–212E` and `213B–213E`, in the TCM namespace only. It separately records PCM default-session positives `0137`, `0320`, `1FCC–1FD9`, and KWP `21 01–07` first frames, plus NRC `12` at `1FDA/1FDB`, in the PCM namespace only. The same summary was added to the [candidate DID inventory](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_candidate_did_inventory.md#2026-09-24-addendum-in-vehicle-f1-client-reads).
- **abs_canch / eps_canch / half_canch / orc_canch** → identity only, in the [CAN-CH verification](../projects/ecu_mapping/findings/promaster_2022/2026-07-25_canch_live_verification.md) and the 2026-09-24 F1A0/F132/F100 results in the in-vehicle F1 scan finding. No DID sweep has been run.
- **ics_bcan / uconnect_bcan / climate_bcan / emcm2_bcan** → [`2026-07-21 B-CAN live ECU discovery`](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_bcan_live_ecu_discovery.md) for exact addressing/identity, DTC semantics, result-only routines, and inherited-session `F100-F1FF`; [`live AlfaOBD status correlation`](../projects/ecu_mapping/findings/promaster_2022/2026-07-21_alfaobd_live_status_correlation.md) for exact common scalars, candidate ICS/Uconnect status groups, and controlled EMCM2 `2A00/2A01` rotary/Mute/Screen mappings. The selected Climate profile failed variant verification, so its observed gauge labels/scales are explicitly invalid for the installed ECU.

**PCM thermal follow-up, 2026-09-06:** parked ignition-on/engine-off physical
padded `22 069F` returned `62 06 9F 60` (32 °C / 89.6 °F) without a session
change. Thirteen matching production pairs independently verified the
engine-running VVT gauge at 75.2–80.6 °F. The paired standardized EOT candidate
`22 F45C` was rejected with `7F 22 12`; it is not a working telemetry source
in this tested recipe. Exact passive restoration completed after two C-CAN
TX packets, with zero errors/inhibits and no B-CAN/CAN-CH TX change.
[Evidence](../projects/ecu_mapping/findings/promaster_2022/2026-09-05_drive_inventory_oil_candidates.md#september-6-live-support-and-recorder-recovery).

To plan a new module inventory without touching CAN, run, from the repository root,
`python3 -m tools.did_sweep <key> START END` (dry-run is the default). A parked live run requires
the explicit `--execute --confirm-parked --pair ... --conditions ...` gates described in the root
README. Checkpointed JSONL plus an atomic summary land under `tmp/inventories/<key>/`; a clean,
complete run also produces a compatibility text view under `tmp/sweeps/`. Promote selected evidence
and its per-ECU analysis into that project's `findings/`, then add a pointer row here.
