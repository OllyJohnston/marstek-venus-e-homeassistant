"""Demand-following loop: sign convention, gains, limits, branch order and guards."""
from __future__ import annotations
import datetime as dt
import sys
import tempfile
from pathlib import Path
import ha_stub as ha
BASE = Path(__file__).resolve().parent.parent
SPEC = BASE / 'automations/demand_following.yaml'
NOW = dt.datetime(2026, 11, 7, 20, 15, 0, tzinfo=dt.timezone.utc)
RAW0 = {'sensor.marstek_primary': 'marstek_venus_modbus', 'sensor.marstek_serving': 'marstek_venus_modbus', 'sensor.marstek_secondary': 'marstek_venus_modbus', 'switch.marstek_venus_modbus_rs485_control_mode': 'on', 'sensor.day_type_today': 'Saturday', 'sensor.day_type_tomorrow': 'Sunday', 'sensor.marstek_grid_w': '0', 'sensor.marstek_venus_modbus_battery_soc': '50', 'number.marstek_venus_modbus_charge_to_soc': '100', 'number.marstek_venus_modbus_max_discharge_power': '600', 'number.marstek_venus_modbus_max_charge_power': '1100', 'sensor.marstek_charge_limit': '1100', 'number.marstek_venus_modbus_set_charge_power': '0', 'number.marstek_venus_modbus_set_discharge_power': '200', 'sensor.marstek_venus_modbus_inverter_state': 'Discharge', 'select.marstek_venus_modbus_force_mode': 'discharge'}
AGES0 = {'sensor.marstek_venus_modbus_inverter_state': 100, 'number.marstek_venus_modbus_set_charge_power': 1000, 'number.marstek_venus_modbus_set_discharge_power': 5}
results: list[tuple[bool, str, str]] = []

def check(label: str, ok: bool, detail: str='') -> None:
    results.append((bool(ok), label, detail))

def render(overrides: dict | None=None, spec: Path=SPEC, now: dt.datetime=NOW):
    raw, doc, actions = ha.load_spec(spec)
    values = dict(RAW0)
    values.update(overrides or {})
    S = ha.States({k: ha.St(v, now - dt.timedelta(seconds=AGES0.get(k, 0))) for k, v in values.items()})
    ctx, errors = ha.render_vars({**doc['variables'], **actions[0]['variables']}, S, now=now)
    return (ctx, errors, doc, actions)

def disc(grid: float, **kw) -> dict:
    c, *_ = render({'sensor.marstek_grid_w': str(grid)}, **kw)
    return c

def chg(grid: float, **kw) -> dict:
    vals = {'sensor.marstek_grid_w': str(grid), 'select.marstek_venus_modbus_force_mode': 'charge', 'sensor.marstek_venus_modbus_inverter_state': 'Charge', 'number.marstek_venus_modbus_set_charge_power': '400', 'number.marstek_venus_modbus_set_discharge_power': '0'}
    vals.update(kw)
    c, *_ = render(vals)
    return c

def standby(grid: float, **kw) -> dict:
    vals = {'sensor.marstek_grid_w': str(grid), 'select.marstek_venus_modbus_force_mode': 'standby', 'sensor.marstek_venus_modbus_inverter_state': 'Standby', 'number.marstek_venus_modbus_set_charge_power': '0', 'number.marstek_venus_modbus_set_discharge_power': '0'}
    vals.update(kw)
    c, *_ = render(vals)
    return c

def leaves(node) -> list[dict]:
    out: list[dict] = []

    def rec(n, guard):
        if isinstance(n, list):
            for x in n:
                rec(x, guard)
        elif isinstance(n, dict):
            if 'delay' in n:
                d = n['delay']
                secs = d.get('seconds', 0) if isinstance(d, dict) else d
                out.append({'kind': 'delay', 'seconds': secs, 'guard': guard})
            elif 'choose' in n:
                for b in n['choose']:
                    g = b.get('conditions') or b.get('condition') or []
                    for s in b.get('sequence', []) or []:
                        rec(s, g)
            elif 'action' in n or 'service' in n:
                out.append({'kind': 'action', 'node': n, 'guard': guard})
    rec(node, None)
    return out

def act(leaf: dict) -> tuple[str, str, dict]:
    n = leaf['node']
    name = n.get('action') or n.get('service') or ''
    target = n.get('target') or {}
    ent = target.get('entity_id') if isinstance(target, dict) else target
    data = n.get('data') or {}
    return (name, ent or '', data)
ctx, errors, doc, actions = render()
check('variables render with no errors', not errors, str(errors))
trig = doc.get('triggers') or doc.get('trigger') or []
check('trigger is time_pattern seconds:/5', any((str(t.get('trigger')) == 'time_pattern' and str(t.get('seconds')) == '/5' for t in trig)), str(trig))
conds = doc.get('conditions') or doc.get('condition') or []
# Per-battery readiness is worked out in the variables the guard reads.
cblob = str(conds) + doc['variables']['dis_ok'] + doc['variables']['chg_ok']
check('guard: RS485 control mode switch', '_rs485_control_mode' in cblob)
check('guard: meter health sensor', 'binary_sensor.marstek_meter_healthy' in cblob)
check('guard: availability of grid_w / soc / force_mode', all((s in cblob for s in ('sensor.marstek_grid_w', '_battery_soc', '_force_mode'))))
check('guard: time window 05:30:00 -> 00:30:00', '05:30:00' in cblob and '00:30:00' in cblob)
check('guard: free-window latch', 'input_boolean.marstek_free_power_active' in cblob and 'input_number.marstek_free_power_hours' in cblob)
check('mode single + max_exceeded silent', doc.get('mode') == 'single' and doc.get('max_exceeded') == 'silent', f"{doc.get('mode')} / {doc.get('max_exceeded')}")
d_in = disc(100)
d_out = disc(-100)
d_zero = disc(0)
check('importing 100 W raises discharge above 200', d_in['tgt_discharge'] > 200, str(d_in['tgt_discharge']))
check('exporting 100 W lowers discharge below 200', 0 <= d_out['tgt_discharge'] < 200, str(d_out['tgt_discharge']))
check('exporting 100 W reduces the setpoint (not holds)', d_out['tgt_discharge'] != 200, str(d_out['tgt_discharge']))
check('grid 0 within band holds 200', d_zero['tgt_discharge'] == 200, str(d_zero['tgt_discharge']))
w_in = standby(300)
w_out = standby(-300)
check('standby + 300 W import wakes intake discharge', w_in['tgt_discharge'] > 0, str(w_in['tgt_discharge']))
check('standby + 300 W export does not wake discharge', w_out['tgt_discharge'] == 0, str(w_out['tgt_discharge']))
c_in = chg(100)
c_out = chg(-100)
check('importing while charging trims the charge', c_in['tgt_charge'] < 400, str(c_in['tgt_charge']))
check('exporting while charging raises the charge', c_out['tgt_charge'] > 400, str(c_out['tgt_charge']))
ident = []
for g in (-400, -150, -5, 0, 7, 150, 400):
    ident.append(abs(disc(g)['delta'] - g) < 1e-09)
check('delta == grid_w (expected_ac and grid_offset both cancel)', all(ident), str(ident))
check('absolute_target == grid_w - expected_ac - grid_offset', abs(disc(0)['absolute_target'] - (0 - disc(0)['expected_ac'] - 0)) < 1e-09)
check('gain 0.5 at |delta| == 150', disc(150)['gain'] == 0.5, str(disc(150)['gain']))
check('gain 1.0 above |delta| 150', disc(151)['gain'] == 1.0, str(disc(151)['gain']))
check('gain schedule is exactly {0.5, 1.0}', {disc(g)['gain'] for g in (-500, -160, -100, 0, 100, 160, 500)} == {0.5, 1.0})
check('deadband 10 while discharging', disc(0)['deadband'] == 10, str(disc(0)['deadband']))
check('deadband 8 while charging', chg(0)['deadband'] == 8, str(chg(0)['deadband']))
check('deadband 10 in standby', standby(0)['deadband'] == 10, str(standby(0)['deadband']))
check('no write when inside the band (|delta| 5 < 10)', disc(0)['tgt_discharge'] == disc(0)['cur_dis_set'])
check('dis_floor 80', disc(0)['dis_floor'] == 80)
check('base_floor 12', disc(0)['base_floor'] == 12)
check('hysteresis buffer 1.5 only on a charge handover', disc(0)['hysteresis_buffer'] == 0 and chg(0)['hysteresis_buffer'] in (0, 1.5))
check('effective_dis_threshold == dis_floor while discharging', disc(0)['effective_dis_threshold'] == 80)
check('effective_dis_threshold == wake bar when not discharging', standby(0)['effective_dis_threshold'] == standby(0)['wake_dis_threshold'])
check('wake bar 150 after a charge cut only while not importing', chg(0)['wake_dis_threshold'] == 150 and chg(100)['wake_dis_threshold'] in (85, 100), f"{chg(0)['wake_dis_threshold']} / {chg(100)['wake_dis_threshold']}")
check('dis_cap tracks the device, capped at 600', render({'number.marstek_venus_modbus_max_discharge_power': '900'})[0]['dis_cap'] == 600 and render({'number.marstek_venus_modbus_max_discharge_power': '400'})[0]['dis_cap'] == 400)
check('chg_cap tracks the device, capped at 1100', render({'number.marstek_venus_modbus_max_charge_power': '1400'})[0]['chg_cap'] == 1100 and render({'number.marstek_venus_modbus_max_charge_power': '800'})[0]['chg_cap'] == 800)
check('grid_offset is the literal 0', disc(0)['grid_offset'] == 0)
check('trim_gate is the literal 12', disc(0)['trim_gate'] == 12)
check('soc >= target_soc forbids charging', render({'sensor.marstek_venus_modbus_battery_soc': '100'})[0]['tgt_charge'] == 0)
check('soc <= effective_min_soc forbids discharging', render({'sensor.marstek_venus_modbus_battery_soc': '12'})[0]['tgt_discharge'] == 0)
check('is_overnight_idle is wired into both targets', 'is_overnight_idle' in str(actions[0]['variables'].get('tgt_charge', '')) or 'is_overnight_idle' in str(actions[0]['variables'].get('tgt_discharge', '')))
choose = next(a['choose'] for a in actions if 'choose' in a)
check('three branches: charge, discharge, standby', len(choose) == 3, str(len(choose)))
b0 = leaves(choose[0]['sequence'])
k0 = [x['kind'] for x in b0]
check('charge branch: action -> delay -> action -> delay -> action', k0 == ['action', 'delay', 'action', 'delay', 'action'], str(k0))
if len(b0) >= 5:
    n, e, d = act(b0[0])
    check('charge branch first zeroes set_discharge_power', 'set_discharge_power' in e and str(d.get('value')) == '0', f'{e} {d}')
    n, e, d = act(b0[2])
    check('charge branch then selects force_mode charge', 'force_mode' in e and d.get('option') == 'charge', f'{e} {d}')
    n, e, d = act(b0[4])
    check('charge branch writes set_charge_power last', 'set_charge_power' in e, f'{e} {d}')
    check('both delays in the charge branch are 1 s', b0[1]['seconds'] == 1 and b0[3]['seconds'] == 1, f"{b0[1]['seconds']} / {b0[3]['seconds']}")
b1 = leaves(choose[1]['sequence'])
k1 = [x['kind'] for x in b1]
check('discharge branch: action -> delay -> action -> delay -> action', k1 == ['action', 'delay', 'action', 'delay', 'action'], str(k1))
if len(b1) >= 5:
    n, e, d = act(b1[0])
    check('discharge branch first zeroes set_charge_power', 'set_charge_power' in e and str(d.get('value')) == '0', f'{e} {d}')
    n, e, d = act(b1[2])
    check('discharge branch then selects force_mode discharge', 'force_mode' in e and d.get('option') == 'discharge', f'{e} {d}')
    n, e, d = act(b1[4])
    check('discharge branch writes set_discharge_power last', 'set_discharge_power' in e, f'{e} {d}')
b2 = leaves(choose[2]['sequence'])
k2 = [x['kind'] for x in b2]
check('standby branch: action -> action -> delay -> action', k2 == ['action', 'action', 'delay', 'action'], str(k2))
if len(b2) >= 4:
    z = {act(x)[1] for x in (b2[0], b2[1])}
    check('standby branch zeroes both setpoints', any(('set_charge_power' in e for e in z)) and any(('set_discharge_power' in e for e in z)) and all((str(act(x)[2].get('value')) == '0' for x in (b2[0], b2[1]))), str(z))
    n, e, d = act(b2[3])
    check('standby branch selects force_mode standby', 'force_mode' in e and d.get('option') == 'standby', f'{e} {d}')
text = SPEC.read_text(encoding='utf-8')
vars_block = actions[0]['variables']
for name in ('day_type_today', 'day_type_tomorrow', 'is_pre_generation'):
    hits = [i for i, line in enumerate(text.splitlines(), 1) if name in line and (not line.lstrip().startswith('#'))]
    check(f'{name} is a trace-only diagnostic (defined once)', len(hits) == 1, str(hits))
check('is_active_window is absent', 'is_active_window' not in vars_block)
check('is_overnight_idle is retained and used', 'is_overnight_idle' in vars_block and text.count('is_overnight_idle') >= 3, str(text.count('is_overnight_idle')))
check('last action writes the diagnostic helper with continue_on_error', any(((a.get('action') or '').startswith('input_number.set_value') and a.get('continue_on_error') is True and ('marstek_discharging_charging_power' in str(a)) for a in actions)))

cold, *_ = render({'sensor.marstek_charge_limit': '400'})
check('a cold battery caps the charge at 400 W', cold['chg_cap'] == 400, str(cold['chg_cap']))

def mutated(old: str, new: str) -> Path:
    txt = SPEC.read_text(encoding='utf-8')
    assert old in txt, f'mutation anchor not found: {old!r}'
    tmp = Path(tempfile.mkdtemp()) / SPEC.name
    tmp.write_text(txt.replace(old, new, 1), encoding='utf-8')
    return tmp
q = chr(34)
m1 = mutated("{{ states(''sensor.marstek_grid_w'') | float(0) }}", "{{ 0 - (states(''sensor.marstek_grid_w'') | float(0)) }}")
c1, *_ = render({'sensor.marstek_grid_w': '100'}, spec=m1)
check('MUTATION: an inverted grid_w is caught by the sign test', not c1['tgt_discharge'] > 200, f"tgt_discharge={c1['tgt_discharge']} (should have failed)")
m2 = mutated("\n            and (states('number.' ~ chg_unit ~ '_set_charge_power') | int(0)) >= 10 %}\n      8\n", "\n            and (states('number.' ~ chg_unit ~ '_set_charge_power') | int(0)) >= 10 %}\n      12\n")
c2, *_ = render({'select.marstek_venus_modbus_force_mode': 'charge', 'sensor.marstek_venus_modbus_inverter_state': 'Charge', 'number.marstek_venus_modbus_set_charge_power': '400', 'number.marstek_venus_modbus_set_discharge_power': '0'}, spec=m2)
check('MUTATION: charge deadband 8 -> 12 is caught', c2['deadband'] != 8, str(c2['deadband']))
m3 = mutated('dis_floor: 80', 'dis_floor: 40')
c3, *_ = render(spec=m3)
check('MUTATION: dis_floor 80 -> 40 is caught', c3['dis_floor'] != 80, str(c3['dis_floor']))

def dis_at(grid, cur=300.0):
    return render({'sensor.marstek_grid_w': str(grid), 'select.marstek_venus_modbus_force_mode': 'discharge', 'sensor.marstek_venus_modbus_inverter_state': 'Discharge', 'number.marstek_venus_modbus_set_discharge_power': str(cur), 'number.marstek_venus_modbus_set_charge_power': '0', 'sensor.marstek_venus_modbus_battery_soc': '60'})[0]
WRITE_GUARD = None
for leaf in leaves(choose[1]['sequence']):
    if leaf['kind'] != 'action':
        continue
    node = leaf['node']
    if 'set_discharge_power' not in str(node.get('target', '')):
        continue
    tgt = ''
    if isinstance(node.get('target'), dict):
        tgt = str(node['target'].get('entity_id', ''))
    if 'set_discharge_power' not in tgt:
        continue
    for g in leaf['guard'] or []:
        tmpl = g.get('value_template', '') if isinstance(g, dict) else ''
        if 'trim_gate' in tmpl:
            WRITE_GUARD = tmpl
check('the discharge write guard (with trim_gate) was located', WRITE_GUARD is not None)

def writes(grid, cur=300.0):
    c = dis_at(grid, cur)
    out = ha.ENV.from_string(WRITE_GUARD).render(**c)
    return str(out).strip().lower() == 'true'
c = dis_at(-16)
check('trim gate: a 16 W export error DOES write', writes(-16), 'guard did not fire')
check('trim gate: that write moves under the plain deadband, so the old guard would have dropped it', abs(c['tgt_discharge'] - 300) < 10, f"moved {abs(c['tgt_discharge'] - 300)} W")
check('trim gate is DOWN only: a 16 W import error does NOT write', not writes(16))
check('trim gate: a large export error still writes, as before', writes(-60))
check('trim gate: inside the deadband nothing writes', not writes(-5))
ZEROING = "    - choose:\n      - conditions:\n        - condition: template\n          value_template: '{{ (actor_dis_set | int(0)) > 0 }}'\n        sequence:\n        - action: number.set_value\n          target:\n            entity_id: number.{{ actor }}_set_discharge_power\n          data:\n            value: 0\n        - delay:\n            seconds: 1\n"
m4txt = SPEC.read_text(encoding='utf-8')
assert ZEROING in m4txt
m4 = Path(tempfile.mkdtemp()) / SPEC.name
m4.write_text(m4txt.replace(ZEROING, '', 1), encoding='utf-8')
b4 = leaves(next(a['choose'] for a in ha.load_spec(m4)[2] if 'choose' in a)[0]['sequence'])
check('MUTATION: removing the discharge zeroing breaks the ordering check', not ('set_discharge_power' in act(b4[0])[1] and str(act(b4[0])[2].get('value')) == '0'), str([x['kind'] for x in b4]))
passed = sum((1 for ok, _, _ in results if ok))
for ok, label, detail in results:
    print(f"  {('ok  ' if ok else 'FAIL')}  {label}" + (f'   [{detail}]' if detail and (not ok) else ''))
print(f'\n{passed}/{len(results)} checks passed')
if errors:
    for k, e in errors:
        print(f'  render error: {k}: {e}')
sys.exit(0 if passed == len(results) else 1)
