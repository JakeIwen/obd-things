// Broker-card wording for the scan-tool pause. Times are local; pin the van's zone.
process.env.TZ = "America/Denver";

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { brokerModel } from "../src/views/historySystem.helpers.js";
import { SCAN_TOOL_PAUSE, SCAN_TOOL_PAUSE_LABEL, scanToolPauseRow } from "../src/scanToolPause.helpers.js";

const NOW = Date.parse("2026-11-23T23:30:00Z"); // 4:30 pm MST
const FULL = JSON.parse(readFileSync(new URL("./fixtures/summary-v2.json", import.meta.url), "utf8")).status_full;
const base = (over) => ({
  state: "none", resumes: 0, resume_limit: 3, quiet_needed_seconds: 60, quiet_seconds: null,
  paused_at: null, last_tester_request_at: null, original_reason: null,
  last_outcome: null, last_outcome_at: null, ...over,
});
const text = (over) => scanToolPauseRow(base(over), NOW).v;

test("the row is absent unless the broker reports the object", () => {
  for (const bad of [undefined, null, false, "paused", 3, [], {}, { state: "bogus" }, { state: 7 }]) {
    assert.equal(scanToolPauseRow(bad, NOW), null, String(bad));
  }
});

test("the shared vocabulary is the one the broker uses", () => {
  assert.equal(SCAN_TOOL_PAUSE.reason, "scan_tool_connected");
  assert.equal(SCAN_TOOL_PAUSE_LABEL, "Scan tool pause");
});

test("checking and paused states", () => {
  assert.deepEqual(scanToolPauseRow(base({ state: "checking" }), NOW),
    { k: "Scan tool pause", v: "Checking whether a scan tool is connected", tone: "" });
  const paused = scanToolPauseRow(base({ state: "paused", paused_at: "2026-11-23T23:51:00+00:00" }), NOW);
  assert.equal(paused.v, "Paused since yesterday 4:51 pm · polling resumes after 60 s with no scan tool request".replace("yesterday ", "tomorrow ").replace("tomorrow ", ""));
  assert.equal(paused.tone, "amber");
  assert.equal(text({ state: "paused" }), "Paused · polling resumes after 60 s with no scan tool request");
  assert.equal(text({ state: "paused", paused_at: "not a time", quiet_needed_seconds: "x" }), "Paused");
});

test("every outcome has wording, in local time", () => {
  const t = "2026-11-24T00:23:00Z"; // 5:23 pm MST
  assert.equal(text({ resumes: 1, last_outcome: "resumed", last_outcome_at: t }), "Resumed 5:23 pm (1 of 3 this engine run)");
  assert.equal(text({ resumes: 3, last_outcome: "limit_reached", last_outcome_at: t }), "Limit reached; the helper stays off until the engine stops");
  assert.equal(text({ last_outcome: "engine_stopped", last_outcome_at: t }), "Engine stopped during the pause 5:23 pm");
  assert.equal(text({ last_outcome: "not_scan_tool", last_outcome_at: t }), "No scan tool seen 5:23 pm; the helper stays off until the engine stops");
  assert.equal(text({ last_outcome: "unobserved", last_outcome_at: t }), "Could not check for a scan tool 5:23 pm; the helper stays off until the engine stops");
  assert.equal(text({ last_outcome: "abandoned", last_outcome_at: t }), "Pause ended early 5:23 pm; the helper stays off until the engine stops");
  for (const name of SCAN_TOOL_PAUSE.outcomes) {
    const row = scanToolPauseRow(base({ last_outcome: name === "ineligible" ? "ineligible:hold_active" : name }), NOW);
    assert.ok(row.v.length > 0 && !row.v.includes("_"), row.v);
  }
});

test("a resume from before the count was reset is not this engine run's", () => {
  const t = "2026-11-24T00:23:00Z";
  assert.equal(text({ resumes: 0, last_outcome: "resumed", last_outcome_at: t }), "None this engine run");
  assert.equal(text({ resumes: 1, last_outcome: "resumed", last_outcome_at: t }), "Resumed 5:23 pm (1 of 3 this engine run)");
});

test("every ineligible fact reads as words", () => {
  for (const fact of SCAN_TOOL_PAUSE.ineligible_facts) {
    const v = text({ last_outcome: "ineligible:" + fact });
    assert.match(v, /^Not paused: [a-z -]+; the helper stays off until the engine stops$/, v);
  }
  assert.equal(text({ last_outcome: "ineligible:hold_active" }), "Not paused: a broker restart was under way; the helper stays off until the engine stops");
  assert.match(text({ last_outcome: "ineligible:brand_new_fact" }), /brand new fact/);
  assert.match(text({ last_outcome: "ineligible" }), /not eligible/);
});

test("idle with no outcome, a spent resume count, and unknown outcomes", () => {
  assert.equal(text({}), "None this engine run");
  assert.equal(text({ resumes: 2, last_outcome: "not_scan_tool" }).startsWith("No scan tool seen"), true);
  assert.equal(text({ resumes: 2, last_outcome: "from_the_future" }), "No pause now · 2 of 3 resumes used");
  assert.equal(text({ resumes: "x", last_outcome: 5 }), "None this engine run");
});

test("broker: a scan-tool pause shows on the helper row and its own row; absent when the broker omits it", () => {
  const f = { ...FULL };
  f.active_drive = { ...f.active_drive, state: "idle", reason: "scan_tool_connected", interface_mode: "listen_only",
    scan_tool_pause: { state: "paused", resumes: 1, resume_limit: 3, quiet_needed_seconds: 60, quiet_seconds: 12,
      paused_at: "2026-11-23T18:51:00+00:00", original_reason: "malformed_response", last_outcome: "resumed", last_outcome_at: null } };
  const rows = brokerModel(f, NOW).rows;
  const by = Object.fromEntries(rows.map((r) => [r.k, r.v]));
  assert.equal(by["Drive helper"], "Idle · paused, another scan tool is connected");
  assert.equal(by["Scan tool pause"], "Paused since 11:51 am · polling resumes after 60\u00a0s with no scan tool request");
  assert.equal(rows.findIndex((r) => r.k === "Scan tool pause"), rows.findIndex((r) => r.k === "Drive helper") + 1);
  assert.equal(brokerModel(FULL, NOW).rows.some((r) => r.k === "Scan tool pause"), false);
});
