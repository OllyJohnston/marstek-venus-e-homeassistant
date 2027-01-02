"""The shared two-battery dashboard stands on this repo alone, and its combined sensors add up."""
import pathlib
import sys

import jinja2
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
failures = []


def check(name, ok):
    if not ok:
        failures.append(name)
        print("FAIL", name)


def load(*parts):
    path = ROOT.joinpath(*parts)
    if not path.exists():
        sys.exit(f"FAIL {path.relative_to(ROOT).as_posix()} is missing")
    text = path.read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


text, board = load("dashboards", "two_batteries.yaml")
_, package = load("packages", "marstek_dashboard.yaml")

for house_only in ("battery_outlook", "predicted_finish", "grid_import_daily", "grid_import_power_smooth",
                   "marstek_max_discharge", "PC time"):
    check(f"no {house_only}", house_only not in text)
check("grid line shows export too", "sensor.marstek_grid_w" in text and "sensor.grid_import_power" not in text)
for wanted in ("name: Failover", "name: Maintenance mode", "Return to service", "sensor.marstek_total_battery_soc",
               "sensor.marstek_battery_a_usable_soc", "sensor.marstek_battery_b_usable_soc"):
    check(f"has {wanted}", wanted in text)



def take_outs(node, button=None):
    """(button name, data, confirmation) of every take-out button."""
    if isinstance(node, dict):
        action = node.get("tap_action", {})
        if action.get("perform_action") == "script.marstek_battery_take_out":
            yield node["name"], action["data"], action["confirmation"]["text"]
        for value in node.values():
            yield from take_outs(value)
    elif isinstance(node, list):
        for value in node:
            yield from take_outs(value)


buttons = list(take_outs(board))
check("four take-out buttons", len(buttons) == 4)
for name, data, asked in buttons:
    failover = name == "Failover"
    check(f"{name} {data['unit']} marked for auto return only if Failover", data.get("failover", False) is failover)
    check(f"{name} {data['unit']} says when it comes back", ("00:30" in asked) is failover)

sensors = {e["name"]: e for block in package["template"] for e in block["sensor"]}
readings = {
    "sensor.marstek_venus_modbus_battery_soc": "100", "sensor.garage_marstek_battery_b_battery_soc": "56",
    "sensor.marstek_venus_modbus_battery_total_energy": "5.12",
    "sensor.garage_marstek_battery_b_battery_total_energy": "5.12",
    "sensor.marstek_venus_modbus_ac_power": "300", "sensor.garage_marstek_battery_b_ac_power": "-100",
    "input_select.marstek_out_of_service": "Neither",
}


def render(name, **changed):
    states = {**readings, **changed}
    env = jinja2.Environment()
    env.globals.update(states=lambda e: states.get(e, "unknown"),
                       is_state=lambda e, v: states.get(e) == v,
                       has_value=lambda e: states.get(e) not in (None, "unknown", "unavailable"))
    return float(env.from_string(sensors[name]["state"]).render())


OUT_B = {"input_select.marstek_out_of_service": "Battery B"}
check("usable SoC leaves out the 12.00%", render("Marstek Battery A Usable SoC") == 88)
check("overall SoC is a share of what both can use", render("Marstek Total Battery SoC") == 75)
check("stored energy counts usable charge", render("Marstek Total Stored Energy") == 6.76)
check("power adds both", render("Marstek Total AC Power") == 200)
check("a battery out of service is not counted", render("Marstek Total AC Power", **OUT_B) == 300)

print(len(failures), "failure(s)")
sys.exit(1 if failures else 0)
