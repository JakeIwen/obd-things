"""Broker snapshots around one battery reading, shared by the passive battery alert tests."""

from datetime import datetime, timedelta, timezone

from projects.vehicle_data.metrics import METRICS

START = datetime(2026, 12, 29, 19, 46, 0, tzinfo=timezone.utc)
SOURCES = {"c-can": "ccan.broadcast.0x41a", "b-can": "bcan.broadcast.0x46c"}
AWAKE = ("awake", None, "passive_bus_activity")
ASLEEP = ("asleep", False, "passive_bus_silence")
DEAF = ("awake", None, "passive_can_ch_activity_c_can_silent")
RUNNING = ("running", True, "qualified_ccan_0x0fc_engine_speed")
IGNITION = ("ignition_on", None, "ccan_0x2ef_ignition_gate")
MISSING = ("unknown", None, "can_adapter_missing")


def at(seconds):
    return START + timedelta(seconds=seconds)


def snapshot(captured, volts, observed, state=AWAKE, *, bus="c-can", vehicle_age_ms=500, metrics=None, **fields):
    """A snapshot captured ``captured`` s after START holding a reading observed at ``observed`` s."""
    age = max(0, round((captured - observed) * 1000))
    voltage = {
        "metric": "battery.voltage", "available": True, "unit": "V", "value": volts,
        "source": SOURCES[bus], "bus": bus, "acquisition": "passive", "interface_mode": "listen_only",
        "quality": "verified", "observed_at": at(observed).isoformat(), "age_ms": age, "stale": age > 30_000,
        **fields,
    }
    name, running, basis = state
    vehicle = {"state": name, "running": running, "basis": basis, "confidence": "observed",
               "observed_at": at(captured).isoformat(), "age_ms": vehicle_age_ms}
    metrics = {"battery.voltage": voltage, **(metrics or {})}
    return {"status": {"vehicle_state": vehicle}, "metrics": metrics,
            "catalog": [METRICS[name].public_dict() for name in metrics]}


def assessment(observed, state="normal"):
    return {"rule": "battery_voltage_low_parked", "state": state,
            "current": {"observed_at": at(observed).isoformat()}}
