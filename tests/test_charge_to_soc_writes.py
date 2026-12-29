"""Writing Charge to SoC starts a charge, even when the value does not change.

So every write must be followed by a Force Mode command, and a write that is not
starting a charge must be skipped unless the value really needs changing.
Pass automation files as arguments to check copies other than automations/.
"""
import pathlib
import sys
import yaml

REGISTER = 'number.marstek_venus_modbus_charge_to_soc'
MODE = 'select.marstek_venus_modbus_force_mode'
RESTORE_GUARD = {'condition': 'numeric_state', 'entity_id': REGISTER, 'below': 100}


def targets(step, entity):
    return isinstance(step, dict) and step.get('target', {}).get('entity_id') == entity


def sequences(node, guarded=False):
    """Yield (steps, guarded) for every list of action steps in an automation."""
    if isinstance(node, list):
        if any(isinstance(s, dict) and ('action' in s or 'if' in s) for s in node):
            yield node, guarded
        for item in node:
            yield from sequences(item, guarded)
    elif isinstance(node, dict):
        for key, value in node.items():
            inner = guarded or (key == 'then' and node.get('if') == [RESTORE_GUARD])
            yield from sequences(value, inner)


def problems(path):
    doc = yaml.safe_load(path.read_text(encoding='utf-8'))
    found = []
    for steps, guarded in sequences(doc.get('actions', [])):
        for i, step in enumerate(steps):
            if not targets(step, REGISTER):
                continue
            modes = [s['data']['option'] for s in steps[i + 1:] if targets(s, MODE)]
            where = f"write of {step['data']['value']!r}"
            if not modes:
                found.append(f'{where} has no Force Mode command after it')
            elif modes[0] != 'charge' and not guarded:
                found.append(f'{where} can happen when the battery should be idle')
    return found


root = pathlib.Path(__file__).resolve().parent.parent / 'automations'
paths = [pathlib.Path(a) for a in sys.argv[1:]] or sorted(root.glob('*.yaml'))
failed = 0
for path in paths:
    for problem in problems(path):
        failed += 1
        print(f'  FAIL  {path.name}: {problem}')
if failed:
    print(f'FAILED ({failed})')
    sys.exit(1)
print(f'ALL CHECKS PASSED ({len(paths)} files)')
