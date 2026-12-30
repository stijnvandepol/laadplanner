"""Configuration of the bridge, stored in the container and served to the bridge.

The container only stores and validates this; it never talks to a device. The bridge fetches the configuration
(with the bearer token) and builds its drivers from it. The reserve (`min`) and the power limit of a battery come
from the household profile, not from here; a battery may lower its own limit with `max_w`, never raise it."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from bridge.drivers import MAX_FOUND, MAX_WATT, READ_KEYS, REGISTRY, ROLES, Driver, DriverError, scrub, search_info

MASK = '***'
MAX_ITEMS = 8
MAX_KEY = 40
MAX_VALUE = 1000
NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,29}')  # used with fullmatch
SLOT_ROLE = {'meter': 'meter', 'zon': 'solar', 'accus': 'battery'}

# Limits on the catalogue of custom drivers the bridge reports. It is untrusted input: the container only stores and
# checks it (it never imports or runs a custom driver) and uses it to validate and mask the configuration.
DRIVER_NAME = re.compile(r'[a-z][a-z0-9_]{0,39}')
FIELD_KEY = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,39}')
MAX_CUSTOM = 20
MAX_FIELDS = 40
MAX_LABEL = 200
MAX_DEFAULT = 200
MAX_ERRORS = 50
MAX_ERROR_FILE = 200
MAX_ERROR_TEXT = 300
MAX_VERSION = 40
# what the built-in drivers use, plus the three kinds a custom driver may use
KINDS = frozenset(
    {f['kind'] for cls in REGISTRY.values() for f in cls.describe()} | {'text', 'number', 'password', 'bool'}
)


class Invalid(ValueError):
    """Input that cannot be used; the message is shown to the user (Dutch)."""


def _searches(cls) -> bool:
    return getattr(cls.discover, '__func__', None) is not Driver.discover.__func__


def catalogue(source: Any = None) -> dict[str, dict]:
    """Built-in drivers plus the custom ones the bridge reported: {name: {rol, verified, eigen, velden, zoeken}}.
    ``source`` is the stored custom part (``{name: entry}``), or a database connection to read it from. A built-in
    wins a name; a custom entry is never verified."""
    custom = source
    if source is not None and hasattr(source, 'execute'):
        from storage import kv_lees  # the container's own database; imported late, the checks below need none

        custom = (kv_lees(source, 'bridge_drivers')[0] or {}).get('drivers')
    out: dict[str, dict] = {}
    if isinstance(custom, dict):
        for name, entry in custom.items():
            if isinstance(name, str) and isinstance(entry, dict) and isinstance(entry.get('velden'), list):
                out[name] = {
                    'rol': entry.get('rol'),
                    'velden': entry.get('velden'),
                    'verified': False,
                    'eigen': True,
                    'zoeken': entry.get('zoeken') is True,
                }
    for name, cls in REGISTRY.items():
        out[name] = {'rol': cls.ROLE, 'velden': cls.describe(), 'verified': bool(cls.TESTED), 'eigen': False,
                     'zoeken': _searches(cls), **search_info(cls)}
    return dict(sorted(out.items()))


# control characters, C1 controls, zero-width and bidirectional formatting characters, line/paragraph separators
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]')
# a custom driver's key that looks secret is masked (over-masking, e.g. 'mapping' for 'pin', is the safe side)
SECRET_KEY = re.compile(r'pass|secret|token|key|auth|pwd|psk|cred|pin|login|bearer', re.I)


def _check_driver(name: Any, entry: Any) -> dict:
    """One reported driver, checked; raises Invalid with a readable reason (the caller reports it and goes on)."""
    if not isinstance(name, str) or not DRIVER_NAME.fullmatch(name):
        raise Invalid('ongeldige naam')
    if name in REGISTRY:
        raise Invalid('de naam is van een ingebouwde driver')
    if not isinstance(entry, dict) or entry.get('rol') not in ROLES:
        raise Invalid('ongeldige rol')
    raw = entry.get('velden')
    if not isinstance(raw, list) or len(raw) > MAX_FIELDS:
        raise Invalid(f'velden klopt niet (maximaal {MAX_FIELDS})')
    fields, seen = [], set()
    for f in raw:
        if not isinstance(f, dict):
            raise Invalid('een veld klopt niet')
        key = f.get('key')
        if not isinstance(key, str) or not FIELD_KEY.fullmatch(key) or key in seen:
            raise Invalid('ongeldige of dubbele sleutel')
        seen.add(key)
        kind = f.get('kind', 'text')
        if not isinstance(kind, str) or kind not in KINDS:
            raise Invalid(f'veld {key} heeft een onbekend type')
        default = f.get('default')
        if isinstance(default, str):
            if len(default) > MAX_DEFAULT or CONTROL.search(default):
                raise Invalid(f'standaardwaarde van {key} is te lang of bevat ongeldige tekens')
        elif default is not None and (
            isinstance(default, bool) or not isinstance(default, (int, float)) or not math.isfinite(default)
        ):
            raise Invalid(f'standaardwaarde van {key} klopt niet')
        required = f.get('required', True)
        if not isinstance(required, bool):
            raise Invalid(f'required van {key} klopt niet')
        label = f.get('label')
        if not isinstance(label, str) or not 0 < len(label) <= MAX_LABEL or CONTROL.search(label):
            raise Invalid(f'label van {key} klopt niet')
        fields.append({'key': key, 'label': label, 'kind': kind, 'default': default, 'required': required})
    searches = entry.get('zoeken', False)
    if not isinstance(searches, bool):
        raise Invalid('zoeken moet true of false zijn')
    return {'rol': entry['rol'], 'velden': fields, 'verified': False, 'eigen': True, 'zoeken': searches}


def _clean_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return CONTROL.sub(' ', value)[:limit].strip()


def check_report(body: Any) -> dict:
    """The catalogue reported by the bridge, checked and normalised: {'drivers': {name: {rol, velden, verified,
    eigen, zoeken}}, 'fouten': [{bestand, fout}]}. Nothing of it is trusted (sizes, names, kinds). Only a malformed body
    raises Invalid; a driver that does not pass is left out and listed in 'fouten' with the reason, so one bad
    driver does not hide the others."""
    if not isinstance(body, dict) or not isinstance(body.get('drivers'), dict):
        raise Invalid('Rapport van de bridge klopt niet: drivers ontbreekt')
    versie = body.get('versie', '')
    if not isinstance(versie, str) or len(versie) > MAX_VERSION:
        raise Invalid('Rapport van de bridge klopt niet: versie')
    errors_in = body.get('fouten', [])
    if not isinstance(errors_in, list):
        raise Invalid('Rapport van de bridge klopt niet: fouten')
    errors: list[dict] = []
    for e in errors_in[:MAX_ERRORS]:  # a folder with many broken files must still report; the rest is cut off
        if isinstance(e, dict):
            file, text = _clean_text(e.get('bestand'), MAX_ERROR_FILE), _clean_text(e.get('fout'), MAX_ERROR_TEXT)
            if file and text is not None:
                errors.append({'bestand': file, 'fout': text})
    drivers: dict[str, dict] = {}
    for i, (name, entry) in enumerate(body['drivers'].items()):
        shown = _clean_text(name, 40) or '?' if isinstance(name, str) else '?'
        try:
            if i >= MAX_CUSTOM:
                raise Invalid(f'maximaal {MAX_CUSTOM} eigen drivers')
            drivers[name] = _check_driver(name, entry)
        except Invalid as e:
            errors.append({'bestand': shown, 'fout': f'driver niet geaccepteerd: {e}'})
    return {'drivers': drivers, 'fouten': errors[:MAX_ERRORS]}


def _fields(driver: str, cat: dict[str, dict]) -> dict[str, dict]:
    return {f['key']: f for f in cat[driver]['velden']}


def _settings(driver: str, raw: Any, where: str, cat: dict[str, dict]) -> dict[str, str | int | float]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise Invalid(f'{where}: instellingen hebben een onbekend formaat')
    fields = _fields(driver, cat)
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
        if fields[key].get('kind') == 'password' and not isinstance(value, str):
            value = str(value)  # a password is always stored as text (a number sent by a client included)
        if fields[key].get('kind') == 'number' and cat[driver]['eigen']:
            try:
                ok = not isinstance(value, str) or math.isfinite(float(value))
            except ValueError:
                ok = False
            if not ok:
                raise Invalid(f'{where}: {fields[key]["label"]} moet een getal zijn')
        out[key] = value
    for key, f in fields.items():
        if f['required'] and key not in out:
            raise Invalid(f'{where}: {f["label"]} ontbreekt')
    return out


def _driver(item: Any, slot: str, where: str, cat: dict[str, dict]) -> tuple[str, dict]:
    if not isinstance(item, dict):
        raise Invalid(f'{where}: onbekend formaat')
    name = item.get('driver')
    if not isinstance(name, str) or name not in cat:
        shown = repr(name[:40]) if isinstance(name, str) and name else 'zonder naam'
        raise Invalid(f'{where}: driver {shown} is niet beschikbaar; kies een driver uit {", ".join(sorted(cat))}')
    values = _settings(name, item.get('settings'), where, cat)
    entry = cat[name]
    role = (values.get('role') if not entry['eigen'] else None) or entry['rol']
    if role != SLOT_ROLE[slot]:
        raise Invalid(f'{where}: driver {name} is geen {SLOT_ROLE[slot]}-driver (rol {role})')
    if not entry['eigen']:  # a custom driver cannot run here: the bridge validates it when it builds or tests it
        try:
            REGISTRY[name].validate(values)
        except DriverError as e:
            raise Invalid(f'{where}: {e}') from e
    return name, values


def _name(item: dict, default: str, where: str) -> str:
    name = item.get('naam', default)
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise Invalid(f'{where}: naam moet kleine letters, cijfers en streepjes zijn')
    return name


def clean(payload: dict, battery_names: list[str], custom: Any = None, stored: dict | None = None) -> dict[str, Any]:
    """{'meter': {...}|None, 'zon': [...], 'accus': [...]} from the dashboard form, checked against the drivers
    (built-in plus the reported ``custom`` ones) and the batteries of the profile. Raises Invalid. Each saved item
    gets ``geheim``: the keys that are secret now or were when saved before (``stored``), so they stay masked towards
    the dashboard even if a later report describes the field differently."""
    cat = catalogue(custom)
    stored = stored if isinstance(stored, dict) else {}

    def secret(item: dict, slot: str, name: str, driver: str, values: dict) -> dict:
        before = _was_secret(stored, slot, name, driver)
        keys = sorted(k for k in values if k in _secret_keys(driver, cat) or k in before)
        return {'geheim': keys} if keys else {}
    meter = payload.get('meter')
    if meter is not None:
        driver, values = _driver(meter, 'meter', 'Meter', cat)
        meter = {'driver': driver, 'settings': values, **secret(meter, 'meter', '', driver, values)}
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
        driver, values = _driver(z, 'zon', where, cat)
        zname = _name(z, f'zon-{i}', where)
        solar.append({'naam': zname, 'driver': driver, 'settings': values, **secret(z, 'zon', zname, driver, values)})
    batteries = []
    for i, b in enumerate(batteries_in):
        if not isinstance(b, dict):
            raise Invalid(f'Accu {i + 1}: onbekend formaat')
        name = b.get('naam', battery_names[i])
        if name not in battery_names:
            raise Invalid(f'Accu {str(name)[:30]}: staat niet in het profiel ({", ".join(battery_names)})')
        where = f'Accu {name}'
        driver, values = _driver(b, 'accus', where, cat)
        max_w = b.get('max_w')
        if max_w in ('', None):
            max_w = None
        elif isinstance(max_w, bool) or not isinstance(max_w, (int, float)) or not 0 < max_w <= MAX_WATT:
            raise Invalid(f'{where}: max_w moet tussen 0 en {MAX_WATT} W liggen')
        elif isinstance(max_w, float) and not math.isfinite(max_w):
            raise Invalid(f'{where}: max_w is geen geldig getal')
        batteries.append(
            {
                'naam': name,
                'driver': driver,
                'settings': values,
                'max_w': max_w,
                **secret(b, 'accus', name, driver, values),
            }
        )
    single = [b['driver'] for b in batteries if getattr(REGISTRY.get(b['driver']), 'ONE_PER_HOME', False)]
    if len(single) != len(set(single)):
        raise Invalid("Accu's: de HomeWizard-batterijen samen zijn één accu, vul ze bij elkaar in")
    for label, items in (('Zon', solar), ("Accu's", batteries)):
        if len({x['naam'] for x in items}) != len(items):
            raise Invalid(f'{label}: elke naam kan maar één keer voorkomen')
    return {'meter': meter, 'zon': solar, 'accus': batteries}


def _was_secret(stored: dict | None, slot: str, name: str | None, driver: str) -> set[str]:
    """The ``geheim`` keys saved before for the same slot, name (not for the meter) and driver."""
    stored = stored if isinstance(stored, dict) else {}
    old = [stored.get('meter')] if slot == 'meter' else [x for x in stored.get(slot) or [] if isinstance(x, dict)]
    old = [
        x
        for x in old
        if isinstance(x, dict) and x.get('driver') == driver and (slot == 'meter' or x.get('naam') == name)
    ]
    return set(old[0].get('geheim') or []) if old and isinstance(old[0].get('geheim'), list) else set()


def _secret_keys(driver: str, cat: dict[str, dict]) -> set[str]:
    """Password-kind keys, plus (custom drivers) keys that look secret, whatever their kind: a numeric 'pin' is a real
    secret. The dashboard never puts a masked value in a number input; restore_masked puts the stored number back."""
    custom = cat[driver]['eigen']
    return {
        k for k, f in _fields(driver, cat).items() if f['kind'] == 'password' or (custom and SECRET_KEY.search(k))
    }


def settings_for_dashboard(config: dict | None, custom: Any = None) -> dict | None:
    """A copy of the config with every password-kind setting replaced by '***'. A driver that is neither built in
    nor currently reported is unknown: everything of it is masked."""
    if not config:
        return config
    cat = catalogue(custom)

    def mask(item):
        """Fail closed: a value is shown only when the current description lists its key with a non-secret kind
        and the key neither looks secret nor was secret when saved (``geheim``). Everything else is masked, whatever
        its kind (a number too: the dashboard shows a '***' in a password input and restore_masked puts it back)."""
        saved = item.get('geheim')
        was = set(saved) if isinstance(saved, list) else set()
        item = {k: v for k, v in item.items() if k != 'geheim'}  # the list of secret keys is never shown
        if item['driver'] not in cat:   # unknown driver: we cannot tell what is secret, so hide everything
            return {**item, 'settings': {k: MASK for k in item['settings']}}
        known = _fields(item['driver'], cat)
        secret = _secret_keys(item['driver'], cat)
        return {**item, 'settings': {k: (v if k in known and k not in secret and k not in was else MASK)
                                     for k, v in item['settings'].items()}}

    return {
        'meter': mask(config['meter']) if config.get('meter') else None,
        'zon': [mask(z) for z in config.get('zon', [])],
        'accus': [mask(a) for a in config.get('accus', [])],
    }


def _stored_settings(stored: Any, slot: str, item: dict) -> dict:
    """The stored settings of the same slot, name and driver, or {} (a changed driver inherits no old secrets)."""
    stored = stored if isinstance(stored, dict) else {}
    if slot == 'meter':
        candidates = [stored.get('meter')]
    else:
        items = stored.get(slot)
        candidates = [s for s in items if isinstance(s, dict)] if isinstance(items, list) else []
        candidates = [s for s in candidates if s.get('naam') == item.get('naam')]
    for c in candidates:
        if isinstance(c, dict) and c.get('driver') == item.get('driver'):  # a malformed stored item is skipped
            settings = c.get('settings')
            return settings if isinstance(settings, dict) else {}
    return {}


# A '***' in a test is restored only for exactly the saved device: no key-name guessing about which setting is an
# address (a custom driver may call it anything), so any other changed setting means the password must be typed again.
SECRET_RETYPE = 'Vul het wachtwoord opnieuw in: een instelling van dit apparaat is gewijzigd'


def _same_value(a: Any, b: Any) -> bool:
    """Exactly equal as the form sends it: strings compared without surrounding spaces; a number equals a string only
    when the string is its canonical form (5 and '5', 2.5 and '2.5'; not '5.0' or '1e1'). No float coercion."""
    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    def canonical(n, text):
        return text.strip() == (str(n) if isinstance(n, int) else repr(n))

    if isinstance(a, str) and isinstance(b, str):
        return a.strip() == b.strip()
    if number(a) and isinstance(b, str):
        return canonical(a, b)
    if isinstance(a, str) and number(b):
        return canonical(b, a)
    if number(a) and number(b):
        return a == b
    return type(a) is type(b) and json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _changed_with_secret(stored: Any, slot: str, item: dict) -> bool:
    """Fail closed: True when the item holds a '***' and any other setting differs from the stored device of the same
    slot, name and driver (a changed, added or removed value)."""
    settings = item.get('settings') if isinstance(item.get('settings'), dict) else {}
    if MASK not in settings.values():
        return False
    before = _stored_settings(stored, slot, item)
    keys = {k for k, v in settings.items() if v != MASK} | {k for k in before if settings.get(k) != MASK}
    return any(k not in settings or k not in before or not _same_value(settings[k], before[k]) for k in keys)


def refuse_changed_secrets(payload: Any, stored: dict | None) -> None:
    """Raise Invalid(SECRET_RETYPE) when any meter, solar or battery item holds a '***' while another of its settings,
    its driver or its name differs from the stored device: a saved secret never goes to a changed device (someone
    with the dashboard password could point it at their own host). A retyped password has no '***' and passes."""
    if not isinstance(payload, dict):
        return
    items = [('meter', payload.get('meter'))] if isinstance(payload.get('meter'), dict) else []
    for slot in ('zon', 'accus'):
        if isinstance(payload.get(slot), list):
            items += [(slot, x) for x in payload[slot] if isinstance(x, dict)]
    if any(_changed_with_secret(stored, slot, item) for slot, item in items):
        raise Invalid(SECRET_RETYPE)


def restore_masked(payload: dict, stored: dict | None) -> dict:
    """The form payload with '***' put back to the stored value of the same slot and key, so the dashboard can
    save without having to know the passwords. A '***' without a stored value for that slot, key and driver is
    refused: it must never be saved as a real password."""
    stored = stored if isinstance(stored, dict) else {}

    def fix(slot: str, item: Any):
        if not isinstance(item, dict) or not isinstance(item.get('settings'), dict):
            return item
        before = _stored_settings(stored, slot, item)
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


# ---------- jobs: "test this device" and "search", run by the bridge ----------

JOB_KINDS = ('test', 'zoek')
MAX_MS = 600_000
MAX_READING = 1e9


def _job_item(payload: dict, driver: Any) -> tuple[str, dict]:
    slot = payload.get('slot')
    if slot not in SLOT_ROLE:
        raise Invalid('Test: slot moet meter, zon of accus zijn')
    name = payload.get('naam')
    if name is not None and (not isinstance(name, str) or not NAME.fullmatch(name)):
        raise Invalid('Test: naam moet kleine letters, cijfers en streepjes zijn')
    item = {'driver': driver, 'settings': payload.get('settings') if payload.get('settings') is not None else {}}
    if not isinstance(item['settings'], dict):
        raise Invalid('Test: instellingen hebben een onbekend formaat')
    if name is not None:
        item['naam'] = name
    return slot, item


def _restored(item: dict, slot: str, stored: dict | None) -> dict:
    """The item with every '***' put back from the saved device of the same slot, name and driver."""
    restored = restore_masked({'meter': item} if slot == 'meter' else {slot: [item]}, stored)
    return restored['meter'] if slot == 'meter' else restored[slot][0]


def cat_label(cat: dict, driver: str, key: str) -> str:
    return next((f['label'] for f in cat[driver]['velden'] if f['key'] == key), key)


def job_request(payload: Any, stored: dict | None, custom: Any = None) -> dict:
    """A job from the dashboard, checked: {'soort', 'driver', 'slot', 'settings', 'verberg'}. A test is validated as
    ``clean`` validates a device of that slot (role, settings, a built-in's own checks); a '***' is restored from the
    stored config of the same slot, name and driver, so the dashboard never needs a password. ``verberg`` are the
    setting values that may be secret (fail closed, as ``settings_for_dashboard`` masks), to blank them in the result
    text. Raises Invalid (Dutch)."""
    if not isinstance(payload, dict) or payload.get('soort') not in JOB_KINDS:
        raise Invalid('Onbekende taak: soort moet test of zoek zijn')
    cat = catalogue(custom)
    driver = payload.get('driver')
    if payload['soort'] == 'zoek':
        if not isinstance(driver, str) or driver not in cat:
            raise Invalid('Zoeken: onbekende driver')
        if not cat[driver].get('zoeken'):
            raise Invalid(f'Zoeken: driver {driver} kan niet naar apparaten zoeken')
        needed = cat[driver].get('zoek_met')
        if not needed:
            return {'soort': 'zoek', 'driver': driver, 'slot': None, 'settings': {}, 'verberg': []}
        slot, item = _job_item(payload, driver)
        if _changed_with_secret(stored, slot, item):
            raise Invalid(SECRET_RETYPE)
        item = _restored(item, slot, stored)
        given = {k: str(item['settings'].get(k) or '').strip() for k in needed}
        missing = [k for k, v in given.items() if not v]
        if missing:
            raise Invalid(f'Zoeken: vul eerst {", ".join(cat_label(cat, driver, k) for k in missing)} in')
        hide = _secret_keys(driver, cat)
        verberg = sorted({given[k] for k in given if k in hide}, key=len, reverse=True)
        return {'soort': 'zoek', 'driver': driver, 'slot': None, 'settings': given, 'verberg': verberg}
    slot, item = _job_item(payload, driver)
    name = item.get('naam')
    if _changed_with_secret(stored, slot, item):  # a saved password never goes to a changed device (a new address)
        raise Invalid(SECRET_RETYPE)
    item = _restored(item, slot, stored)
    driver, values = _driver(item, slot, 'Test', cat)
    known = _fields(driver, cat)
    hide = _secret_keys(driver, cat) | _was_secret(stored, slot, name, driver)
    verberg = sorted(
        {str(v) for k, v in values.items() if k not in known or k in hide or SECRET_KEY.search(k)} - {''},
        key=len,
        reverse=True,
    )
    return {'soort': 'test', 'driver': driver, 'slot': slot, 'settings': values, 'verberg': verberg}


def _number(value: Any):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if abs(value) <= MAX_READING else None


def _job_text(value: Any, limit: int, verberg: list[str]) -> str:
    """Untrusted text from the bridge for the dashboard: URLs scrubbed, control characters removed, possible secrets
    replaced by '***', bounded."""
    text = scrub(_clean_text(value, limit * 4) or '')
    for secret in verberg:
        text = text.replace(secret, MASK)
    text = CONTROL.sub(' ', text)[:limit].strip()
    for secret in verberg:  # a cut-off start of a secret at the end (the bridge may have cut the text)
        for size in range(len(secret) - 1, 2, -1):
            if text.endswith(secret[:size]):
                return text[:-size] + MASK
    return text


def check_job_result(job: dict, body: Any) -> dict:
    """The result the bridge posted, filtered for the dashboard: {'ok': True, 'lezing': {key: number|None}, 'ms'}
    (test; only the read keys of the slot's role), {'ok': True, 'gevonden': [{naam, host, info}], 'ms'} (search) or
    {'ok': False, 'fout': text}. Nothing of it is trusted; texts are scrubbed and have possible secrets blanked."""
    verberg = [v for v in job.get('verberg') or [] if isinstance(v, str) and v]
    if body.get('ok') is not True:
        return {'ok': False, 'fout': _job_text(body.get('fout'), MAX_ERROR_TEXT, verberg) or 'onbekende fout'}
    res = body.get('resultaat')
    if not isinstance(res, dict):
        return {'ok': False, 'fout': 'de bridge gaf geen resultaat'}
    ms = res.get('ms')
    ms = ms if isinstance(ms, int) and not isinstance(ms, bool) and 0 <= ms <= MAX_MS else None
    if job.get('soort') == 'test':
        reading = res.get('lezing')
        if not isinstance(reading, dict):
            return {'ok': False, 'fout': 'de bridge gaf geen meting'}
        out = {}
        for key in READ_KEYS[SLOT_ROLE[job['slot']]]:
            value = reading.get(key)
            if key == 'phases_a':
                out[key] = [_number(x) for x in value[:3]] if isinstance(value, list) else None
            else:
                out[key] = _number(value)
        return {'ok': True, 'lezing': out, 'ms': ms}
    found = res.get('gevonden')
    if not isinstance(found, list):
        return {'ok': False, 'fout': 'de bridge gaf geen lijst met apparaten'}
    devices = []
    for item in found[: MAX_FOUND * 10]:
        if not isinstance(item, dict):
            continue
        host = _job_text(item.get('host'), 100, verberg)
        if host:
            devices.append({'naam': _job_text(item.get('naam'), 60, verberg), 'host': host,
                            'info': _job_text(item.get('info'), 200, verberg)})
        if len(devices) >= MAX_FOUND:
            break
    return {'ok': True, 'gevonden': devices, 'ms': ms}
