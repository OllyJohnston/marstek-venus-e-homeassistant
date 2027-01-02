"""Writing Charge to SoC starts a charge, even when the value does not change.

So every write must be followed by a Force Mode command, and a write that is not
starting a charge must be skipped unless the value really needs changing.
Pass files as arguments to check copies other than automations/ and scripts/.
"""
import pathlib
import sys
import yaml

REGISTER = '_charge_to_soc'
# "Only if it is below 100": for Battery A by name, or for whichever unit is in hand.
RESTORE_GUARDS = [
    [{'condition': 'numeric_state', 'entity_id': 'number.marstek_venus_modbus_charge_to_soc', 'below': 100}],
] + [[{'condition': 'template',
       'value_template': "{{ states('number.' ~ " + unit + " ~ '_charge_to_soc') | float(100) < 100 }}"}]
     for unit in ('repeat.item', 'unit')]


def target(step):
    return str(step.get('target', {}).get('entity_id')) if isinstance(step, dict) else ''


def sequences(node, guarded=False):
    """Yield (steps, guarded) for every list of action steps in an automation."""
    if isinstance(node, list):
        if any(isinstance(s, dict) and ('action' in s or 'if' in s) for s in node):
            yield node, guarded
        for item in node:
            yield from sequences(item, guarded)
    elif isinstance(node, dict):
        for key, value in node.items():
            inner = guarded or (key == 'then' and node.get('if') in RESTORE_GUARDS)
            yield from sequences(value, inner)


def problems(path):
    doc = yaml.safe_load(path.read_text(encoding='utf-8'))
    found = []
    for steps, guarded in sequences(doc.get('actions', doc.get('sequence', []))):
        for i, step in enumerate(steps):
            if not target(step).endswith(REGISTER):
                continue
            # the Force Mode of the same battery
            mode = target(step).replace('number.', 'select.', 1).replace(REGISTER, '_force_mode')
            modes = [s['data']['option'] for s in steps[i + 1:] if target(s) == mode]
            # a zero charge setpoint after it, in the same steps, stops the charge just started
            power = target(step).replace(REGISTER, '_set_charge_power')
            zeroed = any(target(s) == power and str(s['data']['value']) == '0' for s in steps[i + 1:])
            where = f"write of {step['data']['value']!r}"
            if not modes:
                found.append(f'{where} has no Force Mode command after it')
            elif modes[0] != 'charge' and not guarded and not zeroed:
                found.append(f'{where} can happen when the battery should be idle')
    return found


root = pathlib.Path(__file__).resolve().parent.parent
paths = [pathlib.Path(a) for a in sys.argv[1:]] or sorted(root.glob('automations/*.yaml')) + sorted(root.glob('scripts/*.yaml'))
failed = 0
for path in paths:
    for problem in problems(path):
        failed += 1
        print(f'  FAIL  {path.name}: {problem}')
if failed:
    print(f'FAILED ({failed})')
    sys.exit(1)
print(f'ALL CHECKS PASSED ({len(paths)} files)')
