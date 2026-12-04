/**
 * Drive page 2, "Sensors" (design 3.1.1): the fuel tank level and range, the estimated fuel
 * rate, the odometer, radar aim, transmission shaft speeds with their ratio, target torque,
 * intake air and A/C high side. Nothing page 1 already shows (speed limit, ACC, gear, power,
 * torque, instant economy) is repeated here. One screen, no scrolling, at 800×1280 portrait and
 * 1280×800 landscape. Loaded lazily the first time page 2 is shown; while page 1 is on screen
 * none of this is mounted.
 *
 * Every changing piece is a module-level computed string bound to a text node or attribute, so
 * the tree renders once and later updates touch only the text that changed.
 */

import { computed, useComputed } from "@preact/signals";
import { Tile } from "../components/Tile.jsx";
import { TileLabel } from "../components/TileLabel.jsx";
import { DriveFooter } from "./DriveFooter.jsx";
import { liveValue, obs, isHidden, dayClock } from "../app/derive.js";
import * as store from "../store.js";
import { DASH } from "../format.js";
import { candidateReadingModel } from "../candidateReading.helpers.js";
import { fuelRateText } from "../fuelEconomy.helpers.js";
import { FUEL_LEVEL, FUEL_RANGE } from "../fuelLevel.js";
import { FUEL_FLOOR } from "../fuelFloor.js";
import { tankTileModel } from "../fuelFloor.helpers.js";
import {
  RADAR_TILE_AXES,
  radarTileModel,
  ratioText,
} from "./driveMore.helpers.js";
import { PARKED_CHANGE_TITLE, WINDOW_CHANGE_TITLES } from "../radarAim.js";

// Fuel rate: read from the record (candidate quality, so derive.obs would never call it live).
// No sub-line: the instant economy it used to carry sits under page 1's Speed numeral.
const fuel = computed(() => fuelRateText(store.metricSignal("engine.fuel_rate").value));
const fuelCls = computed(() => "tile tile--value area-d2fuel " + (fuel.value === DASH ? "tile--off" : "tile--live"));
const fuelUnit = computed(() => (fuel.value === DASH ? "" : "gal/h"));

function FuelTile() {
  return (
    <section class={fuelCls} aria-label="Fuel rate">
      <TileLabel text="Fuel rate" />
      <div class="tile__value num">
        <span>{fuel}</span>
        <span class="tile__unit">{fuelUnit}</span>
      </div>
      <div class="tile__sub"></div>
    </section>
  );
}

// Fuel tank: level percent with the distance to empty beneath it (both candidate quality, read from
// the record like the rate). Dims like the held tiles when the level is a retained reading.
const tankRec = computed(() => store.metricSignal(FUEL_LEVEL.metric).value);
const tankObs = computed(() => obs(FUEL_LEVEL.metric).value);
// The gauge keeps counting below the van's own 0 % (fuel_floor.json): the numeral, sub-line and
// red state come from one model, which is the plain tile while the floor is 0 and no episode is open.
const tankModel = computed(() => {
  const lite = store.statusLite.value;
  const full = store.summary.statusFull.value;
  return tankTileModel({
    levelRec: tankRec.value,
    levelObs: tankObs.value,
    rangeRec: store.metricSignal(FUEL_RANGE.metric).value,
    rangeObs: obs(FUEL_RANGE.metric).value,
    block: (lite && lite[FUEL_FLOOR.status_key]) || (full && full[FUEL_FLOOR.status_key]) || null,
    stale: store.statusStale.value,
  });
});
const tank = computed(() => tankModel.value.value);
const tankUnit = computed(() => (tank.value ? "%" : ""));
const tankCls = computed(() => "tile tile--value area-d2tank " +
  (!tank.value ? "tile--off" : tankModel.value.live ? "tile--live" : "tile--held") +
  (tankModel.value.negative ? " tile--below-empty" : ""));
const tankSub = computed(() => tankModel.value.sub);

function TankTile() {
  return (
    <section class={tankCls} aria-label="Fuel tank">
      <TileLabel text="Fuel tank" />
      <div class="tile__value num">
        <span>{tank}</span>
        <span class="tile__unit">{tankUnit}</span>
      </div>
      <div class="tile__sub">{tankSub}</div>
    </section>
  );
}

// Candidate readings without a retained value (intake air, A/C high side): the record is read
// directly, as for the fuel rate, because derive.obs would never call candidate quality live.
function CandidateTile({ name, label, area }) {
  const model = useComputed(() => candidateReadingModel(name, store.metricSignal(name).value));
  const cls = useComputed(() => `tile tile--value area-${area} tile--${model.value.kind}`);
  const text = useComputed(() => model.value.text);
  const unit = useComputed(() => model.value.unit);
  return (
    <section class={cls} aria-label={label}>
      <TileLabel text={label} />
      <div class="tile__value num">
        <span>{text}</span>
        <span class="tile__unit">{unit}</span>
      </div>
      <div class="tile__sub"></div>
    </section>
  );
}

// Turbine ÷ output shaft ratio under the Output shaft numeral (page 1's RPM tile carries the gear).
const ratio = computed(() =>
  ratioText(liveValue("transmission.turbine_speed").value, liveValue("transmission.output_speed").value),
);

// Radar aim: latest angle per axis (current record, else the dated last reading), plus the
// broker's 1-minute, 5-minute and 30-minute means, the signed change over the current drive and
// the change across the park before it.
// They ride on status-lite, which republishes only when its stable projection (these included)
// changes; status_full is the fallback.
const radar = computed(() => {
  void dayClock.value; // "last 3:10 pm" becomes "yesterday 3:10 pm" after midnight
  const axes = {};
  for (let i = 0; i < RADAR_TILE_AXES.length; i += 1) {
    const axis = RADAR_TILE_AXES[i];
    const rec = store.metricSignal(axis.name).value;
    const o = obs(axis.name).value;
    axes[axis.id] = {
      fresh: Boolean(rec && rec.available && !rec.stale && typeof rec.value === "number"),
      value: rec && typeof rec.value === "number" ? rec.value : null,
      held: o.kind === "held" && o.retained ? o.retained : null,
    };
  }
  const lite = store.statusLite.value;
  const full = store.summary.statusFull.value;
  const pick = (key) => (lite && lite[key]) || (full && full[key]) || null;
  return radarTileModel({
    axes,
    windows: pick("radar_alignment"),
    polling: pick("radar_alignment_polling"),
    nowMs: Date.now(),
  });
});
const radarCls = computed(() => "tile area-d2radar drive2-radar" + (radar.value.live ? "" : " drive2-radar--held"));
const radarNote = computed(() => radar.value.note);
const radarText = RADAR_TILE_AXES.map((axis) => ({
  id: axis.id,
  label: axis.label,
  latest: computed(() => radar.value.axes[axis.id].latest),
  aim: computed(() => radar.value.axes[axis.id].aim),
  m1: computed(() => radar.value.axes[axis.id].m1),
  m5: computed(() => radar.value.axes[axis.id].m5),
  m30: computed(() => radar.value.axes[axis.id].m30),
  drive: computed(() => radar.value.axes[axis.id].drive),
  parked: computed(() => radar.value.axes[axis.id].parked),
}));

function RadarTile() {
  return (
    <section class={radarCls} aria-label="Radar aim">
      <div class="drive2-radar__head">
        <TileLabel text="Radar aim" />
        <div class="drive2-radar__note">{radarNote}</div>
      </div>
      <div class="drive2-radar__axes">
        {radarText.map((t) => (
          <div class="drive2-radar__axis" key={t.id}>
            <div class="drive2-radar__name">{t.label}</div>
            <div class="drive2-radar__value num">{t.latest}</div>
            <div class="drive2-radar__aim">{t.aim}</div>
            <div class="drive2-radar__row">
              <span title={WINDOW_CHANGE_TITLES[60]}>Δ 1 min</span>
              <b class="num">{t.m1}</b>
            </div>
            <div class="drive2-radar__row">
              <span title={WINDOW_CHANGE_TITLES[300]}>Δ 5 min</span>
              <b class="num">{t.m5}</b>
            </div>
            <div class="drive2-radar__row">
              <span title={WINDOW_CHANGE_TITLES[1800]}>Δ 30 min</span>
              <b class="num">{t.m30}</b>
            </div>
            <div class="drive2-radar__row">
              <span>Δ drive</span>
              <b class="num">{t.drive}</b>
            </div>
            <div class="drive2-radar__row" title={PARKED_CHANGE_TITLE}>
              <span>Δ parked</span>
              <b class="num">{t.parked}</b>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

export default function DriveMore({ page, onPageChange }) {
  const show = (id) => !isHidden("drive", id);
  return (
    <>
      <div class="drive2">
        {show("field") && <TankTile />}
        {show("fuel") && <FuelTile />}
        {show("radar") && <RadarTile />}
        {show("turbine") && <Tile name="transmission.turbine_speed" label="Turbine" area="d2turb" />}
        {show("output") && <Tile name="transmission.output_speed" label="Output shaft" area="d2out" sub={ratio} />}
        {show("target") && <Tile name="engine.target_crankshaft_torque" label="Target torque" area="d2target" />}
        {show("odometer") && <Tile name="vehicle.odometer" label="Odometer" area="d2odo" />}
        {show("intake") && <CandidateTile name="engine.intake_air_temperature" label="Intake air" area="d2iat" />}
        {show("acpress") && <CandidateTile name="hvac.ac_high_side_pressure" label="A/C high side" area="d2airc" />}
      </div>
      <DriveFooter page={page} onPageChange={onPageChange} />
    </>
  );
}
