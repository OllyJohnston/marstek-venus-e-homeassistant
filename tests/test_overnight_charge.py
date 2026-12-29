"""Overnight charge: rate, finish time, hold at 100 % and restart behaviour."""
import datetime as dt
import pathlib
import sys
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub
P = pathlib.Path(__file__).resolve().parent.parent / 'automations/overnight_charge.yaml'
FREE = pathlib.Path(__file__).resolve().parent.parent / 'automations/free_power_hour.yaml'
SOC = 'sensor.marstek_venus_modbus_battery_soc'
TGT = 'sensor.marstek_overnight_target_soc'
MODE = 'select.marstek_venus_modbus_force_mode'
MAXW = 'number.marstek_venus_modbus_max_charge_power'
SETP = 'number.marstek_venus_modbus_set_charge_power'
LIMIT = 'sensor.marstek_charge_limit'
fails = []

def check(ok, label, detail=''):
    print(('  PASS  ' if ok else '  FAIL  ') + label + (f'   -- {detail}' if detail else ''))
    if not ok:
        fails.append(label)
src = P.read_text(encoding='utf-8')
print('=' * 84)
print('OVERNIGHT TOU CHARGE - structure and dynamic rate')
print('=' * 84)
check(src.count('\xa0') == 0, 'no non-breaking spaces')
doc = yaml.safe_load(src)
print('YAML OK; triggers:', [t.get('id') for t in doc['triggers']])
check(len(doc['triggers']) == 6, 'six triggers', str(len(doc['triggers'])))
vars_block = doc['actions'][0]['variables']
choose = doc['actions'][1]['choose']
bodies = [c.get('sequence', []) for c in choose]

def render(now, **vals):
    values = {SOC: vals.get('soc', 50), TGT: vals.get('target', 100), MODE: vals.get('mode', 'charge'), MAXW: vals.get('maxw', '1100'), LIMIT: vals.get('limit', '1100')}
    S = ha_stub.build_state(values)
    ctx = ha_stub.make_ctx(S, now)

    def today_at(t):
        hh, mm = (int(x) for x in str(t).split(':'))
        return now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    ctx['today_at'] = today_at
    errors = []
    for k, v in vars_block.items():
        if not isinstance(v, str):
            ctx[k] = v
            continue
        try:
            ctx[k] = ha_stub.native(ha_stub.ENV.from_string(v).render(**ctx))
        except Exception as e:
            ctx[k] = f'<ERR {type(e).__name__}: {e}>'
            errors.append(k)
    return (ctx, errors)

def at(h, m=0):
    return dt.datetime(2026, 12, 3, h, m, tzinfo=dt.timezone.utc)
print('\n  the arithmetic:')
ctx, errs = render(at(0, 32), soc=12, target=100)
check(not errs, 'variables render with no errors', str(errs))
check(abs(ctx['hours_left'] - 3.717) < 0.01, '100% target: hours_left at 00:32 is 3.717 (to 04:15)', str(ctx['hours_left']))
check(ctx['dyn_w'] == 1100, '12% -> 100% by 04:15 needs the ceiling', f"{ctx['dyn_w']} W")
ctx, _ = render(at(0, 32), soc=28, target=100)
check(abs(ctx['dyn_w'] - 1080) <= 10, '28% -> 100% asks for ~1080 W, under the ceiling', f"{ctx['dyn_w']} W")
ctx, _ = render(at(0, 32), soc=28, target=70)
check(abs(ctx['hours_left'] - 4.717) < 0.01, '70% target still finishes at 05:15', str(ctx['hours_left']))
check(ctx['dyn_w'] == 550, '28% -> 70% stays at ~550 W', f"{ctx['dyn_w']} W")
ctx, _ = render(at(0, 32), soc=12, target=100, limit='400')
check(ctx['dyn_w'] == 400, 'the temperature charge limit caps the rate', f"{ctx['dyn_w']} W")
ctx, _ = render(at(0, 32), soc=90, target=100)
check(ctx['dyn_w'] == 400, '90% -> 100% asks for the 400 W floor', f"{ctx['dyn_w']} W")
ctx, _ = render(at(5, 0), soc=40, target=100)
check(ctx['dyn_w'] == 1100, 'behind schedule at 05:00 saturates at max', f"{ctx['dyn_w']} W")
ctx, _ = render(at(0, 32), soc=12, target=100, maxw='900')
check(ctx['dyn_w'] == 900, 'dyn_w is bounded by max_charge_power, not by 1100', f"{ctx['dyn_w']} W with max 900")
ctx, _ = render(at(0, 32), soc=100, target=100)
check(ctx['dyn_w'] == 400, 'at target the rate is the floor, not negative', f"{ctx['dyn_w']} W")
ctx, _ = render(at(0, 32), soc=110, target=100)
check(ctx['dyn_w'] == 400 and ctx['pts_needed'] == 0, 'above target clamps to zero points', f"{ctx['dyn_w']} W, {ctx['pts_needed']} pts")
ctx, _ = render(at(5, 40), soc=50, target=100)
check(ctx['hours_left'] == 0.15, 'hours_left floors at 0.15 after the finish time', str(ctx['hours_left']))
check(ctx['dyn_w'] == 1100, 'after the finish time it pins at max', f"{ctx['dyn_w']} W")
print('\n  self-correction (the property that makes a fixed rate wrong):')
ramp = [render(at(0, 32) + dt.timedelta(minutes=10 * k), soc=60, target=100)[0]['dyn_w'] for k in range(0, 9)]
check(all((a <= b for a, b in zip(ramp, ramp[1:]))), 'the asked-for rate never falls with time', ' -> '.join((str(x) for x in ramp)))
on_time, _ = render(at(2, 32), soc=80, target=100)
behind, _ = render(at(2, 32), soc=70, target=100)
check(behind['dyn_w'] > on_time['dyn_w'], 'a pack that fell behind is asked for more', f"{behind['dyn_w']} W behind vs {on_time['dyn_w']} W on time")
print('\n  structure:')
flat = yaml.dump(choose, allow_unicode=True)
check('dyn_w' in flat, 'the choose branches use dyn_w')
check("'>= 60'" in flat or '>= 60' in flat, 'a 60 W deadband guards the rate-tracking write')
start = [b for b in choose if "cur_force_mode != 'charge'" in str(b.get('conditions', ''))]
check(len(start) == 1, 'the start-charging branch is identifiable', str(len(start)))
if start:
    writes = [a for a in start[0]['sequence'] if a.get('target', {}).get('entity_id') == SETP]
    check(len(writes) == 1, 'it writes set_charge_power exactly once', str(len(writes)))
    if writes:
        val = str(writes[0]['data']['value'])
        check('dyn_w' in val, 'the start branch writes the DYNAMIC rate', val)
        check('1100' not in val, 'it no longer writes a fixed 1100', val)
print('\n  closed loop (the rule driving the plant, 10-minute ticks):')

def run_night(start, target, eff=1.0):
    soc = float(start)
    t = 0.0
    ticks = []
    while t < 296.0 and soc < target:
        ctx, _ = render(at(0, 32) + dt.timedelta(minutes=t), soc=soc, target=target)
        w = ctx['dyn_w']
        ticks.append(w)
        pts_per_h = (w * eff - 108) / 50.0
        step = min(10.0, 296.0 - t)
        soc = min(target, soc + max(pts_per_h, 0.0) * step / 60.0)
        t += step
    return (soc, 32 + t, ticks)
soc, mins, ticks = run_night(12, 100)
check(soc >= 99.99 and mins < 328, '12% -> 100% completes inside the window', f'100% by {int(mins) // 60:02d}:{int(mins) % 60:02d}, cutoff 05:28')
check(max(ticks) <= 1100, 'the deep night stays at or under the ceiling', f'max {max(ticks)} W')
soc, mins, ticks = run_night(40, 100)
check(soc >= 99.99, 'a typical winter start (40%) completes', f'100% by {int(mins) // 60:02d}:{int(mins) % 60:02d}')
check(mins <= 270, 'with an hour or more left to balance', f'100% by {int(mins) // 60:02d}:{int(mins) % 60:02d}')
check(max(ticks) <= 950, 'and stays below the maximum rate', f'max {max(ticks)} W')
soc, mins, ticks = run_night(90, 100)
check(set(ticks) == {400}, 'a nearly-full pack charges at the 400 W floor only', str(set(ticks)))
soc, mins, ticks = run_night(12, 100, eff=0.85)
check(soc < 100, 'a plant 15% below the ask CANNOT complete - a device limit, not a rule bug', f'{soc:.1f}% at 05:28')
print('\n  holding at 100% to balance:')

def truthy(cond, ctx, trigger):
    kind = cond['condition']
    if kind == 'trigger':
        return trigger == cond['id']
    if kind == 'or':
        return any((truthy(c, ctx, trigger) for c in cond['conditions']))
    return ha_stub.ENV.from_string(cond['value_template']).render(**ctx).strip() == 'True'

def first_branch(now, trigger, **vals):
    ctx, _ = render(now, **vals)
    for c in choose:
        if all((truthy(x, ctx, trigger) for x in c['conditions'])):
            return c['sequence']
    return []

def stands_down(seq):
    return any((a.get('data', {}).get('option') == 'standby' for a in seq))
for trig in ('target_reached', 'check_loop'):
    seq = first_branch(at(4, 20), trig, soc=100, target=100)
    check(not stands_down(seq), f'100% target reached ({trig}): stays in charge mode')
    seq = first_branch(at(4, 20), trig, soc=70, target=70)
    check(stands_down(seq), f'70% target reached ({trig}): still goes to standby')
check(stands_down(first_branch(at(5, 28), 'safety_cutoff', soc=100, target=100)), 'the 05:28 cutoff still stands a full pack down')

def starts_charge(seq):
    return any((a.get('data', {}).get('option') == 'charge' for a in seq))
check(starts_charge(first_branch(at(4, 40), 'check_loop', soc=100, target=100, mode='standby')), 'a full pack left in standby resumes its hold')
check(not starts_charge(first_branch(at(4, 40), 'check_loop', soc=70, target=70, mode='standby')), 'a 70% pack at target stays in standby')
print('\n  the free window deliberately keeps the MAXIMUM rate:')
fsrc = FREE.read_text(encoding='utf-8')
fdoc = yaml.safe_load(fsrc)
fseq = yaml.dump(fdoc, allow_unicode=True)
check('dyn_w' not in fseq, 'the free window does NOT use the dynamic rule')
check('value: 1100' in fsrc and '[1100, states' in fsrc, 'the free window asks for 1100 W, capped by temperature')
print()
if fails:
    print(f'FAILED ({len(fails)}): ' + '; '.join(fails))
    sys.exit(1)
print('ALL CHECKS PASSED')
