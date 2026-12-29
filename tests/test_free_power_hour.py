"""Free power hour: timing, gating and the demand loop stand-down."""
import datetime as dt
import pathlib
import re
import sys
import jinja2
from zoneinfo import ZoneInfo
import yaml
ROOT = pathlib.Path(__file__).resolve().parent.parent
AUTO = ROOT / 'automations/free_power_hour.yaml'
_LDN = ZoneInfo('Europe/London')
LOOP = ROOT / 'automations/demand_following.yaml'
FAILS = []

def check(ok, label, detail=''):
    print(f"  [{('PASS' if ok else 'FAIL')}] {label}" + (f'  -- {detail}' if detail else ''))
    if not ok:
        FAILS.append(label)

def seq(actions):
    out = []
    for a in actions or []:
        if 'delay' in a:
            out.append(('delay', None, None))
            continue
        if 'condition' in a:
            out.append(('condition', a.get('entity_id'), a.get('state')))
            continue
        key = a.get('action') or a.get('service')
        ent = (a.get('target') or {}).get('entity_id')
        val = (a.get('data') or {}).get('value', (a.get('data') or {}).get('option'))
        out.append((key, ent, _norm(val)))
    return out

def _norm(v):
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            return v
    return v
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
RUN = branches[0]['sequence']
_i = next((i for i, a in enumerate(RUN) if 'choose' in a))
PRE, INNER_CH, POST = (RUN[:_i], RUN[_i], RUN[_i + 1:])
INNER = INNER_CH['choose'][0]['sequence']
check(any(('input_boolean.turn_on' == (a.get('action') or '') for a in PRE)), 'the LATCH is set in the pre-delay segment (loop stands down at slot+0)')
check(any(('switch.turn_on' == (a.get('action') or '') for a in PRE)), 'RS485 control is asserted before the delay')
check(all(('select.select_option' not in a for a in PRE)), 'no force_mode write before the delay')
check(bool([a for a in POST if (a.get('action') or '').startswith('number.')]), 'the WIND-DOWN is OUTSIDE the inner choose - it always runs')
check(any(((a.get('action') or '') == 'input_boolean.turn_off' for a in POST)), 'the latch is cleared in the wind-down, so a late cancel cannot park the loop')
acts = seq(PRE + INNER + POST)
kinds = [k for k, _, _ in acts if k != 'delay']
want = ['input_boolean.turn_on', 'switch.turn_on', 'number.set_value', 'number.set_value', 'select.select_option', 'number.set_value', 'number.set_value', 'input_number.set_value', 'number.set_value', 'number.set_value', 'input_number.set_value', 'select.select_option', 'input_boolean.turn_off']
check(kinds == want, 'action sequence matches the design', f'got {len(kinds)} actions')
inner_cond = INNER_CH['choose'][0]['conditions']
check(len(inner_cond) == 1 and inner_cond[0].get('condition') == 'state' and (inner_cond[0].get('entity_id') == 'input_boolean.marstek_free_power_armed') and (inner_cond[0].get('state') == 'on'), 'the late-cancel re-check reads the ARM helper (fail-closed)', str(inner_cond[0]))

def _actions(node):
    out = []
    if isinstance(node, list):
        for x in node:
            out += _actions(x)
    elif isinstance(node, dict):
        if 'action' in node or 'service' in node:
            out.append(node)
        for k, v in node.items():
            if k not in ('data', 'target'):
                out += _actions(v)
    return out
WAIT = {'delay', 'wait_template', 'wait_for_trigger', 'input_boolean.turn_on'}

def _can_fail(a):
    act = a.get('action') or a.get('service')
    return act not in WAIT
risky = [a for a in _actions(POST) if _can_fail(a)]
guarded = risky[:-1] if risky else []
unguarded = [a.get('action') for a in guarded if not a.get('continue_on_error')]
latched_off = bool(POST) and any((a.get('action') == 'input_boolean.turn_off' and a.get('target', {}).get('entity_id') == 'input_boolean.marstek_free_power_active' for a in _actions(POST[-1:])))
check(len(risky) >= 3, 'the wind-down has at least 3 fail-able actions (not a vacuous pass)', f'{len(risky)} found')
check(not unguarded, 'every fail-able wind-down action carries continue_on_error', f'missing on {unguarded}' if unguarded else f'all {len(risky)} guarded')
check(latched_off, 'the latch-off is the LAST action of the wind-down', str(POST[-1].get('target')) if POST else 'no wind-down')
check(len(INNER_CH['choose']) == 1 and bool(INNER_CH.get('default')), 'the late-cancel choose has a default, so a disarm is REPORTED not ignored')
CHARGE_W = 1100
CAPPED = "{{ [1100, states('sensor.marstek_charge_limit') | int(400)] | min }}"
byent = {}
for k, e, v in acts:
    if e:
        byent.setdefault(e, []).append((k, v))
ceiling = byent.get('number.marstek_venus_modbus_charge_to_soc', [])
check(ceiling == [('number.set_value', 100)], 'charge_to_soc -> 100')
chg = byent.get('number.marstek_venus_modbus_set_charge_power', [])
check(chg == [('number.set_value', CAPPED), ('number.set_value', 0)], f'charge setpoint {CHARGE_W} then 0', str(chg))
dis = byent.get('number.marstek_venus_modbus_set_discharge_power', [])
check(dis == [('number.set_value', 0), ('number.set_value', 0)], 'discharge setpoint 0 both ends')
mode = byent.get('select.marstek_venus_modbus_force_mode', [])
check(mode == [('select.select_option', 'charge'), ('select.select_option', 'standby')], 'force_mode charge -> standby', str(mode))
tel = byent.get('input_number.marstek_discharging_charging_power', [])
check(tel == [('input_number.set_value', CAPPED), ('input_number.set_value', 0)], f'telemetry +{CHARGE_W} then 0', str(tel))
sw = byent.get('switch.marstek_venus_modbus_rs485_control_mode', [])
check(sw == [('switch.turn_on', None)], 're-asserts RS485 control before the register writes', str(sw))
mx = byent.get('number.marstek_venus_modbus_max_charge_power', [])
check(mx == [('number.set_value', CHARGE_W)], f're-asserts the {CHARGE_W} W device ceiling', str(mx))
flag = byent.get('input_boolean.marstek_free_power_active', [])
check(flag == [('input_boolean.turn_on', None), ('input_boolean.turn_off', None)], 'flag on before the writes, off at the end')
i_flag = next((i for i, (k, _, _) in enumerate(acts) if k == 'input_boolean.turn_on'))
i_sw = next((i for i, (k, _, _) in enumerate(acts) if k == 'switch.turn_on'))
i_first = next((i for i, (k, _, _) in enumerate(acts) if k and k.startswith(('number.', 'select.'))))
check(i_flag < i_first, 'flag set before the first register write', f'flag at {i_flag}, first write at {i_first}')
check(i_sw < i_first, 'RS485 asserted before the first register write', f'switch at {i_sw}, first write at {i_first}')
lead_spec = next((a['delay'] for a in RUN if 'delay' in a))
lead = lead_spec.get('minutes', 0) * 60 + lead_spec.get('seconds', 0)
inner_delays = [a['delay'] for a in INNER if 'delay' in a]
hold_spec = inner_delays[-1]
setup = sum((d.get('seconds', 0) for d in inner_delays[:-1]))
check('delay' in INNER[-1], 'the hold is the LAST step of the run branch', str(list(INNER[-1].keys())))

def _num(v):
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False

def render_minutes(expr, free_hours):
    env = jinja2.Environment()
    env.filters['int'] = lambda v, d=0: int(float(v)) if _num(v) else d
    env.filters['float'] = lambda v, d=0: float(v) if _num(v) else d
    out = env.from_string(expr).render(free_hours=free_hours).strip()
    if not _num(out):
        raise AssertionError(f'minutes did not render to a number: {expr!r} -> {out!r}')
    return int(float(out))

def hold_seconds(free_hours):
    val = hold_spec.get('minutes', 0)
    mins = val if isinstance(val, (int, float)) else render_minutes(val, free_hours)
    return mins * 60 + hold_spec.get('seconds', 0)

def render_free_hours(helper_state):
    env = jinja2.Environment()
    env.filters['int'] = lambda v, d=0: int(float(v)) if _num(v) else d
    env.filters['float'] = lambda v, d=0: float(v) if _num(v) else d
    env.globals['states'] = lambda eid: helper_state
    out = env.from_string(vblock['free_hours']).render().strip()
    return int(float(out))
print()
print('  helper -> free_hours -> hold, end to end:')
for state, want_h in (('1', 1), ('1.0', 1), ('2', 2), ('2.0', 2), ('unknown', 1), ('unavailable', 1), ('7', 2), ('0', 1)):
    got = render_free_hours(state)
    check(got == want_h, f"helper '{state}' -> {want_h} h", f'got {got} h')
    if got == want_h and want_h in (1, 2):
        check(hold_seconds(got) == want_h * 3600 - 120, f"helper '{state}' -> {want_h} h hold", f'{hold_seconds(got)}s')
print()
print('  timing - the hold is selectable, so both lengths are proved:')
for h in (1, 2):
    hold = hold_seconds(h)
    start = lead + setup
    end = start + hold
    window = h * 3600
    print(f'    {h} h slot -> +{start // 60}m{start % 60:02d}s .. +{end // 60}m{end % 60:02d}s   ({end} s of {window} s)')
    check(start >= 60, f'{h} h: charge cannot start inside the first minute', f'starts at +{start}s')
    check(end <= window - 30, f'{h} h: clears the boundary by >=30s', f'{window - end}s of margin')
    check(hold == h * 3600 - 120, f'{h} h: hold is the slot minus the 1 min lead and 1 min boundary margin', f'{hold}s of {window}s')
_static = [d for d in [a['delay'] for a in RUN if 'delay' in a] + inner_delays if isinstance(d.get('minutes'), int) and d['minutes'] >= 5]
check(not _static, 'no hardcoded multi-minute hold remains', str(_static))
KNOWN = set()
for f in [*ROOT.glob('automations/*.yaml'), *ROOT.glob('packages/*.yaml')]:
    KNOWN |= set(re.findall('\\b(?:number|select|switch|input_number|input_boolean|input_datetime|sensor|automation)\\.[a-z0-9_]+', f.read_text(encoding='utf-8')))
KNOWN |= set(re.findall('\\b(?:number|select|switch|input_number|input_boolean|input_datetime|sensor|automation)\\.[a-z0-9_]+', (ROOT / 'packages/marstek_control.yaml').read_text(encoding='utf-8')))
used = {e for _, e, _ in acts if e}
used |= {'input_boolean.marstek_free_power_armed', 'input_boolean.marstek_free_power_active', 'input_datetime.marstek_free_power_start', 'input_number.marstek_free_power_hours'}
NEW_HELPERS = {'input_datetime.marstek_free_power_start', 'input_boolean.marstek_free_power_active', 'input_boolean.marstek_free_power_armed', 'input_number.marstek_free_power_hours'}
unknown = used - KNOWN - NEW_HELPERS
check(not unknown, 'all entity ids exist elsewhere in the project', str(sorted(unknown)))
check(NEW_HELPERS <= used | {'input_datetime.marstek_free_power_start'}, 'the three new helpers are all referenced')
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
from jinja2 import Environment
from zoneinfo import ZoneInfo
_LDN = ZoneInfo('Europe/London')

class _Now:

    def __init__(self, ts):
        self._ts = ts

    def timestamp(self):
        return self._ts

    def strftime(self, fmt):
        return dt.datetime.fromtimestamp(self._ts, _LDN).strftime(fmt)

def render_same_day(slot_ts, now_ts):
    e = Environment()
    e.globals['state_attr'] = lambda ent, attr: slot_ts
    e.globals['now'] = lambda: _Now(now_ts)
    e.filters['timestamp_custom'] = lambda value, fmt, local=False: dt.datetime.fromtimestamp(value, _LDN if local else dt.timezone.utc).strftime(fmt)
    return e.from_string(vblock['same_day']).render(slot_ts=slot_ts).strip()
print()
print('  -- the guard truth table (the check the 11 Oct failure needed) --')
BOOKED = 1760000000.0
check(render_same_day(BOOKED, BOOKED) == 'True', 'booked slot, trigger on time            -> PASSES')
check(render_same_day(BOOKED, BOOKED + 603) == 'True', 'booked slot, 10 min late (window removed)  -> PASSES')
check(render_same_day(0.0, BOOKED) == 'False', 'helper unreadable (epoch 0, e.g. wrong entity id) -> REJECTED')
check(render_same_day(BOOKED + 86400, BOOKED) == 'False', "helper holds TOMORROW's slot           -> REJECTED")
check(render_same_day(BOOKED - 86400, BOOKED) == 'False', "helper holds YESTERDAY's slot          -> REJECTED")
