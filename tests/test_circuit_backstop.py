"""The two batteries share one 16 A circuit: together they must not charge above 1600 W.

Each battery has a claim sensor (what it is, or may be, drawing from the grid) and the
backstop cuts charging when the two claims add up to more than the circuit limit.
"""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import notices, render, run
from world import A, B, NAMES, World

ROOT = pathlib.Path(__file__).resolve().parent.parent
CLAIM = {A: 'sensor.marstek_battery_a_charge_claim', B: 'sensor.marstek_battery_b_charge_claim'}
AC = 'sensor.{}_ac_power'
START = dt.datetime(2026, 12, 30, 1, 0, tzinfo=ha.LDN)
SHORT = 3  # measured AC draw sits this far under the setpoint
fails = []


def check(ok, name, detail=''):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f'   -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


package = yaml.safe_load((ROOT / 'packages/marstek_control.yaml').read_text(encoding='utf-8'))
SENSORS, TRIGGERS = {}, {}
for block in package['template']:
    for sensor in block.get('sensor', []):
        SENSORS[sensor.get('default_entity_id')] = sensor
        TRIGGERS[sensor.get('default_entity_id')] = block.get('triggers', [])
backstop = yaml.safe_load((ROOT / 'automations/circuit_backstop.yaml').read_text(encoding='utf-8'))


class Circuit(World):
    """Both batteries with their AC draw, and the claim sensors following every change."""

    def __init__(self, primary=A, secondary=B):
        super().__init__(primary, secondary)
        self.time, self.events = START, []
        self.ceiling_charge, self.refusing = set(), set()
        self.excess = {A: 0, B: 0}  # draw above the usual, in watts
        for unit in (A, B):
            self.values[AC.format(unit)] = '0'
            self.values[CLAIM[unit]] = '0'

    def claim(self, unit):
        states = ha.build_state(self.values)
        this = ha.St(self.values[CLAIM[unit]])
        return float(render(SENSORS[CLAIM[unit]]['state'], dict(ha.make_ctx(states), this=this)))

    def follow(self, unit):
        """The unit's draw, then its claim, after anything about it changes."""
        if self.values[f'select.{unit}_force_mode'] == 'unavailable':
            pass
        else:
            by_setpoint = self.charging(unit)
            watts = 1066 if unit in self.ceiling_charge else \
                round(self.get(unit, 'charge_w')) - SHORT + self.excess[unit] if by_setpoint else 0
            super().put(AC.format(unit), -watts)
        super().put(CLAIM[unit], round(self.claim(unit)))

    def put(self, entity, value):
        super().put(entity, value)
        for unit in (A, B):
            if unit in entity and not entity.startswith('sensor.marstek_battery'):
                if entity == f'select.{unit}_force_mode' and str(value) == 'standby':
                    self.ceiling_charge.discard(unit)
                self.follow(unit)

    # -- what a test sets up
    def charge(self, unit, watts):
        self.set(unit, mode='charge', charge_w=watts)

    def charge_to_soc(self, unit, rs485='on'):
        """Charging with Force Mode on standby and no setpoint: only a standby stops it."""
        self.ceiling_charge.add(unit)
        self.set(unit, rs485=rs485)

    def drop(self, unit):
        for entity in (f'select.{unit}_force_mode', f'number.{unit}_set_charge_power',
                       f'switch.{unit}_rs485_control_mode', AC.format(unit)):
            super().put(entity, 'unavailable')
        super().put(CLAIM[unit], round(self.claim(unit)))

    def total(self):
        return sum(float(self.values[CLAIM[u]]) for u in (A, B))

    # -- the clock and the writes
    def now(self):
        return self.time

    def passes(self, states, duration, until=None):
        self.live = states
        self.time += dt.timedelta(seconds=duration)
        while self.events and self.events[0][0] <= (self.time - START).total_seconds():
            self.events.pop(0)[1](self)
        return bool(until) and until()

    def apply(self, states, action, target, data):
        if target is None or any(unit in target for unit in self.refusing):
            return
        self.live = states
        value = {'turn_on': 'on', 'turn_off': 'off'}.get(action.split('.')[1]) \
            or data.get('value', data.get('option'))
        self.writes.append((action, target, str(value)))
        self.put(target, value)

    def fire(self):
        self.writes = []
        refuse = tuple(f'{d}.{u}_{n}' for u in self.refusing for d, n in
                       (('number', 'set_charge_power'), ('select', 'force_mode'),
                        ('switch', 'rs485_control_mode')))
        calls = run(backstop, self.values, refuse=refuse, on_call=self.apply, clock=self)
        self.notes = notices(calls)
        return self


def sent(world, unit):
    return [(t.split('.')[1].replace(unit + '_', ''), v) for _, t, v in world.wrote_to(unit)]


def told(world, unit):
    return any(f'Battery {NAMES[unit]}' in n.get('title', '') for n in world.notes)


LOWERED = [('set_charge_power', '500')]
STOPPED = [('set_charge_power', '0'), ('force_mode', 'standby')]

print('what each battery claims of the circuit:')
for unit in (A, B):
    w = Circuit()
    check(w.claim(unit) == 0, f'{NAMES[unit]} idle claims nothing')
    w.charge(unit, 1100)
    check(w.claim(unit) == 1100, f'{NAMES[unit]} at an 1100 W setpoint claims 1100', str(w.claim(unit)))
    w.set(unit, mode='standby')
    check(w.claim(unit) == 0, f'{NAMES[unit]}: a setpoint left in standby claims nothing')
    w.charge_to_soc(unit, rs485='off')
    check(w.claim(unit) == 1066, f'{NAMES[unit]} drawing with no setpoint claims its draw', str(w.claim(unit)))
    for draw, name in ((500, 'discharging'), (-30, 'a 30 W trickle')):
        w = Circuit()
        w.values[AC.format(unit)] = str(draw)
        check(w.claim(unit) == 0, f'{NAMES[unit]}: {name} claims nothing', str(w.claim(unit)))
    w = Circuit()
    w.charge(unit, 500)
    w.drop(unit)
    check(w.claim(unit) == 1100, f'{NAMES[unit]} lost mid-charge is assumed to draw 1100', str(w.claim(unit)))
    w.drop(unit)
    check(w.claim(unit) == 1100, f'{NAMES[unit]} and stays so while it is away')
    w.set(unit, rs485='on', mode='standby', charge_w=0)
    check(w.claim(unit) == 0, f'{NAMES[unit]} back and idle claims nothing again', str(w.claim(unit)))
    w = Circuit()
    w.drop(unit)
    check(w.claim(unit) == 0, f'{NAMES[unit]} lost while idle claims nothing', str(w.claim(unit)))
    watched = {e for t in TRIGGERS[CLAIM[unit]] if t.get('trigger') == 'state' for e in t['entity_id']}
    need = {f'select.{unit}_force_mode', f'number.{unit}_set_charge_power',
            f'switch.{unit}_rs485_control_mode', AC.format(unit)}
    check(watched == need, f'{NAMES[unit]} claim is trigger-based, so it survives a restart', str(watched))

print('\nwithin the limit:')
w = Circuit()
w.charge(A, 1100)
w.charge(B, 500)
check(w.total() == 1600 and w.fire().writes == [] and w.notes == [], '1100 + 500 is left alone')
w.excess[B] = 23
w.follow(B)
check(float(w.values[AC.format(B)]) == -520 and w.total() == 1600 and w.fire().writes == [],
      'and with B drawing 520 at its 500 W setting', str(w.total()))
w.excess[B] = 120
w.follow(B)
check(w.total() == 1717, 'a draw well above the setting counts as drawn', str(w.total()))
w = Circuit()
w.charge(A, 1100)
w.charge(B, 1100)
w.excess[B] = 23
w.follow(B)
w.fire()
check(sent(w, B) == LOWERED, 'B lowered to 500 and drawing 520 is not stopped', str(w.writes))

print('\nover the limit, the battery that is not primary is cut:')
for primary, other in ((A, B), (B, A)):
    w = Circuit(primary, other)
    w.charge(primary, 1100)
    w.charge(other, 1100)
    w.fire()
    check(sent(w, other) == LOWERED and sent(w, primary) == [],
          f'primary {NAMES[primary]}: {NAMES[other]} lowered to 500', str(w.writes))
    check(told(w, other) and not told(w, primary), f'notification names Battery {NAMES[other]}', str(w.notes))
w = Circuit('unavailable', 'unavailable')
w.charge(A, 1100)
w.charge(B, 1100)
check(sent(w.fire(), B) == LOWERED and sent(w, A) == [], 'primary unreadable: B is cut', str(w.writes))

print('\nA only, and B starts a Charge to SoC charge while A charges:')
w = Circuit(A, A)
w.charge(A, 1100)
w.charge_to_soc(B)
w.fire()
check(sent(w, B) == STOPPED and sent(w, A) == [], 'B is stopped, A is not touched', str(w.writes))
check(w.total() == 1100 and told(w, B), 'total back within the limit and B named', str(w.total()))
w = Circuit(A, A)
w.charge(A, 1100)
w.charge_to_soc(B, rs485='off')
w.fire()
check(sent(w, B) == [('rs485_control_mode', 'on')] + STOPPED and sent(w, A) == [],
      'with RS485 off it is turned on so the stop is obeyed', str(w.writes))

print('\nlowering is not enough:')
w = Circuit()
w.charge(A, 1100)
w.charge(B, 1100)
w.ceiling_charge.add(B)
w.follow(B)
w.fire()
check(sent(w, B) == LOWERED + STOPPED and sent(w, A) == [], 'B lowered, then stopped', str(w.writes))

print('\na brief overlap is ignored:')
w = Circuit()
w.charge(A, 1100)
w.charge(B, 1100)
w.events = [(5, lambda world: world.set(B, charge_w=500))]
check(w.fire().writes == [] and w.notes == [], 'gone within 10 s: nothing sent', str(w.writes))

print('\na battery drops offline:')
for gone, stays in ((B, A), (A, B)):
    w = Circuit()
    w.charge(stays, 1100)
    w.charge(gone, 500)
    w.drop(gone)
    w.fire()
    check(sent(w, stays) == LOWERED and sent(w, gone) == [],
          f'{NAMES[gone]} lost mid-charge: {NAMES[stays]} lowered to 500', str(w.writes))
    said = w.notes[0]['message'] if w.notes else ''
    check(f'Battery {NAMES[gone]} cannot be reached' in said and '1100 W' in said,
          'the notification says why', said)
    w.set(stays, charge_w=1100)  # the overnight charge's next check
    check(sent(w.fire(), stays) == LOWERED, f'{NAMES[stays]} raised again: cut again', str(w.writes))
w = Circuit()
w.charge(A, 1100)
w.drop(B)
check(w.fire().writes == [] and w.notes == [], 'an idle battery dropping costs the other nothing')

print('\nthe battery to cut refuses the writes:')
w = Circuit()
w.charge(A, 1100)
w.charge(B, 1100)
w.refusing.add(B)
w.fire()
check(sent(w, A) == LOWERED and told(w, A), 'the primary is lowered instead', str(w.writes))

print('\nnothing can be reached:')
w = Circuit()
w.charge(A, 1100)
w.charge(B, 500)
w.drop(A)
w.drop(B)
w.fire()
check(w.writes == [] and any('still above' in n.get('message', '') for n in w.notes),
      'says it could not bring the total down', str(w.notes))

print('\nwiring:')
kinds = {t['trigger']: t for t in backstop['triggers']}
over = kinds.get('template', {}).get('value_template', '')
w = Circuit()
w.charge(A, 1100)
for watts, want in ((500, False), (1100, True)):
    w.charge(B, watts)
    check(render(over, ha.make_ctx(ha.build_state(w.values))) is want, f'trigger with B at {watts} is {want}')
check(kinds.get('time_pattern', {}).get('minutes') == '/1', 'and an overload is looked for every minute')
check(backstop['mode'] == 'single', 'one run at a time', backstop.get('mode'))

print()
if fails:
    print(f'FAILED ({len(fails)})')
    sys.exit(1)
print('ALL CHECKS PASSED')
