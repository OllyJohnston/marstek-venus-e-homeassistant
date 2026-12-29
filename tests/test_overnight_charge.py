"""Overnight charge with one battery: rate, finish time, hold at 100 % and restart behaviour."""
import datetime as dt
import pathlib
import sys
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub
from ha_run import context, render, run
P = pathlib.Path(__file__).resolve().parent.parent / 'automations/overnight_charge.yaml'
FREE = pathlib.Path(__file__).resolve().parent.parent / 'automations/free_power_hour.yaml'
A = 'marstek_venus_modbus'
SOC = f'sensor.{A}_battery_soc'
TGT = 'sensor.marstek_overnight_target_soc'
MODE = f'select.{A}_force_mode'
MAXW = f'number.{A}_max_charge_power'
SETP = f'number.{A}_set_charge_power'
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

def states(soc=50, target=100, mode='charge', maxw='1100', limit='1100', setpoint=0):
    return {SOC: soc, TGT: target, MODE: mode, MAXW: maxw, LIMIT: limit, SETP: setpoint,
            f'number.{A}_set_discharge_power': '0', f'number.{A}_charge_to_soc': target,
            f'switch.{A}_rs485_control_mode': 'on',
            'sensor.marstek_primary': A, 'sensor.marstek_secondary': A}

def rate(now, **vals):
    """The charge rate the automation works out for the battery."""
    ctx = context(doc, states(**vals), now=now)
    ctx['trigger'] = {'id': 'check_loop'}
    for key, value in doc['actions'][0]['variables'].items():
        ctx[key] = render(value, ctx)
    return ctx['plan'][0]['watts']

def calls(now, trigger='check_loop', **vals):
    return run(doc, states(**vals), now=now, id=trigger)

def at(h, m=0):
    return dt.datetime(2026, 12, 3, h, m, tzinfo=dt.timezone.utc)
print('\n  the arithmetic:')
w = rate(at(0, 32), soc=12, target=100)
check(w == 1100, '12% -> 100% by 04:15 needs the ceiling', f'{w} W')
w = rate(at(0, 32), soc=28, target=100)
check(abs(w - 1080) <= 10, '28% -> 100% asks for ~1080 W, under the ceiling', f'{w} W')
w = rate(at(0, 32), soc=28, target=70)
check(w == 550, '28% -> 70% finishes at 05:15, so stays at ~550 W', f'{w} W')
w = rate(at(0, 32), soc=12, target=100, limit='400')
check(w == 400, 'the temperature charge limit caps the rate', f'{w} W')
w = rate(at(0, 32), soc=90, target=100)
check(w == 400, '90% -> 100% asks for the 400 W floor', f'{w} W')
w = rate(at(5, 0), soc=40, target=100)
check(w == 1100, 'behind schedule at 05:00 saturates at max', f'{w} W')
w = rate(at(0, 32), soc=12, target=100, maxw='900')
check(w == 900, 'the rate is bounded by max_charge_power, not by 1100', f'{w} W with max 900')
w = rate(at(0, 32), soc=100, target=100)
check(w == 400, 'at target the rate is the floor, not negative', f'{w} W')
w = rate(at(0, 32), soc=110, target=100)
check(w == 400, 'above target clamps to zero points', f'{w} W')
w = rate(at(5, 40), soc=50, target=100)
check(w == 1100, 'after the finish time it pins at max', f'{w} W')
print('\n  self-correction (the property that makes a fixed rate wrong):')
ramp = [rate(at(0, 32) + dt.timedelta(minutes=10 * k), soc=60, target=100) for k in range(0, 9)]
check(all((a <= b for a, b in zip(ramp, ramp[1:]))), 'the asked-for rate never falls with time', ' -> '.join((str(x) for x in ramp)))
on_time, behind = rate(at(2, 32), soc=80, target=100), rate(at(2, 32), soc=70, target=100)
check(behind > on_time, 'a pack that fell behind is asked for more', f'{behind} W behind vs {on_time} W on time')
print('\n  writing the rate:')

def setpoints(seq):
    return [data['value'] for _, target, data in seq if target == SETP]
wanted = rate(at(0, 32), soc=28, target=70)
started = setpoints(calls(at(0, 32), soc=28, target=70, mode='standby'))
check(started == [wanted] and wanted != 1100, 'starting a charge writes the DYNAMIC rate once', f'{started} vs {wanted}')
check(setpoints(calls(at(0, 32), soc=28, target=70, setpoint=wanted - 50)) == [], 'a 50 W drift is left alone')
check(setpoints(calls(at(0, 32), soc=28, target=70, setpoint=wanted - 70)) == [wanted], 'a 70 W drift is followed')
print('\n  closed loop (the rule driving the plant, 10-minute ticks):')

def run_night(start, target, eff=1.0):
    soc = float(start)
    t = 0.0
    ticks = []
    while t < 296.0 and soc < target:
        w = rate(at(0, 32) + dt.timedelta(minutes=t), soc=soc, target=target)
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

def stands_down(seq):
    return any((data.get('option') == 'standby' for _, _, data in seq))

def starts_charge(seq):
    return any((data.get('option') == 'charge' for _, _, data in seq))
for trig in ('target_reached', 'check_loop'):
    seq = calls(at(4, 20), trig, soc=100, target=100)
    check(not stands_down(seq), f'100% target reached ({trig}): stays in charge mode')
    seq = calls(at(4, 20), trig, soc=70, target=70)
    check(stands_down(seq), f'70% target reached ({trig}): still goes to standby')
check(stands_down(calls(at(5, 28), 'safety_cutoff', soc=100, target=100)), 'the 05:28 cutoff still stands a full pack down')
check(starts_charge(calls(at(4, 40), soc=100, target=100, mode='standby')), 'a full pack left in standby resumes its hold')
check(not starts_charge(calls(at(4, 40), soc=70, target=70, mode='standby')), 'a 70% pack at target stays in standby')
# The start-up script runs this with automation.trigger, which gives no trigger id.
check(starts_charge(run(doc, states(soc=40, target=100, mode='standby'), now=at(2, 0))), 'resumes when run by the start-up script')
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
