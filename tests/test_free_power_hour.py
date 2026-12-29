"""Free power hour: timing, gating and the demand loop stand-down."""
import datetime as dt
import pathlib
import sys
import jinja2
from zoneinfo import ZoneInfo
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from world import LIMIT, FreeWindow
ROOT = pathlib.Path(__file__).resolve().parent.parent
AUTO = ROOT / 'automations/free_power_hour.yaml'
_LDN = ZoneInfo('Europe/London')
LOOP = ROOT / 'automations/demand_following.yaml'
FAILS = []

def check(ok, label, detail=''):
    print(f"  [{('PASS' if ok else 'FAIL')}] {label}" + (f'  -- {detail}' if detail else ''))
    if not ok:
        FAILS.append(label)

def _num(v):
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


print('=' * 84)
print('FREE POWER HOUR - verification')
print('=' * 84)
doc = yaml.safe_load(AUTO.read_text(encoding='utf-8'))
trig = doc['triggers']
check(len(trig) == 1 and trig[0]['trigger'] == 'time', 'single time trigger')
check(trig[0]['at'] == 'input_datetime.marstek_free_power_start', 'trigger reads the start helper', str(trig[0]['at']))
chooser = next((a for a in doc['actions'] if 'choose' in a))
branches = chooser['choose']
default = chooser.get('default', [])
vblock = next((a['variables'] for a in doc['actions'] if 'variables' in a))
check("state_attr('input_datetime.marstek_free_power_start', 'timestamp')" in vblock.get('slot_ts', ''), "guard reads the helper's timestamp ATTRIBUTE, not its state string", vblock.get('slot_ts', '')[:70])
check('as_timestamp(states(' not in str(vblock), 'no as_timestamp(states(...)) anywhere in the gate')
check('input_number.marstek_free_power_hours' in str(vblock.get('free_hours', '')), 'the duration helper is read into a variable', str(vblock.get('free_hours', ''))[:80])
check(len(branches) == 1, 'one run branch in the choose', f'got {len(branches)}')
gate = branches[0]['conditions'][0].get('value_template', '')
check('armed' in gate and 'active' in gate and ('same_day' in gate), 'run branch requires armed AND not active AND same_day', gate[:80])
check(bool(default), 'choose has a default branch - a rejection cannot be silent')
notif = default[0] if default else {}
check(notif.get('action') == 'persistent_notification.create', 'the default branch RAISES A NOTIFICATION', str(notif.get('action')))
msg = (notif.get('data') or {}).get('message', '')
check('slot_state' in msg and 'slot_ts' in msg and ('armed' in msg) and ('active' in msg), 'the notification quotes every input it rejected on')

# -- what one battery ("A only") is actually sent
def window(helper='1'):
    w = FreeWindow(doc, 'marstek_venus_modbus', 'marstek_venus_modbus')
    w.values['input_number.marstek_free_power_hours'] = helper
    return w


A_ = 'number.marstek_venus_modbus_'
MODE = 'select.marstek_venus_modbus_force_mode'
TELEMETRY = 'input_number.marstek_discharging_charging_power'
LATCH = 'input_boolean.marstek_free_power_active'
WANT = [(LATCH, 'on'), ('switch.marstek_venus_modbus_rs485_control_mode', 'on'), (A_ + 'charge_to_soc', '100'),
        (A_ + 'set_discharge_power', '0'), (MODE, 'charge'), (A_ + 'max_charge_power', '1100'),
        (A_ + 'set_charge_power', '1100'), (TELEMETRY, '1100'), (A_ + 'set_charge_power', '0'),
        (A_ + 'set_discharge_power', '0'), (TELEMETRY, '0'), (MODE, 'standby'), (LATCH, 'off')]
w = window().fire()
sent = [(target, value) for _, target, value in w.log]
check(sent == WANT, 'one battery: the writes, in order', str(sent))
when = {(target, value): t for t, target, value in w.log}
check(when[(LATCH, 'on')] == 0, 'the LATCH is set at once (the loop stands down at slot+0)')
check(all(t >= 60 for t, target, _ in w.log if target.startswith(('number.', 'select.'))),
      'no battery register is written during the one-minute lead')
w = window()
w.values[LIMIT['marstek_venus_modbus']] = '400'
w.fire()
check(any(target == A_ + 'set_charge_power' and v == '400' for _, target, v in w.log),
      'the charge is capped by the temperature limit')

print()
print('  helper -> window length, end to end:')
for state, want_h in (('1', 1), ('1.0', 1), ('2', 2), ('2.0', 2), ('unknown', 1), ('unavailable', 1), ('7', 2), ('0', 1)):
    last = window(state).fire().log[-1][0]
    check(last == want_h * 3600 - 58, f"helper '{state}' -> wound down a minute before {want_h} h ends", f'+{last}s')

print()
print('  nothing can leave the latch set:')


def device_steps(node):
    if isinstance(node, list):
        return [s for x in node for s in device_steps(x)]
    if not isinstance(node, dict):
        return []
    own = [node] if str(node.get('action', '')).split('.')[0] in ('number', 'select', 'switch', 'input_number') else []
    return own + [s for k, v in node.items() if k not in ('data', 'target') for s in device_steps(v)]


steps = device_steps(doc['actions'])
check(len(steps) >= 10, 'there are device writes to check', str(len(steps)))
unguarded = [s['action'] for s in steps if not s.get('continue_on_error')]
check(not unguarded, 'every device write carries continue_on_error', str(unguarded))
check(doc['actions'][-1]['choose'][0]['sequence'][-1]['target']['entity_id'] == LATCH,
      'the latch-off is the LAST step of the run')

loop = yaml.safe_load(LOOP.read_text(encoding='utf-8'))
gate = [c for c in loop['conditions'] if c.get('condition') == 'template' and 'marstek_free_power_active' in str(c.get('value_template', ''))]
check(len(gate) == 1, 'demand loop has exactly one free-power gate condition')
check(len(loop['conditions']) >= 4, 'loop still has its other conditions', f"{len(loop['conditions'])} total")
TMPL = gate[0]['value_template'] if gate else ''

def render(flag, t_off_min, armed='on', slot_day=0, hours='1'):
    now = dt.datetime(2026, 9, 27, 14, 30, 0, tzinfo=dt.timezone.utc)
    t = (now + dt.timedelta(days=slot_day)).timestamp() + t_off_min * 60

    def states(eid):
        return {'input_boolean.marstek_free_power_active': flag, 'input_boolean.marstek_free_power_armed': armed, 'input_number.marstek_free_power_hours': hours, 'input_datetime.marstek_free_power_start': t}.get(eid, 'unknown')

    def as_ts(v, default=0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    class _N:

        def timestamp(self):
            return now.timestamp()

        def strftime(self, fmt):
            return now.strftime(fmt)
    print()
    env = jinja2.Environment()
    env.filters['abs'] = abs
    env.filters['int'] = lambda v, d=0: int(float(v)) if _num(v) else d
    env.filters['float'] = lambda v, d=0: float(v) if _num(v) else d
    env.filters['timestamp_custom'] = lambda value, fmt, local=False: dt.datetime.fromtimestamp(value, _LDN if local else dt.timezone.utc).strftime(fmt)
    env.globals['is_state'] = lambda eid, st: states(eid) == st
    out = env.from_string(TMPL).render(states=states, now=lambda: _N(), as_timestamp=as_ts)
    return out.strip().lower() == 'true'
cases = [('loop RUNS  - nothing booked (helper unknown)', 'off', +10, 'on', 0, '1', True), ('loop RUNS  - BOOKED + ARMED but the hour FAILED (latch off)', 'off', -30, 'on', 0, '1', True), ('loop RUNS  - booked + armed, slot is NOW, latch not yet set', 'off', 0, 'on', 0, '1', True), ('loop GATED - latch on, mid-hour (1 h slot)', 'on', -30, 'on', 0, '1', False), ('loop RUNS  - latch STALE, slot was 70 min ago (1 h slot)', 'on', -70, 'on', 0, '1', True), ('loop RUNS  - booked TOMORROW, latch on but out of window', 'on', -30, 'on', +1, '1', True), ('loop GATED - 2 h slot, latch on, 30 min in', 'on', -30, 'on', 0, '2', False), ('loop GATED - 2 h slot, latch on, 70 min in (still charging)', 'on', -70, 'on', 0, '2', False), ('loop GATED - 2 h slot, latch on, 120 min in (wind-down pending)', 'on', -120, 'on', 0, '2', False), ('loop GATED - 2 h slot, latch on, 124 min in (last minute)', 'on', -124, 'on', 0, '2', False), ('loop RUNS  - 2 h slot, latch STALE at 130 min', 'on', -130, 'on', 0, '2', True), ('loop GATED - helper unreadable, 30 min in (defaults to 1 h)', 'on', -30, 'on', 0, 'unknown', False), ('loop RUNS  - helper unreadable, 70 min in (defaults to 1 h)', 'on', -70, 'on', 0, 'unknown', True)]
print('  demand loop gate truth table:')
for label, flag, off, armed, day, hours, expect in cases:
    got = render(flag, off, armed=armed, slot_day=day, hours=hours)
    check(got == expect, label, f"expected {('runs' if expect else 'gated')}")
guard = vblock['same_day']
DAY = dt.timedelta(days=1)

def guard_ok(helper, now, armed='on', active='off'):
    ts = 0.0 if helper is None else helper.timestamp()

    class _N:

        def timestamp(self):
            return now.timestamp()

        def strftime(self, fmt):
            return now.strftime(fmt)
    env = jinja2.Environment()
    env.filters['abs'] = abs
    env.filters['timestamp_custom'] = lambda value, fmt, local=False: dt.datetime.fromtimestamp(value, _LDN if local else dt.timezone.utc).strftime(fmt)
    env.globals['state_attr'] = lambda ent, attr: ts
    env.globals['now'] = lambda: _N()
    same_day = env.from_string(vblock['same_day']).render(slot_ts=ts).strip() == 'True'
    return bool(armed == 'on' and active != 'on' and same_day)
T = dt.datetime(2026, 9, 27, 14, 0, 0, tzinfo=dt.timezone.utc)
gcases = [('runs  - booked today, fired on time', T, T, True), ('runs  - booked today, fired 3 min late', T, T + dt.timedelta(minutes=3), True), ('runs  - booked today, fired 10 min late (no longer blocked)', T, T + dt.timedelta(minutes=10), True), ("BLOCK - helper holds YESTERDAY's slot", T - DAY, T, False), ("BLOCK - helper holds TOMORROW's slot", T + DAY, T, False), ('BLOCK - helper never set (unknown)', None, T, False)]
print()
print("  automation guard truth table (the 'fires the next day' case):")
for label, helper, now, expect in gcases:
    got = guard_ok(helper, now)
    check(got == expect, label, f"expected {('proceed' if expect else 'blocked')}")
print()
print('  full run decision - armed AND in-window AND not already active:')

def run_decision(armed, helper, now, active):
    return guard_ok(helper, now, armed=armed, active=active)
T2 = dt.datetime(2026, 9, 27, 14, 0, 0, tzinfo=dt.timezone.utc)
acases = [('RUNS  - armed, trigger fired on time, not active', 'on', T2, T2 + dt.timedelta(seconds=5), 'off', True), ('BLOCK - armed switched OFF (the last-minute cancel)', 'off', T2, T2 + dt.timedelta(seconds=5), 'off', False), ('BLOCK - armed unknown (fail-closed)', 'unknown', T2, T2 + dt.timedelta(seconds=5), 'off', False), ('BLOCK - armed, but already active', 'on', T2, T2 + dt.timedelta(seconds=5), 'on', False), ('RUNS  - armed, trigger fired 10 min late but SAME DAY', 'on', T2, T2 + dt.timedelta(minutes=10), 'off', True), ("BLOCK - armed, but yesterday's slot", 'on', T2, T2 + DAY, 'off', False)]
for label, armed, helper, now, active, expect in acases:
    got = run_decision(armed, helper, now, active)
    check(got == expect, label, f"expected {('proceed' if expect else 'blocked')}")
print()
print('=' * 84)
if FAILS:
    print(f'FAILED ({len(FAILS)}): ' + '; '.join(FAILS))
    sys.exit(1)
print('ALL CHECKS PASSED')
print('=' * 84)
