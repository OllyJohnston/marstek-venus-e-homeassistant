"""A battery too cold to charge fully misses its turn as primary.

`automations/cold_turn.yaml` decides at 00:31 and records it in
`input_text.marstek_primary_today`, which `sensor.marstek_primary` follows in Auto.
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
NAME = {A: "Battery A", B: "Battery B"}
PICKER = "input_select.marstek_primary_override"
OUT = "input_select.marstek_out_of_service"
HELD = "input_text.marstek_primary_today"
LIMIT = {A: "sensor.marstek_charge_limit", B: "sensor.garage_marstek_battery_b_charge_limit"}
package = yaml.safe_load((ROOT / "packages/marstek_control.yaml").read_text(encoding="utf-8"))
sensors = {e["name"]: e for block in package["template"] for e in block.get("sensor", [])}
cold_turn = yaml.safe_load((ROOT / "automations/cold_turn.yaml").read_text(encoding="utf-8"))
fails = []


def check(ok, name, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   -- {detail}" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def at(day, hour=0, minute=31):
    return dt.datetime(2027, 1, day, hour, minute, tzinfo=ha.LDN)


A_DAY, B_DAY = at(1), at(2)


def unit(soc, temp, limit=None, most="1100"):
    """One battery's readings; the charge limit is what its sensor would show."""
    if limit is None:
        limit = "0" if float(temp) < 0 else "400" if float(temp) < 5 else "1100"
    return {"soc": soc, "temp": temp, "limit": limit, "most": most}


def readings(a, b, pick="Auto", out="Neither"):
    states = {PICKER: pick, OUT: out}
    for name, r in ((A, a), (B, b)):
        states[f"sensor.{name}_battery_soc"] = r["soc"]
        states[f"sensor.{name}_min_cell_temperature"] = r["temp"]
        states[LIMIT[name]] = r["limit"]
        states[f"number.{name}_max_charge_power"] = r["most"]
    return states


def decide(a, b, now=B_DAY, **kw):
    """The unit recorded as primary, whether it was a cold swap, and the notification calls."""
    states = readings(a, b, **kw)
    if not allowed(cold_turn, states, now=now):
        return None, False, []
    calls = run(cold_turn, states, now=now)
    written = [c[2]["value"] for c in calls if c[1] == HELD]
    assert len(written) == 1, calls
    day, chosen, *why = written[0].split(":")
    assert day == str((now - dt.timedelta(minutes=31)).date().toordinal()), written
    return chosen, why == ["cold"], [c for c in calls if c[0].startswith("persistent_notification")]


def chosen(a, b, **kw):
    return decide(a, b, **kw)[0]


warm, empty = unit("30", "9"), unit("12", "8")

print("which battery is primary (B's day unless said):")
check(chosen(empty, warm) == B, "both warm: the schedule")
pick, cold, notes = decide(empty, unit("30", "3"))
check((pick, cold) == (A, True), "B too cold to fill: A stays primary", str((pick, cold)))
check(len(notes) == 1 and notes[0][0] == "persistent_notification.create"
      and "Battery B is too cold" in notes[0][2]["message"]
      and "Battery A stays primary" in notes[0][2]["message"]
      and "58%" in notes[0][2]["message"], "it says so, with what B would have reached", str(notes))
pick, cold, notes = decide(empty, warm)
check([n[0] for n in notes] == ["persistent_notification.dismiss"] and not cold,
      "an earlier notice is cleared on a normal day", str(notes))
check(chosen(unit("30", "3"), empty, now=A_DAY) == B, "A too cold on A's day: B")
check(chosen(empty, unit("90", "3")) == B, "cold but full enough to reach 100% at 400 W: B")
check(chosen(empty, unit("30", "4.9")) == B, "only just cold: warms in time to fill")
check(chosen(empty, unit("12", "4.9")) == A, "only just cold but nearly empty: no time to fill, A")
check(chosen(empty, unit("30", "5.2", limit="400")) == B, "inside the 5.5 margin: warms in time")
check(chosen(empty, unit("55", "4")) == A, "warms at the measured 0.4 degrees an hour, not faster")
check(chosen(empty, unit("30", "-1")) == A, "below freezing: cannot charge, A")
check(chosen(empty, unit("100", "-1")) == B, "below freezing but already full: B")
check(chosen(unit("12", "2"), unit("50", "3")) == B, "both cold: the one that ends higher, B")
check(chosen(unit("60", "2"), unit("20", "3")) == A, "both cold: the one that ends higher, A")
check(chosen(unit("30", "3"), unit("30", "3")) == B, "no better either way: the schedule")
check(chosen(empty, unit("30", "9", most="400")) == A, "a low Max Charge Power counts as a limit")
for label, b in (("temperature", unit("30", "3") | {"temp": "unavailable"}),
                 ("charge", unit("30", "3") | {"soc": "unknown"}),
                 ("charge limit", unit("30", "3") | {"limit": "unavailable"})):
    check(chosen(empty, b) == B, f"B {label} unreadable: the schedule")
check(chosen(unit("12", "8") | {"soc": "unavailable"}, unit("30", "3")) == B,
      "the other unreadable: the schedule")

print("when it does not decide:")
for pick in ("A only", "A", "B"):
    check(chosen(empty, unit("30", "3"), pick=pick) is None, f"picker on {pick}")
for out in ("Battery A", "Battery B"):
    check(chosen(empty, unit("30", "3"), out=out) is None, f"{out} out of service")
times = [str(t.get("at")) for t in cold_turn["triggers"]]
check(times == ["00:31:10"], "it decides as the day changes, before the 00:32 charge", str(times))


def primary(held, pick="Auto", out="Neither", now=at(2, 14)):
    states = {PICKER: pick, OUT: out, HELD: held}
    return render(sensors["Marstek Primary"]["state"], ha.make_ctx(ha.build_state(states), now))


board = yaml.safe_load((ROOT / "dashboards/two_batteries.yaml").read_text(encoding="utf-8"))


def header(node):
    """The markdown that names today's primary."""
    if isinstance(node, dict):
        if "Primary today" in str(node.get("content", "")):
            return node["content"]
        node = list(node.values())
    if isinstance(node, list):
        return next((found for found in map(header, node) if found), None)


def line(held, pick="Auto", primary_now=A, out="Neither"):
    states = {PICKER: pick, OUT: out, HELD: held, "sensor.marstek_primary": primary_now,
              "sensor.marstek_serving": primary_now}
    return str(render(header(board), ha.make_ctx(ha.build_state(states), at(2, 14))))


today = B_DAY.date().toordinal()
print("the dashboard line:")
said = line(f"{today}:{A}:cold")
check("B is too cold: A stays primary" in said, "says why A is primary on B's day", said)
check("too cold" not in line(f"{today}:{B}", primary_now=B), "nothing on a normal day")
check("too cold" not in line(f"{today}:{A}:cold", pick="A"), "nothing after a manual pick")
check("too cold" not in line(f"{today}:{A}:cold", primary_now=B, out="Battery A"),
      "nothing once the battery that stayed primary is taken out")
check("too cold" not in line(f"{today - 2}:{A}:cold", primary_now=B), "nothing from a stale record")

print("what the primary sensor does with it:")
check(primary(f"{today}:{A}:cold") == A, "held today: A on B's day")
check(primary(f"{today}:{A}:cold", now=at(3, 0, 30)) == A, "still at 00:30")
check(primary(f"{today}:{A}:cold", now=at(4, 14)) == B, "a stale record is ignored")
check(primary(f"{today}:{A}:cold", pick="B") == B, "a manual pick wins")
check(primary(f"{today}:{A}:cold", out="Battery A") == B, "maintenance wins")
for junk in ("unknown", "", f"{today}", f"{today}:nonsense"):
    check(primary(junk) == B, f"unreadable record {junk!r}: the schedule")
helper = package.get("input_text", {}).get("marstek_primary_today", {})
check(bool(helper) and "initial" not in helper, "the helper exists and survives a restart", str(helper))

print("\n" + ("ALL PASSED" if not fails else f"FAILED: {fails}"))
sys.exit(1 if fails else 0)
