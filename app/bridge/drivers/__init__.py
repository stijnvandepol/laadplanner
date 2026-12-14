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

TIMEOUT_S = 5.0

ROLES = ('meter', 'solar', 'battery')

# Keys a read() result always carries for a role (unknown -> None).
READ_KEYS = {
    'meter': ('net_w', 'phases_a', 'import_kwh', 'export_kwh'),
    'solar': ('w',),
    'battery': ('soc', 'w', 'temp', 'silent_s', 'noodstroom_w', 'geladen_kwh', 'ontladen_kwh'),
}


class DriverError(Exception):
    """A device could not be read or commanded; the message is human readable."""


class Driver:
    """Base class of all drivers."""

    ROLE = 'battery'
    TESTED = False

    def __init__(self, settings: dict):
        self.settings = dict(settings or {})

    @classmethod
    def describe(cls) -> list[dict]:
        """Settings the dashboard asks for: [{key, label, kind, default, required}]."""
        return []

    def read(self) -> dict:
        raise NotImplementedError

    def set_power(self, watt: int) -> None:
        """Batteries only: + = charging, - = discharging, 0 = hold."""
        raise DriverError('this driver cannot set power')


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


def make(name: str, settings: dict) -> Driver:
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise DriverError(f'unknown driver: {name}') from None
    return cls(settings)
