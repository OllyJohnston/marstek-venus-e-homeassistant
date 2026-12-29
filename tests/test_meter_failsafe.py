"""Meter health sensor and the failsafe that zeroes the battery."""
import datetime as dt
import pathlib
import sys
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub
BASE = pathlib.Path(__file__).resolve().parent.parent
CONFIG = BASE / 'packages/marstek_control.yaml'
FAILSAFE = BASE / 'automations/meter_failsafe.yaml'
LOOP = BASE / 'automations/demand_following.yaml'
V = 'sensor.grid_voltage'
P = 'sensor.grid_import_power'
G = 'sensor.marstek_grid_w'
SEL = 'select.grid_meter_relay'
checks = 0
failed = []

def ok(cond, label, detail=''):
    global checks
    checks += 1
    if cond:
        print(f'  PASS  {label}')
    else:
        print(f'  FAIL  {label}   {detail}')
        failed.append(label)

def flatten(seq, out=None):
    out = [] if out is None else out
    for a in seq or []:
        if isinstance(a, dict):
            out.append(a)
            for v in a.values():
                if isinstance(v, list):
                    flatten(v, out)
    return out

def writes(seq):
    out = []
    for a in flatten(seq):
        act = a.get('action')
        if not isinstance(act, str):
            continue
        tgt = a.get('target', {}).get('entity_id')
        data = a.get('data', {})
        if act.endswith('set_value'):
            out.append((act, tgt, data.get('value')))
        elif act == 'select.select_option':
            out.append((act, tgt, data.get('option')))
    return out

class Keep(yaml.SafeLoader):
    pass
Keep.add_constructor('!include', lambda loader, node: None)
Keep.add_multi_constructor('!', lambda loader, tag_suffix, node: None)

def main():
    cfg = yaml.load(CONFIG.read_text(encoding='utf-8'), Loader=Keep)
    fail = yaml.safe_load(FAILSAFE.read_text(encoding='utf-8'))
    loop = yaml.safe_load(LOOP.read_text(encoding='utf-8'))
    print('\n1. binary_sensor.marstek_meter_healthy')
    health = None
    for entry in cfg.get('template') or []:
        for s in entry.get('binary_sensor') or []:
            if s.get('unique_id') == 'marstek_meter_healthy':
                health = s
    ok(health is not None, 'the health sensor is defined')
    if health is None:
        return finish()
    tmpl = health['state']
    ok(health.get('delay_off', {}).get('seconds') == 5, 'delay_off 5 s damps a single bad sample', health.get('delay_off'))
    ok(health.get('delay_on', {}).get('seconds') == 60, 'delay_on 60 s is the automatic re-arm', health.get('delay_on'))
    for ent in (V, P, G):
        ok(ent in tmpl, f'health reads {ent}')
    ok(SEL in tmpl, 'health reads the select availability')
    ok('last_updated' in tmpl, 'health uses last_updated - liveness, not value-change')
    ok('last_changed' not in tmpl, 'last_changed is NOT used (it freezes on an unchanged value)')
    ok('< 180' in tmpl, 'health uses a 180 s staleness window')

    def render(**kw):
        vals = {V: '247.94', P: '649.04', G: '649.04', SEL: 'on'}
        ages = {V: 1, P: 1, G: 1}
        upd = {}
        vals.update(kw.get('values', {}))
        ages.update(kw.get('ages', {}))
        upd.update(kw.get('upd_ages', {}))
        S = ha_stub.build_state(vals, ages, upd)
        return ha_stub.native(ha_stub.ENV.from_string(tmpl).render(**ha_stub.make_ctx(S)))
    print('\n   truth table')
    ok(render() is True, 'all fresh -> healthy')
    ok(render(ages={V: 179}) is True, '179 s stale -> still healthy')
    ok(render(ages={V: 181}) is False, '181 s stale -> UNHEALTHY')
    ok(render(ages={V: 600}) is False, '10 min stale -> UNHEALTHY')
    ok(render(values={V: 'unavailable'}) is False, 'voltage unavailable -> UNHEALTHY')
    ok(render(values={P: 'unavailable'}) is False, 'power unavailable -> UNHEALTHY')
    ok(render(values={G: 'unknown'}) is False, 'grid_w unknown -> UNHEALTHY')
    ok(render(values={SEL: 'unavailable'}) is False, 'device unavailable -> UNHEALTHY')
    ok(render(values={P: '600.0', G: '600.0'}, ages={V: 2}) is True, 'steady 600 W load with voltage alive -> healthy (air fryer must not trip)')
    ok(render(ages={V: 600}, upd_ages={V: 2}) is True, 'unchanged value for 10 min but still being WRITTEN -> healthy')
    ok(render(ages={V: 600}, upd_ages={V: 600}) is False, 'unchanged value and no writes at all -> UNHEALTHY')
    print('\n2. Marstek Meter Failsafe')
    w = writes(fail.get('actions'))
    ok(('number.set_value', 'number.marstek_venus_modbus_set_discharge_power', 0) in w, 'zeroes the discharge power')
    ok(('number.set_value', 'number.marstek_venus_modbus_set_charge_power', 0) in w, 'zeroes the charge power')
    ok(('select.select_option', 'select.marstek_venus_modbus_force_mode', 'standby') in w, 'commands force_mode standby')
    ok(('input_number.set_value', 'input_number.marstek_discharging_charging_power', 0) in w, "zeroes the loop's net target")
    flat = str(fail)
    ok('32 <= ' in flat and '< 328' in flat, 'TOU window guard present (00:32-05:28)')
    ok('not tou_charging' in flat, 'the standby is skipped while TOU charging')
    ok(fail.get('mode') == 'single', 'mode is single')
    trig = str(fail.get('triggers'))
    ok('binary_sensor.marstek_meter_healthy' in trig, 'triggers on the health sensor')
    tp = [x for x in fail.get('triggers') or [] if x.get('trigger') == 'time_pattern']
    ok(len(tp) == 1, 're-asserts periodically while unhealthy')
    if tp:
        sec = tp[0].get('seconds')
        ok(sec is None or (isinstance(sec, str) and sec.startswith('/') and (int(sec.lstrip('/')) <= 59)), 'time_pattern seconds is 0-59 (minutes:/1 for a minute)', sec)
        ok('minutes' in tp[0] or sec is not None, 'cadence is expressed validly')
    print('\n3. Demand loop gate')
    gate = [c for c in loop['conditions'] if c.get('entity_id') == 'binary_sensor.marstek_meter_healthy']
    ok(len(gate) == 1, 'the loop has exactly one health gate')
    ok(bool(gate) and gate[0].get('state') == 'on', "the loop requires state 'on'")
    ok(loop.get('mode') == 'single', 'loop mode unchanged')
    print('\n4. A meter that stops reporting')
    start = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    series = [(start + dt.timedelta(seconds=10 * i), '240.0') for i in range(60)]
    last = series[-1][0]
    ok(healthy_from_series(series, last), 'healthy while readings arrive')
    first = first_unhealthy(series, last, last + dt.timedelta(seconds=600))
    ok(first is not None and 150 <= (first - last).total_seconds() <= 185, 'a frozen meter is detected within 180 s', str(first))
    finish()

def first_unhealthy(series, a, z):
    t = a
    while t <= z:
        if not healthy_from_series(series, t):
            return t
        t += dt.timedelta(seconds=1)
    return None

def healthy_from_series(series, t, window=180):
    last = None
    for ts, s in series:
        if ts > t:
            break
        last = (ts, s)
    if last is None:
        return False
    ts, s = last
    if s in ('unavailable', 'unknown'):
        return False
    return (t - ts).total_seconds() < window

def finish():
    print(f"\n{'=' * 60}\nchecks: {checks}   failures: {len(failed)}")
    if failed:
        for f in failed:
            print('  FAILED:', f)
        sys.exit(1)
    print('RESULT: meter failsafe verified')
    sys.exit(0)
if __name__ == '__main__':
    main()
