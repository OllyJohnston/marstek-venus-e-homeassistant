"""Every entity referenced is either created by this repo or listed in prerequisites.txt."""
import pathlib
import re
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOMAINS = "sensor|binary_sensor|number|select|switch|input_boolean|input_number|input_datetime|input_select|input_text|script|calendar|automation"
SERVICES = {"turn_on", "turn_off", "set_value", "select_option", "trigger", "get_events", "reload_config_entry"}


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


# <domain>.{{ unit }}_<name>, or ' ~ unit ~ ' in a template, stands for one entity on each battery.
UNITS = ("marstek_venus_modbus", "garage_marstek_battery_b")
TEMPLATED = re.compile(rf"\b({DOMAINS})\.(?:\{{\{{ [\w.]+ \}}\}}|' ~ [\w.]+ ~ '|\$\{{u\}})_([a-z0-9_]+)")

created, used = set(), set()
for path in ROOT.glob("*/*.yaml"):
    text = path.read_text(encoding="utf-8")
    used |= {m.group(0) for m in re.finditer(rf"\b(?:{DOMAINS})\.[a-z0-9_]*[a-z0-9]\b", text)
             if m.group(0).split(".")[1] not in SERVICES}
    used |= {f"{domain}.{unit}_{name}" for domain, name in TEMPLATED.findall(text) for unit in UNITS}
    doc = yaml.load(text, Loader=Loader)
    if path.parent.name == "automations":
        created.add("automation." + slug(doc["alias"]))
    elif path.parent.name == "scripts":
        script_id = re.search(r"Script id: (\w+)", text)
        created.add("script." + (script_id.group(1) if script_id else slug(doc["alias"])))
    else:
        for domain in ("input_boolean", "input_number", "input_datetime", "input_select", "input_text"):
            created |= {f"{domain}.{key}" for key in doc.get(domain, {})}
        for block in doc.get("template", []):
            for domain in ("sensor", "binary_sensor"):
                for entity in block.get(domain, []):
                    created.add(entity.get("default_entity_id", f"{domain}.{slug(entity['name'])}"))
        for block in doc.get("rest", []):
            created |= {f"sensor.{slug(e['name'])}" for e in block["sensor"]}

listed = {line.strip() for line in (ROOT / "prerequisites.txt").read_text(encoding="utf-8").splitlines()
          if line.strip() and not line.startswith("#")}
missing = sorted(used - created - listed)
unused = sorted(listed - used)
print("MISSING:", missing)
print("LISTED BUT UNUSED:", unused)
sys.exit(1 if missing or unused else 0)
