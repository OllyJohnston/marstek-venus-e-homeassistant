"""Discharge wake threshold just after a charge."""
import datetime as _dt
import sys
import ha_stub as ha
P = str(__import__('pathlib').Path(__file__).resolve().parent.parent) + '/automations/demand_following.yaml'
raw, doc, actions = ha.load_spec(P)
vars_block = {**doc['variables'], **actions[0]['variables']}
OLD = 'was_charging_recently | bool %}'
NEW = 'was_charging_recently | bool and (grid_w | float(0)) <= 30 %}'
BASE = {'sensor.marstek_primary': 'marstek_venus_modbus', 'sensor.marstek_serving': 'marstek_venus_modbus', 'sensor.marstek_secondary': 'marstek_venus_modbus', 'switch.marstek_venus_modbus_rs485_control_mode': 'on', 'sensor.day_type_today': 'Office', 'sensor.day_type_tomorrow': 'Office', 'sensor.marstek_grid_w': '127', 'sensor.marstek_venus_modbus_battery_soc': '60', 'number.marstek_venus_modbus_charge_to_soc': '100', 'number.marstek_venus_modbus_max_discharge_power': '600', 'number.marstek_venus_modbus_max_charge_power': '1100', 'sensor.marstek_charge_limit': '1100', 'number.marstek_venus_modbus_set_charge_power': '0', 'number.marstek_venus_modbus_set_discharge_power': '0', 'sensor.marstek_venus_modbus_inverter_state': 'Standby', 'select.marstek_venus_modbus_force_mode': 'standby', 'sensor.marstek_expected_battery_gain': '3', 'sensor.adjusted_today_solar': '3', 'sensor.adjusted_tomorrow_solar': '3', 'sun.sun': 'above_horizon'}
RECENT = {'number.marstek_venus_modbus_set_charge_power': 20, 'number.marstek_venus_modbus_set_discharge_power': 200, 'sensor.marstek_venus_modbus_inverter_state': 10}
STALE = {'number.marstek_venus_modbus_set_charge_power': 200, 'number.marstek_venus_modbus_set_discharge_power': 20, 'sensor.marstek_venus_modbus_inverter_state': 10}
fails = []

def at(hour):
    return _dt.datetime(2026, 9, 18, hour, 0, tzinfo=ha.LDN)

def render(vb, values, ages, hour, template_key='wake_dis_threshold'):
    S = ha.build_state(values, ages)
    ctx, errs = ha.render_vars(vb, S, now=at(hour))
    if errs:
        fails.append(f'render errors: {errs}')
        print(f'    !! render errors: {errs}')
    return ctx.get(template_key)
print('1. integrity - rendering every variable with no error stubs')
ctx, errs = ha.render_vars(vars_block, ha.build_state(BASE, RECENT), now=at(14))
print(f"   YAML parsed, {len(vars_block)} variables, {('NO errors' if not errs else f'{len(errs)} ERRORS: {errs}')}")
if errs:
    fails.append('variable render errors')
print('\n2. wake_dis_threshold truth table')
print(f"   {'recent':<8}{'grid_w':>8}{'hour':>6}   {'wake':>6}  {'expect':>7}   result")
print('   ' + '-' * 52)
CASES = [(True, -50, 14, 150), (True, 0, 14, 150), (True, 30, 14, 150), (True, 31, 14, 85), (True, 127, 14, 85), (True, 5, 10, 150), (True, 127, 10, 85)] + [(False, 127, h, 85) for h in (0, 8, 9, 10, 11, 14, 20)] + [(False, 0, 14, 85)]
for recent, grid, hour, expect in CASES:
    got = render(vars_block, dict(BASE, **{'sensor.marstek_grid_w': str(grid)}), RECENT if recent else STALE, hour)
    ok = got == expect
    if not ok:
        fails.append(f'wake recent={recent} grid={grid} h={hour}: {got} != {expect}')
    print(f"   {str(recent):<8}{grid:>8}{hour:>6}   {str(got):>6}  {expect:>7}   {('ok' if ok else 'FAIL')}")

def eff(vb, values, ages, hour):
    return render(vb, values, ages, hour, 'effective_dis_threshold')
print('\n3. effective_dis_threshold consistency (the 80 W floor must be intact)')
print('   standby + importing + recent   ->', eff(vars_block, dict(BASE, **{'sensor.marstek_grid_w': '120'}), RECENT, 14), '(wake bar, was 150)')
print('   discharging (setpoint 140)     ->', eff(vars_block, dict(BASE, **{'select.marstek_venus_modbus_force_mode': 'discharge', 'sensor.marstek_venus_modbus_inverter_state': 'Discharge', 'number.marstek_venus_modbus_set_discharge_power': '140'}), {}, 14), '(hold floor, must be 80)')
print('\n4. discharge floor variables unchanged')
for k, want in (('dis_floor', 80), ('base_floor', 12)):
    got = ctx.get(k)
    ok = got == want
    if not ok:
        fails.append(f'{k}={got} expected {want}')
    print(f"   {k:<12}{str(got):>5}  {('ok' if ok else 'FAIL')}")
print('\n5. mutation check - the OLD condition must FAIL the new expectations')
mut = dict(vars_block)
mut['wake_dis_threshold'] = vars_block['wake_dis_threshold'].replace(NEW, OLD)
print(f"   substitution made: {NEW in vars_block['wake_dis_threshold']} -> {OLD in mut['wake_dis_threshold']}")
discriminating = 0
for recent, grid, hour, expect in CASES:
    if not (recent and grid > 30):
        continue
    got = render(mut, dict(BASE, **{'sensor.marstek_grid_w': str(grid)}), RECENT if recent else STALE, hour)
    differs = got != expect
    discriminating += differs
    print(f"   old law: recent={recent} grid={grid:>4} h={hour:>2} -> {got} (new law {expect})  {('differs ok' if differs else 'NO DIFFERENCE')}")
if not discriminating:
    fails.append('mutation check: old and new laws behave identically')
print('\n6. residual scan for an unguarded 150 branch')
hits = [i + 1 for i, ln in enumerate(raw.splitlines(), 1) if 'was_charging_recently | bool %}' in ln]
print(f"   lines with a bare `was_charging_recently | bool %}}`: {(hits if hits else 'none')}")
if hits:
    fails.append(f'unguarded 150 branch at lines {hits}')
print(f"\n{'=' * 60}")
if fails:
    print(f'FAIL - {len(fails)} problem(s)')
    for f in fails:
        print(f'  - {f}')
    sys.exit(1)
print('PASS - wake guard applies only while not importing; 80 W floor intact')
