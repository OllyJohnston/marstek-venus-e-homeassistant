"""The demand loop with two batteries, run against a simple model of the house and both units.

Each tick runs the loop once and applies its writes one at a time, so the model can check
that the two batteries never oppose each other, even part way through a run.
"""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import allowed, render, run

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOOP = yaml.safe_load((ROOT / "automations" / "demand_following.yaml").read_text(encoding="utf-8"))
A, B = "marstek_venus_modbus", "garage_marstek_battery_b"
NAMES = {A: "A", B: "B"}
LIMIT = {A: "sensor.marstek_charge_limit", B: "sensor.garage_marstek_battery_b_charge_limit"}
NOON = dt.datetime(2026, 11, 7, 14, 0, tzinfo=ha.LDN)
failures = []
LATCH = "input_text.marstek_failover_latch"
PACKAGE = yaml.safe_load((ROOT / "packages" / "marstek_control.yaml").read_text(encoding="utf-8"))
SERVING = next(e["state"] for block in PACKAGE["template"] for e in block.get("sensor", [])
               if e["name"] == "Marstek Serving")
FULL = {e["default_entity_id"]: e["state"] for block in PACKAGE["template"]
        for e in block.get("binary_sensor", []) if e["name"].endswith(" Full")}


def latched(unit, day=NOON):
    return f"{day.toordinal()}:{unit}"


class World:
    def __init__(self, primary=A, secondary=B):
        self.load = self.solar = 0
        self.now = NOON
        self.values, self.changed = {}, {}
        self.roles(primary, secondary)
        for unit in (A, B):
            self.put(f"switch.{unit}_rs485_control_mode", "on")
            self.put(f"sensor.{unit}_battery_soc", "50")
            self.put(f"number.{unit}_charge_to_soc", "100")
            self.put(f"number.{unit}_max_charge_power", "1100")
            self.put(f"number.{unit}_max_discharge_power", "600")
            self.put(LIMIT[unit], "1100")
            self.put(f"select.{unit}_force_mode", "standby")
            self.put(f"number.{unit}_set_charge_power", "0")
            self.put(f"number.{unit}_set_discharge_power", "0")
            self.put(f"sensor.{unit}_inverter_state", "Standby")
        self.put("binary_sensor.marstek_meter_healthy", "on")
        self.writes = []

    def put(self, entity, value):
        value = str(value)
        if self.values.get(entity) != value:
            self.values[entity], self.changed[entity] = value, self.now

    def roles(self, primary, secondary):
        self.put("sensor.marstek_primary", primary)
        self.put("sensor.marstek_secondary", secondary)

    def power(self, unit):
        """What the unit is doing: positive charging, negative discharging."""
        if self.values[f"switch.{unit}_rs485_control_mode"] != "on":
            return 0
        mode = self.values[f"select.{unit}_force_mode"]
        if mode == "charge":
            return int(self.values[f"number.{unit}_set_charge_power"])
        if mode == "discharge":
            return -int(self.values[f"number.{unit}_set_discharge_power"])
        return 0

    def grid(self):
        return self.load - self.solar + self.power(A) + self.power(B)

    def states(self):
        self.put("sensor.marstek_grid_w", self.grid())
        self.put("sensor.marstek_serving",
                 render(SERVING, ha.make_ctx(ha.build_state(self.values), self.now)))
        for unit in (A, B):
            state = {1: "Charge", -1: "Discharge", 0: "Standby"}[(self.power(unit) > 0) - (self.power(unit) < 0)]
            self.put(f"sensor.{unit}_inverter_state", state)
        for entity, template in FULL.items():
            ctx = ha.make_ctx(ha.build_state(self.values), self.now)
            ctx["this"] = ha.St(self.values.get(entity, "off"))
            self.put(entity, "on" if str(render(template, ctx)).strip().lower() == "true" else "off")
        ages = {k: (self.now - at).total_seconds() for k, at in self.changed.items()}
        return dict(self.values), ages

    def tick(self, label):
        values, ages = self.states()
        ran = allowed(LOOP, values, now=self.now, ages=ages)
        if ran:
            for action, target, data in run(LOOP, values, now=self.now, ages=ages):
                if action == "number.set_value":
                    self.put(target, data["value"])
                elif action == "select.select_option":
                    self.put(target, data["option"])
                if target and not target.startswith("input_number."):
                    self.writes.append(target)
                if self.power(A) * self.power(B) < 0:
                    failures.append(f"{label}: batteries opposing each other after {action} {target}")
        self.now += dt.timedelta(seconds=5)
        return ran

    def settle(self, label, ticks=12):
        for _ in range(ticks):
            self.tick(label)
        return self

    def active(self):
        """Units that hold a command."""
        return [NAMES[u] for u in (A, B)
                if self.values[f"select.{u}_force_mode"] != "standby"
                or self.values[f"number.{u}_set_charge_power"] != "0"
                or self.values[f"number.{u}_set_discharge_power"] != "0"]

    def writes_to(self, unit):
        return [w for w in self.writes if f".{unit}_" in w]


def check(label, ok, detail=""):
    if not ok:
        failures.append(f"{label}  [{detail}]")


def expect(world, label, a, b, tolerance=12):
    got = (world.power(A), world.power(B))
    check(label, abs(got[0] - a) <= tolerance and abs(got[1] - b) <= tolerance, f"A, B = {got}, want {(a, b)}")
    busy = [n for n, p in (("A", a), ("B", b)) if p]
    check(f"{label}: nothing else holds a command", world.active() == busy, f"holding: {world.active()}")


# Surplus charges the secondary, a deficit discharges the primary, and each hands over to the other.
w = World()
w.load, w.solar = 200, 800
expect(w.settle("surplus"), "surplus charges the secondary", 0, 600)
w.load, w.solar = 400, 0
expect(w.settle("surplus to deficit"), "then a deficit moves to the primary", -400, 0)
w.load, w.solar = 100, 900
expect(w.settle("deficit to surplus"), "and surplus moves back to the secondary", 0, 800)

w = World(primary=B, secondary=A)
w.load = 400
expect(w.settle("B primary"), "with B primary a deficit discharges B", 0, -400)
w.load, w.solar = 100, 700
expect(w.settle("B primary surplus"), "with B primary surplus charges A", 600, 0)

# Limits belong to the battery doing the job.
# Solar overflow: a full secondary hands the surplus to the primary.
for primary, secondary in ((A, B), (B, A)):
    name = f"{NAMES[secondary]} full"
    into_primary = (500, 0) if primary == A else (0, 500)
    into_secondary = (0, 500) if primary == A else (500, 0)
    w = World(primary, secondary)
    w.solar = 500
    expect(w.settle(name), f"{name}: the secondary charges first", *into_secondary)
    w.put(f"sensor.{secondary}_battery_soc", "100")
    expect(w.settle(name), f"{name}: the surplus moves to {NAMES[primary]}", *into_primary)
    for soc in ("99", "98"):
        w.put(f"sensor.{secondary}_battery_soc", soc)
        expect(w.settle(name), f"{name}: at {soc} % overflow carries on", *into_primary)
    w.put(f"sensor.{secondary}_battery_soc", "99")
    w.solar = 0
    expect(w.settle(name), f"{name}: no surplus, both stand by", 0, 0)
    w.solar = 500
    expect(w.settle(name), f"{name}: a cloud passing does not end the overflow", *into_primary)
    w.put(f"sensor.{secondary}_battery_soc", "97.9")
    expect(w.settle(name), f"{name}: below 98 % solar goes back", *into_secondary)
    w.put(f"sensor.{secondary}_battery_soc", "99")
    expect(w.settle(name), f"{name}: and stays there until it is full again", *into_secondary)

    w.put(f"sensor.{secondary}_battery_soc", "100")
    w.put(f"sensor.{primary}_battery_soc", "100")
    expect(w.settle(name), f"{name}, both full: both stand by", 0, 0)

    w.put(f"sensor.{primary}_battery_soc", "50")
    w.settle(name)
    w.load, w.solar = 400, 0
    expect(w.settle(name), f"{name}: a deficit ends the charge and the primary covers it",
           *((-400, 0) if primary == A else (0, -400)))

w = World()
w.put(f"sensor.{B}_battery_soc", "100")
w.put(LIMIT[A], "400")
w.solar = 900
expect(w.settle("cold primary"), "overflow keeps to the primary's own charge limit", 400, 0)

# Overflow after a failover.
w = World()
w.put(f"sensor.{A}_battery_soc", "12.4")
w.put(f"sensor.{B}_battery_soc", "100")
w.put(LATCH, latched(A))
w.solar = 500
expect(w.settle("refill"), "an empty primary is refilled by the overflow", 500, 0)
w.load, w.solar = 300, 0
expect(w.settle("refill deficit"), "and the secondary still covers the house", 0, -300)

w = World()
w.put(f"sensor.{B}_battery_soc", "100")
w.put(f"select.{A}_force_mode", "unavailable")
w.put(LATCH, latched(A))
w.solar = 500
w.settle("primary away, secondary full")
check("an unreachable primary takes no overflow", w.power(A) == 0 == w.power(B) and not w.writes_to(A), w.writes_to(A))
w.load, w.solar = 300, 0
w.settle("primary away deficit")
check("and the secondary still covers the house", w.power(B) == -300, w.power(B))

# The primary takes the house back once the secondary has run dry too.
w = World()
w.load = 90
w.put(f"sensor.{B}_battery_soc", "12.4")
w.put(f"select.{B}_force_mode", "discharge")
w.put(f"number.{B}_set_discharge_power", "90")
w.put(LATCH, latched(B))
w.tick("take-back")
expect(w, "a small load is not dropped when the primary takes back", -90, 0)

w = World(primary=A, secondary=A)
w.put(f"sensor.{A}_battery_soc", "100")
w.solar = 500
expect(w.settle("A only full"), "A only: a full battery leaves the surplus to export", 0, 0)
check("A only: B is not written to by overflow", not w.writes_to(B), w.writes_to(B))

w = World()
w.put(f"sensor.{A}_battery_soc", "12.0")
w.put(f"sensor.{B}_battery_soc", "80")
w.load = 400
expect(w.settle("primary empty"), "an empty primary stays idle until it is latched", 0, 0)

w = World()
w.put(LIMIT[B], "400")
w.solar = 900
expect(w.settle("cold secondary"), "a cold secondary charges at its own 400 W limit", 0, 400)

w = World()
w.put(f"number.{B}_max_discharge_power", "300")
w.roles(B, A)
w.load = 500
expect(w.settle("primary's discharge limit"), "the primary's own discharge limit applies", 0, -300)

# Changing the picker while a battery is working stops the one that loses its job.
w = World(primary=A, secondary=A)
w.load = 400
expect(w.settle("A only"), "A only discharges A", -400, 0)
w.roles(B, A)
expect(w.settle("A only to B primary"), "making B primary stops A and starts B", 0, -400)

w = World()
w.solar = 600
expect(w.settle("A primary"), "B charges as secondary", 0, 600)
w.roles(A, A)
expect(w.settle("back to A only"), "going back to A only stops B and charges A", 600, 0)

w = World()
w.roles(B, A)
w.load = 400
w.settle("B discharging")
w.roles(A, A)
expect(w.settle("B dropped"), "B is stopped when both roles move to A", -400, 0)

# A battery that cannot be stopped keeps the other one from starting against it.
w = World()
w.solar = 600
w.settle("B charging")
w.load, w.solar = 400, 0
values, ages = w.states()
calls = run(LOOP, values, now=w.now, ages=ages, refuse={f"number.{B}_set_charge_power"})
check("a refused stop ends the run", not [c for c in calls if c[1] and f".{A}_" in c[1]], calls)

# A only never touches a battery that is idle, out of reach or not under RS485 control.
for label, entity, value in (
    ("B idle", f"select.{B}_force_mode", "standby"),
    ("B's RS485 off", f"switch.{B}_rs485_control_mode", "off"),
    ("B unavailable", f"select.{B}_force_mode", "unavailable"),
):
    w = World(primary=A, secondary=A)
    w.put(entity, value)
    w.load = 400
    w.settle(label)
    check(f"A only, {label}: A still follows the load", w.power(A) == -400, w.power(A))
    check(f"A only, {label}: B is not written to", not w.writes_to(B), w.writes_to(B))

# The loop does not run when it cannot tell which battery to use.
for label, primary, secondary, entity, value in (
    ("both roles reading B (mid-swap)", B, B, None, None),
    ("primary unknown", "unknown", A, None, None),
    ("secondary unavailable", A, "unavailable", None, None),
    ("secondary's RS485 off", A, B, f"switch.{B}_rs485_control_mode", "off"),
    ("primary's charge level missing", B, A, f"sensor.{B}_battery_soc", "unavailable"),
):
    w = World(primary=primary, secondary=secondary)
    if entity:
        w.put(entity, value)
    w.load = 400
    check(f"does not run with {label}", not w.tick(label))

# Failover: once latched the secondary covers the house and the primary is stood down first.
for primary, secondary in ((A, B), (B, A)):
    name = f"{NAMES[primary]} to {NAMES[secondary]}"
    first = 0 if primary == A else 1
    w = World(primary, secondary)
    w.load = 300
    w.settle(name)
    w.put(f"sensor.{primary}_battery_soc", "12.4")
    before = (-300, 0) if primary == A else (0, -300)
    expect(w.settle(f"{name} before"), f"{name}: the primary keeps serving until it is latched", *before)
    w.put(LATCH, latched(primary))
    w.writes.clear()
    check(f"{name}: the handover runs", w.tick(name))
    after = (0, -300) if primary == A else (-300, 0)
    expect(w, f"{name}: the secondary takes the whole load in one run", *after)
    check(f"{name}: the primary is stopped before the secondary starts",
          w.writes and f".{primary}_" in w.writes[0], w.writes)
    w.put(f"sensor.{primary}_battery_soc", "14")
    expect(w.settle(f"{name} latched"), f"{name}: a little charge back does not undo it", *after)
    w.load, w.solar = 100, 700
    expect(w.settle(f"{name} surplus"), f"{name}: solar still charges the secondary",
           *((0, 600) if secondary == B else (600, 0)))

w = World()
w.load = 90
w.put(f"select.{A}_force_mode", "discharge")
w.put(f"number.{A}_set_discharge_power", "90")
w.put(LATCH, latched(A))
w.tick("small load")
expect(w, "a small load being served is not dropped at the handover", 0, -90)

w = World()
w.load = 400
w.put(f"sensor.{A}_battery_soc", "12.4")
w.put(f"sensor.{B}_battery_soc", "12.0")
w.put(LATCH, latched(A))
expect(w.settle("both empty"), "both empty: both stand by", 0, 0)

w = World()
w.load = 400
w.put(LATCH, latched(A))
w.settle("latched")
w.now = NOON + dt.timedelta(days=1)
expect(w.settle("next day"), "the next day the primary serves again", -400, 0)

w = World()
w.load = 400
w.put(LATCH, latched(A))
w.put(f"select.{A}_force_mode", "unavailable")
w.settle("primary away")
check("after the switch an unreachable primary does not park the loop", w.power(B) == -400, w.power(B))
check("and it is not written to", not w.writes_to(A), w.writes_to(A))

# Below 40 W of surplus a charge costs more than it stores: start at 40 W, stop under 30 W.
def surplus(world, watts):
    world.load, world.solar = 100, 100 + watts
    return world.settle(f"surplus {watts} W").power(A)


w = World(primary=A, secondary=A)
for watts, charging in ((35, False), (39, False), (40, True), (35, True), (31, True),
                        (28, False), (35, False), (45, True), (30, True), (22, False)):
    got = surplus(w, watts)
    check(f"surplus {watts} W: {'charges' if charging else 'stands by'}",
          (got >= 30) if charging else (got == 0 and not w.active()), f"charge {got} W, holding {w.active()}")

w = World(primary=A, secondary=A)
surplus(w, 50)
w.writes.clear()
for watts in (44, 33, 41, 31, 45, 36):
    surplus(w, watts)
check("a surplus wandering above 30 W does not click the mode",
      not [t for t in w.writes if t.startswith("select.")], w.writes)

# "Full" outlasts a restart or a Modbus dropout.
for entity, template in FULL.items():
    unit = A if "_a_" in entity else B
    def flag(soc, before):
        ctx = ha.make_ctx(ha.build_state({f"sensor.{unit}_battery_soc": soc, f"number.{unit}_charge_to_soc": "100"}), NOON)
        ctx["this"] = None if before is None else ha.St(before)
        return str(render(template, ctx)).strip().lower() == "true"
    for soc, before, want in (("unavailable", "on", True), ("unknown", "off", False), ("99", "on", True),
                              ("97.9", "on", False), ("99", None, False), ("unavailable", None, False)):
        check(f"{entity}: {soc} after {before} is {'full' if want else 'not full'}", flag(soc, before) is want)

# Both full stays both full while they drift, so they do not take turns topping up.
for primary, secondary in ((A, B), (B, A)):
    name = f"{NAMES[primary]} primary, both full"
    w = World(primary, secondary)
    w.solar = 500
    for unit in (A, B):
        w.put(f"sensor.{unit}_battery_soc", "100")
    w.settle(name)
    w.writes.clear()
    for first, second in (("99.9", "99"), ("100", "99"), ("99", "98"), ("98", "100")):
        w.put(f"sensor.{primary}_battery_soc", first)
        w.put(f"sensor.{secondary}_battery_soc", second)
        w.settle(name)
        check(f"{name}: at {first} and {second} % neither charges",
              w.writes_to(A) == [] == w.writes_to(B), w.writes[:4])
    for low in (primary, secondary):
        w.put(f"sensor.{primary}_battery_soc", "99")
        w.put(f"sensor.{secondary}_battery_soc", "99")
        w.put(f"sensor.{low}_battery_soc", "97.9")
        w.settle(name)
        check(f"{name}: {NAMES[low]} under 98 % is the one that charges",
              (w.power(A), w.power(B)) == ((500, 0) if low == A else (0, 500)), (w.power(A), w.power(B)))
        w.put(f"sensor.{low}_battery_soc", "100")
        w.settle(name)

print("\n".join(failures) or "ALL PASSED")
sys.exit(1 if failures else 0)
