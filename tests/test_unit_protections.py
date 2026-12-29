"""Thermal, low-charge and charge-limit automations act on the battery that needs it.

Battery A keeps the marstek_venus_modbus entity IDs, Battery B uses
garage_marstek_battery_b.  A fault on one must send nothing to the other.
"""
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha

ROOT = pathlib.Path(__file__).resolve().parent.parent
UNITS = {'A': 'marstek_venus_modbus', 'B': 'garage_marstek_battery_b'}
LIMIT = {'A': 'sensor.marstek_charge_limit', 'B': 'sensor.garage_marstek_battery_b_charge_limit'}
fails = []


def check(ok, name, detail=''):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f'   -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


def load(name):
    return yaml.safe_load((ROOT / 'automations' / f'{name}.yaml').read_text(encoding='utf-8'))


# --- just enough of Home Assistant's action runner for these automations -----
def render(value, ctx):
    if isinstance(value, str) and ('{{' in value or '{%' in value):
        return ha.native(ha.ENV.from_string(value).render(**ctx))
    return value


def holds(cond, ctx):
    kind = cond['condition']
    if kind == 'trigger':
        ids = cond['id'] if isinstance(cond['id'], list) else [cond['id']]
        return ctx['trigger'].get('id') in ids
    if kind == 'template':
        return render(cond['value_template'], ctx) is True
    if kind == 'numeric_state':
        states = ctx['states']
        read = lambda v: states(v) if isinstance(v, str) else v
        value = read(cond['entity_id'])
        bounds = [(read(cond[k]), k) for k in ('above', 'below') if k in cond]
        if not ha.is_number(value) or not all(ha.is_number(b) for b, _ in bounds):
            return False
        return all(float(value) > float(b) if k == 'above' else float(value) < float(b)
                   for b, k in bounds)
    raise NotImplementedError(kind)


class Refused(Exception):
    """A device write that Home Assistant rejects, which ends the run."""


def execute(steps, ctx, calls, refuse=()):
    for step in steps:
        if 'variables' in step:
            for key, value in step['variables'].items():
                ctx[key] = render(value, ctx)
        elif 'if' in step:
            if all(holds(c, ctx) for c in step['if']):
                execute(step['then'], ctx, calls, refuse)
        elif 'choose' in step:
            for branch in step['choose']:
                if all(holds(c, ctx) for c in branch['conditions']):
                    execute(branch['sequence'], ctx, calls, refuse)
                    break
        else:
            target = render(step.get('target', {}).get('entity_id'), ctx)
            data = {k: render(v, ctx) for k, v in step.get('data', {}).items()}
            calls.append((step['action'], target, data))
            if target in refuse and not step.get('continue_on_error'):
                raise Refused(target)


def run(automation, states, refuse=(), **trigger):
    ctx = ha.make_ctx(ha.build_state(states))
    ctx['trigger'] = trigger
    calls = []
    try:
        execute(automation['actions'], ctx, calls, refuse)
    except Refused:
        pass
    return calls


def device(calls):
    return [c for c in calls if c[1] is not None]


def notices(calls):
    return [c[2] for c in calls if c[1] is None]


def watched(automation, trigger_id):
    for t in automation['triggers']:
        if t.get('id') == trigger_id:
            ids = t['entity_id']
            return (ids if isinstance(ids, list) else [ids]), t
    return [], {}


# --- thermal watchdog --------------------------------------------------------
thermal = load('thermal_watchdog')
for unit, prefix in UNITS.items():
    print(f'\nthermal watchdog, Battery {unit}:')
    for trigger_id, suffix, above in (('cell_hot', 'max_cell_temperature', 48),
                                      ('inverter_hot', 'internal_temperature', 65)):
        entity = f'sensor.{prefix}_{suffix}'
        ids, spec = watched(thermal, trigger_id)
        check(entity in ids and spec.get('above') == above, f'{trigger_id} watches {entity} above {above}')
        calls = run(thermal, {}, id=trigger_id, entity_id=entity)
        check(device(calls) == [
            ('number.set_value', f'number.{prefix}_set_charge_power', {'value': 0}),
            ('number.set_value', f'number.{prefix}_set_discharge_power', {'value': 0}),
            ('select.select_option', f'select.{prefix}_force_mode', {'option': 'standby'}),
            ('switch.turn_off', f'switch.{prefix}_rs485_control_mode', {}),
        ], f'{trigger_id} stops Battery {unit} only', str([c[1] for c in device(calls)]))
        check(any(f'Battery {unit}' in n.get('title', '') for n in notices(calls)),
              f'{trigger_id} warning names Battery {unit}')
print()
check(run(thermal, {}, platform=None) == [], 'thermal watchdog run by hand does nothing')

# --- low charge warning: the units stop themselves at 12.00%, so only tell -----
low = load('low_charge_warning')
for unit, prefix in UNITS.items():
    print(f'\nlow charge warning, Battery {unit}:')
    entity = f'sensor.{prefix}_battery_soc'
    spec = low['triggers'][0]
    ids = spec['entity_id'] if isinstance(spec['entity_id'], list) else [spec['entity_id']]
    check(entity in ids and spec['below'] == 10, f'watches {entity} below 10')
    calls = run(low, {entity: '9.8'}, entity_id=entity)
    check([c[0] for c in calls] == ['persistent_notification.create'],
          'only notifies, writes nothing to either battery', str([c[0] for c in calls]))
    note = notices(calls)[0] if notices(calls) else {}
    check(note.get('notification_id') == f'marstek_low_charge_{unit.lower()}', 'has its own notification id',
          str(note.get('notification_id')))
    check(f'Battery {unit}' in note.get('title', ''), f'names Battery {unit}', note.get('title', ''))
    check('9.8 %' in note.get('message', '') and '12.00%' in note.get('message', ''),
          'gives the level and the floor', note.get('message', ''))

# --- charge limit ------------------------------------------------------------
limit = load('charge_limit')
for unit, prefix in UNITS.items():
    print(f'\ncharge limit, Battery {unit}:')
    power = f'number.{prefix}_set_charge_power'
    for trigger_id, entity in (('limit_changed', LIMIT[unit]), ('power_set', power),
                               ('limit_held', LIMIT[unit])):
        check(entity in watched(limit, trigger_id)[0], f'{trigger_id} watches {entity}')

    # Both units charge flat out and both are limited: only this one is touched.
    states = {f'number.{p}_set_charge_power': '1100' for p in UNITS.values()}
    states.update({LIMIT['A']: '400', LIMIT['B']: '400'})
    calls = run(limit, states, id='power_set', entity_id=power)
    check(calls == [('number.set_value', power, {'value': 400})],
          f'1100 W over a 400 W limit is cut on Battery {unit} only', str(calls))
    calls = run(limit, states, id='limit_changed', entity_id=LIMIT[unit])
    check(calls == [('number.set_value', power, {'value': 400})], 'and when the limit changes', str(calls))
    calls = run(limit, states, id='limit_held', entity_id=LIMIT[unit])
    check(device(calls) == [('number.set_value', power, {'value': 400})],
          'and when the limit has been held', str(device(calls)))

    for name, change in (('within the limit', {power: '400'}),
                         ('limit unreadable', {LIMIT[unit]: 'unavailable'}),
                         ('setpoint unreadable', {power: 'unavailable'})):
        calls = run(limit, dict(states, **change), id='power_set', entity_id=power)
        check(calls == [], f'{name}: nothing sent', str(calls))

    held = dict(states, **{power: '0', f'sensor.{prefix}_min_cell_temperature': '3',
                           f'sensor.{prefix}_max_cell_temperature': '4',
                           f'sensor.{prefix}_internal_temperature': '12'})
    calls = run(limit, held, id='limit_held', entity_id=LIMIT[unit])
    note = notices(calls)[0] if notices(calls) else {}
    want_id = 'marstek_charge_limit' if unit == 'A' else 'garage_marstek_battery_b_charge_limit'
    check(note.get('notification_id') == want_id, f'notification has its own id {want_id}')
    check(f'Battery {unit}' in note.get('title', ''), f'notification names Battery {unit}')
    check('400 W' in note.get('message', '') and 'Cells 3 to 4' in note.get('message', '')
          and 'internal 12' in note.get('message', ''), 'notification gives its limit and temperatures',
          note.get('message', ''))
    calls = run(limit, dict(held, **{LIMIT[unit]: '1100'}), id='limit_held', entity_id=LIMIT[unit])
    check(calls == [], 'no notification when not limited', str(calls))

print('\na refused write does not cancel the rest of a stop:')
for unit, prefix in UNITS.items():
    trigger = {'id': 'cell_hot', 'entity_id': f'sensor.{prefix}_max_cell_temperature'}
    normal = run(thermal, {}, **trigger)
    for _, target, _ in device(normal):
        got = run(thermal, {}, refuse=(target,), **trigger)
        check(got == normal, f'thermal watchdog, Battery {unit}: {target} refused',
              f'{len(got)} of {len(normal)} actions ran')

print('\nboth batteries can trip at once:')
for name, automation in (('thermal watchdog', thermal), ('low charge warning', low), ('charge limit', limit)):
    check(automation['mode'] == 'parallel', f'{name} runs in parallel', automation['mode'])

# --- the charge limit sensors ------------------------------------------------
print('\nBattery B charge limit sensor matches Battery A:')
package = yaml.safe_load((ROOT / 'packages/marstek_control.yaml').read_text(encoding='utf-8'))
sensors = {s.get('default_entity_id'): s for block in package['template'] for s in block.get('sensor', [])}
check(LIMIT['B'] in sensors, f"{LIMIT['B']} is defined")
if LIMIT['B'] in sensors:
    def evaluate(unit, lo, hi, inverter):
        prefix = UNITS[unit]
        states = {f'sensor.{prefix}_min_cell_temperature': lo,
                  f'sensor.{prefix}_max_cell_temperature': hi,
                  f'sensor.{prefix}_internal_temperature': inverter}
        return render(sensors[LIMIT[unit]]['state'], ha.make_ctx(ha.build_state(states)))

    grid = [(lo, hi, inv) for lo in ('-1', '0', '4.9', '5', 'unavailable')
            for hi in ('10', '48', '49') for inv in ('30', '65', '66', 'unknown')]
    differ = [g for g in grid if evaluate('A', *g) != evaluate('B', *g)]
    check(not differ, f'same limit for the same temperatures ({len(grid)} cases)', str(differ[:3]))
    check(evaluate('B', '10', '12', '30') == 1100, 'warm B allows 1100 W, read from B sensors')

print()
if fails:
    print(f'FAILED ({len(fails)})')
    sys.exit(1)
print('ALL CHECKS PASSED')
