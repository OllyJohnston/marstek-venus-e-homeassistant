"""The free-power window with two batteries, run against a model of both units (world.py).

The secondary charges first, with the primary stood down, and the primary takes over if the
secondary fills. Delays and waits pass time on the model's clock, so changes can be made to
happen part way through the window.
"""
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from world import A, ACTIVE, ARMED, B, LIMIT, NAMES, RECORD
from world import FreeWindow

ROOT = pathlib.Path(__file__).resolve().parent.parent
FREE = yaml.safe_load((ROOT / "automations" / "free_power_hour.yaml").read_text(encoding="utf-8"))
ROLES = ((A, B), (B, A))
failures = []


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok or not detail else f"   -- {detail}"))
    if not ok:
        failures.append(label)


def World(*args, **kwargs):
    return FreeWindow(FREE, *args, **kwargs)


def clean(world, label):
    check(not world.broken, f"{label}: limits held on every write", str(world.broken))


print("\n  the primary stood down, the secondary charged:")
for primary, secondary in ROLES:
    tag = f"{NAMES[primary]} primary"
    w = World(primary, secondary)
    w.set(primary, mode="discharge", discharge_w=300)
    w.set(secondary, rs485="off")
    w.fire()
    check(all(t >= 60 for t, target, _ in w.log if target.startswith(("number.", "select."))),
          f"{tag}: no battery is written during the one-minute lead", str(w.log[:4]))
    check(w.values[f"switch.{secondary}_rs485_control_mode"] == "on", f"{tag}: RS485 on for the secondary")
    stop = w.position(f"select.{primary}_force_mode", "standby")
    start = w.position(f"number.{secondary}_charge_to_soc", "100")
    check(0 <= stop < start, f"{tag}: the primary stands by before the secondary is touched", f"{stop} / {start}")
    check(w.when(secondary, "charge_w", 1100) is not None, f"{tag}: the secondary gets the full 1100 W", str(w.log))
    check(not w.commanded(primary), f"{tag}: the primary is not charged")
    check(any(x[1:] == (RECORD, "1100") for x in w.log),
          f"{tag}: the power record shows 1100 W", str([x for x in w.log if x[1] == RECORD]))
    check(w.finished(), f"{tag}: both end in standby and the latch is released", str(w.log[-6:]))
    check(w.log[-1][0] == 3542, f"{tag}: wound down a minute before the hour ends", str(w.log[-1]))
    check(w.notes == [], f"{tag}: nothing to report", str(w.notes))
    clean(w, tag)

print("\n  the secondary fills part way:")
for primary, secondary in ROLES:
    for hours, filled in ((1, 1200), (2, 5000)):
        tag = f"{NAMES[secondary]} full after {filled // 60} min of {hours} h"
        w = World(primary, secondary, hours)
        w.set(primary, soc=40)
        w.at(filled, lambda world, unit=secondary: world.set(unit, soc=100))
        w.fire()
        stood = next((t for t, target, v in w.log
                      if target == f"select.{secondary}_force_mode" and v == "standby" and t >= filled), None)
        took = w.when(primary, "charge_w", 1100)
        check(stood is not None and took is not None and filled <= stood < took <= filled + 15,
              f"{tag}: the secondary stands by, then the primary charges", f"{stood} / {took}")
        check(w.finished() and w.log[-1][0] == hours * 3600 - 58, f"{tag}: and the window still ends on time",
              str(w.log[-1]))
        clean(w, tag)

print("\n  full at the start:")
for primary, secondary in ROLES:
    tag = f"{NAMES[secondary]} already full"
    w = World(primary, secondary)
    w.set(secondary, soc=100)
    w.fire()
    check(not w.commanded(secondary), f"{tag}: it is left alone", str(w.wrote_to(secondary)))
    check(w.when(primary, "charge_w", 1100) == 64, f"{tag}: the primary charges from the start",
          str(w.when(primary, "charge_w", 1100)))
    check(w.finished(), f"{tag}: and is stood down at the end")
    clean(w, tag)
w = World()
w.set(A, soc=100)
w.set(B, soc=100)
w.fire()
check(w.commanded(A) and not w.commanded(B), "both full: the primary holds in charge mode, as one battery does")
clean(w, "both full")
w = World()
w.set(A, soc=100)
w.at(900, lambda world: world.set(B, soc=100))
w.fire()
check(not w.commanded(A) and w.commanded(B), "primary full: nothing to hand over to when the secondary fills",
      str(w.wrote_to(A)))
clean(w, "primary full")

print("\n  temperature:")
w = World()
w.values[LIMIT[B]] = "400"
w.fire()
check(w.when(B, "charge_w", 400) is not None and not w.commanded(A), "a cold secondary charges at 400 W")
w = World()
w.values[LIMIT[B]] = "0"
w.fire()
check(not w.commanded(B) and w.commanded(A), "a secondary that may not charge is passed over", str(w.log))
clean(w, "cap 0")
w = World()
w.at(1200, lambda world: world.put(LIMIT[B], 0))
w.fire()
took = w.when(A, "charge_w", 1100)
check(took is not None and 1200 <= took <= 1215, "one that must stop part way hands over", str(took))
clean(w, "cap 0 part way")

print("\n  when a battery cannot be confirmed:")
w = World()
w.set(A, mode="discharge", discharge_w=300)
w.fire(refuse={f"select.{A}_force_mode"})
check(not w.commanded(B), "a primary that will not stand by: the secondary is not charged", str(w.wrote_to(B)))
check(w.notes == ["marstek_free_power_not_charged"], "and you are told", str(w.notes))
check(w.log[-1][1:] == (ACTIVE, "off"), "and the latch is still released", str(w.log[-1]))
clean(w, "stop refused")
w = World()
w.put(f"select.{A}_force_mode", "unavailable")
w.fire()
check(not w.commanded(B), "a primary that cannot be read: the secondary is not charged", str(w.wrote_to(B)))
check(w.notes == ["marstek_free_power_not_charged"], "and you are told", str(w.notes))
w = World()
w.set(B, rs485="off")
w.fire(refuse={f"switch.{B}_rs485_control_mode"})
check(not w.commanded(B) and not w.commanded(A), "a secondary that stays out of RS485 control: neither charges",
      str(w.log))
check(w.notes == ["marstek_free_power_not_charged"] and w.log[-1][1:] == (ACTIVE, "off"),
      "you are told and the latch is released", str(w.notes))
w = World()
w.put(f"sensor.{B}_battery_soc", "unavailable")
w.fire()
check(not w.commanded(B) and w.commanded(A), "a secondary with no charge reading is passed over", str(w.log))
clean(w, "no reading")

print("\n  refused writes:")
for register in ("number.{}_charge_to_soc", "number.{}_max_charge_power"):
    w = World()
    w.fire(refuse={register.format(B)})
    check(w.when(B, "charge_w", 1100) is not None and w.finished(),
          f"{register.format('B')} refused: the charge goes on and winds down", str(w.log))
    clean(w, register.format("B"))
w = World()
w.fire(refuse={f"number.{B}_set_charge_power"})
check(w.log[-1][1:] == (ACTIVE, "off") and w.get(B, "mode") == "standby",
      "the charge setpoint refused: still stood down and released", str(w.log[-4:]))

print("\n  changes part way:")
w = World()
w.at(1200, lambda world: world.put(ARMED, "off"))
w.fire()
check(w.finished() and w.log[-1][0] == 3542, "switching the arm off mid-window changes nothing, as before")
w = World()
w.at(30, lambda world: world.put(ARMED, "off"))
w.fire()
check(not w.commanded(A) and not w.commanded(B) and w.finished(), "disarmed during the lead: no charge",
      str(w.log))
check(w.notes == ["marstek_free_power_late_cancel"], "and reported", str(w.notes))
w = World()
w.at(600, lambda world: (world.put("sensor.marstek_primary", B), world.put("sensor.marstek_secondary", A)))
w.fire()
check(w.finished(), "picker changed mid-window: the battery that was charging is still stood down", str(w.log[-6:]))
clean(w, "picker changed")
w = World(B, B)
w.fire()
check(not w.commanded(A) and not w.commanded(B) and w.log[-1][1:] == (ACTIVE, "off"),
      "both roles reading B (picker mid-change): nothing charges", str(w.log))
check(w.notes == ["marstek_free_power_not_charged"], "and you are told", str(w.notes))

# After a failover it is the secondary that is covering the house when the window opens.
w = World()
w.set(B, mode="discharge", discharge_w=300)
w.fire()
check(w.get(B, "discharge_w") == 0 and w.when(B, "charge_w", 1100) is not None and w.finished(),
      "secondary discharging after a failover: its discharge is zeroed and it charges", str(w.log))
clean(w, "secondary discharging")

print("\n  one battery (A only):")
w = World(A, A)
w.set(B, rs485="off", mode="discharge", discharge_w=200)
w.fire()
check(w.when(A, "charge_w", 1100) is not None and w.wrote_to(B) == [], "B is not written while RS485 is off",
      str(w.wrote_to(B)))
w = World(A, A)
w.fire()
check(w.wrote_to(B) == [], "nor when it is idle", str(w.wrote_to(B)))
w = World(A, A)
w.set(B, mode="discharge", discharge_w=200)
w.fire()
check(w.position(f"select.{B}_force_mode", "standby") < w.position(f"number.{A}_charge_to_soc", "100"),
      "a B left discharging is stopped before A charges", str(w.log))
check(w.get(B, "discharge_w") == 0 and w.when(A, "charge_w", 1100) is not None, "and A still charges")
clean(w, "B left discharging")
w = World(A, A)
w.set(A, soc=100)
w.fire()
check(w.commanded(A), "a full A still gets the window")

print()
if failures:
    print(f"FAILED ({len(failures)})")
    sys.exit(1)
print("ALL CHECKS PASSED")
