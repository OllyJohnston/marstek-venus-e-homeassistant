"""An orderly switch to the secondary when the primary is nearly empty.

`sensor.marstek_serving` names the battery that covers the house: the primary, or the secondary
once today's latch says the primary reached 13.00 %. The demand loop's side of the handover is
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


USABLE = {A: "binary_sensor.marstek_battery_a_usable", B: "binary_sensor.marstek_battery_b_usable"}


def serving(now=at(7), primary=A, secondary=B, latch="unknown", usable=()):
    states = {"sensor.marstek_primary": primary, "sensor.marstek_secondary": secondary, LATCH: latch}
    states.update({USABLE[u]: v for u, v in usable})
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
    check(wrote == latches(unit=unit) and 10 <= waited <= 30,
          f"primary {NAMES[unit]} at 12.4 % for 10 s", f"{wrote} after {waited:.0f} s")
for soc, want in (("13.00", True), ("12.9", True), ("13.01", False), ("13.1", False), ("11.2", True),
                  ("unavailable", False), ("unknown", False)):
    wrote, _ = fire(soc=soc)
    check(bool(wrote) is want, f"primary at {soc}: {'latched' if want else 'not latched'}", str(wrote))
for other, want in (("13.0", False), ("12.0", False), ("13.1", True), ("unavailable", False)):
    wrote, _ = fire(other=other)
    check(bool(wrote) is want, f"secondary at {other}: {'latched' if want else 'primary carries on'}", str(wrote))
check(fire(secondary=A)[0] == [], "A only: nothing to switch to")
check(fire(then={f"sensor.{A}_battery_soc": "13.1"})[0] == [], "recovered within the 10 s: not latched")
check(fire(latch=key(7, A), soc="60", other="12.4")[0] == [], "switched and well charged: nothing written")
check(fire(latch=key(6, A))[0] == latches(), "yesterday's latch does not count")

print("\na battery that cannot be used:")
for unit, other in ((A, B), (B, A)):
    n = NAMES[unit]
    check(serving(primary=unit, secondary=other, usable=[(unit, "off")]) == other, f"{n} primary out: the other covers")
    check(serving(primary=unit, secondary=other, usable=[(unit, "unknown")]) == unit, f"{n} primary unknown: no switch")
    check(serving(primary=unit, secondary=other, usable=[(unit, "off"), (other, "off")]) == unit, f"{n}: both out, no switch")
    check(serving(primary=unit, secondary=other, latch=key(7, unit), usable=[(other, "off")]) == unit,
          f"{n} latched empty and the other out: {n}")
check(serving(secondary=A, usable=[(A, "off")]) == A, "A only: nothing to switch to")
values = {"sensor.marstek_primary": A, "sensor.marstek_secondary": B, "sensor.marstek_serving": A, LATCH: "unknown",
          f"sensor.{A}_battery_soc": "12.4", f"sensor.{B}_battery_soc": "60", USABLE[B]: "off"}
check(not allowed(failover, values, now=at(7)), "an empty primary is not switched to a battery that cannot be used")

usable = {e["default_entity_id"]: e for block in package["template"]
          for e in block.get("binary_sensor", []) if e["name"].endswith(" Usable")}
for unit, entity in USABLE.items():
    spec = usable.get(entity, {})
    check(spec.get("delay_off") == {"minutes": 3} and spec.get("delay_on") == {"minutes": 5},
          f"{NAMES[unit]} usable: out after 3 minutes, back after 5", str(spec.get("delay_off")))

    def raw(before, rs485="on", soc="50", mode="standby", ac="0"):
        ctx = ha.make_ctx(ha.build_state({
            f"switch.{unit}_rs485_control_mode": rs485, f"sensor.{unit}_battery_soc": soc,
            f"select.{unit}_force_mode": mode, f"sensor.{unit}_ac_power": ac}), at(7))
        ctx["this"] = None if before is None else ha.St(before)
        return str(render(spec["state"], ctx)).strip().lower() == "true"

    for label, got, want in (
        ("working while usable", raw("on", mode="discharge", ac="300"), True),
        ("working just after a restart", raw(None, mode="discharge", ac="300"), True),
        ("RS485 off", raw("on", rs485="off"), False),
        ("charge level unreadable", raw("on", soc="unavailable"), False),
        ("mode unreadable", raw("on", mode="unavailable"), False),
        ("back and already working", raw("off", mode="discharge", ac="300"), True),
        ("back, standby but drawing", raw("off", ac="-200"), False),
        ("back, standby and idle", raw("off", ac="0"), True),
    ):
        check(got is want, f"{NAMES[unit]} {label}: {'usable' if want else 'not usable'}")

warn = yaml.safe_load((ROOT / "automations/battery_unavailable.yaml").read_text(encoding="utf-8"))


def told(a="on", b="on", rs485="on", secondary=B, readable=False):
    values = {"sensor.marstek_primary": A, "sensor.marstek_secondary": secondary, "sensor.marstek_serving": B,
              USABLE[A]: a, USABLE[B]: b, f"switch.{A}_rs485_control_mode": rs485,
              f"switch.{B}_rs485_control_mode": "on"}
    if readable:
        values.update({f"sensor.{A}_battery_soc": "50", f"select.{A}_force_mode": "standby"})
    return [(c[0], c[2]) for c in run(warn, values, now=at(7))] if allowed(warn, values, now=at(7)) else []


out = told(a="off", rs485="unavailable")
check(len(out) == 1 and out[0][0] == "persistent_notification.create" and "Battery A" in out[0][1]["message"]
      and "not answering" in out[0][1]["message"] and "Battery B is covering" in out[0][1]["message"],
      "notification names the battery, the reason and what covers the house", str(out))
check(out[0][1]["message"] == "Battery A is not answering. Battery B is covering the house.",
      "as one line", repr(out[0][1]["message"]))
check("RS485" in told(a="off", rs485="off")[0][1]["message"], "and says when RS485 is off")
checking = told(a="off", readable=True)[0][1]["message"]
check("being checked" in checking and "not answering" not in checking, "and when it is back but not yet trusted", checking)
check("sensor.marstek_serving" in str(warn["triggers"]), "the message is rewritten when the covering battery changes")
back = told()
check([c[0] for c in back] == ["persistent_notification.dismiss"], "it is cleared on return", str(back))
check(told(a="off", secondary=A) == [], "A only: no failover notification")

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
