"""An orderly switch to the secondary when the primary is nearly empty.

`sensor.marstek_serving` names the battery that covers the house: the primary, or the secondary
once today's latch says the primary reached 12.50 %. The demand loop's side of the handover is
in test_demand_two_batteries.py.
"""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import allowed, render, run

ROOT = pathlib.Path(__file__).resolve().parent.parent
A, B = "marstek_venus_modbus", "garage_marstek_battery_b"
NAMES = {A: "A", B: "B"}
LATCH = "input_text.marstek_failover_latch"
package = yaml.safe_load((ROOT / "packages/marstek_control.yaml").read_text(encoding="utf-8"))
sensors = {e["name"]: e for block in package["template"] for e in block.get("sensor", [])}
failover = yaml.safe_load((ROOT / "automations/failover.yaml").read_text(encoding="utf-8"))
fails = []


def check(ok, name, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   -- {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def at(day, hour=14, minute=0):
    return dt.datetime(2026, 11, day, hour, minute, tzinfo=ha.LDN)


def key(day, unit):
    return f"{dt.date(2026, 11, day).toordinal()}:{unit}"


def serving(now=at(7), primary=A, secondary=B, latch="unknown"):
    states = {"sensor.marstek_primary": primary, "sensor.marstek_secondary": secondary, LATCH: latch}
    return render(sensors["Marstek Serving"]["state"], ha.make_ctx(ha.build_state(states), now))


print("which battery covers the house:")
check(serving() == A, "no latch: the primary")
check(serving(latch=key(7, A)) == B, "latched today: the secondary")
check(serving(at(8, 0, 30), latch=key(7, A)) == B, "still the secondary at 00:30")
check(serving(at(8, 0, 31), latch=key(7, A)) == A, "the latch expires at 00:31")
check(serving(primary=B, secondary=A, latch=key(7, A)) == B, "a latch on the other battery is ignored")
check(serving(primary=B, secondary=A, latch=key(7, B)) == A, "B primary latched: A")
check(serving(secondary=A, latch=key(7, A)) == A, "A only: the primary")
check(serving(secondary="unavailable", latch=key(7, A)) == A, "secondary unknown: the primary")
helper = package.get("input_text", {}).get("marstek_failover_latch", {})
check(bool(helper) and "initial" not in helper, "the latch helper exists and survives a restart", str(helper))


class Clock:
    """A run's delay passes on this clock; `then` changes what the run sees meanwhile."""

    def __init__(self, start, then):
        self.time, self.then, self.waited = start, then, 0

    def now(self):
        return self.time

    def passes(self, states, duration, until=None):
        self.waited += duration
        self.time += dt.timedelta(seconds=duration)
        for entity, value in self.then.items():
            states[entity] = ha.St(value)
        return False


def fire(primary=A, soc="12.4", other="60", now=at(7), then=None, latch="unknown", secondary=None):
    """`soc` is the charge of the battery covering the house, `other` the one that could take over."""
    second = secondary or (B if primary == A else A)
    covering = serving(now, primary, second, latch)
    spare = second if covering == primary else primary
    values = {"sensor.marstek_primary": primary, "sensor.marstek_secondary": second, LATCH: latch,
              "sensor.marstek_serving": covering, f"sensor.{covering}_battery_soc": soc}
    if spare != covering:
        values[f"sensor.{spare}_battery_soc"] = other
    if not allowed(failover, values, now=now):
        return [], 0
    clock = Clock(now, then or {})
    calls = run(failover, values, clock=clock)
    return [(c[1], c[2]["value"]) for c in calls if c[1]], clock.waited


def latches(day=7, unit=A):
    return [(LATCH, key(day, unit))]


print("\nwhen the latch is set:")
for unit in (A, B):
    wrote, waited = fire(primary=unit)
    check(wrote == latches(unit=unit) and waited >= 60,
          f"primary {NAMES[unit]} at 12.4 % for 60 s", f"{wrote} after {waited:.0f} s")
for soc, want in (("12.50", True), ("12.51", False), ("12.6", False), ("11.2", True),
                  ("unavailable", False), ("unknown", False)):
    wrote, _ = fire(soc=soc)
    check(bool(wrote) is want, f"primary at {soc}: {'latched' if want else 'not latched'}", str(wrote))
for other, want in (("12.5", False), ("12.0", False), ("12.6", True), ("unavailable", False)):
    wrote, _ = fire(other=other)
    check(bool(wrote) is want, f"secondary at {other}: {'latched' if want else 'primary carries on'}", str(wrote))
check(fire(secondary=A)[0] == [], "A only: nothing to switch to")
check(fire(then={f"sensor.{A}_battery_soc": "13.0"})[0] == [], "recovered within the 60 s: not latched")
check(fire(latch=key(7, A), soc="60", other="12.4")[0] == [], "switched and well charged: nothing written")
check(fire(latch=key(6, A))[0] == latches(), "yesterday's latch does not count")

print("\nthe primary taking the house back:")
for unit, spare in ((A, B), (B, A)):
    for other, want in (("14.9", False), ("15.00", True), ("40", True), ("unavailable", False)):
        wrote, _ = fire(primary=unit, latch=key(7, unit), other=other)
        check(wrote == (latches(unit=spare) if want else []),
              f"{NAMES[spare]} dry, {NAMES[unit]} refilled to {other}: {'takes back' if want else 'not yet'}", str(wrote))
    for other, want in (("14.9", False), ("15", True)):
        wrote, _ = fire(primary=unit, latch=key(7, spare), other=other)
        check(wrote == (latches(unit=unit) if want else []),
              f"after taking back, {NAMES[spare]} needs 15.00 % to have it again: {other}", str(wrote))
check(fire(latch=key(7, A), other="12.4")[0] == [], "both dry: nothing written")

print("\nonly while the loop is covering the house (a new primary can be empty before it is charged):")
for now, day, want in ((at(8, 0, 10), 7, True), (at(8, 0, 31), None, False), (at(8, 3, 0), None, False),
                       (at(8, 5, 29), None, False), (at(8, 5, 31), 8, True)):
    wrote, _ = fire(now=now)
    check(wrote == (latches(day) if want else []), f"{now:%H:%M}: {'latched' if want else 'not latched'}", str(wrote))

kinds = {t["trigger"]: t for t in failover["triggers"]}
check(kinds.get("time_pattern", {}).get("minutes") == "/1" and "template" in kinds,
      "looked for on the change and every minute, so a restart or swap cannot miss it")
check(failover["mode"] == "single", "one run at a time", failover.get("mode"))

print()
if fails:
    print(f"FAILED ({len(fails)})")
    sys.exit(1)
print("ALL CHECKS PASSED")
