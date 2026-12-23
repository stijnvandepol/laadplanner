"""Settings: the household profile and the adjusted planner settings.

The one place where both are checked and written, with a log of who changed what and why. Also the
export/import format, which is what the example profiles in app/profiles use."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import datetime
from typing import Any

from .config import TUNABLES, BatteryConfig, PlannerConfig, from_dict, to_dict
from .shadow import KvRead, KvWrite
from .sources import PRICE_SOURCES
from .timeutil import format_minute, get_tz

CONFIG_KEY = 'config'
LOG_KEY = 'config_log'
LOG_ENTRIES = 200


def write_config(
    con: Any,
    kv_read: KvRead,
    kv_write: KvWrite,
    values: dict[str, Any],
    who: str,
    why: str | None,
    now_ms: int,
    in_force: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merges `values` into the adjusted settings (other settings stay as they are) and logs the changes.
    `who`: 'weekcontrole', 'Claude', 'handmatig' or 'setup'. `in_force`: the values that applied until now
    (profile plus earlier adjustments), so a setting that was never adjusted is not logged as changed."""
    current = kv_read(con, CONFIG_KEY)[0]
    current = current if isinstance(current, dict) else {}
    merged = {**current, **values}
    before = {**current, **(in_force or {})}
    changes = {
        key: {'oud': before.get(key), 'nieuw': value}
        for key, value in values.items()
        if key not in ('t', 'bron', 'dagFactor') and before.get(key) != value
    }
    kv_write(con, CONFIG_KEY, merged)
    if changes:
        log = kv_read(con, LOG_KEY)[0]
        log = log if isinstance(log, list) else []
        log.append({'t': format_minute(now_ms) + ':00Z', 'wie': who, 'waarom': why, 'wijzigingen': changes})
        kv_write(con, LOG_KEY, log[-LOG_ENTRIES:])
    return merged


# ---------------------------------------------------------------------------
# Household profile
# ---------------------------------------------------------------------------
PROFILE_KEY = 'planner_config'
EXPORT_FORMAT = 1
MAX_BATTERIES = 8
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,29}$')


class Invalid(ValueError):
    """A setting that cannot be accepted; the message is shown to the user (Dutch)."""


# editable number fields of the profile: (low, high, label)
PROFILE_NUMBERS: dict[str, tuple[float, float, str]] = {
    'main_fuse_a': (6, 80, 'Hoofdzekering per fase (A)'),
    'pv_kwp': (0, 100, 'Vermogen van de zonnepanelen (kWp, 0 = onbekend: de planner leert het)'),
    'roof_tilt': (0, 90, 'Helling van de panelen (graden)'),
    'roof_azimuth': (-180, 180, 'Richting van de panelen (0 = zuid, -90 = oost, 90 = west)'),
    'hardware_min_pct': (0, 50, 'Ondergrens die de accu zelf bewaakt (%)'),
    'soc_max_pct': (50, 100, 'Laden tot (%)'),
    'vat': (0, 0.3, 'Btw (0,21 = 21%)'),
    'feed_in_markup': (0, 0.2, 'Opslag op teruglevering na salderen, per kWh (EUR)'),
    'price_markup': (0, 0.2, 'Day-ahead: inkoopopslag per kWh incl. btw (EUR)'),
    'price_energy_tax': (0, 0.3, 'Day-ahead: energiebelasting per kWh incl. btw (EUR; 0,11 in 2026)'),
    'fixed_price': (0.01, 1, 'Vast tarief: prijs per kWh, alles inbegrepen (EUR)'),
    'fixed_price_night': (0, 1, 'Vast tarief: nachttarief per kWh (EUR, 0 = hetzelfde als overdag)'),
    'night_start_hour': (0, 23, 'Nachttarief begint om (uur)'),
    'night_end_hour': (0, 23, 'Nachttarief eindigt om (uur); het weekend geldt ook als nacht'),
    'fixed_feed_in': (0, 1, 'Vast tarief: vergoeding per teruggeleverde kWh na salderen (EUR)'),
}
PROFILE_FLAGS: dict[str, str] = {
    'allow_selling': 'Ontladen naar het net toestaan (verkopen)',
    'solar_per_quarter': 'Zonvoorspelling vloeiend per kwartier',
    'heating_advice': 'Advies voor voorverwarmen meesturen (airco of warmtepomp)',
}
PROFILE_CHOICES: dict[str, tuple[str, dict[str, str]]] = {
    'price_source': ('Prijsbron', PRICE_SOURCES),
}
BATTERY_NUMBERS: dict[str, tuple[float, float, str]] = {
    'min_pct': (0, 90, 'Reserve (%)'),
    'capacity_kwh': (0.5, 100, 'Capaciteit (kWh)'),
    'max_w': (100, 25000, 'Max vermogen (W)'),
    'phase': (0, 3, 'Fase (1, 2 of 3; 0 = onbekend)'),
}


def _checked_number(value: Any, low: float, high: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Invalid(f'{label}: geen getal')
    if not low <= value <= high:
        raise Invalid(f'{label}: moet tussen {low:g} en {high:g} liggen')
    return value


def _checked_batteries(values: Any) -> tuple[BatteryConfig, ...]:
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_BATTERIES:
        raise Invalid(f"Accu's: 1 tot {MAX_BATTERIES} accu's")
    batteries = []
    for b in values:
        if not isinstance(b, dict) or not isinstance(b.get('name'), str) or not NAME.match(b['name']):
            raise Invalid('Accu: de naam mag alleen kleine letters, cijfers en streepjes bevatten (zoals accu-1)')
        numbers = {
            # phase came later: a profile from before has none
            k: _checked_number(b.get(k, 0 if k == 'phase' else None), low, high, f'{b["name"]}: {label}')
            for k, (low, high, label) in BATTERY_NUMBERS.items()
        }
        if numbers['phase'] != int(numbers['phase']):
            raise Invalid(f'{b["name"]}: de fase is 1, 2 of 3 (0 = onbekend)')
        numbers['phase'] = int(numbers['phase'])
        batteries.append(BatteryConfig(name=b['name'], controlled=b.get('controlled') is not False, **numbers))
    if len({b.name for b in batteries}) != len(batteries):
        raise Invalid("Accu's: elke accu heeft een eigen naam nodig")
    if not any(b.controlled for b in batteries):
        raise Invalid("Accu's: minstens een accu moet meedoen in het plan")
    return tuple(batteries)


def _checked_aliases(values: Any, batteries: tuple[BatteryConfig, ...]) -> dict[str, str]:
    """Names a source may use for a battery: {'venus1': 'accu-1'}. Each must point at a battery of the profile."""
    if not isinstance(values, dict):
        raise Invalid('Andere accunamen: geen object')
    names = {b.name for b in batteries}
    aliases = {}
    for alias, target in values.items():
        if not isinstance(alias, str) or not alias.strip() or not isinstance(target, str) or target not in names:
            raise Invalid(
                f'Andere accunamen: "{alias}" moet naar een accu uit de lijst verwijzen ({", ".join(sorted(names))})'
            )
        aliases[alias.strip().lower()] = target
    return aliases


def checked_profile(current: PlannerConfig, changes: dict[str, Any]) -> PlannerConfig:
    """The profile with the changes applied. Raises Invalid; fields that are not editable are ignored."""
    values: dict[str, Any] = {}
    for key, (low, high, label) in PROFILE_NUMBERS.items():
        if key in changes:
            values[key] = _checked_number(changes[key], low, high, label)
    for key, label in PROFILE_FLAGS.items():
        if key in changes:
            if not isinstance(changes[key], bool):
                raise Invalid(f'{label}: ja of nee')
            values[key] = changes[key]
    for key, (label, options) in PROFILE_CHOICES.items():
        if key in changes:
            if changes[key] not in options:
                raise Invalid(f'{label}: kies uit {", ".join(options)}')
            values[key] = changes[key]
    if 'timezone' in changes:
        try:
            get_tz(str(changes['timezone']))
        except Exception:  # noqa: BLE001
            raise Invalid('Tijdzone: onbekend (bijvoorbeeld Europe/Amsterdam)') from None
        values['timezone'] = str(changes['timezone'])
    if 'net_metering_until' in changes:
        try:
            moment = datetime.fromisoformat(str(changes['net_metering_until']))
        except ValueError:
            raise Invalid('Einde salderen: geen geldige datum') from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=get_tz(values.get('timezone', current.timezone)))
        values['net_metering_until'] = moment.isoformat()
    if 'batteries' in changes:
        batteries = _checked_batteries(changes['batteries'])
        values['batteries'] = batteries
        values['log_batteries'] = tuple(b.name for b in batteries)  # the order of the columns of a history row
    profile = replace(current, **values)
    if 'battery_aliases' in changes:
        profile = replace(profile, battery_aliases=_checked_aliases(changes['battery_aliases'], profile.batteries))
    else:  # an alias of a battery that is gone no longer counts
        names = {b.name for b in profile.batteries}
        profile = replace(profile, battery_aliases={a: t for a, t in profile.battery_aliases.items() if t in names})
    for b in profile.batteries:
        if b.min_pct >= profile.soc_max_pct:
            raise Invalid(f'{b.name}: de reserve moet onder "laden tot" liggen')
    return profile


def read_profile(con: Any, kv_read: KvRead) -> PlannerConfig:
    stored = kv_read(con, PROFILE_KEY)[0]
    return from_dict(stored) if isinstance(stored, dict) and stored else PlannerConfig()


def _log(con: Any, kv_read: KvRead, kv_write: KvWrite, who: str, why: str | None, changes: dict, now_ms: int) -> None:
    log = kv_read(con, LOG_KEY)[0]
    log = log if isinstance(log, list) else []
    log.append({'t': format_minute(now_ms) + ':00Z', 'wie': who, 'waarom': why, 'wijzigingen': changes})
    kv_write(con, LOG_KEY, log[-LOG_ENTRIES:])


def write_profile(
    con: Any, kv_read: KvRead, kv_write: KvWrite, changes: dict[str, Any], who: str, why: str | None, now_ms: int
) -> PlannerConfig:
    current = read_profile(con, kv_read)
    profile = checked_profile(current, changes)
    old, new = to_dict(current), to_dict(profile)
    changed = {k: {'oud': old[k], 'nieuw': new[k]} for k in new if old.get(k) != new[k] and k != 'log_batteries'}
    kv_write(con, PROFILE_KEY, new)
    if changed:
        _log(con, kv_read, kv_write, who, why, changed, now_ms)
    return profile


def checked_tunables(values: Any) -> dict[str, float]:
    """Planner settings set by hand: known names, numbers, within their limits."""
    if not isinstance(values, dict):
        raise Invalid('Instellingen: geen object')
    limits = {t.key: t for t in TUNABLES}
    checked = {}
    for key, value in values.items():
        if key not in limits:
            raise Invalid(f'{key}: onbekende instelling')
        checked[key] = _checked_number(value, limits[key].low, limits[key].high, key)
    return checked


# ---------------------------------------------------------------------------
# Screen, export and import
# ---------------------------------------------------------------------------
def _profile_export(profile: PlannerConfig) -> dict[str, Any]:
    """The editable part of the profile: what the settings screen shows and an export holds."""
    editable = (
        'timezone',
        'net_metering_until',
        'batteries',
        'battery_aliases',
        *PROFILE_NUMBERS,
        *PROFILE_FLAGS,
        *PROFILE_CHOICES,
    )
    data = to_dict(profile)
    return {key: data[key] for key in editable}


def tunable_values(profile: PlannerConfig, config: Any) -> dict[str, float]:
    """The planner settings in force: the profile with the adjusted settings on top."""
    effective = profile.with_overrides(config if isinstance(config, dict) else None)
    return {t.key: getattr(effective, t.attr) for t in TUNABLES}


def profile_view(profile: PlannerConfig) -> dict[str, Any]:
    return _profile_export(profile)


def export(con: Any, kv_read: KvRead, strategy: str) -> dict[str, Any]:
    """Everything needed to set up the same household elsewhere. No location, token, password or key."""
    profile = read_profile(con, kv_read)
    return {
        'laadplanner_export': EXPORT_FORMAT,
        'profiel': _profile_export(profile),
        'instellingen': tunable_values(profile, kv_read(con, CONFIG_KEY)[0]),
        'strategie': strategy,
    }


def import_(con: Any, kv_read: KvRead, kv_write: KvWrite, data: Any, who: str, why: str, now_ms: int) -> PlannerConfig:
    """Replaces profile and planner settings by an export or an example profile. All or nothing."""
    if not isinstance(data, dict) or data.get('laadplanner_export') != EXPORT_FORMAT:
        raise Invalid('Dit is geen export van Laadplanner (of van een nieuwere versie)')
    if not isinstance(data.get('profiel'), dict):
        raise Invalid('De export bevat geen profiel')
    tunables = checked_tunables(data.get('instellingen') or {})
    checked_profile(read_profile(con, kv_read), data['profiel'])  # refuse before anything is written
    in_force = tunable_values(read_profile(con, kv_read), kv_read(con, CONFIG_KEY)[0])
    profile = write_profile(con, kv_read, kv_write, data['profiel'], who, why, now_ms)
    if tunables:
        write_config(con, kv_read, kv_write, tunables, who, why, now_ms, in_force)
    return profile
