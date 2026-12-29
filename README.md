# Home Energy Planner

[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Validate](https://github.com/Aephir/ha-home-energy-planner/actions/workflows/validate.yml/badge.svg)](https://github.com/Aephir/ha-home-energy-planner/actions/workflows/validate.yml)
[![CI](https://github.com/Aephir/ha-home-energy-planner/actions/workflows/ci.yml/badge.svg)](https://github.com/Aephir/ha-home-energy-planner/actions/workflows/ci.yml)

A Home Assistant integration that decides when to charge your electric cars and when to charge, use or sell your home battery. It aims for the lowest electricity cost and watches the main fuse, lowering or stopping car charging before a phase is overloaded.

It works with the entities you already have: a price sensor with a forecast, the switch of your car charger, the mode select of your battery, and the current sensors of your meter. It does not talk to any cloud service itself.

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Installation](#installation)
- [Setup](#setup)
- [Adding cars, chargers, phones and more](#adding-cars-chargers-phones-and-more)
- [Options](#options)
- [First days: shadow mode](#first-days-shadow-mode)
- [Entities](#entities)
- [Actions](#actions)
- [Notifications](#notifications)
- [Events](#events)
- [How the plan is made](#how-the-plan-is-made)
- [Examples](#examples)
- [Backtesting](#backtesting)
- [Troubleshooting](#troubleshooting)
- [Logs](#logs)
- [Known limitations](#known-limitations)
- [Removal](#removal)
- [Development](#development)

## What it does

Every 15 minutes, and whenever something important changes, the planner makes a plan for the coming hours: the battery as far as prices are published, the cars up to 48 hours ahead with estimated prices past the published ones:

- **Cars** charge in the cheapest slots before they leave, up to their minimum level. Above that, up to the car's own charge limit, they only charge when the price is cheap compared with the surrounding days, less so the fuller the car is.
- **Cars are planned before they are plugged in.** A car with a location that is away is expected home later today (or when the away calendar says the household is back), with its level minus the drive home. That way the battery does not take the cheap hours the car will need, and a car coming back empty from a long trip gets them.
- **The home battery** charges from the grid when power is cheap, powers the house when it is expensive, and sells only when that pays off after battery wear, optionally keeping a reserve for the house. The planner decides this in every slot by default, knowing what most batteries cannot: a car coming home that needs the cheap night hours, a house that will be empty for days, guests. When the plan wants to hold the level and the battery has no mode for that, the battery runs in its own automatic mode. If you prefer, the battery can keep its own automatic mode all the time, and the planner steps in only where its knowledge is expected to save money. Either way the planner never plans below or above the levels you set.
- **A running comparison** books, every 15 minutes, what actually happened next to what the full planner would have done with the same consumption, so you can see whether the battery's own mode or the planner does better in your house.
- **Prices past the published ones** are estimated, in Denmark (DK1 and DK2) from the wind and sun forecast, elsewhere from recent days.
- **Solar** production is taken into account from a forecast sensor (for example Solcast), corrected over time by how well past forecasts matched the live production.
- **House consumption** is learned from your own data, separately for workdays and days off, and for when the house is empty, normal or has guests.
- **The main fuse** is guarded all the time. If a phase goes over its limit, the watchdog first stops the battery's grid charging (when the planner controls the battery), then lowers the car's charging current (when the car allows it), then stops charging, and resumes when the load has dropped. The car part of the watchdog works even when automatic control is off.
- **Each phase** is planned within the fuse, not just the total. House load is assumed to be spread evenly; a single-phase inverter or charger is counted on its own phase.

The cars always come first: the battery is planned around the cars, never the other way round, and a problem with the battery never blocks car charging.

## Requirements

- Home Assistant 2026.10 or newer.
- A **price sensor with a forecast** in its attributes. Most price integrations work, for example Energi Data Service, Nord Pool, Tibber or Octopus. The sensor must hold the total price you pay per kWh, including tariffs and taxes. Shapes the planner reads:
  - lists of `{start, end, value}` or `{start, price}` (for example `raw_today` and `raw_tomorrow`, `forecast`, `prices`),
  - lists of `{hour, price}`,
  - mappings of time to price.
- **Current sensors per phase** of your grid connection, in amperes (for example from a P1 meter reader or an energy meter).
- **A power sensor** for the house consumption.

Optional, depending on what you have:

- **Car chargers** controlled by a switch, ideally with a sensor that tells whether a car is connected or charging.
- **Cars** with an integration that reports their battery level and whether they are plugged in. Cars without an integration (a guest's car, for example) are supported too.
- **A home battery** with a select entity for its modes (for example "self use", "charge from grid", "sell").
- **A solar forecast**, for example Solcast PV Forecast.
- **The Home Assistant app** on your phones, for actionable notifications.
- **Internet access** for the weather-based price forecast (Denmark only, optional). It downloads public spot prices and the published grid tariffs and fees from Energi Data Service, and weather forecasts for fixed public points (wind farms and solar areas) from Open-Meteo. Neither needs an account, and nothing about your home or location is sent.

## Installation

### Marketplace (recommended)

The Home Assistant Marketplace was formerly called HACS.

1. Go to **Settings → Marketplace** and select **Add from link** in the upper right corner.
2. Enter `https://github.com/Aephir/ha-home-energy-planner` and select **Add**.
3. Open **Home Energy Planner** and install it.
4. Restart Home Assistant.

### Manual

1. Copy `custom_components/home_energy_planner` from this repository into the `custom_components` folder of your Home Assistant configuration.
2. Restart Home Assistant.

## Setup

Go to **Settings → Devices & services → Add integration** and search for **Home Energy Planner**. Only one planner can be set up. The setup asks for the following, in this order. Everything can be changed later with **Reconfigure** on the integration's page.

### 1. Grid connection

| Field | Description |
|---|---|
| Name | Name of the planner device. |
| Phases | 1 or 3. |
| Main fuse | Rating of the main fuse in amperes, for example 25. |
| Voltage per phase | Usually 230. |
| Phase current sensors | One current sensor per phase. Pick exactly as many as there are phases. |
| Import limit | Optional. A lower limit on power from the grid, in kW, if you want one below what the fuse allows. |

### 2. Electricity prices

| Field | Description |
|---|---|
| Buy price sensor | Total price per kWh, with a forecast attribute. The setup checks that at least an hour of future prices can be read. |
| Spot price sensor | Optional. The raw market price. Used for what you get for exported power (spot price minus the selling fee). Without it, the buy price is used. |

### 3. Power sensors

| Field | Description |
|---|---|
| House consumption | Power used by the house now. |
| Consumption includes car charging | Turn on if that sensor also counts the car chargers. The planner then subtracts charger power before learning. |
| Solar production | Optional. Live production; used to correct the solar forecast over time. |
| Grid power | Optional. Power through the grid meter, positive when buying. Makes the comparison with the full planner exact; without it the grid energy is estimated from consumption, cars, solar and the change in battery level. |

### 4. Home battery

Pick **No battery** or **Mode select**. With mode select you then enter:

| Field | Description |
|---|---|
| Mode select | The select entity that changes the battery's mode. |
| State of charge sensor | Battery level in percent. |
| Battery's own controller switch | Optional. If the battery has its own automatic controller that would fight the planner (an "autopilot" switch, for example), pick it here. The planner turns it off while it sets the mode and turns it back on when it hands back or lets the battery run in its own mode. |
| Battery status sensor | Optional. A sensor with text that says what the battery is doing. Used with the next field. |
| Leave the battery alone when the status says | Optional. Text to look for in that sensor (part of it is enough, upper or lower case). Some batteries charge fully now and then for upkeep, whatever the price; while the status says so, the battery stays in its own mode. The status may go quiet for a while, for example while a car charges, so the battery is left alone until the text has been gone for 4 hours, or 15 minutes once the battery is full. |
| Usable capacity | Total capacity of all modules in kWh. Entered here because many batteries do not report it reliably. |
| Lowest and highest level | The planner keeps the battery between these levels. |
| Maximum charge and discharge power | In kW. |
| Inverter phase | The phase a single-phase inverter is connected to (L1, L2 or L3), so the planner keeps that phase within the fuse. Pick **All phases** for a three-phase inverter. |

Next, match the planner's modes to the options of your select. Leave a mode empty if your battery has no such option; at least "use battery" or "charge from grid" is needed.

| Planner mode | Meaning | Example option |
|---|---|---|
| Battery decides itself | The battery's own logic. Used when handing back, and to hold the level when there is no mode for that. | `Automatic` |
| Use battery for the house | Discharge to cover the house load (not the car), no grid charging. | `Use battery now` |
| Charge from the grid | Charge at full power from the grid. | `Charge now` |
| Sell to the grid | Discharge to the grid. | `Sell now` |
| Hold the level | Neither charge nor discharge. Leave empty if the battery has no such mode: the planner then uses "battery decides itself" when it wants to hold. The battery may still charge or discharge a little then, and the fuse watchdog can stop it. | `Standby` |

**Handing back.** "Handing back" sets the battery to the mode for "battery decides itself" and turns the battery's own controller back on if the planner turned it off. The planner hands back when automatic control or battery automation is turned off, when the integration is disabled or removed, when Home Assistant shuts down, and when there are no prices to plan with. After a shutdown or a gap in prices it takes over again without a notification. Changing settings does not hand back.

### 5. Solar forecast

All optional.

| Field | Description |
|---|---|
| Forecast sensors | Sensors whose attributes hold the forecast. For Solcast, pick both "Forecast today" and "Forecast tomorrow". |
| Forecast field | Which estimate to use. For Solcast, `pv_estimate` is the median, `pv_estimate10` cautious, `pv_estimate90` optimistic. |
| Weather | Optional. A weather entity with cloud cover (for example Met.no). The correction is then learned separately for clear and cloudy hours, since trees and buildings only cost production when the sun is out. Its hourly forecast says which applies to each hour ahead. |

Without forecast sensors the planner assumes no solar production.

### 6. Household

All optional. The planner learns a separate consumption profile for each situation, so these make the plan better.

| Field | Description |
|---|---|
| Residents | `person` entities whose presence changes the load. |
| Guests present | A binary sensor or toggle that is on while guests are here. |
| Vacation mode | While on, every day counts as a day off. The away calendars and the residents' locations decide whether the house is empty. Without residents, the house counts as empty. |
| Guest mode | On while someone stays over. |
| Holiday calendar | Days with events count as days off. |

When setup finishes, the planner starts in **shadow mode**: it plans and shows what it would do, but changes nothing except through the fuse watchdog. See [First days: shadow mode](#first-days-shadow-mode).

## Adding cars, chargers, phones and more

On the integration's page, use the **⋮** menu or the buttons under the entry to add parts. Each part gets its own device and can be changed or deleted on its own. Add chargers before cars, so you can link a car to its charger.

### Charger

| Field | Description |
|---|---|
| Name | For example "Driveway". |
| Charging switch | Switch that starts and stops charging. |
| Plug sensor | Recommended. A binary sensor that is on while a cable is plugged in. Many chargers report "available" again when a session ends even though the cable is still in, so this is the reliable way to know a car is there. |
| State sensor | Tells whether the charger is charging. Needed if there is no plug sensor. If you pick one, the next step asks which of its states mean "connected" and which mean "charging". |
| Power sensor | Optional. Charging power. |
| Phases, maximum and minimum current | Used to work out charging power and fuse headroom. |

Pick at least a plug sensor or a state sensor. When a sensor is unavailable, the planner keeps the car it knew was there and does not switch the charger until the sensor is back.

### Car

First choose whether the car has an integration in Home Assistant.

**With integration**

| Field | Description |
|---|---|
| Battery level | The car's level in percent. |
| Plugged in | Binary sensor that is on while the cable is connected. |
| Location | Optional but recommended. Device tracker. Lets the planner expect the car before it is plugged in: when it is home, or when and how empty it will come home. |
| Charge limit | Optional. The limit set in the car (a number entity). The planner charges above the minimum level up to this limit, but only when it is cheap. Without it, 100 %. |
| Charging current | Optional. A number entity for the car's charging current. Lets the watchdog lower the current instead of stopping. |
| Charging switch | Optional. The car's own charging switch (the Tesla integration has one). The watchdog uses it as a last resort when the charger does not answer. |
| Update button | Optional. A button that asks the car for fresh data. It is pressed once when a car is plugged in, to tell which car it is, and now and then while the car charges. An idle car is never woken otherwise. |
| Minimum level | Level the car must have by departure, whatever the price. Default 50 %. Change it per trip with the car's **Minimum level** entity; for a long trip, set it to the charge limit. |
| Consumption | kWh per 100 km, default 18. Used to estimate the level when the car gets home. |

**Without integration**

| Field | Description |
|---|---|
| Default energy | Energy to add each time the car is plugged in. |

**Both**

| Field | Description |
|---|---|
| Battery capacity | Usable capacity in kWh. |
| Charging efficiency | Share of energy from the wall that ends up in the battery. 90 % is typical. |
| Usual departure | When the car usually leaves. Change the daily time with the car's **Departure** entity, or set a one-off date and time with **Next departure**. |
| Usual charger | The charger this car normally uses. |

### Phone

Pick a device from the mobile app integration, whether it should be notified always or only when home, and whether it has **priority**. Alerts (the fuse watchdog, for example) always reach the priority phones, wherever they are. When at least one phone has priority, alerts go only to priority phones; with none, every phone gets them. See [Notifications](#notifications).

### Away calendar

A calendar with trips, for example a shared family calendar. Add one for each calendar that has them.

| Setting | Description |
|---|---|
| Recognise places | Events that name a country, a region or a larger city count as trips: `Anna in Lyon`, `Costa Rica`. English and Danish names work, in upper or lower case. Places in your own country count when they are more than 100 km from home. |
| Trip words | Other words that mark a trip, such as `travel` or `#away`. With no trip words and **Recognise places** off, every event counts. |
| People away | Who is away when the title names nobody. Empty means everyone. |

Residents named in the title are the ones who are away. First names, full names and joined initials (`A & B`, `B+A`) are understood; add names for several people, such as `Kids`, under **Configure → Trips and return**.

The list of places is part of the integration, so titles are not sent anywhere. Names that are also ordinary words or first names, such as Nice or Sofia, count only after a word like `in`, `to`, `i` or `til`, or in events of several days.

On the first day of a trip the calendar decides, even while people are still home: they can leave at any time that day. From the second day, someone who is home counts as home, whatever the calendar says.

A trip entered in whole days ends on its last day at 07:00 (adjustable); an event with times ends when it says. Nobody is expected before they could be back from where their phone is, by road or by air.

## Options

Open **Configure** on the integration's page. The options are grouped in a menu.

### Costs and battery wear

| Option | Default | Description |
|---|---|---|
| Selling fee | 0.015 | Subtracted from the spot price per kWh you sell. In your currency. |
| Battery price | 0 | What the battery cost. 0 means no wear cost. |
| Rated cycles | 6000 | Full cycles the maker rates the battery for. |
| Capacity at end of life | 70 % | Remaining capacity after the rated cycles. |
| Wear cost override | empty | Set a wear cost per kWh directly. |
| Round-trip efficiency | 90 % | Share of energy you get back. You can measure it from the battery's lifetime counters: total discharged ÷ total charged (the change in level is negligible over hundreds of kWh). |
| Battery reserve for the house | 0 % | When selling, keep at least this share of what the house is expected to need from the battery until the next cheap hours (the cheapest quarter of the plan). 0 lets the planner sell whenever it pays. Raise it if you find yourself buying at peak prices after selling. |

The wear cost per kWh moved through the battery is

```
battery price / capacity × (1 − end of life) / cycles
```

For example, a 32 kWh battery that cost 60,000 and is rated for 8000 cycles to 70 %: 60,000 / 32 × 0.3 / 8000 ≈ 0.07 per kWh. The battery only cycles when the price difference beats this, so a higher value means less cycling.

### Car charging

| Option | Default | Description |
|---|---|---|
| Cheap share at start / end | 30 % / 5 % | Energy above the minimum level is only charged when the price is among this cheapest share of prices. The share shrinks from the first value (empty car) to the second (nearly full car). |
| Price history | 3 days | Days of past prices that, together with all known and estimated prices ahead, define "cheap". |
| Usual arrival time | 17:00 | A car that is away, but not far, is expected home today at this time, or after the drive home if that is later. |
| Far away | 150 km | Road distance beyond which a car is not expected home today, unless an away calendar says when the household is back. |
| Plug-in reminder | on | Notify when a car at home is not plugged in and its charging is planned within an hour. |
| Charge in one stretch | on | Charge each car in the cheapest unbroken stretch instead of scattered cheap slots, so the charger is not switched on and off and the battery charges before or after the car. Scattered slots are used only when they make the whole plan, battery included, cheaper by more than 1 (currency): with an inverter that charges the battery as fast as the car charges, the battery takes the cheap slots the car leaves, so the two cost the same. Turn off to always use scattered 15-minute slots, which can suit a small single-phase inverter. |
| Prices past the published ones | Forecast from wind and sun | Or "Same time on recent days". The weather forecast needs a price area below and internet access. |
| Price area | none | DK1 or DK2. Pick yours to use the weather forecast; with none, recent days are used. |
| Car update interval | 60 min | How often a charging car is asked for an update. |
| Unknown car | Charge cheaply | What to do when a car is plugged in and the planner cannot tell which one, until you answer the notification. |
| Energy and departure for an unknown car | 20 kWh, 07:00 | What to plan for an unknown car when nobody picks a duration. |
| Wait before asking | 2 min | How long to wait for cars to report before asking which car was plugged in. |
| Prefer solar surplus | off | Let cars charge when the solar forecast expects more production than the house uses, valuing that energy at what it would sell for. Leave off when the panels rarely produce more than the house uses. |

**Charge now** (the car's charge mode, or the button for an unknown car) charges right away, whatever the price, and lasts one session: when the car is unplugged, the mode goes back to charging cheaply.

### Trips and return

| Option | Default | Description |
|---|---|---|
| The house is empty without | empty | When all of these residents are away, the others are taken to be away too, unless they are home. |
| Group names | empty | Names for several residents in calendar titles, one per entry: `Kids = Anna, Bo`. |
| Home on the last day at | 07:00 | For trips entered in whole days. |
| Ask when farther away than | 250 km | When everyone is farther away than this, in a straight line, and no calendar says when you are back, a notification asks once. 0 never asks. |

### Battery control and switching

| Option | Default | Description |
|---|---|---|
| Battery control | Planner decides all the time | **Planner decides all the time**: the planner decides in every slot whether the battery charges, covers the house, sells or holds. **Battery decides, planner steps in**: the battery stays in its own automatic mode, and the planner overrides it only where its knowledge is worth at least the amount below (see [How the plan is made](#how-the-plan-is-made)). |
| Step in when it saves at least | 0.5 | Expected saving over the published prices, in your currency, before the planner overrides the battery's own mode. Overriding costs nothing in itself; the limit only keeps the planner from stepping in (and sending a notification) over differences smaller than the forecasts can tell. An override in force stays until the expected saving falls below half of this, so it does not switch back and forth. |
| Minimum time between battery mode changes | 15 min | Protects the battery and inverter from rapid switching. Fuse alerts, level limits and manual changes are exempt. |
| Planning horizon | 48 h | How far ahead to plan. |

### Fuse watchdog

| Option | Default | Description |
|---|---|---|
| Enabled | on | Turning it off needs a confirmation, and raises a repair issue until it is on again. |
| Limit per phase | fuse rating | Act above this current. |
| Readings before acting | 2 | Consecutive readings above the limit. |
| Act at once above | 1.4 × limit | A single reading above this acts at once. |
| Resume below | limit − 3 A | Charging (and battery grid charging) resumes when every phase has been below this… |
| Resume after | 5 min | …for this long. |
| Lower charging current first | on | Lower the car's current before stopping, when the car has a charging current entity. The current range comes from the charger's settings. |

The watchdog's order is: stop the battery's grid charging, lower the car's current, stop the car. A reading above the "act at once" level stops the battery's grid charging and the car together. If lowering the current fails (a cloud error, for example), it stops the car at the charger instead. If the charger does not answer either, it stops charging with the car's own charging switch, when the car has one. Only when that fails too does it ask you to stop charging by hand.

Charging resumes on its own when there is room for the car's full current. If the car's current can be set and there is room only for a lower current, the watchdog asks first: **Start lower** starts at the current that fits and raises it step by step as room allows, **Wait for full power** waits. Without an answer it starts at the lower current after 15 minutes, since a car that is not charged is the bigger problem. The watchdog switches back on the chargers it switched off, also in shadow mode. When the car's current is raised back, it returns to what it was before the watchdog lowered it.

If a phase sensor is unavailable or has not reported for 3 minutes, the watchdog estimates that phase from the house consumption (or the cautious forecast) and the car's charging power, and acts on the estimate. After 2 minutes it sends an alert and raises a repair issue.

The watchdog is a backstop that depends on the charger and car integrations answering. It does not replace the main fuse.

### Learn from history

Seeds the consumption profile from long-term statistics so the plan is useful from day one. Pick power sensors (defaults to the house consumption sensor), how many days to read, an optional last day, and a power above which hours are ignored (to skip hours with car charging in an older sensor that included it).

Each hour of history is filed under who was actually home then. That comes from the household members' recorded presence (the recorder usually keeps about 10 days) and, further back, from the away calendars: an event that covers every member means the house was empty. Hours where it is not known who was home go into a separate general profile. It is only used until the away, home and guests profiles have learned enough from live data, and it is never mixed into them. Days off come from the holiday calendar.

## First days: shadow mode

The **Automatic control** switch starts off. While it is off, the planner runs in shadow mode:

- it plans as usual and fills all sensors,
- the **Next action** sensor shows what it would do, with a `would_do` attribute listing every change it would make,
- it changes nothing, except that the **fuse watchdog still acts**.

Leave it like this for a few days and compare the plan with what you would have done. When you are happy, turn on **Automatic control**. You can also leave control on and turn off **Automatic battery control** or a car's **Automatic charging** to keep one part manual.

## Entities

### Planner

| Entity | Description |
|---|---|
| Automatic control (switch) | Master switch. Off means shadow mode. |
| Allow selling (switch) | Lets the plan sell from the battery. |
| Fuse watchdog (switch) | Shows whether the watchdog is on. It can be turned on here, but only turned off in the options. |
| Status (sensor) | `shadow`, `paused`, `no_prices` or `active`. |
| Next action (sensor) | What happens next, in words. Attribute `would_do` in shadow mode. |
| Planned cost (sensor) | Cost of the plan. Attribute `plan` holds every slot (not recorded in history). |
| Planned savings (sensor) | Compared with charging cars at once and not using the battery. |
| Sell price (sensor) | What you get per kWh sold now. |
| Expected consumption (sensor) | Learned house load for this slot. |
| Price forecast (sensor) | Diagnostic. `weather` when prices past the published ones come from the wind and sun forecast, `recent_days` otherwise. Attributes: the forecast's average error over the last 30 days next to that of the recent-days estimate, when it was fitted, the grid tariff found, the tariffs and fees in force, the markup learned from the buy price, and the weather sites. |
| Highest phase current (sensor) | Diagnostic; disabled by default. |
| Fuse overload (binary sensor) | On while the watchdog holds charging back. |
| Paused until (datetime) | Pause everything until this time. |
| Expected home (datetime) | When the household is back, set by hand or in the notification. It counts while nobody is home and clears itself when someone comes home. Its `trips` attribute lists the trips read from the calendars. |
| Plan again (button) | Make a new plan now. |

### Battery (when configured)

| Entity | Description |
|---|---|
| Automatic battery control (switch) | Off leaves the battery alone. |
| Planned mode (sensor) | What the full planner would do now: `auto`, `self_use`, `grid_charge`, `export` or `idle`. |
| Control (sensor) | Who decides the battery mode now: `battery` (its own automatic mode), `override` (the planner has stepped in) or `planner` (the planner decides all the time). It also says `battery` while the battery does a job of its own, such as a full charge. Attributes: the expected saving, when the override ends, why, and whether the battery is busy with its own job. |
| Full planner advantage (sensor) | Diagnostic. What the full planner would have saved over what actually happened since counting started (negative: the actual control did better). Attributes: both costs, both battery levels, the value per kWh used for the difference in stored energy, and the last 7 days. |
| Planned level (sensor) | Level at the end of the current slot. |
| Wear cost (sensor) | Diagnostic; disabled by default. |
| Battery mode mismatch (binary sensor) | On when the battery did not take the requested mode after retries. |
| Battery paused until (datetime) | Pause only the battery. |

### Each car

| Entity | Description |
|---|---|
| Automatic charging (switch) | Off leaves this car alone. |
| Charge mode (select) | `smart` (cheapest), `charge_now`, `off` or `manual`. |
| Minimum level (number) or Energy to add (number) | For the next departure. Above the minimum the car charges up to its charge limit only when cheap. |
| Departure (time) | Usual daily departure. |
| Next departure (datetime) | A one-off departure, for example in three days. While it is in the future it replaces the daily time, so the car is not charged for tomorrow morning; once it has passed it clears itself. |
| Paused until (datetime) | Pause this car. |
| At charger (binary sensor) | The car is plugged in at one of the chargers. |
| Planned start, Planned energy, Expected level at departure, Planned charging cost (sensors) | The car's part of the plan. Planned energy has attributes `need_kwh`, `shortfall_kwh` and `departure`. |

### Each charger

| Entity | Description |
|---|---|
| State (sensor) | `disconnected`, `connected`, `charging` or `unavailable`. |
| Car (sensor) | Which car is plugged in, `unknown`, or empty. |
| Manual override (binary sensor) | On while someone has taken manual control. |

## Actions

All actions take `config_entry_id` (the planner). Actions about one car or charger take that part's `device_id`.

| Action | Description |
|---|---|
| `home_energy_planner.pause` | Pause automatic control. `part`: `all` or `battery`; or a car's `device_id`. Give `until` or `duration`; without either, the pause lasts one hour. The watchdog keeps working. |
| `home_energy_planner.resume` | End a pause. |
| `home_energy_planner.replan` | Make a new plan now. |
| `home_energy_planner.set_departure` | For the next departure of a car: `departure`, `target` (%), `energy` (kWh, cars without integration), `mode`. |
| `home_energy_planner.identify_car` | Say which car is at a charger: the car's subentry ID, or `charge_now`, `smart` or `off`. The same as answering the notification. |
| `home_energy_planner.set_override` | For a charger switched by hand: `keep`, a number of hours, or `auto`. |

## Notifications

Notifications go to the phones you add as **Phone** entries. They follow a few rules:

- **One notification per topic.** Each topic has its own tag, so a newer message replaces the older one instead of stacking.
- **Alerts have their own tags.** Fuse alerts never get replaced by a routine message.
- **Alerts always reach the priority phones**, even phones set to "only when home".
- **Answering on one phone clears the notification on all phones.**
- **Anything the planner changes on your behalf can be undone with one tap.** For example, when it switches off the battery's own controller, the notification has an **Undo** button.
- **Alerts are time-sensitive** (iOS) and high priority (Android), so focus modes and battery saving do not hold them back.

| Topic | When | Buttons |
|---|---|---|
| When are you home again? | Everyone is far away and no calendar says when you are back. | Today, Tomorrow, Another day… (type `14`, `14/1` or `+9`), Ask again in 3 days, Ask again in a week. Android shows the first three. |
| Plug in (car) | The car is home but not plugged in, and its charging is planned within an hour. Cleared when it is plugged in. Can be turned off in the options. | – |
| Car plugged in | A car is plugged in and no known car reports it. | One per likely car, Charge now, Cheapest 2 h, Cheapest 5 h, Don't charge |
| Switched by hand | Someone turned a charger on or off outside the planner. Automatic control pauses for that charger until the car is unplugged. | Keep manual, 2 h, 6 h, Back to automatic |
| Battery under planner control | The battery's own controller was turned off (when the planner decides all the time). | Undo |
| Planner steps in for the battery | The battery leads, and the planner overrides it: what it does, until when, why, and the expected saving. Cleared when the override ends. | Let the battery decide |
| Battery does not keep the planned mode | The battery went back to its automatic mode four times within an hour. The planner leaves it there until you answer or hand it back. Alert. | Try again in 2 h, Try again now |
| Battery mode changed by hand | Someone changed the battery's mode outside the planner. The planner leaves the battery alone until you answer or hand it back. | Keep manual, 2 h, 6 h, Back to automatic |
| EV Smart Charging is also active | Automatic control is on while EV Smart Charging's "Smart charging activated" switch is on, so both would switch the same charger. Alert. | Turn it off (then Undo) |
| Battery grid charging stopped | The fuse watchdog stopped the battery charging from the grid. Alert. | – |
| Car charging reduced / stopped | The fuse watchdog acted. Alert. | – |
| Restart car charging at a lower current? | Only a lower current fits after a stop. Alert. Starts by itself after 15 minutes. | Start lower, Wait for full power |
| High load on the main fuse | A phase is over the limit with no car charging, so there is nothing to reduce. Alert. | – |
| Fuse watchdog is estimating | A phase current sensor has been unavailable for 2 minutes. Alert, with a repair issue. | – |
| Energy planner is missing inputs | An input (prices, battery, charger, house consumption, solar forecast, a car's level) has been unavailable for 10 minutes. Lists each one and what the planner does instead. Alert, with a repair issue. Cleared when they are back. | – |

A change of a charger switch is not counted as "by hand" when it matches what the planner asked for in the last 5 minutes (cloud chargers often report a command late), or when the charger switched off because the session ended (the car is full). The same applies to the battery's mode.

The battery going offline for a while is not counted either, as long as it comes back in the same mode. When the battery returns to its own automatic mode without anyone choosing it in Home Assistant (some batteries do this at midnight), the planner sets the planned mode again. After the fourth time within an hour it leaves the battery in its automatic mode and sends an alert. A choice of the automatic mode in the battery's own app looks the same to Home Assistant, so to keep the planner away from the battery, turn off **Automatic battery control** instead.

## Events

The planner fires `home_energy_planner_action` whenever it does something, with `entry_id`, `type` and details. Types: `charger`, `battery_mode`, `battery_takeover`, `battery_handback`, `battery_override`, `battery_override_declined`, `battery_reset`, `watchdog`, `manual_override`, `identified`, `car_amps`, `car_mode`, `conflict_resolved`. Use them for your own logging or automations.

## How the plan is made

1. **Prices** are read from the price sensor and cut into 15-minute slots. Hours past the published prices are estimated:
   - **From wind and sun** (DK1 and DK2). Nordic prices depend mostly on how much wind and sun there is, which recent days say little about. A small model predicts each hour from the day before's prices, the wind forecast at the region's wind farms, the sun over its solar parks, the hour and whether it is a weekend. It is refitted once a month on the past year. Spot prices become buy prices as described below. Backtested on DK2 over the year to December 2026, its average error was 0.22 DKK/kWh against 0.30 for recent days, and the cost of wrongly choosing between known and unknown hours for a 6 hour charge fell by about two thirds. If it cannot estimate (no internet, for example), recent days are used, and after a while a repair issue says so.

     **From spot to buy price.** A Danish buy price is (spot + grid tariff + Energinet's fees + electricity tax) × 1.25 VAT, plus any supplier markup. The grid tariff changes by hour and by season (winter October–March, summer April–September), and tariffs and fees change on 1 January, so the buy price sensor's tariffs on 30 September are wrong for 1 October. The planner therefore reads every grid company's published tariffs from Energi Data Service (DatahubPricelist, usually published months ahead), finds yours by matching them against your own buy and spot prices, and uses the tariff that applies on each date. What is left (the VAT factor on spot and the supplier's markup by hour) is learned from your buy price sensor. If no published tariff matches (a supplier markup that changes by hour, for example), the tariffs are learned from the buy prices alone and a change of season is only picked up after it happens; the log says so. Selling is not affected: the sell price is the spot price minus your selling fee, without VAT.

     **Checked every day.** Every estimate is compared with the real price once it is published, next to the recent-days estimate for the same hour. The log has one line per day with both errors. When the forecast has been worse than recent days over the last 30 days (after at least 10 days of checks), the planner switches to recent days, raises a repair issue, and keeps checking; it switches back when the forecast is better again.

     **Keeping it current.** The weather points stand for the wind and solar capacity that sets DK1 and DK2 prices as of December 2026. The monthly refit adapts to more or less capacity at those points, but not to large new farms elsewhere. The points, weights and the date they were last reviewed are logged at each refit and shown on the Price forecast sensor; review them when large farms come online, or when the daily error creeps up.
   - **From recent days** otherwise: the median of the same time on the last 7 days, plus 10 % for the uncertainty.

   Estimates are used to place car charging and to judge what is cheap; the car waits for an estimated cheaper hour only if it is clearly cheaper than what is known. The battery is planned on published prices only. The price history is seeded from the recorder at start-up.
2. **Consumption** for each slot comes from the learned profile for that time of day, type of day (workday or day off) and occupancy (away, home, guests). The profile keeps an average and a cautious high estimate.
3. **Solar** comes from the forecast sensors, corrected by how well past forecasts matched the live production. Forecast services already handle the sun's height, the roof and the weather, but not the site: trees, other buildings, the house's own wings, the panels' quirks. Those follow the sun's position in the sky, so the correction is learned per patch of sky (4° of height by 10° of direction, calculated from Home Assistant's location, nothing is sent anywhere) and, with a weather entity, separately for clear and cloudy hours. What is learned in December applies again in early January and the following November. A patch is used after four 15-minute observations; until then the patches around it stand in, and without those the forecast is used as it is. Newer observations keep weighing in, so trimmed trees or new leaves are picked up within a few days of that sun position. The learned table is in the diagnostics download.
4. **Cars** are planned first. Each car's need is worked out from its level, minimum level, charge limit and departure. A car that is not plugged in is included when its location says when it will be: at home now; away while an away calendar covers every resident, until that ends; otherwise home today at the usual arrival time (or after the drive, at 70 km/h over 1.3 × the straight-line distance), unless it is further than "far away". Its level on arrival is its level now minus the drive. Its charging cannot start before it arrives. Its energy goes into the cheapest slots before departure where every phase of the fuse has room, using the cautious high consumption estimate. "Charge now" uses the earliest slots instead. When the fuse leaves less than the car's full power in a slot, the car's current is lowered to fit (if it has a charging current entity) and put back afterwards.
5. **The battery** is planned around that with dynamic programming over the stored energy: for every slot it picks charge, use for the house, sell or hold to minimise cost, including wear cost. "Use for the house" covers the house only, not the car. Behind a summation meter, selling while a car charges nets out against the car's import, and the plan counts it that way. The plan is only remade when its inputs have changed. Energy left in the battery at the end is valued at a typical cheap price, so the plan does not empty the battery just because the horizon ends. With a battery reserve set, selling stops while the level is below that share of what the house is expected to draw from the battery (cautious estimate) until the next cheap slot.
   **When the battery leads** (an option), the battery is planned twice over the published prices: once as the battery itself would see it (the usual consumption for the time and day, no cars), and once with everything Home Assistant knows (occupancy, guests, the cars, planned or expected). Both plans are played against what is actually expected, with the battery deciding again in every slot from the level it has reached: when a car keeps it from charging, it catches up afterwards. If the second saves at least the "step in" amount, the slots where the two differ are overridden and the battery keeps its own mode everywhere else. The first plan stands in for the battery's own logic, which is not known; the comparison below shows how well that works in practice.

   **The comparison with the full planner.** Every finished slot is booked twice: what went through the grid meter (or an estimate) at that slot's price, and a simulated battery that follows the full planner's choice with the consumption, cars and solar that actually happened. The two batteries drift apart, so the difference in stored energy is valued at a typical cheap price. Battery wear is left out of both: this is money paid and received.
6. **Without prices** (the forecast has run out), the battery is handed back to its own automatic mode and cars charge right away. A car is never left uncharged because prices are missing.
7. **Control** follows the plan every minute. Battery mode changes are spaced at least the minimum switch time apart, checked after 90 seconds and retried once. Chargers stay on or off for at least two minutes before switching again.

## Examples

Show the plan in a dashboard with an ApexCharts card:

```yaml
type: custom:apexcharts-card
graph_span: 36h
span:
  start: minute
series:
  - entity: sensor.home_energy_planner_planned_cost
    name: Price
    type: line
    data_generator: |
      return entity.attributes.plan.map(s => [new Date(s.start).getTime(), s.buy]);
  - entity: sensor.home_energy_planner_planned_cost
    name: Cars
    type: column
    data_generator: |
      return entity.attributes.plan.map(s => [new Date(s.start).getTime(), s.cars_kw]);
  - entity: sensor.home_energy_planner_planned_cost
    name: Battery
    type: column
    data_generator: |
      return entity.attributes.plan.map(s => [new Date(s.start).getTime(), s.battery_kw]);
```

Set an early departure from a script or a calendar automation:

```yaml
action: home_energy_planner.set_departure
data:
  config_entry_id: YOUR_ENTRY_ID
  device_id: YOUR_CAR_DEVICE_ID
  departure: "2026-12-07 05:30:00"
  target: 90
```

Pause the battery while you work on it:

```yaml
action: home_energy_planner.pause
data:
  config_entry_id: YOUR_ENTRY_ID
  part: battery
  duration: "04:00:00"
```

## Backtesting

The `backtest` folder holds a small command line tool that replays exported history through the planner and compares the cost with a simple baseline (cars charge at once, battery unused). It needs no Home Assistant.

```bash
python -m backtest.run backtest/sample/sample.json
```

See [backtest/README.md](backtest/README.md) for the input format and how to export your own data.

## Troubleshooting

- **Status is `no_prices`.** The price sensor has no forecast for the coming slots. Check its attributes in **Developer tools → States**. A repair issue explains the same.
- **The battery does not follow the plan.** Check **Battery mode mismatch** and that the mode mapping in **Reconfigure** matches your select's options exactly.
- **A car is never recognised.** Check that its **Plugged in** sensor turns on when the cable is connected, and add an **Update button** if the car's data is slow to arrive.
- **Charging stops unexpectedly.** Look at **Fuse overload** and the `home_energy_planner_action` events of type `watchdog`.
- **Download diagnostics** from the integration's page when reporting a problem. Entity IDs are kept, but no location or personal data is included.

Debug logging:

```yaml
logger:
  logs:
    custom_components.home_energy_planner: debug
```

## Logs

The planner logs to `custom_components.home_energy_planner`. At the default level you see:

- each refit of the price model: hours used, average error on them, the weather points and their weights, and when the points were last reviewed;
- the grid tariff found from your prices, and when tariffs or fees change in the coming days;
- one line per day with the price forecast's average error and that of the recent-days estimate;
- any download that fails, and when the planner switches between the forecast and recent days.

Set the level to `debug` (in `logger:` or on the integration's page) for the model's coefficients and more. The diagnostics download includes the same price forecast details.

## Known limitations

- The battery can only be controlled through a select with modes. Direct power setpoints are not supported yet.
- Charging power is controlled by switching the charger on and off. The car's current is only changed by the watchdog and in slots where the fuse leaves less than full power.
- The fuse watchdog acts through the charger's and the car's integrations. When they are cloud services, a reaction can take a minute or more.
- House load is assumed to be spread evenly over the phases.
- The watchdog only stops the battery's grid charging while the planner controls the battery; in shadow mode it can only alert.
- Prices must be published as a forecast in a sensor attribute.
- One planner per Home Assistant instance.

## Removal

1. Turn off **Automatic control**. With a battery, the planner hands it back: the battery is set to "battery decides" and its own controller is turned back on if the planner turned it off.
2. Go to **Settings → Devices & services → Home Energy Planner**, open the **⋮** menu and pick **Delete**. The stored state (learned profiles and settings) is deleted with it.
3. Uninstall the integration in the Marketplace, or delete `custom_components/home_energy_planner`, and restart Home Assistant.

## Development

```bash
python3.14 -m venv .venv
. .venv/bin/activate
pip install -r requirements_test.txt
ruff check . && ruff format --check .
mypy custom_components/home_energy_planner backtest
pytest --cov
```

The planning logic lives in `custom_components/home_energy_planner/planner/` and has no Home Assistant imports, so it can be tested and backtested on its own.

## Licence

MIT. See [LICENSE](LICENSE). The place names in `places.json` come from [GeoNames](https://www.geonames.org/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)) and Unicode CLDR; `tools/build_places.py` builds the file.
