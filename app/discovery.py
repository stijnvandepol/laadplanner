"""Discovery: the Homey script lists its devices, the dashboard lets the user say which is the meter, the solar
inverters and the batteries, and the container writes that choice into the script it hands out.

The mapping never travels at run time: the script keeps its own device ids and safety rules (protocol v1 is
unchanged), so a wrong choice here cannot reach a device without the user pasting the new script."""

from __future__ import annotations

import re
from typing import Any

MAX_DEVICES = 400
DRIVERS = ('marstek_venus', 'homey_target_power')
ID = re.compile(r'^[A-Za-z0-9._:\-]{1,80}$')
CAPABILITY = re.compile(r'^[A-Za-z0-9._\-]{1,80}$')
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,29}$')


class Invalid(ValueError):
    """Input that cannot be used; the message is shown to the user (Dutch)."""


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ''


def clean_devices(payload: dict) -> list[dict[str, Any]]:
    """The device list as the script sent it, reduced to what the dashboard shows. No other fields are kept."""
    devices = payload.get('apparaten')
    if not isinstance(devices, list):
        raise Invalid('apparaten ontbreekt')
    out = []
    for d in devices[:MAX_DEVICES]:
        if not isinstance(d, dict) or not ID.match(str(d.get('id', ''))):
            continue
        capabilities = [c for c in (d.get('capabilities') or []) if isinstance(c, str) and CAPABILITY.match(c)]
        out.append(
            {
                'id': d['id'],
                'naam': _text(d.get('naam'), 60),
                'klasse': _text(d.get('klasse'), 30),
                'driver': _text(d.get('driver'), 80),
                'capabilities': capabilities[:60],
            }
        )
    return out


def guess(device: dict[str, Any]) -> dict[str, Any]:
    """Suggested role of a device: 'meter', 'zon', 'accu' or None."""
    caps, klass = set(device['capabilities']), device['klasse']
    if 'measure_battery' in caps and klass in ('battery', 'other', ''):
        driver = 'marstek_venus' if 'marstek' in device['driver'].lower() else 'homey_target_power'
        return {'rol': 'accu', 'driver': driver}
    if 'meter_power.consumed' in caps and 'measure_power' in caps:
        return {'rol': 'meter'}
    if klass in ('solarpanel', 'solar') and 'measure_power' in caps:
        return {'rol': 'zon', 'capability': 'measure_power'}
    return {'rol': None}


def with_guesses(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**d, 'gok': guess(d)} for d in devices]


def checked_mapping(payload: dict, devices: list[dict[str, Any]], battery_names: list[str]) -> dict[str, Any]:
    """{'meter': id, 'zon': [{'id', 'capability', 'naam'?}], 'accus': [{'id', 'driver', 'naam'}]}, checked against
    the devices that were reported and the batteries of the profile."""
    known = {d['id']: d for d in devices}

    def device(identifier: Any, what: str) -> dict[str, Any]:
        if not isinstance(identifier, str) or identifier not in known:
            raise Invalid(f'{what}: dit apparaat is niet gemeld door het script')
        return known[identifier]

    meter = device(payload.get('meter'), 'Meter')
    solar = []
    for i, z in enumerate(payload.get('zon') or [], 1):
        if not isinstance(z, dict):
            raise Invalid('Zon: onbekend formaat')
        d = device(z.get('id'), 'Zonnepanelen')
        capability = z.get('capability') or 'measure_power'
        if capability not in d['capabilities'] or not CAPABILITY.match(capability):
            raise Invalid(f'Zonnepanelen: {d["naam"] or d["id"]} heeft geen {capability}')
        name = z.get('naam') if isinstance(z.get('naam'), str) and NAME.match(z['naam']) else f'zon-{i}'
        solar.append({'id': d['id'], 'capability': capability, 'naam': name})
    batteries = payload.get('accus')
    if not isinstance(batteries, list) or not batteries:
        raise Invalid("Accu's: kies minstens één accu")
    if len(batteries) > len(battery_names):
        raise Invalid(f"Accu's: het profiel kent {len(battery_names)} accu's, kies er niet meer")
    result = []
    for i, b in enumerate(batteries):
        if not isinstance(b, dict) or b.get('driver') not in DRIVERS:
            raise Invalid(f'Accu {i + 1}: kies een driver uit {", ".join(DRIVERS)}')
        name = b.get('naam', battery_names[i])   # the dashboard names the battery; without it the order counts
        if name not in battery_names:
            raise Invalid(f'Accu {name}: staat niet in het profiel ({", ".join(battery_names)})')
        result.append({'naam': name, 'id': device(b.get('id'), f'Accu {name}')['id'], 'driver': b['driver']})
    if len({b['naam'] for b in result}) != len(result):
        raise Invalid("Accu's: elke accu uit het profiel kan maar één keer voorkomen")
    ids = [meter['id'], *(z['id'] for z in solar if z['id'] == meter['id']), *(b['id'] for b in result)]
    if len(set(ids)) != len(ids) or len({b['id'] for b in result}) != len(result):
        raise Invalid('Eén apparaat kan maar één rol hebben')
    return {'meter': meter['id'], 'zon': solar, 'accus': result}


def _js(value: str) -> str:
    """A JavaScript string literal for a value that was checked above (no quote or backslash can be in it)."""
    return "'" + value + "'"


def _limits(battery: Any) -> str:
    if battery is None:
        return ', min: 12'
    phase = f', phase: {int(battery.phase)}' if battery.phase else ''
    return f', min: {battery.min_pct:g}, maxW: {battery.max_w:g}{phase}'


def fill_script(text: str, mapping: dict[str, Any], batteries: dict[str, Any]) -> str:
    """The script with METER, SOLAR and BATTERIES replaced by the mapping; reserve, power limit and phase come from
    ``batteries`` (name -> BatteryConfig). Raises RuntimeError if the script
    no longer has the three blocks in the expected shape."""
    solar_lines = [
        f"  {{ name: {_js(z['naam'])}, id: {_js(z['id'])}, capability: {_js(z['capability'])} }}"
        for z in mapping['zon']
    ]
    battery_lines = [
        f"  {{ name: {_js(b['naam'])}, id: {_js(b['id'])}, driver: {_js(b['driver'])}"
        f"{_limits(batteries.get(b['naam']))} }}"
        for b in mapping['accus']
    ]
    solar, batteries = ',\n'.join(solar_lines), ',\n'.join(battery_lines)
    blocks = [
        (r"^const METER = \{[^}]*\};", f"const METER = {{ id: {_js(mapping['meter'])} }};"),
        (r'^const SOLAR = \[.*?^\];', f'const SOLAR = [\n{solar}\n];' if solar else 'const SOLAR = [];'),
        (r'^const BATTERIES = \[.*?^\];', f'const BATTERIES = [\n{batteries}\n];'),
    ]
    for pattern, replacement in blocks:
        text, n = re.subn(pattern, lambda _m, r=replacement: r, text, count=1, flags=re.M | re.S)
        if n != 1:
            raise RuntimeError('Accu-Uitvoerder.js heeft METER, SOLAR of BATTERIES niet meer in de verwachte vorm')
    return text


def fill_fuse(text: str, main_fuse_a: float) -> str:
    """The script with the main fuse of the profile. The script itself never counts more than 25 A per phase."""
    line = f'const MAIN_FUSE_A = {main_fuse_a:g};'
    text, n = re.subn(r'^const MAIN_FUSE_A = [\d.]+;', line, text, count=1, flags=re.M)
    if n != 1:
        raise RuntimeError('Accu-Uitvoerder.js heeft MAIN_FUSE_A niet meer in de verwachte vorm')
    return text
