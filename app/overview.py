"""The glance view: what the system is doing now, the batteries, today's saving and a one-word health verdict.

`build` is a pure function: everything it needs comes in as arguments (`now` included), nothing is read from the
database or the clock. Every field is None (or empty) when its input is missing, and never NaN.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import conf
from planner import control

IDLE_W = 20  # below this the battery counts as idle (same threshold as the Now tab)
SEVERITY = {'ok': 0, 'wacht': 1, 'waarschuwing': 2, 'fout': 3}
QUARTER_FORMAT = '%Y-%m-%dT%H:%M'


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _parse(text: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _quarter(moment: datetime) -> str:
    moment = moment.astimezone(UTC)
    return moment.replace(minute=moment.minute // 15 * 15).strftime(QUARTER_FORMAT)


def _state(now: datetime, plan: Any, status: Any, override: Any, strategy: str) -> dict[str, Any]:
    current = _quarter(now)
    reason = None  # the reason belongs to the quarter the status was made for; an older one explains an old plan
    if isinstance(status, dict) and isinstance(status.get('reden'), str):
        made = _parse(status.get('t'))
        reason = status['reden'] if made is not None and _quarter(made) == current else None
    rows = plan.get('slots') if isinstance(plan, dict) else None
    rows = rows if isinstance(rows, list) else []
    rows = [r for r in rows if isinstance(r, list) and len(r) > 1 and isinstance(r[0], str)]
    until = _parse(override.get('tot')) if isinstance(override, dict) else None
    if until is not None and until > now and override.get('actie') in control.OVERRIDE_ACTIONS:
        return {'actie': override['actie'], 'reden': reason, 'tot': until.strftime(QUARTER_FORMAT), 'handmatig': True,
                'plan': any(r[0][:16] == current for r in rows)}
    for i, row in enumerate(rows):
        if row[0][:16] == current:
            end = next((r[0][:16] for r in rows[i + 1 :] if r[1] != row[1]), None)
            return {'actie': row[1], 'reden': reason, 'tot': end, 'handmatig': False, 'plan': True}
    # no plan row for this quarter: an old plan is not shown as current
    action = 'AUTO' if strategy == control.STRATEGY_ZERO else None
    return {'actie': action, 'reden': reason if action else None, 'tot': None, 'handmatig': False, 'plan': False}


def _batteries(status: Any, batteries: list[tuple[str, float]]) -> tuple[list[dict[str, Any]], float | None]:
    measured: dict[str, dict] = {}
    for a in (status.get('accus') if isinstance(status, dict) else None) or []:
        if isinstance(a, dict) and isinstance(a.get('naam'), str):
            measured[a['naam']] = a  # one entry per battery, the last one counts
    out, weights = [], []
    for name, capacity in batteries:
        a = measured.get(name, {})
        soc, watt = _number(a.get('soc')), _number(a.get('w'))
        direction = None if watt is None else 'laden' if watt > IDLE_W else 'ontladen' if watt < -IDLE_W else 'stil'
        out.append({'naam': name, 'soc': soc, 'w': watt, 'richting': direction})
        if soc is not None:
            weights.append((soc, _number(capacity) or 0.0))
    total_capacity = sum(c for _, c in weights)
    if not weights:
        return out, None
    if total_capacity <= 0:
        return out, sum(s for s, _ in weights) / len(weights)
    return out, sum(s * c for s, c in weights) / total_capacity


def _today(score: Any) -> dict[str, Any]:
    score = score if isinstance(score, dict) else {}
    cost, without = _number(score.get('k')), _number(score.get('kZ'))
    saving = round(without - cost, 2) if cost is not None and without is not None else None
    quarters = _number(score.get('n'))
    measured = int(quarters) if quarters is not None and quarters > 0 else 0
    if not measured:  # a fresh score day starts at zeros; nothing measured yet is not a saving of 0.00
        return {'besparing': None, 'kosten': None, 'zonder_accu': None, 'kwartieren': 0}
    return {'besparing': saving, 'kosten': cost, 'zonder_accu': without, 'kwartieren': measured}


def _health(checks: Any) -> dict[str, Any]:
    checks = [c for c in checks or [] if isinstance(c, dict) and c.get('staat') in SEVERITY]
    if not checks:
        return {'staat': 'wacht', 'aantal_open': 0, 'eerste': None}
    worst = max(checks, key=lambda c: SEVERITY[c['staat']])  # the first of equally severe checks
    open_checks = [c for c in checks if c['staat'] != 'ok']
    first = {'id': worst.get('id'), 'staat': worst['staat']} if worst['staat'] != 'ok' else None
    return {'staat': worst['staat'], 'aantal_open': len(open_checks), 'eerste': first}


def _age(now: datetime, last_receipt: Any) -> dict[str, Any]:
    moment = _parse(last_receipt) if last_receipt else None
    if moment is None:
        return {'minuten': None, 'oud': True}
    minutes = round((now - moment).total_seconds() / 60, 1)
    return {'minuten': minutes, 'oud': minutes > conf.ONTVANGST_OUD_MIN}


def build(*, now: datetime, plan: Any, status: Any, score_today: Any,
          batteries: list[tuple[str, float]], checks: list[dict], last_receipt: str | None, override: Any,
          strategy: str) -> dict[str, Any]:
    """The glance data. `batteries` are the profile's (name, capacity kWh); `status` already carries those names.

    `toestand.plan` says whether the plan has a row for the current quarter; `reden` is only given when the status
    was made in the current quarter. `toestand.tot` None means 'until the end of the plan' (no later quarter with
    another action). A plan without a row for the current quarter (old plan) gives no action. `totaal_soc` only
    counts batteries that report a soc: `accus_gemeten` of `accus_totaal` say how many that is. Staleness of the data
    is in `actueel`."""
    now = now if now.tzinfo else now.replace(tzinfo=UTC)
    accus, total = _batteries(status, batteries)
    measured = sum(a['soc'] is not None for a in accus)
    return {'toestand': _state(now, plan, status, override, strategy), 'accus': accus, 'totaal_soc': total,
            'accus_gemeten': measured, 'accus_totaal': len(accus),
            'vandaag': _today(score_today), 'gezondheid': _health(checks), 'actueel': _age(now, last_receipt)}
