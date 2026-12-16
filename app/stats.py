"""Statistics from the score log: saving, self-use, battery cycles and forecast accuracy per local day.

`build` is a pure function: the score log, today's date and the battery capacity come in as arguments, nothing is
read from the database or the clock. Every figure is None (never NaN or a division by zero) when its input is missing.

Definitions (the dashboard help text repeats them):
  saving          kZ - k in EUR: costs without batteries minus actual costs (negative when the batteries cost money)
  self-use %      100 * (pv - ter) / pv: the share of the solar energy that was not sent to the grid (pv > 0)
  cycles          (lad + ont) / 2 / capacity: gross kWh charged and discharged, per kWh of battery capacity;
                  None for days logged before `lad`/`ont` existed
  forecast error  (forecast - measured) / measured * 100, as in the Week tab; consumption is vV against
                  afn - ter - acc + pv, solar is vPv against pv. Positive = forecast too high.
  complete day    a day before today with at least 80 measured quarters (days with 92 or 100 quarters count
                  as complete). Other days are listed but flagged and left out of the week and month totals.
Week = the last 7 days including today, month = the last 30; only complete days count. Each total says which days it
covers: `dagen` (complete days included), `venster_dagen` (7 / 30) and `tot` (last day included). The mean solar error
is the mean of the absolute errors. The self-use total skips days without solar energy (pv = 0 or missing).

Limits:
  - Self-use counts energy the batteries export to the grid as exported, and it is not clamped: it can be negative.
  - `pv` is an instantaneous solar sample taken at plan time and summed over all quarters of the day, while `ter`
    covers the measured quarters only, so the percentage can be biased upward.
  - Cycles are a lower bound: offsetting battery flows and flows within one quarter cancel, and a counter that is
    missing in one quarter can create a fake step in the next.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

MIN_QUARTERS = 80
WEEK_DAYS = 7
MONTH_DAYS = 30


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None or not math.isfinite(value) else round(value, digits)


def _error_pct(forecast: float | None, measured: float | None) -> float | None:
    if not forecast or measured is None or measured <= 0:
        return None
    return (forecast - measured) / measured * 100


def _day(day: str, today: str, record: dict, capacity: float) -> dict[str, Any]:
    n = _number(record.get('n')) or 0
    afn, ter, acc, pv = (_number(record.get(k)) for k in ('afn', 'ter', 'acc', 'pv'))
    cost, without = _number(record.get('k')), _number(record.get('kZ'))
    gross = [_number(record.get(k)) for k in ('lad', 'ont')]
    measured = n > 0
    if not measured:  # a day that started but has no measured quarter yet: the fields are still the initial zeros
        afn = ter = cost = without = None
    consumption = afn - ter - acc + pv if measured and None not in (afn, ter, acc, pv) else None  # type: ignore[operator]
    return {
        'dag': day,
        'besparing': _round(without - cost, 4) if measured and None not in (cost, without) else None,  # type: ignore[operator]
        'kosten': _round(cost, 4),
        'zonder_accu': _round(without, 4),
        'zon_kwh': _round(pv, 3),
        'afname_kwh': _round(afn, 3),
        'teruglevering_kwh': _round(ter, 3),
        'eigen_verbruik_pct': _round(100 * (pv - ter) / pv, 1) if pv and pv > 0 and ter is not None else None,
        'cycli': _round((gross[0] + gross[1]) / 2 / capacity, 2) if None not in gross and capacity > 0 else None,  # type: ignore[operator]
        'kwartieren': int(n),
        'volledig': day < today and n >= MIN_QUARTERS,
        'verbruik_fout_pct': _round(_error_pct(_number(record.get('vV')), consumption), 1),
        'zon_fout_pct': _round(_error_pct(_number(record.get('vPv')), pv), 1),
    }


def _totals(rows: list[dict[str, Any]], window: int, end: date | None) -> dict[str, Any]:
    full = [r for r in rows if r['volledig']]
    savings = [r['besparing'] for r in full if r['besparing'] is not None]
    cycles = [r['cycli'] for r in full if r['cycli'] is not None]
    used = [r for r in full if r['eigen_verbruik_pct'] is not None]
    pv = sum(r['zon_kwh'] for r in used)
    exported = sum(r['teruglevering_kwh'] for r in used)
    return {
        'dagen': len(full),
        'venster_dagen': window,
        'tot': end.isoformat() if end else None,
        'besparing': _round(sum(savings), 2) if savings else None,
        'cycli': _round(sum(cycles), 2) if cycles else None,
        'eigen_verbruik_pct': _round(100 * (pv - exported) / pv, 1) if pv > 0 else None,
        'kwartieren': sum(r['kwartieren'] for r in full),
    }


def build(*, score: dict[str, dict], today: str, capacities_kwh: float, days: int = 30) -> dict[str, Any]:
    """Per-day statistics for the last `days` days up to and including `today` (YYYY-MM-DD), plus week/month totals."""
    try:
        end = date.fromisoformat(today)
    except (TypeError, ValueError):
        end = None
    capacity = _number(capacities_kwh) or 0.0
    rows: list[dict[str, Any]] = []
    moments: list[date] = []
    if end is not None and isinstance(score, dict):
        start = end - timedelta(days=max(int(days), 1) - 1)
        for day in sorted(score):
            try:
                moment = date.fromisoformat(day)
            except (TypeError, ValueError):
                continue
            if start <= moment <= end and isinstance(score[day], dict):
                rows.append(_day(day, today, score[day], capacity))
                moments.append(moment)

    def last(n: int) -> list[dict[str, Any]]:
        return [r for r, m in zip(rows, moments, strict=True) if end is not None and m > end - timedelta(days=n)]

    errors = [abs(r['zon_fout_pct']) for r in rows if r['volledig'] and r['zon_fout_pct'] is not None]
    return {
        'dagen': rows,
        'totalen': {
            'week': _totals(last(WEEK_DAYS), WEEK_DAYS, end),
            'maand': _totals(last(MONTH_DAYS), MONTH_DAYS, end),
        },
        'zon_gemiddelde_fout_pct': _round(sum(errors) / len(errors), 1) if errors else None,
    }
