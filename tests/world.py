"""A model of both batteries, for tests that run an automation against two of them.

Every write is applied one at a time, so the model can check after each one that the two
charge setpoints stay within the circuit limit and that neither unit charges while the
other discharges.
"""
import datetime as dt

import ha_stub as ha
from ha_run import notices, run

A, B = "marstek_venus_modbus", "garage_marstek_battery_b"
NAMES = {A: "A", B: "B"}
LIMIT = {A: "sensor.marstek_charge_limit", B: "sensor.garage_marstek_battery_b_charge_limit"}
RECORD = "input_number.marstek_discharging_charging_power"
CIRCUIT_W = 1600
KINDS = {"mode": "select.{}_force_mode", "charge_w": "number.{}_set_charge_power",
         "discharge_w": "number.{}_set_discharge_power", "ceiling": "number.{}_charge_to_soc",
         "soc": "sensor.{}_battery_soc", "rs485": "switch.{}_rs485_control_mode"}
SWITCHED = {"turn_on": "on", "turn_off": "off"}
ARMED = "input_boolean.marstek_free_power_armed"
ACTIVE = "input_boolean.marstek_free_power_active"
SLOT = dt.datetime(2026, 12, 29, 13, 0, tzinfo=ha.LDN)


class World:
    def __init__(self, primary=A, secondary=B):
        self.values = {"sensor.marstek_primary": primary, "sensor.marstek_secondary": secondary,
                       RECORD: "0"}
        for unit in (A, B):
            self.values.update({
                f"switch.{unit}_rs485_control_mode": "on",
                f"sensor.{unit}_battery_soc": "30",
                f"number.{unit}_charge_to_soc": "100",
                f"number.{unit}_max_charge_power": "1100",
                LIMIT[unit]: "1100",
                f"select.{unit}_force_mode": "standby",
                f"number.{unit}_set_charge_power": "0",
                f"number.{unit}_set_discharge_power": "0",
            })
        self.writes, self.broken = [], []
        self.live = None  # the states of a run in progress, so that changes reach it

    def get(self, unit, name):
        value = self.values[KINDS[name].format(unit)]
        return value if name in ("mode", "rs485") else float(value)

    def put(self, entity, value):
        self.values[entity] = str(value)
        if self.live is not None:
            self.live[entity] = ha.St(str(value))

    def set(self, unit, **settings):
        for name, value in settings.items():
            self.put(KINDS[name].format(unit), value)

    def under_control(self, unit):
        """A setpoint left on a unit with RS485 off does nothing."""
        return self.values[f"switch.{unit}_rs485_control_mode"] == "on"

    def charging(self, unit):
        return self.under_control(unit) and self.get(unit, "mode") == "charge" and self.get(unit, "charge_w") > 0

    def discharging(self, unit):
        return self.get(unit, "mode") == "discharge" and self.get(unit, "discharge_w") > 0

    def apply(self, states, action, target, data):
        """One service call, as the run's on_call hook."""
        if target is None:
            return
        value = str(SWITCHED.get(action.split(".")[1]) or data.get("value", data.get("option")))
        self.live = states
        self.put(target, value)
        self.writes.append((action, target, value))
        total = sum(self.get(u, "charge_w") for u in (A, B) if self.under_control(u))
        if total > CIRCUIT_W:
            self.broken.append(f"{total:.0f} W of charge setpoints after {target} = {value}")
        for one, other in ((A, B), (B, A)):
            if self.charging(one) and self.discharging(other):
                self.broken.append(f"{NAMES[one]} charging while {NAMES[other]} discharges")

    def wrote_to(self, unit):
        return [w for w in self.writes if unit in w[1]]


class FreeWindow(World):
    """Both batteries through one free-power window: delays and waits pass time on this clock."""

    def __init__(self, automation, primary=A, secondary=B, hours=1):
        super().__init__(primary, secondary)
        self.automation = automation
        self.values.update({ARMED: "on", ACTIVE: "off", "input_number.marstek_free_power_hours": str(hours),
                            "input_datetime.marstek_free_power_start": "2026-12-29 13:00:00"})
        self.hours, self.time = hours, SLOT
        self.events, self.log, self.notes = [], [], []

    # -- the clock ha_run advances on delays and waits
    def now(self):
        return self.time

    def at(self, offset, change):
        """Make `change(world)` happen this many seconds after the window opens."""
        self.events.append((offset, change))
        self.events.sort(key=lambda event: event[0])

    def passes(self, states, duration, until=None):
        self.live = states
        end = self.time + dt.timedelta(seconds=duration)
        while self.events and SLOT + dt.timedelta(seconds=self.events[0][0]) <= end:
            offset, change = self.events.pop(0)
            self.time = max(self.time, SLOT + dt.timedelta(seconds=offset))
            change(self)
            if until and until():
                return True
        self.time = end
        return bool(until) and until()

    # -- writes
    def offset(self):
        return int((self.time - SLOT).total_seconds())

    def apply(self, states, action, target, data):
        super().apply(states, action, target, data)
        if target is None:
            return
        self.log.append((self.offset(), target, self.writes[-1][2]))
        if self.charging(A) and self.charging(B):
            self.broken.append(f"both charging after {target}")
        for one, other in ((A, B), (B, A)):
            if target == f"number.{one}_charge_to_soc" and (self.charging(other) or self.discharging(other)):
                self.broken.append(f"Charge to SoC written to {NAMES[one]} while {NAMES[other]} is busy")

    def fire(self, refuse=()):
        calls = run(self.automation, self.values, refuse=refuse, on_call=self.apply, clock=self,
                    fields={"state_attr": lambda entity, attribute: SLOT.timestamp()})
        self.notes = [n["notification_id"] for n in notices(calls)]
        return self

    # -- questions about what happened
    def when(self, unit, name, value):
        """Seconds after the window opened at which `unit` was first written `value`."""
        entity = {"mode": f"select.{unit}_force_mode", "charge_w": f"number.{unit}_set_charge_power",
                  "ceiling": f"number.{unit}_charge_to_soc"}[name]
        return next((t for t, target, v in self.log if target == entity and v == str(value)), None)

    def commanded(self, unit):
        """Whether the unit was ever told to charge or had its Charge to SoC written."""
        return self.when(unit, "mode", "charge") is not None or self.when(unit, "ceiling", 100) is not None

    def position(self, entity, value):
        return next((i for i, (_, target, v) in enumerate(self.log) if target == entity and v == value), -1)

    def finished(self):
        """Both stood down with nothing commanded, and the latch released as the last write."""
        return (self.log[-1][1:] == (ACTIVE, "off")
                and all(self.get(u, "mode") == "standby" and self.get(u, "charge_w") == 0 for u in (A, B)))
