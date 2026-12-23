# Backtest

Replays recorded history through the planner and compares three strategies:

| Strategy | What it does |
|---|---|
| `no_battery` | Cars charge at full power as soon as they arrive. The battery is not used. |
| `self_use` | Cars as above. The battery covers the house load and stores solar surplus, which is what most batteries do on their own. |
| `planner` | Follows the planner, replanning every hour (`--replan-minutes`). |

The planner only sees what it would have seen live: day-ahead prices appear at the publish hour (13:00 local by default), the load forecast is learned from the past only, and solar uses `pv_forecast` when given (otherwise the actual production, which flatters the planner a little). During the warm-up days (`--warmup-days`, default 7) the planner only learns and the battery runs in self use.

`adjusted` is the cost with the change in stored battery energy valued at a typical cheap price, so a strategy that ends with an empty battery does not look better than it is. `short` is energy the cars missed at departure.

## Running

The backtest runs outside Home Assistant but imports the integration package, so install the test requirements first (`pip install -r requirements_test.txt`).

```bash
python -m backtest.run backtest/sample/sample.json
python -m backtest.run my_house.json --warmup-days 14 --replan-minutes 15
python -m backtest.run my_house.json --oracle-load   # plan with the actual load
python -m backtest.run my_house.json --json
```

`backtest/sample/sample.json` is synthetic: `python -m backtest.make_sample` rebuilds it.

## Input format

```json
{
  "timezone": "Europe/Copenhagen",
  "site": {"phases": 3, "fuse_a": 25, "voltage": 230, "export_allowed": true},
  "sell_fee": 0.015,
  "day_ahead_publish_hour": 13,
  "battery": {
    "capacity_kwh": 20, "min_soc": 0.15, "max_soc": 0.9,
    "max_charge_kw": 5, "max_discharge_kw": 5,
    "round_trip_efficiency": 0.9, "wear_cost": 0.07, "start_soc": 0.5,
    "intents": ["self_use", "grid_charge", "export", "idle"]
  },
  "cars": [
    {"id": "car", "capacity_kwh": 75, "max_kw": 11, "efficiency": 0.9, "limit": 90,
     "sessions": [
       {"arrive": "2026-11-02T16:30:00+00:00", "depart": "2026-11-03T06:30:00+00:00",
        "soc": 45, "target": 80}
     ]}
  ],
  "series": {
    "buy":  [{"start": "2026-11-02T00:00:00+00:00", "value": 1.82}],
    "spot": [{"start": "2026-11-02T00:00:00+00:00", "value": 0.61}],
    "load": [{"start": "2026-11-02T00:00:00+00:00", "value": 0.55}],
    "pv":   [{"start": "2026-11-02T00:00:00+00:00", "value": 0.0}],
    "pv_forecast": []
  }
}
```

- Every time needs a time zone. Series may be hourly or 15-minute; each value lasts until the next one.
- `buy` is the total price per kWh. `spot` is optional; without it, the buy price minus `sell_fee` is used for selling.
- `load` is the house consumption in kW **without** car charging. `pv` is the actual production in kW.
- `battery` can be left out. `cars` can be empty.

## Exporting your own data

In Home Assistant, open **History**, pick the price, consumption and solar sensors and a period, and use **Download data** to get a CSV with `entity_id,state,last_changed`. Convert each sensor's rows to `{"start": last_changed, "value": state}` lists in the format above. Car sessions can be read off the history of the car's "plugged in" and battery level sensors.

Keep exported files out of the repository: they describe your household.
