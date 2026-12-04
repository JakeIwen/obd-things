# Tile heat gradients beyond the alternator

tier: T2 (dashboard feature, frontend-only deploy; review before push)
last reviewed commit: 4bc328e (the page-2 cleanup this request follows; reviewed by gpt-6.2-astra)

## Objective

Owner request, 2026-12-03: "similar to the alternator gauge, apply color temperature gradients
to other fields as applicable, based on my vehicle, transmission model, etc." The alternator
field tile already shades its numeral and sparkline yellow → orange → red from 60 % to 100 %
(`TILE_HEAT` in `projects/vehicle_data/dashboard/src/tileHeat.helpers.js`).

## How the existing mechanism works

- `TILE_HEAT` maps metric → `{from, to}`; only rising ranges are supported (yellow at `from`,
  red at `to` and above, nothing below `from`).
- `components/Tile.jsx` sets the numeral colour through the CSSOM from `heatFraction` +
  `mixHeat(--heat-* tokens)`; `components/Sparkline.jsx` and `dialogs/Chart.jsx`
  (`drawChart(..., heatRangeFor(name))`) lay the range along the line.
- The inline colour beats the class colour today, so a heat colour would hide a warning
  (`tile--amber`/`tile--red` from `m.colour`). Decide: skip heat while `m.colour.value` is set,
  so warnings and red bands outrank display heat.
- `DriveMore.jsx`'s `CandidateTile` (Intake air, A/C high side) does not use `Tile`, so it needs
  heat support added (or a shared hook extracted from `Tile.jsx`).
- Tests pinning the current set: `test/tileHeat.test.mjs` (asserts `TILE_HEAT` keys),
  `test/demoData.test.mjs` and `test/historySeed.test.mjs` (alternator range). The demo scene
  (`tools/demo_data.mjs`) may need values that show a gradient.
- `docs/design.md` section 5 says numerals change colour only for a confirmed warning or a red
  band; the alternator is the existing exception. Update that rule and the drive-pages notes.

## Vehicle facts (verified in the repo)

- Engine: 3.6 L Pentastar V6 (gas), 280 hp @ 6,400 rpm (Ram/Stellantis spec pages). No official
  redline found; one unofficial aggregator says 6,800.
- Transmission: ZF 948TE / 9HP48 (`lib/modules.py`, `docs/bus-map.md` tcm row). No published
  948TE overtemp threshold found on the web; general ATF guidance puts 175–220 °F as normal and
  220 °F+ as accelerated fluid wear.
- R-1234yf A/C: no published ProMaster high-side cutout found on the web. The FCA service docs on
  the Mac (`/Users/jacobr/Jake/J2534/service_docs/ram_2022_GAS_3`) are the place to confirm the
  948TE overtemp point and the A/C high-pressure cutout; not reachable from vanpi.
- Existing thresholds (`src/bands.js` `LIMITS`, which match the tier-0 warning rules): coolant
  normal ≤ 220, red 230, critical 240 °F; transmission normal ≤ 183, red 230 °F; VVT oil normal
  ≤ 219, red 230 °F. Units: intake air °F, A/C high side psi (`intake_ac_metrics.py`).

## Proposed ranges (decide, then disclose to the owner)

| Metric | from → to | Reason |
| --- | --- | --- |
| `engine.coolant_temperature` | 220 → 230 °F | band's normal ceiling to its red threshold |
| `engine.vvt_oil_temperature` | 219 → 230 °F | same |
| `transmission.oil_temperature` | 200 → 230 °F | 9HP highway temps sit near 190–200; red is the rule's 230 |
| `engine.rpm` | 4,500 → 6,400 rpm | peak power point as the top; 4,500 is the band span's end |
| `engine.intake_air_temperature` | 120 → 160 °F | heat-soak range where the PCM pulls timing |
| `hvac.ac_high_side_pressure` | 300 → 430 psi | above hot-day running pressure, toward typical cutouts |

Excluded on purpose: voltage and oil pressure (the bad side is low, which this rising-only scheme
doesn't express; their bands already cover it), power/torque/speed (high isn't harmful; speeding
has its own rule), tires (own bands).

## Constraints

- The van was running at hand-off (2026-12-03 ~17:15 MST). While `vehicle_state.running` is true:
  no Pi-local tests, builds or Chromium captures beyond the frontend deploy build itself; send
  suites to the Mac compute worker (`pi_compute.py run repo-dashboard-suite` / `repo-full-suite`).
- README screenshots 02 and 17 (Drive Sensors) still show the pre-4bc328e page 2; retake them
  (`node tools/readme_shots.mjs --only 02,17`, then look, then `--promote`) only when parked and
  the Pi is calm. Retake any shot that shows a newly heated tile too.
- Model Gateway was bypassed in the writing session, so the Astra review ran through
  `codex exec -m gpt-6.2-astra -s read-only`.

## Next step

Implement the table above (plus the warning-outranks-heat rule and CandidateTile support), update
tests and docs, run the dashboard gate on the Mac, get the Astra review, commit, push, and do the
frontend deploy (`npm run build` in `dashboard/`; allowed while driving).
