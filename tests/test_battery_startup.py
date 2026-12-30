"""The start-up routine sets up one battery at a time.

Battery A must be left exactly as before. Battery B is put under control and
stood by, without touching A, the shared target helper or the overnight charge.
"""
import datetime as dt
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ha_stub as ha
from ha_run import device, run

ROOT = pathlib.Path(__file__).resolve().parent.parent
A, B = 'marstek_venus_modbus', 'garage_marstek_battery_b'
HELPER = ('input_number.set_value', 'input_number.marstek_discharging_charging_power', {'value': 0})
OVERNIGHT = ('automation.trigger', 'automation.marstek_overnight_tou_charge', {})
NIGHT = dt.datetime(2026, 12, 29, 2, 0, tzinfo=ha.LDN)
DAY = dt.datetime(2026, 12, 29, 12, 0, tzinfo=ha.LDN)
fails = []


def check(ok, name, detail=''):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f'   -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


def load(path):
    return yaml.safe_load((ROOT / path).read_text(encoding='utf-8'))


def steps(unit):
    switch = ('switch.turn_on', f'switch.{unit}_rs485_control_mode', {})
    limits = [('number.set_value', f'number.{unit}_max_charge_power', {'value': 1100}),
              ('number.set_value', f'number.{unit}_max_discharge_power', {'value': 600})]
    full = ('number.set_value', f'number.{unit}_charge_to_soc', {'value': 100})
    zero = [('number.set_value', f'number.{unit}_set_charge_power', {'value': 0}),
            ('number.set_value', f'number.{unit}_set_discharge_power', {'value': 0})]
    standby = ('select.select_option', f'select.{unit}_force_mode', {'option': 'standby'})
    return [switch] + limits, full, zero, standby


def states(unit, calibrating=False, ceiling='100'):
    return {'input_boolean.marstek_battery_calibration_active': 'on' if calibrating else 'off',
            'sensor.marstek_charge_limit': '1100', f'number.{unit}_charge_to_soc': ceiling}


startup = load('scripts/battery_startup.yaml')


def boot(unit, now=DAY, refuse=(), **kwargs):
    return run(startup, states(unit, **kwargs), refuse=refuse, now=now, fields={'unit': unit})


print('Battery A is set up as before:')
init, full, zero, standby = steps(A)
calibration = [full, zero[1], ('select.select_option', f'select.{A}_force_mode', {'option': 'charge'}),
               ('number.set_value', f'number.{A}_set_charge_power', {'value': 1100})]
for name, expected, got in (
        ('calibration armed', init + calibration, boot(A, calibrating=True)),
        ('cheap window: stood down, overnight charge restarted', init + zero + [HELPER, standby, OVERNIGHT],
         boot(A, now=NIGHT)),
        ('day, ceiling already 100', init + zero + [HELPER, standby], boot(A)),
        ('day, ceiling below 100', init + [full, standby] + zero + [HELPER, standby], boot(A, ceiling='80'))):
    check(got == expected, name, '' if got == expected else str(got))

print('\nBattery B is stood by, and nothing of A\'s is touched:')
init, full, zero, standby = steps(B)
for name, expected, got in (
        ('calibration armed for A', init + zero + [standby], boot(B, calibrating=True)),
        ('cheap window: stood down, overnight charge restarted', init + zero + [standby, OVERNIGHT],
         boot(B, now=NIGHT)),
        ('day, ceiling already 100', init + zero + [standby], boot(B)),
        ('day, ceiling below 100', init + [full, standby] + zero + [standby], boot(B, ceiling='50')),
        ('cheap window, ceiling below 100: left for the overnight charge', init + zero + [standby, OVERNIGHT],
         boot(B, now=NIGHT, ceiling='50')),
        ('after the 05:28 stop: restored', init + [full, standby] + zero + [standby],
         boot(B, now=NIGHT.replace(hour=5, minute=28, second=30), ceiling='50'))):
    check(got == expected, name, '' if got == expected else str(got))

class AnswersLate:
    """Charge to SoC is unreadable when the script starts and answers while it waits."""

    def __init__(self, unit):
        self.unit = unit

    def now(self):
        return DAY

    def passes(self, states, duration, until=None):
        if until:
            states[f'number.{self.unit}_charge_to_soc'] = ha.St('50')
        return bool(until) and until()


for unit, letter in ((A, 'A'), (B, 'B')):
    init, full, zero, standby = steps(unit)
    got = run(startup, states(unit, ceiling='unavailable'), clock=AnswersLate(unit), fields={'unit': unit})
    check(got[len(init):len(init) + 2] == [full, standby], f'Battery {letter}: a late Charge to SoC is still restored',
          str(got))

print('\nwrites that would start a charge, or be refused:')
# A write starts a charge, so it is only made when the value needs changing.
for unit, letter in ((A, 'A'), (B, 'B')):
    for ceiling in ('100', 'unavailable', 'unknown'):
        got = boot(unit, ceiling=ceiling)
        check(bool(got) and not any(t == f'number.{unit}_charge_to_soc' for _, t, _ in got),
              f'Battery {letter}: Charge to SoC {ceiling} is not written')
for unit, letter in ((A, 'A'), (B, 'B')):
    for label, when in (('day', DAY), ('night', NIGHT)):
        normal = boot(unit, now=when, ceiling='80')
        for _, target, _ in device(normal):
            got = boot(unit, now=when, ceiling='80', refuse=(target,))
            check(bool(normal) and got == normal, f'Battery {letter}, {label}: {target} refused, the rest still runs',
                  f'{len(got)} of {len(normal)} actions ran')
check(startup['mode'] == 'parallel', 'one battery cannot hold up the other', startup['mode'])
check('unit' in startup.get('fields', {}), 'the battery is a named field')

print('\non Home Assistant start:')
trigger = load('automations/startup_limits.yaml')
got = run(trigger, {})
expected = [('script.turn_on', 'script.marstek_battery_startup', {'variables': {'unit': unit}}) for unit in (A, B)]
check(got == expected, 'both batteries are set up, without waiting on each other', str(got))
check(trigger['triggers'] == [{'trigger': 'homeassistant', 'event': 'start'}], 'runs at start only')

print()
if fails:
    print(f'FAILED ({len(fails)})')
    sys.exit(1)
print('ALL CHECKS PASSED')
