"""Meter health sensor and the failsafe that zeroes the battery."""
import datetime as dt
import pathlib
import sys
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub
from ha_run import device, notices, run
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
    units = {'A': 'marstek_venus_modbus', 'B': 'garage_marstek_battery_b'}
    helper = ('input_number.set_value', 'input_number.marstek_discharging_charging_power', {'value': 0})

    def stop(prefix):
        return [('number.set_value', f'number.{prefix}_set_discharge_power', {'value': 0}),
                ('number.set_value', f'number.{prefix}_set_charge_power', {'value': 0}),
                ('select.select_option', f'select.{prefix}_force_mode', {'option': 'standby'})]

    def trip(hhmm, charging=(), refuse=()):
        hour, minute = map(int, hhmm.split(':'))
        states = {f'select.{p}_force_mode': 'charge' if u in charging else 'standby' for u, p in units.items()}
        return run(fail, states, refuse=refuse, now=dt.datetime(2026, 12, 29, hour, minute, tzinfo=ha_stub.LDN))

    def left_charging(calls, unit):
        sent = device(calls)
        discharge, charge, standby = stop(units[unit])
        return discharge in sent and charge not in sent and standby not in sent

    day = trip('08:00')
    ok(sorted(map(str, device(day))) == sorted(map(str, stop(units['A']) + stop(units['B']) + [helper])),
       'stops both batteries and zeroes the net target', str(device(day)))
    ok('left running' not in notices(day)[0]['message'], 'no charge reported as left running')
    message = notices(day)[0]['message']
    ok('Stop commands sent to both batteries' in message and 'stopped' not in message,
       'the notice says what was sent, not that it worked', message)
    for hhmm, keeps in (('00:31', False), ('00:32', True), ('05:27', True), ('05:28', False), ('08:00', False)):
        calls = trip(hhmm, charging=('A', 'B'))
        ok(all(left_charging(calls, u) is keeps for u in units),
           f"{hhmm}: a charging battery is {'left charging' if keeps else 'stopped'}")
    for unit, other in (('A', 'B'), ('B', 'A')):
        calls = trip('02:00', charging=(unit,))
        message = notices(calls)[0]['message']
        ok(left_charging(calls, unit) and all(c in device(calls) for c in stop(units[other])),
           f'overnight, only the charging Battery {unit} is left running')
        ok(f'left running on Battery {unit}' in message and f'Battery {other}' not in message,
           f'the notice names Battery {unit} only', message)
    for _, target, _ in device(day):
        got = trip('08:00', refuse=(target,))
        ok(got == day, f'{target} refused: everything else still happens', f'{len(got)} of {len(day)}')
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
