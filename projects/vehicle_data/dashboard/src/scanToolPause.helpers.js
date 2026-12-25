// Broker-card wording for the scan-tool pause (`active_drive.scan_tool_pause`, present only while the
// broker runs with --enable-scan-tool-resume). Pure: no store, no DOM. The vocabulary (states,
// outcomes, ineligible facts, limits) is the broker's own JSON, never retyped here.
import vocabulary from "../../scan_tool_pause.json" with { type: "json" };
import { obj, num, str, when, humanize } from "./views/view.helpers.js";

export const SCAN_TOOL_PAUSE = Object.freeze(vocabulary);

export const SCAN_TOOL_PAUSE_LABEL = "Scan tool pause";

/** Why a pause was refused, keyed by `ineligible_facts`; the helper stays off for the engine run. */
const INELIGIBLE_WORDS = Object.freeze({
  not_restored: "the adapter was not confirmed listen-only",
  restoration_latched: "a restore fault is latched",
  hold_active: "a broker restart was under way",
  radar_service: "a radar alignment run was involved",
  collector_stopping: "the broker was stopping",
  watch_start_failed: "the bus watch could not start",
});

const STAYS_OFF = "; the helper stays off until the engine stops";

function at(iso, nowMs) {
  const t = when(iso, nowMs);
  return t ? " " + t : "";
}

function ineligibleWords(fact) {
  return SCAN_TOOL_PAUSE.ineligible_facts.includes(fact) && INELIGIBLE_WORDS[fact]
    ? INELIGIBLE_WORDS[fact]
    : humanize(fact);
}

/** Wording of a finished pause check (`last_outcome`), or null for an outcome this build does not know. */
function outcomeText(p, nowMs) {
  const outcome = str(p.last_outcome);
  if (!outcome) return null;
  const time = at(p.last_outcome_at, nowMs);
  const [name, fact] = outcome.split(":");
  if (!SCAN_TOOL_PAUSE.outcomes.includes(name)) return null;
  const limit = num(p.resume_limit);
  const used = num(p.resumes);
  switch (name) {
    case "resumed":
      if (used === 0) return null; // the count was reset since: that resume was in an earlier run
      return { v: "Resumed" + time + (used !== null && limit !== null ? " (" + used + " of " + limit + " this engine run)" : ""), tone: "" };
    case "limit_reached":
      return { v: "Limit reached" + STAYS_OFF, tone: "amber" };
    case "engine_stopped":
      return { v: "Engine stopped during the pause" + time, tone: "" };
    case "not_scan_tool":
      return { v: "No scan tool seen" + time + STAYS_OFF, tone: "amber" };
    case "unobserved":
      return { v: "Could not check for a scan tool" + time + STAYS_OFF, tone: "amber" };
    case "abandoned":
      return { v: "Pause ended early" + time + STAYS_OFF, tone: "amber" };
    case "ineligible":
      return { v: "Not paused" + time + ": " + (fact ? ineligibleWords(fact) : "not eligible") + STAYS_OFF, tone: "amber" };
    default:
      return null;
  }
}

/**
 * The Broker card's "Scan tool pause" row, or null when the broker does not report the object (flag off,
 * or an older broker). Times are local; `nowMs` only picks the day label.
 * @param {object|null} pauseStatus `status_full.active_drive.scan_tool_pause`
 * @param {number} nowMs
 * @returns {{k:string, v:string, tone:string}|null}
 */
export function scanToolPauseRow(pauseStatus, nowMs) {
  const p = obj(pauseStatus);
  if (!p || !SCAN_TOOL_PAUSE.states.includes(p.state)) return null;
  const row = (v, tone = "") => ({ k: SCAN_TOOL_PAUSE_LABEL, v, tone });
  if (p.state === "checking") return row("Checking whether a scan tool is connected");
  if (p.state === "paused") {
    const needed = num(p.quiet_needed_seconds);
    const since = at(p.paused_at, nowMs);
    return row(
      "Paused" + (since ? " since" + since : "") +
        (needed !== null ? " · polling resumes after " + needed + " s with no scan tool request" : ""),
      "amber",
    );
  }
  const finished = outcomeText(p, nowMs);
  if (finished) return row(finished.v, finished.tone);
  const used = num(p.resumes);
  return row(used ? "No pause now · " + used + " of " + num(p.resume_limit) + " resumes used" : "None this engine run");
}
