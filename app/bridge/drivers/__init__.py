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

    @classmethod
    def discover(cls) -> list[dict] | None:
        """Devices of this kind found on the local network, or None when the driver cannot search."""
        return None


def field(key: str, label: str, kind: str = 'text', default=None, required: bool = True) -> dict:
    return {'key': key, 'label': label, 'kind': kind, 'default': default, 'required': required}


from .generic_http import GenericHttp  # noqa: E402
from .homewizard_p1 import HomeWizardP1  # noqa: E402
from .marstek_udp import MarstekUdp  # noqa: E402

REGISTRY: dict[str, type[Driver]] = {
    'generic_http': GenericHttp,
    'homewizard_p1': HomeWizardP1,
    'marstek_udp': MarstekUdp,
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
        }
        for name, cls in sorted(reg.items())
    }


def make(name: str, settings: dict) -> Driver:
    try:
        cls = registry()[name]
    except (KeyError, TypeError):
        raise DriverError(f'unknown driver: {name}') from None
    return cls(settings)
