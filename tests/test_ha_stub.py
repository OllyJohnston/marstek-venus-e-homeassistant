"""The template stub behaves like Home Assistant when a sensor has no value.

Expected values were rendered in Home Assistant's template engine.  Failover
depends on unreadable sensors, so a stub that reads them as 0 proves nothing.
"""
import datetime as dt
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha

LOOP = pathlib.Path(__file__).resolve().parent.parent / 'automations/demand_following.yaml'
SUMMER_NIGHT = dt.datetime(2026, 7, 1, 23, 31, tzinfo=dt.timezone.utc)  # 00:31 on 2 July, London
fails = []


def check(ok, name, detail=''):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f'   -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


def render(template, states=None):
    ctx, errors = ha.render_vars({'out': template}, ha.build_state(states or {}), SUMMER_NIGHT)
    return ctx['out'], errors


def expect(template, want, states=None):
    got, _ = render(template, states)
    check(got == want and type(got) is type(want), template, f'{got!r}, want {want!r}')


print('unreadable sensors take the default:')
for label, states in (('missing', {}), ('unknown', {'sensor.x': 'unknown'}),
                      ('unavailable', {'sensor.x': 'unavailable'})):
    print(f' {label}')
    expect("{{ states('sensor.x') | float(400) }}", 400, states)
    expect("{{ states('sensor.x') | int(400) }}", 400, states)
    expect("{{ float(states('sensor.x'), 7) }}", 7, states)
    expect("{{ int(states('sensor.x'), 7) }}", 7, states)
    expect("{{ is_number(states('sensor.x')) }}", False, states)

print('\nno default is an error, not 0:')
for template in ("{{ states('sensor.x') | float }}", "{{ states('sensor.x') | int }}",
                 "{{ float(states('sensor.x')) }}", "{{ int(states('sensor.x')) }}"):
    got, errors = render(template)
    check(bool(errors), template, f'{got!r}')

print('\nreadable values:')
expect("{{ states('sensor.x') | float(0) }}", 12.4, {'sensor.x': '12.40'})
expect("{{ '12.7' | int(0) }}", 12)
expect("{{ is_number(states('sensor.x')) }}", True, {'sensor.x': '12.00'})
expect("{{ is_number('nan') }}", False)

print('\nstates() is a string, states[] is the state object:')
expect("{{ states('sensor.x') is string }}", True, {'sensor.x': '5'})
expect("{{ states('input_text.x').split(':')[1] }}", 'A', {'input_text.x': '739000:A'})
expect("{{ is_state('sensor.x', 'Sunday') }}", True, {'sensor.x': 'Sunday'})
expect("{{ states['sensor.x'].last_changed.year > 2000 }}", True, {'sensor.x': '5'})

expect("{{ states['sensor.nope'] is none }}", True)
expect("{{ states['sensor.x'] is none }}", False, {'sensor.x': 'unavailable'})
expect("{{ states('sensor.nope') }}", 'unknown')

print('\nhas_value is false without a reading:')
expect("{{ has_value('sensor.x') }}", True, {'sensor.x': 'off'})
for states in ({}, {'sensor.x': 'unknown'}, {'sensor.x': 'unavailable'}):
    expect("{{ has_value('sensor.x') }}", False, states)

print('\nclock is London local:')
expect('{{ now().day }}', 2)
expect("{{ today_at('04:15').strftime('%d %H:%M %z') }}", '02 04:15 +0100')

print('\ndemand loop with the charge limit sensor missing:')
_, doc, actions = ha.load_spec(LOOP)
ctx, errors = ha.render_vars({**doc['variables'], **actions[0]['variables']}, ha.build_state({
    'sensor.marstek_primary': 'marstek_venus_modbus', 'sensor.marstek_serving': 'marstek_venus_modbus',
    'sensor.marstek_secondary': 'marstek_venus_modbus',
    'number.marstek_venus_modbus_max_charge_power': '1100',
    'sensor.marstek_venus_modbus_battery_soc': '50',
}), SUMMER_NIGHT)
check(not errors, 'loop variables render without errors', str(errors))
check(ctx['time_since_chg'] == 9999, 'a missing entity never changed', f"{ctx['time_since_chg']}")
check(ctx['chg_cap'] == 400, 'chg_cap falls back to 400 W', f"{ctx['chg_cap']}")

print()
if fails:
    print(f'FAILED ({len(fails)}): ' + '; '.join(fails))
    sys.exit(1)
print('ALL CHECKS PASSED')
