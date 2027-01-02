"""The overnight charge with two batteries, run against a model of both units (world.py)."""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import allowed, render, run
from world import A, B, CIRCUIT_W, LIMIT, NAMES, RECORD
from world import World as TwoBatteries

ROOT = pathlib.Path(__file__).resolve().parent.parent
NIGHT = yaml.safe_load((ROOT / "automations" / "overnight_charge.yaml").read_text(encoding="utf-8"))
SOLO_TARGET = "sensor.marstek_overnight_target_soc"
SECOND_TARGET = "sensor.marstek_secondary_night_target"
failures = []


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok or not detail else f"   -- {detail}"))
    if not ok:
        failures.append(label)


def clock(hour, minute, second=0):
    return dt.datetime(2026, 12, 3, hour, minute, second, tzinfo=ha.LDN)


class World(TwoBatteries):
    def __init__(self, primary=A, secondary=B):
        super().__init__(primary, secondary)
        self.values.update({SOLO_TARGET: "70", SECOND_TARGET: "50"})

    def fire(self, now, trigger="check_loop", refuse=()):
        """One run of the automation, if its conditions let it start."""
        self.writes, self.live = [], None
        trigger = {"id": trigger}
        if allowed(NIGHT, self.values, now=now, **trigger):
            run(NIGHT, self.values, refuse=refuse, now=now, on_call=self.apply, **trigger)
        return self.writes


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
    check(w.get(primary, "ceiling") == 100 and w.get(secondary, "ceiling") == 50,
          f"{tag}: each Charge to SoC is that unit's target", f"{w.get(primary, 'ceiling')} / {w.get(secondary, 'ceiling')}")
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
w.fire(clock(4, 40))
check(w.get(B, "mode") == "charge" and w.get(B, "charge_w") == 400, "it stays in charge at 400 W to hold",
      f"{w.get(B, 'mode')} {w.get(B, 'charge_w')}")
w.set(B, soc=51)
w.fire(clock(5, 0))
check(w.get(B, "mode") == "charge" and w.wrote_to(B) == [], "1 % over: still held in charge, nothing written to it",
      str(w.wrote_to(B)))
w.set(B, soc=60)
w.fire(clock(5, 20))
check(w.get(B, "mode") == "charge" and w.wrote_to(B) == [], "and 10 % over: still held, nothing written to it",
      str(w.wrote_to(B)))
w.set(B, mode="standby", charge_w=0, soc=50)
w.fire(clock(5, 25))
check(w.charging(B), "found in standby at its target: charged again to hold", str(w.wrote_to(B)))
w.set(B, mode="standby", charge_w=0, soc=49.8)
w.fire(clock(5, 26))
check(w.charging(B), "found in standby 0.2 % under: charged again", str(w.wrote_to(B)))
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

print("\n  05:28 sets every Charge to SoC to 100 first, then stops the charge, before the tariff changes:")
STOP = ["0", "0", "standby"]
for primary, secondary in ((A, B), (B, A)):
    tag = f"{NAMES[secondary]} secondary"
    w = World(primary, secondary)
    w.fire(clock(0, 32))
    w.fire(clock(5, 28), "safety_cutoff")
    check(w.get(secondary, "ceiling") == 100, f"{tag}: from its 50 % target to 100", str(w.get(secondary, "ceiling")))
    check([x[2] for x in w.wrote_to(secondary)] == ["100", "standby"] + STOP,
          f"{tag}: Charge to SoC 100, stood by, then the power is stopped and stood by", str(w.wrote_to(secondary)))
    check([x[2] for x in w.wrote_to(primary)] == ["100", "standby"] + STOP,
          f"{tag}: the primary the same: 100, stood by, then stopped and stood by", str(w.wrote_to(primary)))
    check(not w.charging(A) and not w.charging(B), f"{tag}: both idle")
    check(float(w.values[RECORD]) == 0, f"{tag}: the power record reads 0", w.values[RECORD])
    w.fire(clock(5, 29), "ceiling_restore")
    check(w.writes == [], f"{tag}: the 05:29 retry has nothing to do", str(w.writes))
retry = next(t for t in NIGHT["triggers"] if t["id"] == "ceiling_restore")
check(str(retry["at"]) < "05:30", "the retry is before the tariff changes", str(retry["at"]))


def left_low(label, primary=A, secondary=B, trigger="safety_cutoff", **values):
    """Battery B was left at 50 %; it must be restored whatever else has changed."""
    w = World(primary, secondary)
    w.set(B, ceiling=50)
    w.values.update(values)
    w.fire(clock(5, 28), trigger)
    check(w.get(B, "ceiling") == 100 and w.get(B, "mode") == "standby", f"restored when {label}",
          str(w.wrote_to(B)))


left_low("the secondary's target is unreadable", **{SECOND_TARGET: "unavailable"})
left_low("the picker was moved to A only", secondary=A)
left_low("both roles read B, mid-swap", primary=B)
left_low("its battery level is unreadable", **{f"sensor.{B}_battery_soc": "unavailable"})
left_low("05:28 was missed", trigger="ceiling_restore")
for label, values in (("RS485 is off", {f"switch.{B}_rs485_control_mode": "off"}),
                      ("Charge to SoC is unreadable", {f"number.{B}_charge_to_soc": "unavailable"}),
                      ("Force Mode is unreadable", {f"select.{B}_force_mode": "unavailable"})):
    w = World()
    w.set(B, ceiling=50)
    w.values.update(values)
    w.fire(clock(5, 29), "ceiling_restore")
    check(not [x for x in w.wrote_to(B) if x[1].endswith("charge_to_soc")], f"not written while {label}",
          str(w.wrote_to(B)))

# Commands reach the battery at least 10 s apart, and a stop takes up to another 10 s to act.
print("\n  the 05:28 sequence is over before 05:30, at 10 s a command:")
for label, primary, secondary in (("two batteries", A, B), ("A only, B left charging", A, A)):
    w = World(primary, secondary)
    for unit in (A, B):
        w.set(unit, mode="charge", charge_w=400, ceiling=50)
    w.fire(clock(5, 28), "safety_cutoff")
    commands = [x for x in w.writes if not x[1].startswith("input_number.")]
    seconds = len(commands) * 10 + 10
    check(w.get(A, "ceiling") == w.get(B, "ceiling") == 100 and seconds <= 120,
          f"{label}: {len(commands)} commands, done by {clock(5, 28) + dt.timedelta(seconds=seconds):%H:%M:%S}")

print("\n  a restart in the charge window re-runs the automation with no trigger of its own:")
w = World()
w.fire(clock(2, 0), None)
check(w.get(B, "ceiling") == 50 and w.charging(B), "B is put on its 50 % target, not 100",
      f"{w.get(B, 'ceiling')} {w.wrote_to(B)}")

print("\n  a target under the lowest Charge to SoC the unit accepts:")
w = World()
w.set(B, soc=10)
w.values[SECOND_TARGET] = "11"
w.fire(clock(0, 32))
check(w.get(B, "ceiling") == 12 and w.charging(B), "12 is written, and it charges", f"{w.wrote_to(B)}")

print("\n  the target changes mid-charge:")
w = World()
w.fire(clock(0, 32))
w.values[SECOND_TARGET] = "45"
w.fire(clock(1, 0))
check(w.get(B, "ceiling") == 45 and w.charging(B), "the ceiling follows and it carries on charging",
      f"{w.get(B, 'ceiling')} {w.wrote_to(B)}")
check(not w.broken, "limits held on every write", str(w.broken))

print("\n  roles:")
w = World(A, A)
w.set(B, mode="standby")
w.fire(clock(0, 32))
check(w.charging(A) and w.wrote_to(B) == [], "A only: B is never written when idle")
check(w.get(A, "ceiling") == 70, "A only: Charge to SoC is the overnight target, as before")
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
    holding = w.charging(primary) and (target == 0 or w.charging(secondary))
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
        check(holding, f"{tag}: both still in charge at the cutoff")
        check(50 <= w.get(secondary, "soc") <= 51, f"{tag}: secondary stops at 50 %", str(w.get(secondary, "soc")))
        check(not broken, f"{tag}: limits held on every write", str(broken[:3]))
        check(w.get(primary, "ceiling") == 100 and w.get(secondary, "ceiling") == 100
              and not w.charging(primary) and not w.charging(secondary), f"{tag}: both end at 100 and idle")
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
    for gain, wanted in (("0", 60), ("2", 60), ("2.5", 50), ("4", 20), ("6", 0), ("unavailable", 60)):
        ctx = ha.make_ctx(ha.build_state({"sensor.marstek_expected_battery_gain": gain}))
        got = render(sensors[0]["state"], ctx)
        check(got == wanted, f"{gain} kWh of forecast solar gives {wanted} %", str(got))

print()
if failures:
    print(f"FAILED ({len(failures)})")
    sys.exit(1)
print("ALL CHECKS PASSED")
