"""Configuration of the bridge, stored in the container and served to the bridge.

The container only stores and validates this; it never talks to a device. The bridge fetches the configuration
(with the bearer token) and builds its drivers from it. The reserve (`min`) and the power limit of a battery come
from the household profile, not from here; a battery may lower its own limit with `max_w`, never raise it."""

from __future__ import annotations

import math
import re
from typing import Any

from bridge.drivers import MAX_WATT, REGISTRY, DriverError

MASK = '***'
MAX_ITEMS = 8
MAX_KEY = 40
MAX_VALUE = 1000
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,29}$')
SLOT_ROLE = {'meter': 'meter', 'zon': 'solar', 'accus': 'battery'}


class Invalid(ValueError):
    """Input that cannot be used; the message is shown to the user (Dutch)."""


def _fields(driver: str) -> dict[str, dict]:
    return {f['key']: f for f in REGISTRY[driver].describe()}


def _settings(driver: str, raw: Any, where: str) -> dict[str, str | int | float]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise Invalid(f'{where}: instellingen hebben een onbekend formaat')
    fields = _fields(driver)
    out: dict[str, str | int | float] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or len(key) > MAX_KEY or key not in fields:
            raise Invalid(f'{where}: onbekende instelling {str(key)[:MAX_KEY]!r} voor {driver}')
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise Invalid(f'{where}: {key} moet tekst of een getal zijn')
        if isinstance(value, float) and not math.isfinite(value):
            raise Invalid(f'{where}: {key} is geen geldig getal')
        if isinstance(value, str):
            value = value.strip()
            if len(value) > MAX_VALUE:
                raise Invalid(f'{where}: {key} is te lang (maximaal {MAX_VALUE} tekens)')
            if value == '':
                continue
        out[key] = value
    for key, f in fields.items():
        if f['required'] and key not in out:
            raise Invalid(f'{where}: {f["label"]} ontbreekt')
    return out


def _driver(item: Any, slot: str, where: str) -> tuple[str, dict]:
    if not isinstance(item, dict):
        raise Invalid(f'{where}: onbekend formaat')
    name = item.get('driver')
    if not isinstance(name, str) or name not in REGISTRY:
        raise Invalid(f'{where}: kies een driver uit {", ".join(sorted(REGISTRY))}')
    values = _settings(name, item.get('settings'), where)
    role = values.get('role') or REGISTRY[name].ROLE
    if role != SLOT_ROLE[slot]:
        raise Invalid(f'{where}: driver {name} is geen {SLOT_ROLE[slot]}-driver (rol {role})')
    try:
        REGISTRY[name].validate(values)
    except DriverError as e:
        raise Invalid(f'{where}: {e}') from e
    return name, values


def _name(item: dict, default: str, where: str) -> str:
    name = item.get('naam', default)
    if not isinstance(name, str) or not NAME.match(name):
        raise Invalid(f'{where}: naam moet kleine letters, cijfers en streepjes zijn')
    return name


def clean(payload: dict, battery_names: list[str]) -> dict[str, Any]:
    """{'meter': {...}|None, 'zon': [...], 'accus': [...]} from the dashboard form, checked against the drivers
    and the batteries of the profile. Raises Invalid."""
    meter = payload.get('meter')
    if meter is not None:
        driver, values = _driver(meter, 'meter', 'Meter')
        meter = {'driver': driver, 'settings': values}
    solar_in = payload.get('zon') or []
    batteries_in = payload.get('accus') or []
    if not isinstance(solar_in, list) or not isinstance(batteries_in, list):
        raise Invalid('Zon en accus moeten lijsten zijn')
    if len(solar_in) > MAX_ITEMS:
        raise Invalid(f'Zon: maximaal {MAX_ITEMS} omvormers')
    if len(batteries_in) > len(battery_names):
        raise Invalid(f"Accu's: het profiel kent {len(battery_names)} accu's, kies er niet meer")
    solar = []
    for i, z in enumerate(solar_in, 1):
        where = f'Zon {i}'
        driver, values = _driver(z, 'zon', where)
        solar.append({'naam': _name(z, f'zon-{i}', where), 'driver': driver, 'settings': values})
    batteries = []
    for i, b in enumerate(batteries_in):
        if not isinstance(b, dict):
            raise Invalid(f'Accu {i + 1}: onbekend formaat')
        name = b.get('naam', battery_names[i])
        if name not in battery_names:
            raise Invalid(f'Accu {str(name)[:30]}: staat niet in het profiel ({", ".join(battery_names)})')
        where = f'Accu {name}'
        driver, values = _driver(b, 'accus', where)
        max_w = b.get('max_w')
        if max_w in ('', None):
            max_w = None
        elif isinstance(max_w, bool) or not isinstance(max_w, (int, float)) or not 0 < max_w <= MAX_WATT:
            raise Invalid(f'{where}: max_w moet tussen 0 en {MAX_WATT} W liggen')
        elif isinstance(max_w, float) and not math.isfinite(max_w):
            raise Invalid(f'{where}: max_w is geen geldig getal')
        batteries.append({'naam': name, 'driver': driver, 'settings': values, 'max_w': max_w})
    for label, items in (('Zon', solar), ("Accu's", batteries)):
        if len({x['naam'] for x in items}) != len(items):
            raise Invalid(f'{label}: elke naam kan maar één keer voorkomen')
    return {'meter': meter, 'zon': solar, 'accus': batteries}


def _secret_keys(driver: str) -> set[str]:
    return {k for k, f in _fields(driver).items() if f['kind'] == 'password'}


def settings_for_dashboard(config: dict | None) -> dict | None:
    """A copy of the config with every password-kind setting replaced by '***'."""
    if not config:
        return config

    def mask(item):
        if item['driver'] not in REGISTRY:   # unknown driver: we cannot tell what is secret, so hide everything
            return {**item, 'settings': {k: MASK for k in item['settings']}}
        secret = _secret_keys(item['driver'])
        return {**item, 'settings': {k: (MASK if k in secret else v) for k, v in item['settings'].items()}}

    return {
        'meter': mask(config['meter']) if config.get('meter') else None,
        'zon': [mask(z) for z in config.get('zon', [])],
        'accus': [mask(a) for a in config.get('accus', [])],
    }


def restore_masked(payload: dict, stored: dict | None) -> dict:
    """The form payload with '***' put back to the stored value of the same slot and key, so the dashboard can
    save without having to know the passwords. A '***' without a stored value for that slot, key and driver is
    refused: it must never be saved as a real password."""
    stored = stored or {}

    def old(slot: str, item: dict) -> dict:
        if slot == 'meter':
            candidates = [stored.get('meter') or {}]
        else:
            candidates = [s for s in stored.get(slot, []) if s.get('naam') == item.get('naam')]
        for c in candidates:
            if c.get('driver') == item.get('driver'):   # a changed driver does not inherit the old secrets
                return c.get('settings', {})
        return {}

    def fix(slot: str, item: Any):
        if not isinstance(item, dict) or not isinstance(item.get('settings'), dict):
            return item
        before = old(slot, item)
        values = {}
        for k, v in item['settings'].items():
            if v == MASK:
                if k not in before:
                    who = item.get('naam') or 'Meter'
                    raise Invalid(f'{who}: vul {k} opnieuw in (er is nog geen waarde opgeslagen)')
                v = before[k]
            values[k] = v
        return {**item, 'settings': values}

    out = dict(payload)
    if payload.get('meter') is not None:
        out['meter'] = fix('meter', payload['meter'])
    for slot in ('zon', 'accus'):
        if isinstance(payload.get(slot), list):
            out[slot] = [fix(slot, x) for x in payload[slot]]
    return out
