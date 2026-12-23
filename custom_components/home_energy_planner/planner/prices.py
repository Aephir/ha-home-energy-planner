"""Price helpers: sell price, car value price and terminal value."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from statistics import median

from .models import PriceSlot


def percentile(values: Sequence[float], fraction: float) -> float:
    """Linear-interpolated percentile, ``fraction`` between 0 and 1."""
    if not values:
        raise ValueError("percentile of empty sequence")
    ordered = sorted(values)
    fraction = min(max(fraction, 0.0), 1.0)
    position = fraction * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    weight = position - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def sell_price(spot: float | None, fee: float) -> float | None:
    """Price received for exported energy: spot minus the producer fee.

    Negative spot prices are passed through, so the result can be negative.
    """
    if spot is None:
        return None
    return spot - fee


def build_price_slots(
    starts: Sequence[datetime],
    buy: Sequence[float | None],
    spot: Sequence[float | None] | None,
    fee: float,
) -> list[PriceSlot]:
    """Combine resampled buy and spot series into slots.

    The horizon ends at the first slot without a buy price.
    """
    slots: list[PriceSlot] = []
    for index, start in enumerate(starts):
        price = buy[index]
        if price is None:
            break
        spot_value = spot[index] if spot is not None and index < len(spot) else None
        slots.append(PriceSlot(start, price, sell_price(spot_value, fee)))
    return slots


ESTIMATE_DAYS = 7
ESTIMATE_PREMIUM = 0.10
"""Estimated prices are made this much dearer, so a known price wins a close call."""


def estimate_prices(
    history: Mapping[datetime, float],
    starts: Sequence[datetime],
    days: int = ESTIMATE_DAYS,
    premium: float = ESTIMATE_PREMIUM,
) -> list[PriceSlot]:
    """Estimate prices past the published horizon from the same time on recent days.

    Each slot gets the median of the price at the same time of day over the
    last ``days`` days, plus a premium for the uncertainty. Recent days carry
    the season with them: in summer the cheap hours are often midday, in winter
    at night. Stops at the first slot with no history.
    """
    slots: list[PriceSlot] = []
    for start in starts:
        seen = [
            history[start - timedelta(days=day)]
            for day in range(1, days + 1)
            if start - timedelta(days=day) in history
        ]
        if not seen:
            break
        value = median(seen)
        slots.append(PriceSlot(start, value + abs(value) * premium, None, estimated=True))
    return slots


def car_value_price(
    history: Sequence[float],
    fill_fraction: float,
    cheap_start: float = 0.30,
    cheap_end: float = 0.05,
) -> float | None:
    """Highest price worth paying for energy beyond the car's need.

    The threshold slides from the cheapest ``cheap_start`` share of recent
    prices (an empty car takes more) down to the cheapest ``cheap_end`` share
    (a nearly full car only takes very cheap energy).
    """
    if not history:
        return None
    fill = min(max(fill_fraction, 0.0), 1.0)
    share = cheap_start + (cheap_end - cheap_start) * fill
    return percentile(history, share)


def terminal_price(slots: Sequence[PriceSlot], efficiency: float) -> float:
    """Value of one stored kWh at the end of the horizon.

    Uses the median of the cheaper half of the buy prices, scaled by the
    discharge efficiency. This keeps the planner from emptying the battery just
    because the horizon ends, without rewarding hoarding.
    """
    if not slots:
        return 0.0
    prices = sorted(slot.buy for slot in slots)
    cheaper = prices[: max(1, len(prices) // 2)]
    return percentile(cheaper, 0.5) * efficiency
