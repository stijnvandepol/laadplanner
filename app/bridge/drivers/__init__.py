"""Device drivers of the bridge.

A driver talks to one physical device over the local network. Conventions:

* battery ``w``: + = charging, - = discharging (same as the Homey drivers);
* meter ``net_w``: + = import from the grid, - = export;
* unknown values are ``None``; every failure raises :class:`DriverError`;
* all network access is bounded by ``TIMEOUT_S`` seconds.

Every built-in driver ships with ``TESTED = False``: none has been verified on
real hardware yet.
"""

from __future__ import annotations

import math
import re
import urllib.parse
import urllib.request

TIMEOUT_S = 5.0

ROLES = ('meter', 'solar', 'battery')

# Keys a read() result always carries for a role (unknown -> None).
PHASE_KEYS = ('phase_l1_a', 'phase_l2_a', 'phase_l3_a')  # a meter may name its phases one by one (generic_http)
READ_KEYS = {
    'meter': ('net_w', 'phases_a', 'import_kwh', 'export_kwh'),
    'solar': ('w',),
    'battery': ('soc', 'w', 'temp', 'silent_s', 'noodstroom_w', 'geladen_kwh', 'ontladen_kwh'),
}


class DriverError(Exception):
    """A device could not be read or commanded; the message is human readable."""


_URL = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*://[^\s\'"<>]+')


def _scrub_url(match: re.Match) -> str:
    url = match.group(0)
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return '<url>'
    host = parts.netloc.rpartition('@')[2]  # drop user info (user:password@)
    return f'{parts.scheme}://{host}{parts.path}'  # no query string or fragment (tokens)


def scrub(text: str) -> str:
    """The text with every URL cut to scheme://host[:port]/path, so no password or token reaches a log or report."""
    return _URL.sub(_scrub_url, str(text))


# control characters, C1 controls, zero-width and bidirectional formatting characters, line/paragraph separators
UNSAFE = re.compile(r'[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]')
MAX_FOUND = 20  # devices one search may return


def safe_text(value, limit: int) -> str:
    """Plain text for the dashboard: an exact ``str`` only (else ''), URLs scrubbed, control and direction characters
    replaced by a space, at most ``limit`` characters."""
    if type(value) is not str:
        return ''
    return UNSAFE.sub(' ', scrub(value[: limit * 4]))[:limit].strip()


def clean_found(raw) -> list[dict] | None:
    """A ``discover()`` result as ``[{naam, host, info}]``: at most MAX_FOUND entries with a host, bounded plain text.
    None stays None (the driver cannot search); anything else that is not a list raises DriverError. Exact types only
    (``type(x) is dict``, ``dict.get``), so no method of a driver's own subclass runs here."""
    if raw is None:
        return None
    if type(raw) not in (list, tuple):
        raise DriverError('discover() must return a list')
    out = []
    for item in raw[: MAX_FOUND * 10]:
        if type(item) is not dict:
            continue
        host = safe_text(dict.get(item, 'host'), 100)
        if host:
            out.append(
                {
                    'naam': safe_text(dict.get(item, 'naam'), 60),
                    'host': host,
                    'info': safe_text(dict.get(item, 'info'), 200),
                }
            )
        if len(out) >= MAX_FOUND:
            break
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise DriverError(f'device answered with a redirect to {scrub(newurl)}; redirects are not followed')


# One opener for all LAN devices: never follows redirects (no hops to other hosts or schemes)
# and ignores proxy environment variables.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def number(value):
    """A finite int/float, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:  # an int too large for a float
        return None


MAX_WATT = 100_000  # sanity bound on a power command, far above any home battery


def to_watt(watt) -> int:
    """Whole watts from a number; DriverError for NaN, infinity, non-numeric or |watt| > MAX_WATT."""
    if number(watt) is None or abs(watt) > MAX_WATT:
        raise DriverError(f'power must be a finite number within +-{MAX_WATT} W')
    return int(watt)


def dig(data, path: str):
    """Follow a dotted path through dicts and lists (numeric list indexes allowed); None when absent."""
    cur = data
    for part in str(path).split('.'):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isascii() and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
        if cur is None:
            return None
    return cur


class Driver:
    """Base class of all drivers."""

    ROLE = 'battery'
    TESTED = False
    # True for a battery that keeps its last power until told otherwise (no expiry of its own). The bridge sends it
    # a 0 W hold when it stops, when the dashboard switches it to trial and when the battery leaves the configuration.
    HOLDS_LAST_POWER = False
    # A search that needs settings first (an address and a key): their keys, and the setting the chosen device fills.
    SEARCH_SETTINGS: tuple[str, ...] = ()
    FOUND_FIELD = 'host'
    # True when the user chose the battery's own zero on the meter for AUTO (``set_auto``), instead of the bridge
    # following the house
    own_auto = False

    def __init__(self, settings: dict):
        self.settings = dict(settings or {})

    @classmethod
    def describe(cls) -> list[dict]:
        """Settings the dashboard asks for: [{key, label, kind, default, required}]."""
        return []

    @classmethod
    def validate(cls, settings: dict) -> None:
        """Check settings at save time (no network access); raises DriverError with a readable message.
        The default builds the driver, so the constructor's checks are the single source of truth."""
        cls(settings)

    def read(self) -> dict:
        raise NotImplementedError

    def set_power(self, watt: int) -> None:
        """Batteries only: + = charging, - = discharging, 0 = hold."""
        raise DriverError('this driver cannot set power')

    def set_auto(self) -> None:
        """Batteries with a regulation of their own: hand control back to it."""
        raise DriverError('this driver has no control of its own to go back to')

    def release(self) -> None:
        """Called when a battery is no longer commanded (stop, trial, removed). A battery with its own regulation
        overrides this with ``set_auto``; else it is told 0 W, so it does not keep its last power."""
        self.set_power(0)

    @classmethod
    def discover(cls, settings: dict | None = None) -> list[dict] | None:
        """``settings`` only for a driver with SEARCH_SETTINGS.

        Devices of this kind found on the local network as ``[{'naam': str, 'host': str, 'info': str}]`` (at most
        MAX_FOUND, bounded in time), or None when the driver cannot search. Never writes to a device."""
        return None


def field(key: str, label: str, kind: str = 'text', default=None, required: bool = True) -> dict:
    return {'key': key, 'label': label, 'kind': kind, 'default': default, 'required': required}


from .anker import AnkerSolix  # noqa: E402
from .generic_http import GenericHttp  # noqa: E402
from .homewizard_battery import HomeWizardBattery  # noqa: E402
from .homewizard_p1 import HomeWizardP1  # noqa: E402
from .homey import HomeyBattery, HomeyMeter, HomeySolar  # noqa: E402
from .indevolt import Indevolt  # noqa: E402
from .marstek_ct import MarstekCt  # noqa: E402
from .marstek_udp import MarstekUdp  # noqa: E402
from .meters_http import EsphomeP1, ShellyEm, YouLess  # noqa: E402
from .p1_telegram import P1Telegram  # noqa: E402
from .sessy import Sessy  # noqa: E402
from .zendure import Zendure  # noqa: E402

REGISTRY: dict[str, type[Driver]] = {
    'anker_solix': AnkerSolix,
    'esphome_p1': EsphomeP1,
    'generic_http': GenericHttp,
    'homewizard_battery': HomeWizardBattery,
    'homewizard_p1': HomeWizardP1,
    'homey_battery': HomeyBattery,
    'homey_meter': HomeyMeter,
    'homey_solar': HomeySolar,
    'indevolt': Indevolt,
    'marstek_ct': MarstekCt,
    'marstek_udp': MarstekUdp,
    'p1_telegram': P1Telegram,
    'sessy': Sessy,
    'shelly_em': ShellyEm,
    'youless': YouLess,
    'zendure': Zendure,
}


# Custom drivers loaded by the bridge from its drivers folder (see custom.py); built-ins always win a name.
_custom: dict[str, type[Driver]] = {}


def set_custom(result_registry: dict[str, type[Driver]] | None) -> None:
    """Replace the loaded custom drivers (a ``custom.LoadResult.registry``)."""
    global _custom
    _custom = dict(result_registry or {})


def registry() -> dict[str, type[Driver]]:
    """Built-in drivers plus the loaded custom ones; a built-in wins a name."""
    return {**_custom, **REGISTRY}


def _searches(cls: type[Driver]) -> bool:
    own = getattr(cls, 'SEARCHES', None)  # set by the guard from the class it wraps
    if own is not None:
        return bool(own)
    return getattr(cls.discover, '__func__', None) is not Driver.discover.__func__


def search_info(cls: type[Driver]) -> dict:
    """What the dashboard needs to know for a search that is not just "find an address"."""
    out = {}
    if getattr(cls, 'SEARCH_SETTINGS', ()):
        out['zoek_met'] = list(cls.SEARCH_SETTINGS)
    if getattr(cls, 'FOUND_FIELD', 'host') != 'host':
        out['vult'] = cls.FOUND_FIELD
    return out


def catalogue(reg: dict[str, type[Driver]] | None = None) -> dict[str, dict]:
    """Per driver: role, verified on hardware, custom or built-in, its settings fields and whether it can search."""
    reg = registry() if reg is None else reg
    return {
        name: {
            'rol': cls.ROLE,
            'verified': bool(cls.TESTED),
            'eigen': name not in REGISTRY,
            'velden': cls.describe(),
            'zoeken': _searches(cls),
            **search_info(cls),
        }
        for name, cls in sorted(reg.items())
    }


def make(name: str, settings: dict) -> Driver:
    try:
        cls = registry()[name]
    except (KeyError, TypeError):
        raise DriverError(f'unknown driver: {name}') from None
    if getattr(cls, 'VALIDATES', False):  # a custom driver with its own validate: those checks first, under its guard
        cls.validate(dict(settings or {}))
    return cls(settings)
