#!/bin/bash
# Cron kickoff for the battery voltage monitor -- keeps the crontab line to a single path.
# No arguments means scheduled. Explicit arguments (e.g. --no-notify)
# pass through to voltage_mon.py. For interactive testing run
# `python3 -m projects.battery.voltage_mon` from the repo root -- this wrapper sends output to the log.
#
#   crontab:  0 10-22/2 * * *  /home/pi/dev/obd-things/projects/battery/voltage_mon.sh
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"   # projects/battery/ -> repo root
LOG="$REPO/tmp/battery/voltage_mon.log"
mkdir -p "$(dirname "$LOG")"
exec >> "$LOG" 2>&1
cd "$REPO" || exit 1
if (( $# == 0 )); then
    set -- --scheduled
fi
entry=(-m projects.battery.voltage_mon)
for arg in "$@"; do
    [[ $arg == --scheduled ]] || continue
    # An older module ignores unknown switches and would wake the van. Check
    # the imported module in the same process that will actually run the tick.
    entry=(-c '
from projects.battery import voltage_mon
if hasattr(voltage_mon, "schedule_enabled"):
    voltage_mon.main()
')
    break
done
exec /usr/bin/timeout 90 /usr/bin/python3 "${entry[@]}" "$@"
