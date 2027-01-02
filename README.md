# Marstek Venus E 3.0 control for Home Assistant (one or two batteries)

Automations that run one or two Marstek Venus E 3.0 batteries (5.12 kWh each) over Modbus, with a cheap overnight tariff and solar panels. The single-battery version is on the `main` branch.

> **This controls a real battery connected to the mains.** It is one household's setup, shared as is. Read each automation before you enable it, watch the first few days, and check that the power limits suit your wiring and grid approval.

## What it does

- Follows the house load from a grid meter, discharging up to 600 W and soaking up solar surplus. A solar charge starts at 40 W of surplus and stops under 30 W, because below that the inverter uses more than the charge stores.
- Charges between 00:30 and 05:30 at the lowest power that reaches the target in time. At a 100 % target it aims to finish by 04:15 and stays in charge mode so the cells can balance.
- Works out the overnight target from the solar forecast and the type of day.
- Stops discharging at 12 %, limits charging when the cells are cold or hot, and stands the battery down if the meter stops reporting.
- Optionally charges during a free-electricity window.

## You need

| Item | Used here |
|---|---|
| Home Assistant | 2026.12.2 |
| Battery integration | [Marstek Venus Modbus](https://github.com/ViperRNMC/marstek_venus_modbus) 2026.11.4, with the default `marstek_venus_modbus` entity names |
| Solar forecast | [Solcast PV Forecast](https://github.com/BJReplay/ha-solcast-solar) 4.7.0, plus [Open-Meteo](https://open-meteo.com) (no key needed) |
| Grid meter | Anything giving import power, export power and voltage. I use a Sonoff energy monitor through [SonoffLAN](https://github.com/AlexxIT/SonoffLAN) |
| Calendar | A local calendar called `calendar.day_planner` |

`prerequisites.txt` lists every entity the files expect you to have already.

## Connect through the Modbus port, not the Venus WiFi

Run an Ethernet cable from the RJ45 Modbus port on the Venus E 3.0 to your network. Home Assistant then talks to it with Modbus TCP.

If you can run the cable to your router or a network switch, do that. If you can't, a WiFi extender with an Ethernet port can carry the connection. I use a [TP-Link RE330](https://www.tp-link.com/uk/home-networking/range-extender/re330/) (AC1200): set it to range extender mode, join it to your WiFi, and plug the battery's cable into its Ethernet port.

A common mistake is to connect over WiFi and use the local API the Venus offers there. That API is buggy, and nothing in this repo works with it.

When you add the Marstek Venus Modbus integration:

- Enter the address of the wired connection, port `502` and unit ID `1`.
- Choose device version **E v3**.
- Reserve that address in your router, so it does not change.

Earlier Venus E models (v1/v2) connect differently, through an RS485 adapter.

**Writing Charge to SoC starts a charge**, even if you write the value it already has, and Force Mode still reads `standby` while it does it. Sending a Force Mode command stops it. If you add your own automations, follow every write with one.

## Second battery

The two-battery setup has run on my two units since 30 December 2026, and it is new. Charging and stopping the second battery have been tried on the hardware. A full night with both batteries, failover, taking a battery out of service and charging the second from solar have not yet been seen on real units. The tests run the logic in simulation. Start on **A only**, and watch the first few days after you change it.

So far two batteries are handled by the safety automations (`thermal_watchdog`, `low_charge_warning`, `charge_limit`, `meter_failsafe`, `modbus_recovery`, `modbus_recovery_b` and `circuit_backstop`) and by the start-up routine, which puts the second one under RS485 control and stands it by. `demand_following` handles both: the secondary takes the solar, then the primary once the secondary is full (see below), the primary covers the load, and whichever is not in use is stopped first. `overnight_charge` and `free_power_hour` handle both too (see below and Free-electricity window). When the primary is down to 13.00 % (1 % on the gauge; a unit stops supplying just below that) the `failover` automation hands the house to the secondary until 00:31 (`sensor.marstek_serving` says which is covering it), only if the secondary has more than that. If the secondary then runs down as well, the primary takes the house back, provided overflow has put it to 15.00 %.

Solar overflow: when the secondary reaches its Charge to SoC, the surplus charges the primary instead of being exported, and goes back once the secondary reads 2 % under it (below 98 %). `Marstek Battery A Full` and `B Full` in the package remember this across a restart. With both full, the surplus exports, and neither is topped up until one reads below 98 %.

A battery that cannot be used (not answering, or RS485 control off) for 3 minutes hands its jobs to the other one (`Marstek Battery A Usable` and `B Usable` in the package), and `battery_unavailable` notifies you. It gets them back after 5 good minutes. While one is lost, the other never discharges into it if it was last seen charging, and never charges if it was last seen discharging; a battery last seen idle counts as stopped. This covers the daytime loop only: overnight, with the primary lost, the secondary still charges to its own smaller target.

`circuit_backstop` is for two batteries on one circuit: if together they draw more than 1600 W it cuts the one that is not primary, then the primary, and says so in a notification. A battery that drops offline while charging is assumed to draw 1100 W until it is back. It relies on the two `charge claim` sensors in `packages/marstek_control.yaml`. It is a software check, not a substitute for suitable wiring.

`input_select.marstek_primary_override` picks which battery is primary, through `sensor.marstek_primary` and `sensor.marstek_secondary`: **A only** (the default, both roles on the first battery), **A**, **B**, or **Auto**, which swaps them daily at 00:31. `demand_following` reads them, and on **A only** it also stops the second battery if it finds it holding a command.

**Cold nights (two batteries, Auto).** At 00:31 `automations/cold_turn.yaml` estimates whether the battery due to be primary can reach 100 % by 05:15, from its charge, coldest cell and charge limit. If it cannot and the other can do better, the other stays primary for another day and the cold one stands by on the smaller target, with a notification and a line on the dashboard. In a long cold spell one battery may be primary every day. The warming rate it assumes, 0.4 °C an hour at 400 W, comes from two nights (0.3 and 0.7), and this has not yet been seen on real units.

**Out of service (two batteries).** For maintenance, `scripts/battery_take_out.yaml` takes one battery out and `scripts/battery_return.yaml` brings it back (script ids `marstek_battery_take_out` and `marstek_battery_return`). While one is out, both roles are the other battery, so it covers the house, takes the solar, charges overnight to the one-battery target and runs the free-power window. `automations/out_of_service.yaml` stands the removed battery by and keeps it so. Only one can be out at a time, and it stays out through restarts. One taken out by the **Failover** button is returned by `automations/failover_return.yaml` at 00:30; one in **Maintenance mode** stays out until you return it. **This only stops Home Assistant using the battery. It does not isolate it: switch it off before working on it.**

The dashboard below has a one-press **Failover** button, which takes out whichever battery is covering the house until the `failover_return` automation brings it back at 00:30, a **Maintenance mode** button, which takes out the other one so you can upgrade or reboot it, and a **Return to service** button. While a battery is out, Home Assistant reconnects to it after a reboot but does not set it up again (a restart of Home Assistant itself still does); it still stands it by whenever it sees it leave standby.

Overnight, with two batteries, the primary charges to 100 % (aiming for 04:15) and stays in charge mode until 05:28 to balance. The secondary only takes what the coming day's solar will not fill, up to 60 % (`Marstek Secondary Night Target`), and also stays in charge mode until 05:28 so that it is topped up by its own Charge to SoC, with no stand-down or power change before then. Each battery's Charge to SoC is set to its own target when its charge starts, so it stops there even if Home Assistant does not. At 05:28 each battery's Charge to SoC goes to 100 % first and it is stood by, then its power is set to 0 and it is stood by again. After a restart or a dropout, the start-up routine restarts the overnight charge in the cheap window (so each battery is back on its own target) and puts Charge to SoC back to 100 % outside it. Their charge setpoints together stay within 1600 W, with 1100 W at most on each. That limit is in the automation, not in the hardware. On **A only** the charge behaves as with one battery.

Add the second battery as another entry of the integration. The automations expect its entity IDs to start `garage_marstek_battery_b_`, for example `sensor.garage_marstek_battery_b_battery_soc`. That is how Home Assistant builds them for a device named "Marstek Battery B" in an area called Garage, so if your names differ, rename the IDs or change the prefix in these files. The first battery keeps its `marstek_venus_modbus_` IDs.

## Folder layout

| Folder | Contents |
|---|---|
| `packages/` | Helpers and template sensors, as Home Assistant packages |
| `automations/` | One automation per file |
| `scripts/` | The start-up routine for each battery, the manual calibration charge, and taking a battery out of service and returning it |
| `dashboards/` | A dashboard for the two-battery setup |
| `tests/` | Python checks that run the templates without Home Assistant |

## Install

1. Copy `packages/` into your config folder (with one battery, leave out `marstek_dashboard.yaml`) and add to `configuration.yaml`:

   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```

2. Copy the line from `secrets.yaml.example` into your `secrets.yaml` and set your latitude, longitude, roof tilt and azimuth.
3. Point the meter names at your own entities. Search `packages/` and `automations/` for `sensor.grid_import_power`, `sensor.grid_export_power`, `sensor.grid_voltage` and `select.grid_meter_relay`. Your meter entities must behave like this:

   - Import and export are both positive numbers in watts. `sensor.marstek_grid_w` (import minus export) must then be positive when you are importing. A reversed sign drives the battery the wrong way.
   - The voltage sensor must update at least every 180 seconds, or the meter counts as dead and the battery stands down.
   - `select.grid_meter_relay` must read `on`. If your meter has no such entity, delete that condition from `Marstek Meter Healthy` in `packages/marstek_control.yaml`, or the battery will never run.

   Also enable any entity in `prerequisites.txt` that your integrations leave disabled.
4. Restart, then create each automation: new automation, three-dot menu, **Edit in YAML**, paste. Keep the alias, because other automations refer to the entity IDs made from it.
5. Create the scripts in `scripts/`, with the IDs `marstek_battery_startup` and `marstek_manual_100_calibration_charge_start`, and with two batteries `marstek_battery_take_out` and `marstek_battery_return`. With one battery, delete the second action from `startup_limits` and skip `modbus_recovery_b`.
6. Enable the safety automations first (`low_charge_warning`, `thermal_watchdog`, `charge_limit`, `meter_failsafe`, `modbus_recovery`, and `modbus_recovery_b`, `circuit_backstop`, `battery_unavailable`, `failover`, `failover_return` and `out_of_service` if you have a second battery), then the rest.
7. Run **Marstek Enable RS485 Control + Device Limits** once by hand (or restart again). Until it has run, RS485 control may be off and nothing will happen.

## Dashboard (two batteries, optional)

`dashboards/two_batteries.yaml` shows overall charge, each battery's charge and power, which one is primary, the Failover, Maintenance mode and Return to service buttons, diagnostics and limits on a tab per battery, and charts of power, energy and efficiency. Percentages count only the charge above the 12.00% each battery keeps back, so one full battery gauge reads 88 while Overall SoC reads 100 when both are full.

1. From the Marketplace (called HACS before Home Assistant 2026.11), install [card-mod](https://github.com/thomasloven/lovelace-card-mod), [apexcharts-card](https://github.com/RomRider/apexcharts-card), [tabbed-card](https://github.com/kinghat/tabbed-card) and [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card).
2. Copy `packages/marstek_dashboard.yaml` with the other packages and restart. It assumes both batteries are present.
3. Add a new dashboard, then **Edit**, three-dot menu, **Raw configuration editor**, and paste the file.

It is a copy of mine with the parts that depend on my house left out: the battery prediction to 00:30 and the daily grid import chart. The efficiency charts need the Conversion Efficiency sensor of both batteries enabled.

## Change these for your home

| Setting | Value here | Where |
|---|---|---|
| Cheap tariff window | 00:30 to 05:30 | `overnight_charge`, `demand_following`, `meter_failsafe`, `scripts/battery_startup.yaml` |
| Discharge limit | 600 W | `demand_following`, `scripts/battery_startup.yaml` |
| Charge limit | 1100 W (400 W when cold) | `demand_following`, `overnight_charge`, `free_power_hour` (also resets the device maximum), `scripts/battery_startup.yaml`, `charge_limit`, `marstek_control.yaml`, `marstek_forecast.yaml` |
| Two-battery charging | 1600 W together, 1100 W each, secondary up to 60 % | `overnight_charge` (`circuit_limit_w`, `unit_limit_w`) and Marstek Secondary Night Target. `free_power_hour` charges one at a time, so stays within them |
| Calibration charge power | 800 W | `scripts/calibration_charge_start.yaml` |
| Battery size | 5 kWh usable basis: 50 Wh per point, 20 points per kWh | `overnight_charge` and Overnight Target SoC |
| Solar charging threshold | starts at 40 W of surplus, stops under 30 W | `demand_following` (`min_start_w`, `min_hold_w`) |
| Minimum charge level | 12 % | `demand_following` (`base_floor`) |
| Calendar words | `Holiday`, `Office`, otherwise weekend or home day | Day Type sensors |
| Daytime use by day type | offsets 0.86 to 1.8 kWh, drain 0.63 to 1.04 kWh | Expected Battery Gain and Overnight Target SoC |
| Lowest overnight target | 40 % | Overnight Target SoC |
| Winter full charge | 15 October to 25 February | Overnight Target SoC |
| Panel output factor and inverter limit | 0.771, 800 W | Solar Hourly sensors |
| Morning shading | release time for each month | Solar Hourly sensors |

**Raising the charge limit?** There are two maximums. The integration has its own max charge power setting, and the helper `input_number.marstek_discharging_charging_power` (in `packages/marstek_control.yaml`) accepts -600 to 1600 W. Home Assistant refuses a value outside that range, so raise the helper too.

The shading table and the drain figures were measured on one roof and one house. Yours will differ, so treat the overnight target as a starting point.

## Free-electricity window (optional)

Set `input_datetime.marstek_free_power_start`, choose 1 or 2 hours, and switch on `input_boolean.marstek_free_power_armed`. It was written for Octopus free-power sessions.

With two batteries, the primary is stood by and the secondary charges. If the secondary fills before the window ends, it is stood by and the primary charges. Only one charges at a time, and only once the other is confirmed stopped: if it cannot be, nothing charges and you get a notification. A battery that is full, or too hot or below freezing to charge, is passed over. On **A only** the window behaves as with one battery, and a second battery left holding a command is stopped first.

With one battery, if a session is booked for the coming day, the overnight charge may stop short of its usual target, to leave room for the free power. With two batteries it does not yet. When working out how much room to leave, it assumes the session finishes at 15:00 (starting at 14:00 for one hour, or 13:00 for two). The free charge itself runs at whatever time you book, but for any other time the room left overnight may be too much or too little.

## Tests

With Python 3.13, `pyyaml`, `jinja2` and, on Windows, `tzdata`:

```powershell
Get-ChildItem tests\test_*.py | ForEach-Object { python $_.FullName }
```

The tests cover the automations. The solar forecast and overnight target sensors have no tests here.

`test_no_leaks.py` looks for addresses, IDs, tokens and local paths. Run it before each commit. It is a safety net, not a guarantee.

## Licence

MIT. See [LICENSE](LICENSE).
