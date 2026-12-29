"""The primary/secondary picker: which battery each role points at, for every choice and time."""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import render

ROOT = pathlib.Path(__file__).resolve().parent.parent
A, B = "marstek_venus_modbus", "garage_marstek_battery_b"
PICKER = "input_select.marstek_primary_override"

package = yaml.safe_load((ROOT / "packages" / "marstek_control.yaml").read_text(encoding="utf-8"))
sensors = {e["name"]: e for block in package["template"] for e in block.get("sensor", [])}


def role(name, states, now):
    return render(sensors[name]["state"], ha.make_ctx(ha.build_state(states), now))


def roles(pick, now):
    states = {} if pick is None else {PICKER: pick}
    primary = role("Marstek Primary", states, now)
    states["sensor.marstek_primary"] = primary
    return primary, role("Marstek Secondary", states, now)


def at(year, month, day, hour=12, minute=0):
    return dt.datetime(year, month, day, hour, minute, tzinfo=ha.LDN)


# In Auto, 30 Dec 2026 is an A day and 29 Dec a B day.
A_DAY, B_DAY = at(2026, 12, 30), at(2026, 12, 29)
failures = []


def check(label, got, want):
    if got != want:
        failures.append(f"{label}: got {got}, want {want}")


select = package.get("input_select", {}).get("marstek_primary_override", {})
check("options, safe choice first", select.get("options"), ["A only", "A", "B", "Auto"])
check("choice survives a restart", "initial" in select, False)

for pick, a_day, b_day in (
    ("A only", (A, A), (A, A)),
    ("A", (A, B), (A, B)),
    ("B", (B, A), (B, A)),
    ("Auto", (A, B), (B, A)),
    ("unknown", (A, A), (A, A)),
    ("unavailable", (A, A), (A, A)),
    (None, (A, A), (A, A)),
):
    check(f"{pick}, A day", roles(pick, A_DAY), a_day)
    check(f"{pick}, B day", roles(pick, B_DAY), b_day)

check("Auto before the 00:31 swap", roles("Auto", at(2026, 12, 30, 0, 30)), (B, A))
check("Auto at the 00:31 swap", roles("Auto", at(2026, 12, 30, 0, 31)), (A, B))
check("Auto on New Year's Eve", roles("Auto", at(2026, 12, 31)), (B, A))
check("Auto on New Year's Day", roles("Auto", at(2027, 1, 1)), (A, B))
check("Auto before the swap in summer time", roles("Auto", at(2027, 6, 1, 0, 30)), (A, B))

for waiting in ("unknown", "unavailable"):
    states = {PICKER: "Auto", "sensor.marstek_primary": waiting}
    check(f"secondary while primary is {waiting}", role("Marstek Secondary", states, A_DAY), A)

print("\n".join(failures) or "ALL PASSED")
sys.exit(1 if failures else 0)
