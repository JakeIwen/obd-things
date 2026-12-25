# Machine-data retention and EXFAT archive

This document records where untracked evidence lives and how to distinguish cold archived data
from disposable `tmp/` output. It complements the root README's data convention; it does not make
anything under either `tmp/` tree tracked or backed up.

## Retention rules

- Automatic drive recordings follow "Drive recording retention" below. Otherwise,
  preserve raw data that required this van, a drive, an engine start, an ignition cycle, a
  controlled physical action, AlfaOBD, or a live diagnostic exchange. Promote only reviewed,
  redacted evidence subsets into git.
- Keep active locks/service state, small inventories, current benchmark inputs, executable ECU
  databases, and near-term working results in the Pi's local `tmp/`.
- Put large completed captures and cold raw evidence in
  `/mnt/EXFAT512/obd-things/tmp/` after checking the mount and verifying the copy. Compute
  history stays local (see "Compute history").
- Delete caches, virtual environments, decompiler output, failed staging copies, and other
  mechanical derivatives only when their source remains available.
- A symlink under local `tmp/` is a convenience pointer, not redundancy. If it appears broken,
  inspect `findmnt -T /mnt/EXFAT512` before deciding the artifact is gone.

## Recurring compute retention

Use `python3 -m tools.compute_retention` from the repository root to preview
the owner's **2 GiB cap for completed compute history**, with a maximum age
of **30 days for both successful and failed jobs**. It prints the backend's JSON plan
and changes no data. `--apply` explicitly deletes eligible completed jobs.
This is the storage-administration exception to the usual `pi_compute.py`
frontend rule: analysis still goes through the named compute tasks, and tests
follow the "Safe automated suite" rule in `AGENTS.md`.
The wrapper calls the installed administrative entry point in an isolated
child process; it does not duplicate queue locking, citation scanning or deletion.

The policy selected by the owner on October 21 applies to local `done/` and
`failed/` compute history, including source snapshots, results and metadata:

- Delete uncited jobs older than 30 days, measured from manifest completion.
- If retained history is still above 2,147,483,648 allocated bytes, delete the
  oldest remaining uncited jobs until it fits. The size cap takes precedence
  over keeping a full 30 days; recent disposable jobs can be evicted sooner.
- Preserve jobs cited outside `tmp/` in tracked or nonignored working files,
  their transitive dependencies, and dependencies of queued/running jobs.
- Active jobs and archive symlink targets are outside the completed-history
  budget. Raw vehicle inputs outside the queue are never selected.
- If protected or uninspectable data prevents meeting the budget, report it
  and return failure. Never claim the 2 GiB target was met when it was not.

Before the first manual apply or enabling the timer, review the plan's
eligible IDs. Subsequent hourly runs apply automatically. **Ignored handoffs under
`.agent/` and references inside `tmp/` do not pin jobs.** Promote a needed job
ID into the tracked finding or project documentation that uses it, then rerun
the plan. Existing handoff-only references are preserved in
[`compute-retention-pins.md`](compute-retention-pins.md); keep that list current
as workstreams finish or add evidence. Keep the canonical raw input separately: the pruner does not verify
that a job's original inputs remain available. Do not use compute history as
the only copy of vehicle evidence.

The adapter requires van-compute's supported `--keep-days` and
`--max-history-bytes` options. It passes those flags to the installed
administrative CLI and performs no runtime policy overrides. An older backend
rejects the flags before deletion. Deploy the reviewed van-compute update
through its coupled Mac/Pi installer before activating this policy; do not
patch its immutable Pi release. The source owner is
`/Users/jacobr/dev/van-compute`, with deployment instructions in that repo's
`pi/docs/compute/VAN_COMPUTE.md`.

`tools/systemd/obd-compute-retention.service` and `.timer` apply the
policy hourly (up to five minutes random delay), with persistent missed-run
catch-up. There is no completion trigger, so new completed jobs can take
history over budget until the next hourly pass;
this is a retention limit, not a filesystem quota on active work. They are opt-in: committing these files does
not install or enable them. The service runs as `pi`, has no CAN or network
access, and writes only the queue and van-compute's existing submission-fence
directory. That fence temporarily defers new compute submissions while the
backend rescans citations and holds its queue lock. It does not restart the
compute broker or telemetry services.
Deletion is per file, not atomic per job. An interruption can leave a partial
job that a later plan reports as skipped; investigate that entry rather than
forcing removal. The unit sends SIGINT so the backend can restore its
submission fence during normal cancellation.

Install the two regular unit files in `/etc/systemd/system/`, run
`systemctl daemon-reload`, run the first cleanup, and enable
`obd-compute-retention.timer`. Check the timer's next scheduled run with
`systemctl list-timers obd-compute-retention.timer`; inspect completed runs with
`journalctl -u obd-compute-retention.service`. There is deliberately no path
unit: the broker re-chmods the `done` and `failed` directories every poll cycle,
which `PathChanged=` reports as a change, so it would rescan history every few
seconds. Disable the timer with
`sudo systemctl disable --now obd-compute-retention.timer` to stop future cleanup.
This preserves all remaining data.

The wrapper's public CLI and unit contracts are covered by
`tests/test_compute_retention.py`. Run the whole repository suite as
AGENTS.md "Safe automated suite" describes. Validate the units with
`systemd-analyze verify` before installation. The backend remains responsible
for its own deletion and concurrency tests.

## Drive recording retention

Owner policy (Jacob, 2026-12-25). `projects/vehicle_data/recording_retention.py` keeps the automatic
drive recordings under `/mnt/EXFAT512/obd-things/tmp/captures/three_bus_drive/broker-drive/` at or
below **42 GB** (decimal, allocated size). Over the cap it deletes the oldest recordings first. It never
deletes:

- a recording cited in a tracked file, in an untracked file that git does not ignore, or in a note
  under `.agent/`. Whole names, bare timestamps and shortened names (`broker-drive-20260925T02*`) count;
  a range does not, so list its members in [recording-retention-pins.md](recording-retention-pins.md);
- the **monthly hour**: the longest drives of each van-local month, by the time all three buses were
  recorded at once, until they reach an hour. Drives stay whole, and a month with less than an hour keeps
  everything;
- a recording younger than 30 days, or from the last 20 trips, which `cruise_harvest` may still read;
- a recording with a full-stream file for which `van_scan_harvest` has no error-free receipt of the same
  size and hash, or one whose metadata cannot be read. A power loss leaves a `.partial` file that is never
  harvested, so those recordings stay (3 of 196 in December 2026); delete one by hand if it is worthless;
- anything else in that folder, and every manual capture elsewhere.

Protected recordings count toward the cap. `van-recording-retention.timer` runs it hourly. Preview it
with `python3 -m projects.vehicle_data.recording_retention`; `--preview-cap-gb 10` shows the plan for
another cap, and only `--apply` deletes. Exit 1 means the cap cannot be met because everything left is
protected; exit 2 means it refused to act, for example because the citation search or
the trip history failed.

`broker-drive-retention/` beside the recordings holds `kept.json` (cited recordings and closed months'
picks, kept from then on even if a citation disappears; remove an entry by hand to release it) and
`deleted.jsonl`. A recording is renamed to `.deleting-<name>` before its files go, and an interrupted
deletion is finished by the next run.

At 4 GB a month (September to November 2026) the first deletion falls around July 2027. Turn it off with
`sudo systemctl disable --now van-recording-retention.timer`.

## Storage review policy

Treat **6 GiB local `tmp/` usage as a review trigger**, not a deletion quota.
The machine-managed backup watchdog's existing alert is 8 GiB; do not change
its deployed `~/scripts` copy from this repository. Review monthly and whenever
that alert fires, using `du -xhd1 tmp` (local allocated bytes, without following
archive symlinks) and the compute-retention preview. Check the remaining
EXFAT space separately. Never use a whole-tree age deletion command.

| Data class | Policy |
| --- | --- |
| Completed compute history | 2 GiB cap; at most 30 days for either outcome, with citation/dependency protection above. Checked hourly. |
| Automatic drive recordings (`captures/three_bus_drive/broker-drive/`) | 42 GB cap, oldest first, with protections; see "Drive recording retention". |
| Other raw CAN, AlfaOBD inputs, inventories, owner references | No automatic deletion. Preserve canonical inputs; archive completed large files only after mount/space checks and hash verification. |
| Replay databases, extracted arrays, build copies | Review after the workstream ends or after 30 days idle. Remove only after confirming retained source and reproducible command; preserve named oracle fixtures and SQLite WAL/SHM sets. |
| Browser/Python environments | Review after 30 days unused. Reinstallable, but keep any runtime used by an active workstream; do not repeatedly remove a shared runtime between jobs. |
| Locks, active captures, live service state/history | Excluded. Do not unlink a live lock or change historian retention to meet the scratch-data budget. |

If compute cleanup cannot bring total `tmp/` usage under the review trigger, investigate
the largest remaining category. Prefer a reviewed, task-specific shorter
window for disposable test/build jobs in van-compute over reducing retention
for all research jobs. Archive large evidence files rather than copying
compute source snapshots file by file onto EXFAT's large allocation units.

## Current archive layout

The 2026-07-30 storage audit moved seven large CAN logs into the same relative paths below the
EXFAT tree:

```text
/mnt/EXFAT512/obd-things/tmp/captures/bcan/events/
/mnt/EXFAT512/obd-things/tmp/captures/ccan/events/
/mnt/EXFAT512/obd-things/tmp/captures/ccan/pair6-14_500k_*.log
```

These are 2,132,080,699 bytes of B-CAN/C-CAN drive, ignition, AlfaOBD, and controlled-event
evidence. Each source/destination pair was SHA-256 checked before the local regular file was
replaced with a symlink. Existing finding paths therefore still resolve while EXFAT512 is mounted.
For van-compute inputs, pass the real `/mnt/EXFAT512/...` path because the queue deliberately
rejects symlink inputs.

Three large PROXI/CAN-CH safety captures (298,970,794 bytes) were handled the same way below:

```text
/mnt/EXFAT512/obd-things/tmp/proxi_safety/
```

Their local `tmp/proxi_safety/...` names remain symlinks so the configuration-recovery findings
retain working paths.

## Compute history

All compute history lives locally as real directories under `tmp/compute/done/` and
`tmp/compute/failed/`. There is no EXFAT copy of it and no `tmp/compute/archive` link: the July
archive was removed on 2026-11-14 (see the cleanup ledger below). The five failed jobs that only
the archive held and that tracked findings cite were restored first, so every cited job answers
`pi_compute.py status` and `result`.

Van-compute ignores symlinked job directories and relies on same-filesystem atomic moves, so
never replace `done/` or `failed/`, or a job inside them, with a symlink to another volume.
Completed history is governed by the recurring retention policy above.

## 2026-07-30 cleanup ledger

The audit reduced physical local `tmp/` use from 5,606,412,288 bytes to 1,431,855,104 bytes and
increased root free space from about 2.3 GiB to 5.9 GiB.

The following 697,573,376 bytes were deleted rather than archived because they are mechanical
derivatives:

- two unused APK/androguard Python environments;
- two JADX partial-output trees, one baksmali tree, and one extracted DEX tree, all reproducible
  from the retained owner-supplied APK;
- `tmp/ecu_mapping/compute-inputs/`, whose eight staged compressed captures were byte-identical to
  the canonical EXFAT drive-correlation captures.

The active `tmp/venvs/obd-research/` search environment and `tmp/playwright/` browser runtime were
kept local. ECU catalog databases, benchmark inputs, inventories, sweeps, TPMS/radar data, and all
other smaller or near-term project artifacts were also retained locally.

## 2026-10-12 cleanup ledger

A root-filesystem growth audit moved 4.4 GiB of completed evidence to the same relative paths below
`/mnt/EXFAT512/obd-things/tmp/`. Each file was SHA-256 checked before the local item was replaced
with a symlink, so cited paths still resolve while EXFAT512 is mounted:

- `captures/three_bus_drive/20260819_183854_-0600_can2-ccan_can3-bcan_can0-canch.candump` and the
  `session_20260820_011258_-0600` and `session_20260823T042427.681227Z_1189408` directories. The
  `current_session`/`current_capture_path` pointer files and the metadata/summary files stay local.
- `radar/acc-passive-20260924/`, `radar/acc-passive-20260927/`, `radar/acc-passive-20260928/`.
- `vehicle_data/warning_replay/fix-20260925/` and the seventeen 2026-09-24 `replay-*.sqlite3`
  outputs. Exports, reports, the 2026-10-08 replays, and `system-replay-*` databases (which have
  WAL sidecars) stay local.

Compute history (`tmp/compute/done` and `failed`, about 3.9 GiB in 98k files) was left local.
Copied per file to EXFAT512 it would occupy about 14 GiB because of the 128 KiB allocation unit.
The Pi backup watchdog now alerts when local `tmp/` exceeds its configured budget.

## 2026-10-21 audit (before cleanup)

The reported 7.2 GB is 7.18 GiB: local `tmp/` occupied 7,712,530,432 allocated
bytes, with 7,454,678,071 apparent bytes. Archive symlink targets are excluded.

| Local category | Allocated size, rounded | Interpretation |
| --- | ---: | --- |
| `compute/` | 4.42 GiB | 560 successful and 74 failed jobs; 3.29 GB decimal in repeated source snapshots. |
| `vehicle_data/` | 876 MiB | Includes 455 MiB warning replays and 291 MiB current fuel-economy work. |
| `ecu_mapping/` | 713 MiB | Owner inputs, extracted catalogs and derived analysis; mixed retention needs. |
| `captures/` | 358 MiB | Unique vehicle evidence. |
| `playwright/` | 312 MiB | Mostly reinstallable browser/runtime files. |

Compute history grew by about 1.94 GB decimal across 214 October jobs. The
2026-10-21 19:31 UTC backend preview marked 52 jobs eligible, totalling
219,639,222 apparent bytes (about 209 MiB), while protecting 233 jobs and
keeping 349 inside their age windows. That is a modest immediate saving;
weekly retention prevents indefinite accumulation but is not a hard size cap.
No data was deleted for this audit. The gitignored plan is
`tmp/storage-retention/compute-plan.json`; regenerate it before applying.

The owner then selected 30 days for both outcomes. The adapter's 19:55 UTC
preview identified 195 eligible jobs (184 successful, 11 failed), totalling
789,466,864 apparent bytes (753 MiB). It retained 233 protected jobs and 214
young jobs. That preview is `tmp/storage-retention/compute-plan-30-days.json`;
figures change as current test jobs finish. This remains a preparation-only
audit: no apply or timer installation has run.

After promoting 45 handoff-only references to the tracked pins list, the
20:00 UTC final preview retained 274 protected jobs and 213 young jobs. It
identified **159 eligible jobs, 615,059,366 apparent bytes (587 MiB)**, with
no skipped entries. No pinned ID was eligible. The final review file is
`tmp/storage-retention/compute-plan-30-days-pinned.json`.

Verification on the isolated publish branch: 1,943 Python tests passed with
12 reported skips, 491 dashboard tests and the build passed, and systemd unit
validation and the code-shape ratchet passed. The test-fixture portability
repairs are separate from the retention change. No live cleanup or timer
activation was included in verification.

Normal drive recordings already write zstd chunks directly to EXFAT, with
free-space floors (now 20/15 GiB; see "Low disk space" in the vehicle-data README). EXFAT had about 31 GiB free
(94% used), so moving every scratch directory there would trade one space
problem for another. Agent sandbox mount views can be read-only even when
the underlying filesystem is writable; they do not alone prove a host mount
failure.

A separate small growth source is shared-observer metadata appended by
`lib/diagnostic_safety.py::_acquire_channel_lock`: the C-CAN handoff lock was
about 15 MB and grew around 1.9 MB/day. Fixing that requires preserving the
live shared/exclusive lock contract and checking metadata consumers. It is
excluded from cleanup; never unlink it while owners may hold its inode.

## Owner revision: 2 GiB completed-compute cap

The owner rejected the age-only saving and set a 2 GiB maximum specifically
for compute history. This supersedes the weekly age-only activation script.
The revised backend preview measured 5,216,096,256 allocated bytes and selected
324 uncited jobs totalling 3,082,387,456 bytes. Projected remaining history is
2,133,708,800 bytes: **4.86 GiB → 1.99 GiB**, reclaiming **2.87 GiB** while
preserving cited jobs and active dependencies. The live read-only preview took
35 seconds; its report is `tmp/storage-retention/compute-plan-2g-final.json`.
No data has been deleted.

The updated van-compute suite ran 305 tests successfully (one Linux-only skip
on the Mac worker), including the merged upstream installer changes. The revised consumer has
1,944 passing Python tests (12 reported skips) and 491 passing dashboard tests
plus the build. Systemd validation passed. The published backend baseline
matches the installed Pi source cohort; deployment must still use the Mac's
normal coupled installer. Existing unrelated `queue.py` code-shape growth in
the backend is unchanged; the budget change introduces no size exceptions.

Activation order: deploy the reviewed van-compute backend on Mac and Pi,
install the two obd retention units, run the first cleanup successfully,
then enable the `.timer`. Activated on the Pi 2026-11-15 (23:21 MST
2026-11-14): first run `Result=success`, hourly timer enabled. It needs
van-compute 9833257 or later, whose submission drain skips a process exiting
mid-scan (an older backend failed the first run with `[Errno 3] No such
process`).

## 2026-11-14 cleanup ledger

The owner ordered removal of the uncited July compute archive and of uncited local compute jobs
older than 30 days. A job counted as cited when its ID appeared in a tracked file on any local or
remote branch, in any commit message, in `compute-retention-pins.md`, in a handoff note or other
non-`tmp/` working file, or in another kept job's manifest or results. IDs found only in
`tmp/` plan files or test caches did not count. Age came from the ID timestamp (before
2026-10-15T00:00:00Z) and was re-checked against each manifest's `finished_at`.

- Archive (`/mnt/EXFAT512/obd-things/tmp/compute/`, 420 done and 117 failed jobs): five cited
  failed jobs (`20260726T232522Z-4ff27360`, `20260728T073319Z-e6b7d187`,
  `20260728T073320Z-0a1669a1`, `20260728T073321Z-f88c721d`, `20260728T073322Z-346c3e19`) were
  copied to local `failed/` and verified file by file (names, sizes, SHA-256). The other 61 cited
  jobs already existed locally with identical contents. All 537 archive job directories, then
  the empty archive tree and the local link, were removed, freeing about 4.66 GB on EXFAT512.
- Local: 181 uncited jobs older than 30 days (158 done, 23 failed) were removed, freeing about
  2.33 GB of the Pi root filesystem. 395 done and 76 failed jobs remain.
- Finished jobs no longer keep `source/` (van-compute 359fcc5): `van_compute.py drop-source
  --purge` removed the copies from all 501 finished jobs on 2026-11-14, freeing 4.79 GB.
  After the first capped run, `done/` is 425 MB and `failed/` 19 MB.
