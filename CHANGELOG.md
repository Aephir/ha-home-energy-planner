# Changelog

## 0.2.1

- A car whose battery level is missing, for example after a restart, is asked for fresh data through its update button. Each try that does not help doubles the wait, up to a day, so a parked car is not kept awake.
- Vacation mode counts as days off. The away calendars and the residents' locations decide whether the house is empty and when the car is back, so it can be on while you are home. Without residents, the house still counts as empty.

## 0.2.0

- Away calendars recognise trips by the country, region or larger city in the title, and who is away by the names in it, in upper or lower case. When nobody is named, everyone is away unless the calendar is set to certain residents.
- New options under **Trips and return**: residents whose absence means the house is empty, names for groups, and the time you are home on the last day of a trip entered in whole days (07:00).
- On the first day of a trip the calendar decides, even while people are still home. From the second day, someone who is home counts as home.
- Nobody is expected home before they could be back from where their phone is.
- When everyone is far away and no calendar says when you are back, a notification asks for the day. It can also be set in the new **Expected home** entity.
- The average consumption is kept per set of people at home, in the diagnostics, to see whether it makes a difference. The plan does not use it.

## 0.1.1 (2026-12-24)

- A battery that goes back to its own automatic mode by itself, for example at midnight, gets the planned mode again. It was taken for a manual change, which stopped the planner until someone answered. If it happens four times within an hour, the planner leaves the battery alone and sends an alert.
- A battery that is offline for a moment is no longer taken for a manual change.

## 0.1.0 (2026-12-23)

First version.

- The planner decides the battery mode in every slot by default. A battery without a hold mode runs in its own automatic mode when the plan wants to hold, with its own controller switched back on.
- The battery is left alone while its status sensor reports a job of its own, such as a regular full charge for upkeep.
- As an option, the battery keeps its own automatic mode. The planner then steps in only where what Home Assistant knows (cars, an empty house, guests) is expected to save at least a set amount (0.5 by default), allowing for the battery catching up by itself after a car has charged, says so in a notification with a **Let the battery decide** button, and hands back afterwards.
- Cars charge in the cheapest unbroken stretch by default, and the battery charges before or after them, instead of the car being switched on and off between scattered cheap slots (option **Charge in one stretch**).
- The solar forecast is corrected per position of the sun in the sky instead of per clock hour, and, with an optional weather entity, separately for clear and cloudy hours. Shade from trees and buildings is learned once and applies again whenever the sun is in the same place, in any season.
- A diagnostic **Full planner advantage** sensor compares, slot by slot, what actually happened with what the full planner would have done with the same consumption. An optional grid power sensor makes it exact.
- Plans the home battery and car charging in 15-minute slots for the lowest cost, using the price forecast, the expected house consumption and the solar forecast.
- Keeps the main fuse safe: the fuse watchdog stops the battery's grid charging first, then lowers or stops car charging when a phase goes over its limit.
- Plans every phase within the fuse, with a setting for the phase of a single-phase inverter.
- Notices manual battery mode changes and EV Smart Charging running alongside, and asks what to do.
- Chargers can use a plug sensor; an unavailable sensor never counts as "unplugged".
- A charger or battery reporting the planner's own command late, or a charging session ending by itself, is not taken for a manual change.
- Manual overrides survive a restart. "Charge now" charges in the earliest slots and lasts one session.
- Unknown cars: charge now, or charge for 2 or 5 hours in the cheapest slots.
- When the fuse leaves less than full power, the car's current is lowered to fit and put back afterwards.
- Cars leaving after the published prices can wait for hours estimated to be cheaper. In DK1 and DK2 prices are estimated from the wind and solar forecast (Energi Data Service and Open-Meteo, no account needed), elsewhere from recent days.
- The estimated buy prices use the grid tariff, Energinet's fees and the tax published for each date (DatahubPricelist), so a change of season or a new year's tariffs is right from the first hour. The household's grid tariff is found automatically from its buy prices.
- Every price estimate is checked against the published price and the recent-days estimate. If the forecast has been worse over 30 days, the planner uses recent days and raises a repair issue until it is better. A diagnostic **Price forecast** sensor and the log show the details.
- Cars are planned before they are plugged in: from the car's location, the planner expects it home now, today, or when the away calendar ends, with its level minus the drive home. A reminder asks to plug in when charging is planned within the hour.
- Each car has a minimum level (charged whatever the price) and charges up to its own charge limit only when cheap compared with the surrounding days. A one-off **Next departure** replaces the daily departure time until it has passed.
- The battery covers the house first; an adjustable reserve keeps it from selling energy the house will need before the next cheap hours.
- Optional: cars prefer slots with expected solar surplus.
- Fuse watchdog: estimates missing phase readings and alerts, stops at the charger when lowering the current fails and with the car's own charging switch when the charger does not answer, resumes by itself at full current, asks before resuming at a lower current (starting anyway after 15 minutes), and switches back on what it switched off.
- Nothing fails silently: inputs unavailable for 10 minutes raise one alert and a repair issue saying what the planner assumes instead.
- Without prices the battery is handed back to its own mode and cars charge right away. The battery is also handed back when Home Assistant shuts down, but not when settings change.
- Alerts are time-sensitive on iOS and high priority on Android.
- Cars with or without an integration, several cars and chargers, unknown cars.
- Learns the consumption profile per day type and occupancy (away, home, guests); can seed it from long-term statistics, filed under who was home at the time where that is known.
- Priority phones always get every alert.
- Shadow mode: with automatic control off, the planner shows what it would do without doing it.
- Actionable phone notifications, one per topic, cleared on all phones when answered on one.
- Backtest harness that replays exported history.
- Away calendars take trip words as tags: only events whose title contains one of them count as a trip.
