"""The overnight charge with two batteries, run against a model of both units.

Every write is applied one at a time, so the model can check after each one that the two
charge setpoints stay within the circuit limit and that neither unit charges while the
other discharges.
"""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import allowed, render, run

ROOT = pathlib.Path(__file__).resolve().parent.parent
NIGHT = yaml.safe_load((ROOT / "automations" / "overnight_charge.yaml").read_text(encoding="utf-8"))
A, B = "marstek_venus_modbus", "garage_marstek_battery_b"
NAMES = {A: "A", B: "B"}
LIMIT = {A: "sensor.marstek_charge_limit", B: "sensor.garage_marstek_battery_b_charge_limit"}
SOLO_TARGET = "sensor.marstek_overnight_target_soc"
SECOND_TARGET = "sensor.marstek_secondary_night_target"
RECORD = "input_number.marstek_discharging_charging_power"
CIRCUIT_W = 1600
failures = []


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok or not detail else f"   -- {detail}"))
    if not ok:
        failures.append(label)


def clock(hour, minute, second=0):
    return dt.datetime(2026, 12, 3, hour, minute, second, tzinfo=ha.LDN)


class World:
    def __init__(self, primary=A, secondary=B):
        self.values = {"sensor.marstek_primary": primary, "sensor.marstek_secondary": secondary,
                       SOLO_TARGET: "70", SECOND_TARGET: "50", RECORD: "0"}
        for unit in (A, B):
            self.values.update({
                f"switch.{unit}_rs485_control_mode": "on",
                f"sensor.{unit}_battery_soc": "30",
                f"number.{unit}_charge_to_soc": "100",
                f"number.{unit}_max_charge_power": "1100",
                LIMIT[unit]: "1100",
                f"select.{unit}_force_mode": "standby",
                f"number.{unit}_set_charge_power": "0",
                f"number.{unit}_set_discharge_power": "0",
            })
        self.writes, self.broken = [], []

    def get(self, unit, name):
        kind = {"mode": "select.{}_force_mode", "charge_w": "number.{}_set_charge_power",
                "discharge_w": "number.{}_set_discharge_power", "ceiling": "number.{}_charge_to_soc",
                "soc": "sensor.{}_battery_soc"}[name]
        value = self.values[kind.format(unit)]
        return value if name == "mode" else float(value)

    def set(self, unit, **settings):
        kinds = {"mode": "select.{}_force_mode", "charge_w": "number.{}_set_charge_power",
                 "discharge_w": "number.{}_set_discharge_power", "ceiling": "number.{}_charge_to_soc",
                 "soc": "sensor.{}_battery_soc", "rs485": "switch.{}_rs485_control_mode"}
        for name, value in settings.items():
            self.values[kinds[name].format(unit)] = str(value)

    def under_control(self, unit):
        """A setpoint left on a unit with RS485 off does nothing."""
        return self.values[f"switch.{unit}_rs485_control_mode"] == "on"

    def charging(self, unit):
        return self.under_control(unit) and self.get(unit, "mode") == "charge" and self.get(unit, "charge_w") > 0

    def discharging(self, unit):
        return self.get(unit, "mode") == "discharge" and self.get(unit, "discharge_w") > 0

    def _apply(self, states, action, target, data):
        value = str(data.get("value", data.get("option")))
        self.values[target] = value
        states[target] = ha.St(value)
        self.writes.append((action, target, value))
        total = sum(self.get(u, "charge_w") for u in (A, B) if self.under_control(u))
        if total > CIRCUIT_W:
            self.broken.append(f"{total:.0f} W of charge setpoints after {target} = {value}")
        for one, other in ((A, B), (B, A)):
            if self.charging(one) and self.discharging(other):
                self.broken.append(f"{NAMES[one]} charging while {NAMES[other]} discharges")

    def fire(self, now, trigger="check_loop", refuse=()):
        """One run of the automation, if its conditions let it start."""
        self.writes = []
        trigger = {"id": trigger}
        if allowed(NIGHT, self.values, now=now, **trigger):
            run(NIGHT, self.values, refuse=refuse, now=now, on_call=self._apply, **trigger)
        return self.writes

    def wrote_to(self, unit):
        return [w for w in self.writes if unit in w[1]]


def template_triggers(world, now):
    """Which of the automation's template triggers are true now."""
    ctx = ha.make_ctx(ha.build_state(world.values), now)
    return {t["id"] for t in NIGHT["triggers"]
            if "value_template" in t and render(t["value_template"], ctx) is True}


print("\n  00:32 with yesterday's primary still discharging:")
for primary, secondary in ((A, B), (B, A)):
    tag = f"{NAMES[primary]} primary"
    w = World(primary, secondary)
    w.set(secondary, mode="discharge", discharge_w=300)
    w.fire(clock(0, 32))
    check(w.get(secondary, "discharge_w") == 0, f"{tag}: the discharging unit is stopped")
    check(w.charging(primary) and w.charging(secondary), f"{tag}: both charge",
          f"{w.get(primary, 'charge_w')} / {w.get(secondary, 'charge_w')}")
    check(w.get(primary, "charge_w") == 1050, f"{tag}: primary is sized to be full by 04:15",
          str(w.get(primary, "charge_w")))
    check(w.get(secondary, "charge_w") == 400, f"{tag}: secondary spreads 30 to 50 % over the window",
          str(w.get(secondary, "charge_w")))
    check(w.get(primary, "ceiling") == 100 and w.get(secondary, "ceiling") == 100,
          f"{tag}: both Charge to SoC stay at 100", f"{w.get(primary, 'ceiling')} / {w.get(secondary, 'ceiling')}")
    check(float(w.values[RECORD]) == 1450, f"{tag}: the power record holds the sum", w.values[RECORD])
    check(not w.broken, f"{tag}: limits held on every write", str(w.broken))

print("\n  secondary already at or above its target:")
w = World()
w.set(B, soc=60, mode="discharge", discharge_w=200, ceiling=99)
w.fire(clock(0, 32))
check(w.get(B, "mode") == "standby" and w.get(B, "discharge_w") == 0, "it is stood down", str(w.wrote_to(B)))
check(not [x for x in w.wrote_to(B) if x[1].endswith("charge_to_soc") or x[2] == "charge"],
      "no charge and no Charge to SoC write", str(w.wrote_to(B)))
w.fire(clock(1, 40))
check(w.wrote_to(B) == [], "and left alone after that", str(w.wrote_to(B)))
check(w.charging(A), "while the primary charges")

print("\n  secondary reaching its target:")
w = World()
w.fire(clock(0, 32))
w.set(B, soc=50)
check("secondary_reached" in template_triggers(w, clock(3, 0)), "its own trigger fires")
check("target_reached" not in template_triggers(w, clock(3, 0)), "the primary's trigger does not")
w.fire(clock(3, 0), "secondary_reached")
check(w.get(B, "mode") == "standby" and w.get(B, "charge_w") == 0, "the secondary stands down")
check(w.charging(A), "the primary carries on")

print("\n  primary full, holding to balance:")
w = World()
w.set(A, soc=100, mode="charge", charge_w=1100)
w.set(B, soc=12)
w.fire(clock(3, 40))
check(w.get(A, "mode") == "charge" and w.get(A, "charge_w") == 400, "it drops to the 400 W floor, still in charge",
      f"{w.get(A, 'mode')} {w.get(A, 'charge_w')}")
w.fire(clock(3, 50))
check(w.get(B, "charge_w") > 500, "which frees the circuit for a late secondary", str(w.get(B, "charge_w")))
check(not w.broken, "limits held on every write", str(w.broken))
w = World()
w.set(A, soc=100, mode="standby")
w.fire(clock(4, 40), "target_reached")
check(w.get(A, "mode") == "charge", "a full primary left in standby resumes its hold")

print("\n  the circuit limit:")
w = World()
w.set(A, soc=12)
w.set(B, soc=12)
w.fire(clock(3, 30))
check(w.get(A, "charge_w") + w.get(B, "charge_w") == CIRCUIT_W and w.get(A, "charge_w") == 1100,
      "both behind: primary 1100 W, secondary the rest", f"{w.get(A, 'charge_w')} + {w.get(B, 'charge_w')}")
w = World()
w.set(A, soc=60, mode="charge", charge_w=1060)
w.set(B, soc=12, mode="charge", charge_w=540)
w.fire(clock(3, 30))
check(w.get(A, "charge_w") + w.get(B, "charge_w") <= CIRCUIT_W, "a small step over the limit is still corrected",
      f"{w.get(A, 'charge_w')} + {w.get(B, 'charge_w')}")
check(not w.broken, "and never exceeded on the way", str(w.broken))

print("\n  a unit that will not come down:")
for primary, secondary in ((A, B), (B, A)):
    tag = f"{NAMES[secondary]} stuck at 1100 W"
    w = World(primary, secondary)
    w.set(primary, soc=12, mode="charge", charge_w=400)
    w.set(secondary, soc=12, mode="charge", charge_w=1100)
    w.fire(clock(3, 30), refuse={f"number.{secondary}_set_charge_power"})
    check(not w.broken and w.get(primary, "charge_w") == 500, f"{tag}: the primary only rises to 500 W",
          f"{w.get(primary, 'charge_w')} {w.broken}")
    check(float(w.values[RECORD]) == 1600, f"{tag}: and the record says so", w.values[RECORD])
w = World()
w.set(A, soc=12)
w.set(B, rs485="off", mode="charge", charge_w=900)
w.fire(clock(3, 30))
check(w.get(A, "charge_w") == 1100 and float(w.values[RECORD]) == 1100,
      "a setpoint left on a unit with RS485 off is not counted", f"{w.get(A, 'charge_w')} {w.values[RECORD]}")
w = World(A, A)
w.set(B, rs485="off", charge_w=900)
w.fire(clock(0, 32))
check(float(w.values[RECORD]) == w.get(A, "charge_w"), "A only: nor added to the record", w.values[RECORD])

print("\n  cold cells:")
w = World()
w.set(A, soc=12)
w.set(B, soc=12)
w.values[LIMIT[A]] = w.values[LIMIT[B]] = "400"
w.fire(clock(0, 32))
check(w.get(A, "charge_w") == 400 and w.get(B, "charge_w") == 400, "each takes its own temperature cap")
w.values[LIMIT[A]] = w.values[LIMIT[B]] = "1100"
w.fire(clock(0, 40))
check(w.get(A, "charge_w") == 1100, "and steps back up as the cells warm", str(w.get(A, "charge_w")))
check({LIMIT[A], LIMIT[B]} <= {e for t in NIGHT["triggers"] if t.get("trigger") == "state"
                               for e in ([t["entity_id"]] if isinstance(t["entity_id"], str) else t["entity_id"])},
      "a change of either cap starts a run")

print("\n  one unit unusable or refusing writes:")
for label, broken in (("RS485 off", {"rs485": "off"}), ("unreachable", {"soc": "unavailable", "mode": "unavailable"})):
    w = World()
    w.set(A, **broken)
    w.set(B, soc=12)
    w.fire(clock(3, 30))
    check(w.wrote_to(A) == [], f"primary {label}: nothing written to it", str(w.wrote_to(A)))
    check(w.charging(B) and w.get(B, "charge_w") == 500, f"primary {label}: secondary charges, leaving it 1100 W",
          str(w.get(B, "charge_w")))
    w = World()
    w.set(B, **broken)
    w.fire(clock(0, 32))
    check(w.charging(A) and w.wrote_to(B) == [], f"secondary {label}: primary charges as normal")
w = World()
w.fire(clock(0, 32), refuse={f"select.{B}_force_mode"})
check(w.charging(A), "secondary refuses a write: primary still charges")
w = World()
w.set(B, mode="discharge", discharge_w=300)
w.fire(clock(0, 32), refuse={f"number.{B}_set_discharge_power", f"select.{B}_force_mode"})
check(not w.charging(A), "a unit that will not stop discharging holds back the other's charge", str(w.writes))
check(not w.broken, "so they never oppose", str(w.broken))
for unit, other in ((A, B), (B, A)):
    w = World()
    w.fire(clock(0, 32))
    w.fire(clock(5, 28), "safety_cutoff", refuse={f"number.{unit}_set_charge_power"})
    check(w.get(other, "mode") == "standby" and w.get(other, "charge_w") == 0,
          f"cutoff: {NAMES[unit]} refusing still stops {NAMES[other]}")
    check(w.get(unit, "mode") == "standby", f"cutoff: {NAMES[unit]} is still sent standby")

print("\n  05:28 and 05:30:")
w = World()
w.fire(clock(0, 32))
w.fire(clock(5, 28), "safety_cutoff")
for unit in (A, B):
    check(w.get(unit, "mode") == "standby" and w.get(unit, "charge_w") == 0, f"cutoff stops {NAMES[unit]}")
check(float(w.values[RECORD]) == 0, "and the power record reads 0", w.values[RECORD])
w.set(B, ceiling=99)
w.fire(clock(5, 30, 7), "ceiling_restore")
check(w.get(B, "ceiling") == 100 and w.get(B, "mode") == "standby", "a low Charge to SoC is restored, then standby")
check(w.wrote_to(A) == [], "a unit already at 100 is not written", str(w.wrote_to(A)))

print("\n  roles:")
w = World(A, A)
w.set(B, mode="standby")
w.fire(clock(0, 32))
check(w.charging(A) and w.wrote_to(B) == [], "A only: B is never written when idle")
check(w.get(A, "ceiling") == 70, "A only: Charge to SoC is the overnight target, as before")
check("secondary_reached" not in template_triggers(w, clock(3, 0)), "A only: the secondary trigger never fires")
w.set(B, mode="charge", charge_w=500)
w.fire(clock(1, 0))
check(w.get(B, "mode") == "standby" and w.get(B, "charge_w") == 0, "picker back to A only mid-night: B is stopped")
w = World(B, B)
w.fire(clock(0, 32))
check(w.writes == [], "both roles reading B is mid-swap: nothing is started", str(w.writes))
w.set(B, mode="charge", charge_w=500)
w.fire(clock(5, 28), "safety_cutoff")
check(w.get(B, "mode") == "standby", "but the cutoff still stops B")

print("\n  a whole night:")


def night(primary, secondary, soc_primary, soc_secondary, target=50, cap=1100):
    """Drive the automation with its own triggers against cells that fill at (setpoint - 108) W."""
    w = World(primary, secondary)
    w.set(primary, soc=soc_primary)
    w.set(secondary, soc=soc_secondary)
    w.values[SECOND_TARGET] = str(target)
    w.values[LIMIT[A]] = w.values[LIMIT[B]] = str(cap)
    now, true_before, broken, full_at = clock(0, 32), set(), [], None
    while now < clock(5, 28):
        if now.minute % 10 == 0 or now == clock(0, 32):
            w.fire(now)
            broken += w.broken
        true_now = template_triggers(w, now)
        for trigger in sorted(true_now - true_before):
            w.fire(now, trigger)
        true_before = true_now
        for unit in (A, B):
            if w.charging(unit):
                gain = max(w.get(unit, "charge_w") - 108, 0) / 50.0 / 60.0
                w.set(unit, soc=round(min(w.get(unit, "soc") + gain, w.get(unit, "ceiling")), 3))
        if full_at is None and w.get(primary, "soc") >= 100:
            full_at = now
        now += dt.timedelta(minutes=1)
    holding = w.charging(primary)
    w.fire(now, "safety_cutoff")
    return w, full_at, holding, broken + w.broken


# From 12 % a unit needs 4.4 hours at 1100 W, so it is full just before 05:00 and balances for half an hour.
for label, soc_p, soc_s, full_by in (("from 12 and 12 %", 12, 12, clock(5, 0)),
                                     ("from 40 and 30 %", 40, 30, clock(4, 30)),
                                     ("primary nearly full", 90, 12, clock(4, 30))):
    for primary, secondary in ((A, B), (B, A)):
        w, full_at, holding, broken = night(primary, secondary, soc_p, soc_s)
        tag = f"{label}, {NAMES[primary]} primary"
        check(full_at is not None and full_at <= full_by, f"{tag}: primary full by {full_by:%H:%M}",
              full_at.strftime("%H:%M") if full_at else f"{w.get(primary, 'soc')} %")
        check(holding, f"{tag}: and still in charge at the cutoff")
        check(50 <= w.get(secondary, "soc") <= 51, f"{tag}: secondary stops at 50 %", str(w.get(secondary, "soc")))
        check(not broken, f"{tag}: limits held on every write", str(broken[:3]))
w, full_at, holding, broken = night(A, B, 40, 40, cap=400)
check(not broken and w.get(A, "soc") > 65 and w.get(B, "soc") >= 50, "cold night: both charge at 400 W",
      f"{w.get(A, 'soc')} / {w.get(B, 'soc')}")
w, *_ = night(A, B, 20, 12, target=0)
check(w.get(B, "soc") == 12, "a sunny forecast leaves the secondary alone", str(w.get(B, "soc")))

print("\n  the secondary's target sensor:")
FORECAST = (ROOT / "packages" / "marstek_forecast.yaml").read_text(encoding="utf-8")


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
sensors = [e for block in yaml.load(FORECAST, Loader=Loader)["template"]
           for e in block.get("sensor", []) if e["name"] == "Marstek Secondary Night Target"]
check(len(sensors) == 1, "the package defines it")
if sensors:
    for gain, wanted in (("0", 50), ("2.5", 50), ("4", 20), ("6", 0), ("unavailable", 50)):
        ctx = ha.make_ctx(ha.build_state({"sensor.marstek_expected_battery_gain": gain}))
        got = render(sensors[0]["state"], ctx)
        check(got == wanted, f"{gain} kWh of forecast solar gives {wanted} %", str(got))

print()
if failures:
    print(f"FAILED ({len(failures)})")
    sys.exit(1)
print("ALL CHECKS PASSED")
