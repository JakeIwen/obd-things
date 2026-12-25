# Scan-tool pause and automatic resume

When another scan tool (AlfaOBD on the Y-splitter, for example) talks to the PCM during an engine
run, the Pi's drive helpers stand down and polling stays off for the rest of the run. With the
broker flag `--enable-scan-tool-resume` on, the broker recognizes that stand-down as a pause,
waits until no tester request has been seen for a quiet period, and relaunches both helpers in
the same engine run, with no broker restart and no engine stop. The flag is off by default in the
broker; "Activation and rollback" says whether the tracked unit passes it. With it off, nothing here runs and the
behaviour is the drive-long block described in the vehicle-data README ("A scan tool on the PCM
stands the helper down").

Every name and number below is owned by [`scan_tool_pause.json`](../scan_tool_pause.json), which
the broker and the dashboard both read. Change the JSON, not this page, and update this page to
match.

## Why the helper stands down

Every tester on C-CAN uses source address `F1`: the Pi's helpers, a connected scan tool and the
van's own health check. The PCM answers all of them on `0x18DAF110`. The PCM poller
(`pcm_electrical.py`) sends one request and takes the next frame on that id as the answer; it does
not empty its receive queue first, so a reply meant for another tester is read as a bad answer
(reason `malformed_response`, `response_rejected`, `response_timeout` or `session_required`). When
that happens to a generator-duty poll, the helper ends with verified listen-only restoration and the
broker blocks relaunch until the engine stops. A torque, VVT, oil-life or barometric-pressure poll
that reads one only stops that metric for the helper session, so the stand-down then follows at a
later generator poll. The owner confirmed (2026-11-23) that the Pi should not poll the PCM beside
another tester.

The same trigger fires without a scan tool when a barometric-pressure reply arrives after its
five-second deadline and is read by the next generator poll. The watch then sees no tester request,
and the drive-long block stays (`not_scan_tool`).

## The rule

1. The C-CAN helper ends with one of the four relaunch-blocking reasons, `restored` true and
   `interface_mode` `listen_only`, and the eligibility facts below are clean. The broker starts a
   receive-only tester watch on C-CAN. Status shows today's block with the detail suffix
   `checking_suffix` appended.
2. If the watch sees any tester request before it has accumulated `classify_observed_seconds` of
   observation and before `classify_deadline_seconds` have passed since the end was applied, the
   block becomes a pause: reason `scan_tool_connected`.
   `classify_observed_seconds` of observation with no tester request keeps today's block
   (`not_scan_tool`). If that much observation cannot be gathered within
   `classify_deadline_seconds` of the end being applied, today's block stays (`unobserved`, fail
   closed). The deadline applies to when a request or the observation happened, not to when the
   collector reads it.
3. During the pause the watch keeps observing, also while a helper hold is active. A resume is due
   once it has observed C-CAN continuously for `quiet_seconds` with no tester request and the
   engine runs. When every admission step before the launch claim has passed (no latch, no hold,
   the display receiver has released its lease), the broker stops the watch, takes its final
   evidence and claims the launch, with no waiting step in between. The claim clears the C-CAN
   block (and the B-CAN auxiliary block, when that helper was ended only by this epoch's
   teardown), counts the resume and relaunches both helpers.
4. The final evidence includes what was still queued on the watch's socket and must show the full
   quiet period up to a stop no older than `observation_gap_seconds`. If it does not, or the claim
   is refused, the pause continues with a new watch and a new quiet period, and nothing is counted.
5. At most `resume_limit` automatic resumes per engine run. A stand-down after the last one keeps
   the drive-long block (`limit_reached`). The count resets when an engine stop is observed (two
   consecutive stopped RPM samples) or when the broker restarts.

A tester request is any frame matching `tester_request_filters.FILTERS`: 29-bit physical
`18DAxxFx` and functional `18DBxxFx` requests from sources F0 to FF to any target, and the 11-bit
functional `7DF` and physical `7E0`-`7E7`. A receive-queue overflow counts as a tester request.

## Numbers

From `scan_tool_pause.json` (`limits`):

| Name | Value | Meaning |
| --- | --- | --- |
| `classify_observed_seconds` | 15 | observation needed to call a block "no scan tool" |
| `classify_deadline_seconds` | 45 | from the end being applied to giving up (`unobserved`) |
| `quiet_seconds` | 60 | continuous observation with no tester request before a resume |
| `resume_limit` | 3 | automatic resumes per engine run |
| `observation_gap_seconds` | 2.0 | watch heartbeat gap that breaks continuity and restarts the quiet period |
| `watch_stop_seconds` | 2.0 | bounded join when stopping the watch |
| `receive_timeout_seconds` | 0.25 | watch socket timeout, also its yield-check cadence |
| `route_recheck_seconds` | 1.0 | `check_display_route` cadence inside the watch |
| `failure_retry_seconds` | 5.0 | wait after a failed lease, route check or read before the watch tries again |

Why these values: AlfaOBD sent `3E 01` about once a second, with a longest silence of 2.1 s in its
PCM phase, and a tool holding a non-default session must send within the PCM's 5 s S3 timeout, so
15 s is three S3 periods. The longest silence inside the 2026-11-23 session was 34.0 s (PCM to TCM
switch); 60 s is 1.76 times that and far beyond S3, so the PCM is back in its default session
before the Pi polls again. Replayed against that session (fixture
`tests/fixtures/scan_tool_incident_20261123.json`), the rule classifies the block as a pause
within a second of the watch opening, does not resume across the 34 s gap, and resumes 60 s after
the last request (17:23:29 MST, about 32 minutes after the stand-down).

## Eligibility and fail-closed behaviour

A candidate end is checked only when all of these hold; otherwise today's block stands, the
outcome is `ineligible:<fact>` (`ineligible_facts` in the JSON), and one journal line says why:

- `not_restored`: restoration was not confirmed, or the interface is not listen-only.
- `restoration_latched`: either helper has a restoration latch.
- `hold_active`: a helper hold (`restart_broker --while-running`) is active.
- `radar_service`: a radar service alignment run was requested during the ended run or is active.
- `collector_stopping`: the broker is shutting down.
- `watch_start_failed`: the watch could not start, or an earlier watch has not ended yet.

A cap reached before the check gives `limit_reached`. An end whose reason is not one of the four
candidates records no outcome at all and keeps today's handling silently.

The pause also ends without a resume when: a restoration latch appears (`abandoned`, the block
reverts to the original reason), the block changes for any other reason (`abandoned`), or an engine
stop is observed (`engine_stopped`, count reset). Observation gaps (lease lost or
yielded, route check failed, adapter gone, truncated frame, a heartbeat older than
`observation_gap_seconds`) restart the quiet period and never shorten it. A dead watch never
resumes; a pause replaces it. If the bounded stop of the watch times out, the resume is deferred
and later judged by the evidence the watch ends with; a new watch never starts while an old one is
still ending. A resume is refused once the broker is
shutting down or a restoration latch has appeared while the watch was stopping.

### Losing sight of the engine

Missing RPM evidence is not an engine stop: a USB outage or another bus owner causes it with the
engine running and the scan tool still talking. Five cycles in a row without RPM evidence clear an
ordinary block. They do not end a check or a pause, never reset the count, and do not clear a block
that a scan tool may have caused. That is the block of any stand-down (one of the four
relaunch-blocking reasons) once a tester request has been seen since the last observed engine stop,
unless the watch then saw no request in its check. A watch counts as having seen none only once its
thread has ended and its last evidence is read. If its bounded stop times out, the block is held as
if a scan tool were there, until an observed stop, even if the thread ends later without a request.
In the table, "seen" includes that case:

| How the check or pause ended | Do five cycles without RPM evidence clear the block? |
| --- | --- |
| `limit_reached` | never: three pauses came before it |
| `abandoned` | not after a pause, or when the watch had seen a request; else yes |
| `not_scan_tool` | yes, unless a request was seen after the classification window |
| `unobserved`, `ineligible:<fact>` | yes, unless a request was seen earlier in the run (or, for `unobserved`, after the deadline) |
| no check (any other helper end, such as `engine_not_running`) | yes |

`resumed` and `engine_stopped` leave no block. An observed stop or a broker restart clears every
block.

So when an engine stop is seen only as missing evidence, a pause survives the stop. The watch keeps
observing while the van is parked, and the pause carries into the next engine run: polling resumes
once the engine runs and `quiet_seconds` of continuous quiet have been observed (quiet observed
while parked counts), and that resume uses one of the `resume_limit`. The count is not replenished
until a stop is observed or the broker restarts; past the limit the helpers stay off, into the next
engine run too, until one of those happens. A parked
pause shows `active_drive` idle, listen-only and `engine_not_running`, with
`scan_tool_pause.state` still `paused`. It holds only the shared passive turn and leases that the
display receiver also holds, so it blocks neither the parked `restart_broker`, a wake nor the
engine-off voltage capture.

The watch has no send path: its socket is receive-only, it holds the shared passive turn and
leases, re-proves the route once a second and yields to a waiting cooperative active owner. A
broker restart drops the pause and the count (memory only; the kernel releases the leases). The
new broker launches the helpers at once if the engine runs, and a tester still on the PCM trips it
within one poll, starting a new pause at count 0.

## With the hourly drive DTC read

The [hourly drive DTC read](drive-dtc-read.md) runs inside the C-CAN helper session, so nothing of it
runs during a pause. A resume starts a new helper session with a new reservation from the same
durable budget: its first pass is at least 300 s into that session and at least an hour after the
last moment the ended session could have started one. A resume therefore never adds a DTC request
inside the hour. The two other ways that read can end a session are not stand-downs and never start a
check: a helper without the DTC capability is cancelled before its startup grant and relaunched
without it, and a session stopped for a schedule violation keeps the drive-long block.

## Status

During a pause `active_drive` shows `state: "idle"`, `reason: "scan_tool_connected"`,
`interface_mode: "listen_only"` and the constant `pause_detail` from the JSON (history opens a gap
row whenever a metric's reason or detail changes, so the detail never carries counters or times).
`auxiliary_drive` shows the same when the epoch's teardown alone ended it. These metrics carry the
same reason and detail: generator field duty, crankshaft torque and power, VVT oil temperature, oil
life, barometric pressure and the ACC radar metrics. The four tire pressures do not: their last
readings expire on their own 30 s limit. Nor does `vehicle.odometer`, which keeps the reason its own
helper ended with, although the Odometer helper row says paused. While checking, the detail is today's block text plus `checking_suffix`.
That suffix appears on the status detail only.

With the flag on, `active_drive.scan_tool_pause` (key `status_key`) carries `status_fields`:
`state` (`none`, `checking` or `paused`), `resumes`, `resume_limit`, `quiet_needed_seconds`,
`quiet_seconds` (observed quiet so far, null when not watching), `paused_at`,
`last_tester_request_at`, `original_reason`, `last_outcome` and `last_outcome_at`. Times are ISO
UTC; the dashboard converts them to local time. `last_outcome` is one of `not_scan_tool`,
`unobserved`, `abandoned`, `engine_stopped`, `resumed`, `limit_reached` or
`ineligible:<fact>`. It belongs to the current engine run: the end of a run and every launch that is
not a resume set it to null, except that `engine_stopped` stays until the next launch. With the flag
off the key is absent. The object is refreshed once per collector cycle and at each launch, and the
dashboard reads it from the once-a-minute full status.

The dashboard shows `scan_tool_connected` as "paused, another scan tool is connected" on the Drive
helper and Odometer helper rows and a "Scan tool pause" row, all on the System page's Broker card,
and "paused while another scan tool is connected" as the reason under the metrics named above in the
System page's Metric catalog. Drive tiles do not show the reason
(`dashboard/src/scanToolPause.helpers.js`).

## Journal lines

At startup with the flag on: `scan-tool resume enabled`. Then, prefixed `scan-tool-pause `:
`checking (<reason>)`, `paused (<reason>)`, `not_scan_tool (<reason>)`, `unobserved (<reason>)`,
`ineligible:<fact> (<reason>)`, `limit_reached (<reason>)`, `abandoned (<reason>)`,
`engine_stopped (<reason>)`, `resumed (<n> of <resume_limit>)`,
`resume withdrawn; the quiet period starts again` (the final evidence did not hold),
`watch stop timed out; resume deferred` and `watch start failed; still paused, retrying` (the last
two once per pause).

## Measured background traffic

Measured from saved harvest output only, over 186 campaigns and about 50.8 h of engine-running
time: only 10 genuine foreign tester windows exist. Seven look like the vehicle's own health check
(2026-08-31 and 2026-09-24, each 1 to 14 minutes); three are long scan-tool sessions (two on
2026-11-19 and the 2026-11-23 incident). The longest gap inside any of them is 81 s. Engine-running
time inside a tester window plus 60 s is 0.7 % of the total, so the quiet rule is reachable
practically always when no tool is attached. The roughly 1,200 `other_f1_traffic` windows in
that saved output are the Pi's own once-a-minute `22 2185` oil-life reads, not foreign testers.

Consequences. The van's own health check counts as tester traffic (its `22 21xx` TCM reads
overlap AlfaOBD's, so content filtering is not possible): a sweep that starts during a pause delays
the resume until 60 s after it ends, and a sweep inside the classification window after a genuine
failure is mistaken for a scan tool, which the resume limit bounds to three extra helper runs. A
tool that is connected but silent for 60 s resumes early, costs one helper run and, if it then
talks to the PCM, one more stand-down.

## Activation and rollback

The flag `--enable-scan-tool-resume` is off by default in the broker. It is **enabled**: the tracked
`systemd/van-telemetry.service` unit passes it (owner go-ahead 2026-12-25). With the flag off there
is no control object, no watch thread or socket and no status key, and the behaviour is the
drive-long block. One difference from the broker before this feature applies with the flag off too:
the B-CAN helper also stops as soon as the broker starts shutting down, not only once the C-CAN
helper has ended. A broker that does not know the flag fails argument parsing and does not start, so
the unit that carries it is installed only once the code that knows it is in the Pi checkout. The
helpers and the helper/broker event protocol know nothing of the flag, so they need no handshake.

Run these on the Pi, from an owner-authorized shell, with the reviewed revision checked out in
`/home/pi/dev/obd-things`.

1. Dashboard build, at any time and in either order with the broker (an old page shows "Scan tool
   connected"; a new page on an old broker leaves the new wording unused):

   ```sh
   cd /home/pi/dev/obd-things/projects/vehicle_data/dashboard && npm ci && npm run build
   ```

2. Install the unit. This reloads definitions only; the running broker is unaffected:

   ```sh
   cd /home/pi/dev/obd-things
   sudo install -m 0644 projects/vehicle_data/systemd/van-telemetry.service /etc/systemd/system/
   sudo systemctl daemon-reload
   systemctl show -p ExecStart van-telemetry.service | grep -c -- --enable-scan-tool-resume
   systemctl show -p KillMode,TimeoutStopUSec van-telemetry.service
   ```

   Expect `1`, `KillMode=control-group` and `TimeoutStopUSec=40s`.

3. One guarded restart loads the code and the flag together (README "Restarting the broker"). Run
   **one** of these two, never both. With the van parked and asleep:

   ```sh
   s restart_broker
   ```

   Or, only with the van on:

   ```sh
   s restart_broker --while-running
   ```

4. Live check:

   ```sh
   journalctl --no-pager -o cat _SYSTEMD_INVOCATION_ID="$(systemctl show -p InvocationID --value van-telemetry.service)" | grep 'scan-tool'
   curl -s --unix-socket /run/van-telemetry/api.sock http://broker/v1/status | jq '.active_drive'
   ls /home/pi/dev/obd-things/tmp/locks/operation-state/ | grep inhibit
   ```

   Expect `scan-tool resume enabled`; `scan_tool_pause.state` `none` with `resumes` 0; and no
   inhibit file (the last command prints nothing). Parked, `active_drive` is idle and listen-only; with the engine running, both
   helpers have relaunched.

To switch it off, revert the activation commit, which takes the flag out of the tracked unit together
with the unit test that expects it. The revert conflicts in this page only; these commands keep the
page and correct its one line that says the flag is on:

```sh
git revert --no-commit "$(git log -1 --format=%H --grep='^Activate the scan-tool pause')"
git checkout --ours projects/vehicle_data/docs/scan-tool-pause.md
perl -0pi -e 's/It is \*\*enabled\*\*: the tracked\n(`systemd\S+ unit) passes it \([^)]*\)\./It is **not enabled**: the tracked\n$1 does not pass it./' projects/vehicle_data/docs/scan-tool-pause.md
grep '^The flag.*not enabled' projects/vehicle_data/docs/scan-tool-pause.md
git add projects/vehicle_data/docs/scan-tool-pause.md
git commit
```

The `git revert` line reports the conflict; the `grep` must print the corrected line. Check that revision out on the Pi, then repeat step 2 (expect `0`) and the parked restart of step 3.
`scan_tool_pause` is then absent from `/v1/status`.

To roll the code back as well, do that first, then revert the feature commits, restart again and
rebuild the dashboard. Never start an older broker while the installed unit still carries the flag.

The pause state is memory only. The watch itself writes nothing, but taking its shared lease appends
metadata to the observer lock files in `tmp/locks/`: up to four short lines per attempt. An
undisturbed watch takes the lease once. After a failure it waits `failure_retry_seconds` before the
next attempt; after yielding to an active owner it tries again within `receive_timeout_seconds`.
Those shared lock files grow until an exclusive owner of the same lock empties them, which is
already so for the display receiver's leases. Nothing needs cleaning up for a rollback.

After the resume limit, or with the flag off, `s restart_broker --while-running` is the manual way
to bring polling back without an engine stop.

## On-vehicle check

With the owner present, the engine running and both helpers armed, on the Pi:

```sh
journalctl -f -o cat -u van-telemetry.service | grep --line-buffered scan-tool-pause
```

1. Connect AlfaOBD to the PCM.
   - Within about 20 s the journal prints `checking (<reason>)`, then `paused (<reason>)`.
   - At the same time `/v1/status` (the `curl` in step 4 above) shows `active_drive` idle with
     reason `scan_tool_connected`.
   - Within about a minute more, on the dashboard's **System** page, the Broker card's "Drive
     helper" row says "Idle · paused, another scan tool is connected" and its "Scan tool pause" row
     says "Paused since <time> · ...". The Drive page shows no wording for this: its polled tiles
     only show an old or missing value.
   - From the pause until the resume, the TX packet count of the C-CAN channel
     (`ip -s link show <channel>`) does not move.
2. Disconnect AlfaOBD.
   - About 60 s after its last request the journal prints `resumed (1 of 3)` and the polled values
     return.
   - Within about a minute more, the "Scan tool pause" row says "Resumed <time> (1 of 3 this engine
     run)".
3. Afterwards: no inhibits (step 4 above). Record the result under "Verification status".

## Limits and out of scope

- Detection works only while the helpers are stopped. While they are armed the Pi still polls
  beside a tool on a module it does not poll, and beside an 11-bit-only tool on the PCM (the PCM
  ignored one on 2026-11-23).
- Not done: draining the PCM poller's receive queue or adding a deliberate trigger; B-CAN-only
  stand-downs (the auxiliary helper's own failures); telling the van's health check from a scan
  tool; persisting a pause across a broker restart; a Drive-page banner; resuming an interrupted
  radar service run; any change to the hold, `restart_broker`, the drive DTC watch's semantics,
  the helpers or the Mac dashboard.
- A pause cannot coexist with a restoration latch, and USB drop recovery acts only on a latch, so
  the two never overlap.

## Where things live

`tester_request_filters.py` (the filter set, shared with `drive_dtc_watch.py`);
`scan_tool_pause.py` with `scan_tool_pause.json` (pure rules, vocabulary and numbers);
`scan_tool_watch.py` (the receive-only watch and its evidence); `scan_tool_pause_control.py` (the
broker-side state machine, journal lines and status object); the broker wiring in `broker.py`
behind the flag (`broker_cli.py` owns the argument). Tests: `tests/test_scan_tool_pause.py`,
`test_scan_tool_watch.py`, `test_scan_tool_pause_control.py`, `test_broker_scan_tool_pause.py`
and the dashboard's `test/scanToolPause.test.mjs`.

## Verification status

- Offline: the whole suite covers the rules, the watch, the control and the broker wiring, and
  replays the 2026-11-23 session. With the flag off, `tests/broker_pure_oracle.py` output is
  byte-identical to the broker without this feature; it does not cover the shutdown difference named
  under "Activation and rollback".
- On the vehicle: **not done**. The AlfaOBD connect and disconnect check above has not been run, so
  no pause or automatic resume has been observed on the van.
