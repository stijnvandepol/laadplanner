"""Score log: per local day what was predicted and what really happened, and the costs with and without
the batteries. It is the yardstick for every improvement and the input of the weekly review.

Same fields as the 'lp_score' of the reference script, so the dashboard and the review read both alike:
  vanaf  local time of the first plan of the day     vV / vPv  predicted consumption / solar (kWh)
  n      measured quarters                           pv        solar (kWh)
  afn    from the grid (kWh)                         ter       to the grid (kWh)
  acc    net charged into the batteries (kWh)        p         average price of the day
  lad    gross charged into the batteries (kWh)      ont       gross discharged from the batteries (kWh)
         (per quarter: the positive / negative part of the net battery energy; missing in older days)
  k      costs (EUR)                                 kZ        costs had there been no batteries (EUR)
  act    quarters per action
  vsp    forecast for later days: [average price, consumption, solar, 1 = price was predicted]
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import tzinfo
from typing import Any

from .core import PlanResult, QuarterPrice
from .timeutil import local_day, parse_minute, round_to, to_datetime

KEEP_DAYS = 60
FULL_DAY_QUARTERS = 90  # a later day counts as forecast from this many quarters
MAX_GAP_MS = 40 * 60_000  # counters further apart are not compared
MAX_METER_KWH = 5  # per quarter; more is a counter jump, not consumption
MAX_BATTERY_KWH = 3


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _new_day(now_ms: int, tz: tzinfo, result: PlanResult, prices: Sequence[QuarterPrice]) -> dict[str, Any]:
    """The first plan of a day is kept as that day's forecast."""
    today = local_day(now_ms, tz)
    per_day: dict[str, dict[str, float]] = {}
    for row, (consumption, solar, buy, _sell) in zip(result.rows, result.forecast, strict=True):
        x = per_day.setdefault(local_day(parse_minute(row[0]), tz), {'v': 0, 'pv': 0, 'p': 0, 'n': 0, 'vsp': 0})
        x['v'] += consumption
        x['pv'] += solar
        x['p'] += buy
        x['n'] += 1
        x['vsp'] += 1 if row[6] else 0
    mine = per_day.get(today, {'v': 0, 'pv': 0})
    today_prices = [p.buy for p in prices if local_day(p.start_ms, tz) == today]
    return {
        'vanaf': to_datetime(now_ms).astimezone(tz).strftime('%H:%M'),
        'vV': round_to(mine['v'], 1),
        'vPv': round_to(mine['pv'], 1),
        'n': 0,
        'pv': 0,
        'afn': 0,
        'ter': 0,
        'acc': 0,
        'k': 0,
        'kZ': 0,
        'act': {},
        'vsp': {
            day: [round_to(x['p'] / x['n'], 4), round_to(x['v'], 1), round_to(x['pv'], 1), 1 if x['vsp'] else 0]
            for day, x in per_day.items()
            if day != today and x['n'] >= FULL_DAY_QUARTERS
        },
        'p': round_to(sum(today_prices) / len(today_prices), 4) if today_prices else None,
    }


def update(
    score: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    now_ms: int,
    quarter: str,
    tz: tzinfo,
    measurement: dict,
    result: PlanResult,
    prices: Sequence[QuarterPrice],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Adds this quarter to the score log. Returns (score, counters to compare with next quarter).
    A quarter is counted once: a second call for the same quarter changes nothing."""
    score = dict(score) if isinstance(score, dict) else {}
    today = local_day(now_ms, tz)
    day = score.get(today)
    if not isinstance(day, dict):
        day = score[today] = _new_day(now_ms, tz, result, prices)
    if isinstance(previous, dict) and previous.get('kw') == quarter:
        return score, previous

    meter = measurement.get('meter') or {}
    imported, exported = _number(meter.get('afname_kwh')), _number(meter.get('teruglevering_kwh'))
    battery_net = sum(
        (_number(b.get('geladen_kwh')) or 0) - (_number(b.get('ontladen_kwh')) or 0)
        for b in measurement.get('accus') or []
        if isinstance(b, dict)
    )
    if (
        isinstance(previous, dict)
        and None not in (imported, exported, previous.get('afn'), previous.get('ter'))
        and now_ms - previous.get('t', 0) < MAX_GAP_MS
    ):
        d_in, d_out = imported - previous['afn'], exported - previous['ter']  # type: ignore[operator]
        d_battery = battery_net - previous['acc']
        if 0 <= d_in < MAX_METER_KWH and 0 <= d_out < MAX_METER_KWH and abs(d_battery) < MAX_BATTERY_KWH:
            without = d_in - d_out - d_battery  # what the grid had delivered without batteries
            day['afn'] = round_to(day['afn'] + d_in, 3)
            day['ter'] = round_to(day['ter'] + d_out, 3)
            day['acc'] = round_to(day['acc'] + d_battery, 3)
            if day['n'] == 0:  # the gross fields start with the first measured quarter, not in the first plan (the
                day.setdefault('lad', 0)  # record of the first plan equals the reference script's)
                day.setdefault('ont', 0)
            if 'lad' in day and 'ont' in day:  # a day that started before these fields has no usable gross figure
                day['lad'] = round_to(day['lad'] + max(d_battery, 0), 3)
                day['ont'] = round_to(day['ont'] + max(-d_battery, 0), 3)
            day['k'] = round_to(day['k'] + d_in * previous['koop'] - d_out * previous['verkoop'], 4)
            price = previous['koop'] if without >= 0 else previous['verkoop']
            day['kZ'] = round_to(day['kZ'] + without * price, 4)
            day['n'] += 1
    day['pv'] = round_to(day['pv'] + result.solar_now_w / 1000 * 0.25, 3)
    day['act'][result.action] = day['act'].get(result.action, 0) + 1

    for old in sorted(score)[:-KEEP_DAYS]:
        del score[old]
    buy, sell = result.forecast[0][2], result.forecast[0][3]
    return score, {
        't': now_ms,
        'kw': quarter,
        'afn': imported,
        'ter': exported,
        'acc': battery_net,
        'koop': buy,
        'verkoop': sell,
    }
