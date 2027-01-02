"""A battery taken out of service: stood by, skipped by every job, and the other takes over."""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import allowed, device, notices, render, run
from world import A, B, LIMIT, FreeWindow
from world import World as TwoBatteries

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = "input_select.marstek_out_of_service"
AUTO = "input_boolean.marstek_failover_auto_return"
NAME = {A: "Battery A", B: "Battery B"}
OTHER = {A: B, B: A}
CALIBRATING = "input_boolean.marstek_battery_calibration_active"
failures = []


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok or not detail else f"   -- {detail}"))
    if not ok:
        failures.append(label)


def load(path):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


PACKAGE = load("packages/marstek_control.yaml")
SENSORS = {e["name"]: e["state"] for block in PACKAGE["template"] for e in block.get("sensor", [])}
LOOP, NIGHT, FREE = (load(f"automations/{n}.yaml") for n in ("demand_following", "overnight_charge", "free_power_hour"))


def at(hour, minute=0):
    return dt.datetime(2026, 12, 3, hour, minute, tzinfo=ha.LDN)


def roles(pick, out, now=at(14)):
    """(primary, secondary, serving) as the package's sensors give them."""
    values = {"input_select.marstek_primary_override": pick, OUT: out}
    for name in ("Marstek Primary", "Marstek Secondary", "Marstek Serving"):
        values["sensor." + name.lower().replace(" ", "_")] = render(SENSORS[name], ha.make_ctx(ha.build_state(values), now))
    return tuple(values[f"sensor.marstek_{r}"] for r in ("primary", "secondary", "serving"))


print("the helper:")
helper = PACKAGE["input_select"].get("marstek_out_of_service", {})
check(helper.get("options") == ["Neither", "Battery A", "Battery B"] and "initial" not in helper,
      "one choice, so both can never be out, and it survives a restart", str(helper))

print("\nroles:")
for pick in ("A only", "A", "B", "Auto"):
    for out in (A, B):
        got = roles(pick, NAME[out])
        check(got == (OTHER[out],) * 3, f"picker {pick}, {NAME[out]} out: every role is the other", str(got))
check(roles("A", "Neither") == (A, B, A) and roles("B", "unknown") == (B, A, B), "nothing out: as before")


class World(TwoBatteries):
    """Both batteries with one marked out: roles collapsed on to the other."""

    def __init__(self, out):
        super().__init__(OTHER[out], OTHER[out])
        self.out, self.spare = out, OTHER[out]
        self.values.update({OUT: NAME[out], "sensor.marstek_serving": self.spare,
                            "sensor.marstek_overnight_target_soc": "70", "sensor.marstek_secondary_night_target": "50",
                            "sensor.marstek_grid_w": "0", "binary_sensor.marstek_meter_healthy": "on"})
        for unit in (A, B):
            self.values[f"sensor.{unit}_inverter_state"] = "Standby"
            self.values[f"sensor.{unit}_ac_power"] = "0"

    def fire(self, automation, now, trigger="check_loop"):
        self.writes, self.live = [], None
        trigger = {"id": trigger}
        if allowed(automation, self.values, now=now, **trigger):
            run(automation, self.values, now=now, on_call=self.apply, **trigger)
        return self.writes

    def untouched(self):
        """Nothing sent to the battery that is out but what stands it down."""
        return [w for w in self.wrote_to(self.out) if w[2] not in ("0", "standby")]


for out in (A, B):
    spare = OTHER[out]
    print(f"\n{NAME[out]} out, the house:")
    w = World(out)
    w.put("sensor.marstek_grid_w", 400)
    w.fire(LOOP, at(14))
    check(w.discharging(spare), "the other covers the load", str(w.writes))
    check(not w.untouched(), "nothing drives the one that is out", str(w.untouched()))
    w = World(out)
    w.put("sensor.marstek_grid_w", -600)
    w.fire(LOOP, at(14))
    check(w.charging(spare) and not w.untouched(), "the other takes the solar", str(w.writes))
    w = World(out)
    w.set(out, mode="discharge", discharge_w=300)
    w.fire(LOOP, at(14))
    check(w.get(out, "mode") == "standby" and w.get(out, "discharge_w") == 0, "a command left on it is stopped",
          str(w.writes))
    w = World(out)
    w.put(f"switch.{out}_rs485_control_mode", "unavailable")
    w.put(f"sensor.marstek_battery_{NAME[out][-1].lower()}_discharge_claim", 300)
    w.put("sensor.marstek_grid_w", -600)
    w.fire(LOOP, at(14))
    check(not w.charging(spare), "no solar charge from one lost while still discharging", str(w.writes))

    print(f"{NAME[out]} out, overnight:")
    w = World(out)
    w.fire(NIGHT, at(0, 32))
    check(w.charging(spare) and w.get(spare, "ceiling") == 70, "the other charges to the one-battery target",
          str(w.writes))
    check(w.wrote_to(out) == [], "the one that is out is not written", str(w.wrote_to(out)))
    w.set(out, ceiling=50)
    w.fire(NIGHT, at(5, 28), "safety_cutoff")
    w.fire(NIGHT, at(5, 29), "ceiling_restore")
    check(w.get(out, "ceiling") == 50, "05:28 does not write its Charge to SoC, which would start a charge")
    check(w.get(spare, "ceiling") == 100, "and puts the other back to 100")
    w = World(out)
    w.set(out, mode="charge", charge_w=1100)
    w.fire(NIGHT, at(2, 0))
    check(w.get(out, "mode") == "standby" and w.charging(spare), "taken out mid-charge: stopped, the other starts",
          str(w.writes))

    print(f"{NAME[out]} out, free-power hour:")
    w = FreeWindow(FREE, spare, spare)
    w.values[OUT] = NAME[out]
    w.fire()
    check(w.commanded(spare) and not w.commanded(out), "the other is charged", str(w.log))


def taken_out_at(out):
    def change(world):
        world.put(OUT, NAME[out])
        world.set(out, mode="standby", charge_w=0)
    return change


print("\ntaken out part way through a free-power hour:")
w = FreeWindow(FREE, A, B)
w.at(600, taken_out_at(B))
w.fire()
check(w.when(A, "mode", "charge") is not None and w.when(A, "mode", "charge") >= 600, "the other takes over",
      str(w.log))
w = FreeWindow(FREE, A, B)
w.at(600, taken_out_at(A))
w.set(B, soc=99)
w.at(900, lambda world: world.set(B, soc=100))
w.fire()
check(not w.commanded(A), "one taken out before its turn is not started", str(w.log))

print("\nthe stand-down automation:")
STAND = load("automations/out_of_service.yaml") if (ROOT / "automations/out_of_service.yaml").exists() else {"actions": []}


def stand(values, **trigger):
    """One run of the stand-down automation, if its conditions let it start."""
    return run(STAND, values, **trigger) if allowed(STAND, values, **trigger) else []


for out in (A, B):
    values = {OUT: NAME[out], f"switch.{out}_rs485_control_mode": "on", f"select.{out}_force_mode": "standby",
              f"sensor.{out}_ac_power": "0"}
    calls = stand(values)
    written = [(c[0], c[1]) for c in device(calls)]
    check(written == [("switch.turn_on", f"switch.{out}_rs485_control_mode"),
                      ("number.set_value", f"number.{out}_set_charge_power"),
                      ("number.set_value", f"number.{out}_set_discharge_power"),
                      ("select.select_option", f"select.{out}_force_mode")], f"{NAME[out]}: zeroed and stood by",
          str(written))
    check([c[0] for c in calls if c[1] is None] == ["persistent_notification.dismiss"],
          "confirmed stopped: nothing to say, and an old notice is cleared", str(notices(calls)))
    calls = stand(dict(values, **{f"sensor.{out}_ac_power": "-800"}))
    check([n["notification_id"] for n in notices(calls)] == ["marstek_out_of_service"],
          "still drawing power: says so", str(notices(calls)))
    off = stand({OUT: NAME[out]})
    check(not device(off) and not notices(off), "switched off: left alone", str(off))
check(stand({OUT: "Neither"}) == [], "nothing out: nothing done")
changed = {OUT: "Battery A", f"switch.{A}_rs485_control_mode": "on", f"select.{A}_force_mode": "charge"}
check(stand(changed, entity_id=f"select.{A}_force_mode"), "stood by again if it leaves standby")
check(not stand(changed, entity_id=f"select.{B}_force_mode"), "the other battery's changes are ignored")

print("\nunreachable, and returned part way:")
for claim in ("charge", "discharge"):
    calls = stand({OUT: "Battery A", f"sensor.marstek_battery_a_{claim}_claim": "400"})
    check(not device(calls) and [n["notification_id"] for n in notices(calls)] == ["marstek_out_of_service"]
          and "last seen running" in notices(calls)[0]["message"], f"not answering with a {claim} claim: says so", str(calls))


class ReturnedMeanwhile:
    """The battery is returned during the nth pause of a run."""

    def __init__(self, pause):
        self.pause, self.seen = pause, 0

    def now(self):
        return at(14)

    def passes(self, states, duration, until=None):
        self.seen += 1
        if self.seen == self.pause:
            states[OUT] = ha.St("Neither")
        return bool(until) and until()


live = {OUT: "Battery A", f"switch.{A}_rs485_control_mode": "on", f"select.{A}_force_mode": "charge",
        f"sensor.{A}_ac_power": "-800"}
calls = run(STAND, live, clock=ReturnedMeanwhile(1))
check(calls == [] or not device(calls) and not [c for c in calls if c[0].endswith("create")],
      "returned before the stand-down starts: nothing is written", str(calls))
calls = run(STAND, live, clock=ReturnedMeanwhile(5))
check(device(calls) and not [c for c in calls if c[0].endswith("create")],
      "returned while it waits: no notice", str(calls))

print("\nthe two scripts:")


def script(name, values, **fields):
    path = ROOT / "scripts" / f"{name}.yaml"
    if not path.exists():
        return None
    spec = load(f"scripts/{name}.yaml")
    return run(spec, values, fields=fields)


for out in (A, B):
    base = {OUT: "Neither", CALIBRATING: "off"}
    for fields, marker, why in (({}, "off", "Maintenance mode"), ({"failover": True}, "on", "Failover")):
        got = script("battery_take_out", base, unit=out, **fields)
        check(got == [(f"input_boolean.turn_{marker}", AUTO, {}), ("input_select.select_option", OUT, {"option": NAME[out]})],
              f"{NAME[out]} can be taken out by {why}, marked {marker}", str(got))
got = script("battery_take_out", {OUT: "Battery B", CALIBRATING: "off"}, unit=A)
check(got is not None and not device(got), "not while the other is already out", str(got))
got = script("battery_take_out", {OUT: "Neither", CALIBRATING: "on"}, unit=A)
check(got is not None and not device(got) and len(notices(got)) == 1, "not A during a calibration charge", str(got))
ready = {OUT: "Battery A", f"switch.{A}_rs485_control_mode": "on", f"select.{A}_force_mode": "standby"}
got = script("battery_return", ready)
check(got is not None and [c[0] for c in got[:2]] == ["script.marstek_battery_startup", "input_select.select_option"]
      and got[0][2] == {"unit": A} and got[1][2] == {"option": "Neither"},
      "return: set up again first, then back in service", str(got))
check(("input_boolean.turn_off", AUTO, {}) in (got or []), "return clears the Failover mark", str(got))
got = script("battery_return", {OUT: "Battery A"})
check(got is not None and not device(got) and len(notices(got)) == 1, "not while it is still switched off", str(got))

print("\nFailover returns by itself, Maintenance mode does not:")
check(AUTO.split(".")[1] in PACKAGE["input_boolean"] and "initial" not in PACKAGE["input_boolean"][AUTO.split(".")[1]],
      "the mark exists and survives a restart")
path = ROOT / "automations/failover_return.yaml"
BACK = load("automations/failover_return.yaml") if path.exists() else {"triggers": [], "actions": []}
check([str(t.get("at")) for t in BACK["triggers"]] == ["00:30:00"],
      "at 00:30: after the loop stops, before the 00:31:10 cold check and the 00:32 charge", str(BACK["triggers"]))
for label, values, want in (("after Failover", {OUT: "Battery A", AUTO: "on"}, True),
                            ("in Maintenance mode", {OUT: "Battery A", AUTO: "off"}, False),
                            ("with nothing out", {OUT: "Neither", AUTO: "on"}, False)):
    calls = run(BACK, values) if path.exists() and allowed(BACK, values) else []
    check(bool([c for c in calls if c[0] == "script.marstek_battery_return"]) is want,
          f"{label}: {'returned' if want else 'left alone'}", str(calls))

print("\nother writers:")
STARTUP = load("scripts/battery_startup.yaml")
calls = run(STARTUP, {CALIBRATING: "on", OUT: "Battery A", f"number.{A}_charge_to_soc": "100"}, now=at(14), fields={"unit": A})
check(not [c for c in calls if c[2].get("option") == "charge"], "a restart does not resume A's calibration while out")
calibration = load("scripts/calibration_charge_start.yaml")
calls = run(calibration, {CALIBRATING: "on", OUT: "Battery A"})
check(not [c for c in calls if c[1] and A in c[1]], "calibration cannot be started on A while out", str(calls))
alert = load("automations/battery_unavailable.yaml")
values = {OUT: "Battery A", "sensor.marstek_primary": B, "sensor.marstek_secondary": B, "sensor.marstek_serving": B,
          "binary_sensor.marstek_battery_a_usable": "off", "binary_sensor.marstek_battery_b_usable": "on"}
check(allowed(alert, values) and [c[0] for c in run(alert, values)] == ["persistent_notification.dismiss"],
      "no 'unavailable' notice for the one that is out, and an old one is cleared", str(run(alert, values)))
calls = run(alert, dict(values, **{"binary_sensor.marstek_battery_b_usable": "off"}))
check(any("Neither battery can be used" in n.get("message", "") for n in notices(calls)),
      "the remaining one failing is still reported", str(notices(calls)))

print("\na battery in maintenance that reboots:")
for name, unit in (("modbus_recovery", A), ("modbus_recovery_b", B)):
    back = {f"{d}.{unit}_{n}": "1" for d, n in (("switch", "rs485_control_mode"), ("select", "force_mode"),
            ("number", "max_charge_power"), ("number", "max_discharge_power"), ("number", "set_charge_power"),
            ("number", "set_discharge_power"), ("number", "charge_to_soc"))}
    watchdog = load(f"automations/{name}.yaml")
    for out, expected in ((NAME[unit], False), (NAME[OTHER[unit]], True), ("Neither", True)):
        actions = [c[0] for c in run(watchdog, {OUT: out, **back})]
        check("homeassistant.reload_config_entry" in actions, f"{NAME[unit]}, {out} out: still reconnected", str(actions))
        check(("script.turn_on" in actions) == expected,
              f"{NAME[unit]}, {out} out: {'set up again' if expected else 'left alone'}", str(actions))

print("\nno 'charging limited' notice for a battery in maintenance:")
limiter = load("automations/charge_limit.yaml")
for unit, entity in ((A, "sensor.marstek_charge_limit"), (B, f"sensor.{B}_charge_limit")):
    for out, expected in ((NAME[unit], False), (NAME[OTHER[unit]], True), ("Neither", True)):
        calls = run(limiter, {OUT: out, entity: "400"}, id="limit_held", entity_id=entity)
        check(bool(notices(calls)) == expected,
              f"{NAME[unit]}, {out} out: {'notified' if expected else 'quiet'}", str(calls))

print("\n" + ("FAILED (%d): %s" % (len(failures), failures) if failures else "ALL PASSED"))
sys.exit(1 if failures else 0)
