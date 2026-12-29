#!/usr/bin/env python3
"""Battery monitor using the broker's fixed B-CAN wake profile.

The local Unix broker first checks the permanent C-CAN and B-CAN roles
passively. Only when no already-awake voltage is available may it run the
fixed, role-owned B-CAN wake, validate 0x46C, restore the exact passive
baseline, and publish the sample. There is no direct active CAN fallback when
the authoritative broker is absent or unhealthy.

Alerts go to ntfy (free push, no account): edge-triggered when it first drops below WARN_V, a
throttled re-alert while it stays low, and one 'recovered' note on the way back up. Every message
is datestamped. The policy, state and alert lock are in voltage_alerts.py, shared with the broker's
passive alerts. NTFY_VOLTAGE_URL sets the topic (defined in ~/secrets/.bash_variables, kept out of git).

Connectivity gates notification delivery only. Sampling and CSV history
continue while ntfy is unreachable, and the alert edge remains pending.

    python3 -m projects.battery.voltage_mon             # one run (pushes ntfy if low)
    python3 -m projects.battery.voltage_mon --no-notify  # one run, never pushes (test the read path)
    python3 -m projects.battery.voltage_mon --no-notify --passive-only
                                                        # cache/web-safe; never wakes

Cron's argument-free wrapper passes --scheduled. Only the Van Dashboard's
private opt-in file enables those runs. Direct manual runs remain independent.
    0 10-22/2 * * *  /home/pi/dev/obd-things/projects/battery/voltage_mon.sh   # timeout + log
"""
import os
import stat
import sys
import json
import fcntl
import pathlib
import socket
import datetime
import subprocess
import urllib.parse

from projects.battery import bcan_voltage as bv  # sibling module owns CSV path/root and append helper
from projects.battery import voltage_alerts
from projects.battery.voltage_alerts import WARN_V
from projects.vehicle_data.api import TelemetryClient
from projects.vehicle_data.broker import DEFAULT_SOCKET
from projects.vehicle_data.can_availability import vehicle_hardware_unavailable

REPO = pathlib.Path(__file__).resolve().parents[2]

NTFY_VOLTAGE_URL = os.environ.get("NTFY_VOLTAGE_URL", "")  # topic in ~/secrets/.bash_variables (sourced by .bashrc + cron BASH_ENV); never hardcode
STATE = voltage_alerts.STATE_PATH
# The wrapper kills a run at 90 s. Status (10), connectivity (6), acquisition (30), this wait
# and the push below must fit, and the wait must outlast one broker push (18).
ALERT_LOCK_WAIT_SECONDS = 22
PUSH_SECONDS = 10
LOCK  = os.path.join(REPO, "tmp", "battery", "voltage_mon.lock")
WRAPPER_LOG = REPO / "tmp" / "battery" / "voltage_mon.log"
SCHEDULE_PATH = pathlib.Path("/home/pi/.config/van-voltage-schedule")
SCHEDULE_ON = b"on\n"


def schedule_enabled() -> bool:
    """Only an exact opt-in on the dashboard's atomically replaced file counts."""
    try:
        fd = os.open(SCHEDULE_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            return (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_size == len(SCHEDULE_ON)
                and os.read(fd, len(SCHEDULE_ON) + 1) == SCHEDULE_ON
            )
        finally:
            os.close(fd)
    except OSError:
        return False


def _scheduled_invocation() -> bool:
    if len(sys.argv) > 1:
        return "--scheduled" in sys.argv[1:]
    # During rollout the old wrapper passes no arguments and redirects both
    # streams to this log. A direct no-argument CLI run still works normally.
    try:
        return os.path.samefile(1, WRAPPER_LOG) and os.path.samefile(2, WRAPPER_LOG)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def log(m):
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {m}", flush=True)


def notify(text):
    """Push one datestamped message to ntfy; raise a fixed DeliveryError unless it was accepted."""
    log("ALERT: " + text)
    try:
        sent = subprocess.run(["curl", "-fsS", "-m", str(PUSH_SECONDS), "-H", "Title: Van battery",
                               "-d", text, NTFY_VOLTAGE_URL], capture_output=True, timeout=PUSH_SECONDS + 2)
    except (OSError, subprocess.SubprocessError):  # their text holds the topic URL
        raise voltage_alerts.DeliveryError("curl did not finish") from None
    if sent.returncode != 0:
        raise voltage_alerts.DeliveryError("curl failed")


def maybe_alert(volts, observed_at, *, may_send=True):
    """Push if this reading calls for it. Without may_send only a reading that needs no push is recorded."""
    alerts = voltage_alerts.VoltageAlerts(notify, state_path=STATE)
    reading = voltage_alerts.VoltageReading(volts, observed_at)
    try:
        alerts.process(reading, wait_seconds=ALERT_LOCK_WAIT_SECONDS, record=True, may_send=may_send)
    except voltage_alerts.AlertBusy:
        log("another battery alert is still being sent; this reading was not considered")
    except voltage_alerts.DeliveryError:
        log("ntfy send failed; the alert stays due")
    except (OSError, voltage_alerts.StateNotSaved):
        log("battery alert state could not be saved; an alert may repeat")


BROKER_SOCKET = pathlib.Path(DEFAULT_SOCKET)
_STATUS_UNREAD = object()


def _monitor_result(
    *,
    available,
    value,
    bus,
    acquisition,
    source,
    quality,
    detail,
):
    if not available:
        return None, detail
    if acquisition not in ("passive", "wake_assisted"):
        return None, "telemetry acquisition returned an unapproved acquisition class"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "telemetry acquisition returned an invalid voltage value"
    bus_label = {"c-can": "C-CAN", "b-can": "B-CAN"}.get(
        bus, bus or "unknown bus"
    )
    return (
        value,
        f"{detail} [{acquisition.replace('_', '-')} {bus_label}; source={source}; "
        f"quality={quality}]",
    )


def acquire(*, passive_only=False):
    """Use only the authoritative local broker for wake-capable acquisition."""
    if BROKER_SOCKET.exists():
        if not BROKER_SOCKET.is_socket():
            return None, (
                f"telemetry broker path {BROKER_SOCKET} is not a Unix socket; "
                "direct CAN fallback withheld"
            )
        try:
            status_code, payload = TelemetryClient(
                str(BROKER_SOCKET), timeout=30.0
            ).request(
                "POST",
                "/v1/acquisitions/battery.voltage",
                {"mode": "passive" if passive_only else "wake_if_asleep"},
            )
        except (OSError, RuntimeError, json.JSONDecodeError) as exc:
            return None, (
                f"telemetry broker unavailable ({exc}); "
                "direct CAN fallback withheld"
            )
        detail = str(
            payload.get("detail")
            or payload.get("reason")
            or f"broker returned HTTP {status_code}"
        )
        return _monitor_result(
            available=bool(payload.get("available")),
            value=payload.get("value"),
            bus=payload.get("bus"),
            acquisition=payload.get("acquisition"),
            source=payload.get("source"),
            quality=payload.get("quality"),
            detail=detail,
        )

    return None, (
        f"telemetry broker socket {BROKER_SOCKET} is absent; "
        "direct CAN fallback withheld"
    )


def have_connectivity(url=NTFY_VOLTAGE_URL, timeout=6):
    """True if the configured ntfy host is currently reachable."""
    try:
        u = urllib.parse.urlparse(url)
        host, port = u.hostname, (u.port or (443 if u.scheme == "https" else 80))
        if not host:
            return False
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except (OSError, ValueError):        # ValueError: urlparse().port raises on a non-numeric port
        return False


def broker_vehicle_state():
    """Read the cache-only broker vehicle state once, preserving unknown failures."""
    if not BROKER_SOCKET.is_socket():
        return None
    try:
        status_code, payload = TelemetryClient(str(BROKER_SOCKET), timeout=10.0).request(
            "GET", "/v1/status"
        )
    except (OSError, RuntimeError, json.JSONDecodeError):
        return None
    vehicle = payload.get("vehicle_state") if status_code == 200 and isinstance(payload, dict) else None
    return vehicle if isinstance(vehicle, dict) else None


def vehicle_running(vehicle=_STATUS_UNREAD):
    """True only when the broker reports the engine running; unknown stays false."""
    if vehicle is _STATUS_UNREAD:
        vehicle = broker_vehicle_state()
    return isinstance(vehicle, dict) and vehicle.get("running") is True


def main():
    scheduled = _scheduled_invocation()
    if scheduled and not schedule_enabled():
        return
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("another voltage_mon instance is running; skipping this tick")
            return
        _run_tick(scheduled=scheduled)


def _run_tick(*, scheduled: bool):
    # A broker acquisition can occupy a POST slot for seconds; while running, the
    # broker already records voltage. Missing hardware cannot establish stopped
    # state, so it also fails closed before notification or acquisition work.
    vehicle = broker_vehicle_state()
    if vehicle_hardware_unavailable(vehicle):
        log("CAN adapter availability unresolved; skipping this tick "
            "(vehicle running state is unknown)")
        return
    if vehicle_running(vehicle):
        log("vehicle is running; skipping this tick (the broker records running voltage)")
        return

    allow_send = not ("--no-notify" in sys.argv or "--no-sms" in sys.argv)
    notification_reachable = True
    if allow_send and not NTFY_VOLTAGE_URL:
        notification_reachable = False
        log("NTFY_VOLTAGE_URL unset -- sampling continues; notification withheld")
    elif allow_send and not have_connectivity():
        notification_reachable = False
        log("no internet (ntfy host unreachable) -- sampling continues; notification withheld")

    # The status and connectivity checks can take seconds, enough for the
    # dashboard to have turned the schedule off since we started.
    if scheduled and not schedule_enabled():
        return
    # Taken before the request, so a reading the broker saw later always counts as newer.
    observed_at = datetime.datetime.now(datetime.timezone.utc)
    volts, status = acquire(passive_only="--passive-only" in sys.argv)
    bv.append_csv(bv.CSV_PATH, volts if volts is not None else "", status)
    if volts is None:
        log(f"voltage read FAILED: {status}")
        sys.exit(1)
    log(f"battery {volts:.2f} V  (status={status})")
    if not allow_send:
        log("notification disabled; alert state left unchanged")
    elif not notification_reachable:
        log("a due battery alert waits until ntfy is reachable")
        maybe_alert(volts, observed_at, may_send=False)
    else:
        maybe_alert(volts, observed_at)
    sys.exit(2 if volts < WARN_V else 0)


if __name__ == "__main__":
    main()
