"""Zendure SolarFlow (800, 1600 AC+, 2400 AC/AC+/Pro) over the local HTTP API of zenSDK.

From Zendure's own description (github.com/Zendure/zenSDK, looked up 23 Dec 2026):

* ``GET /properties/report``: ``sn`` and ``properties`` with ``electricLevel`` (%), ``gridInputPower`` (W taken in on
  the AC side), ``outputHomePower`` (W given out there), ``hyperTmp`` (0.1 K); ``packData[].maxTemp`` per battery pack.
* ``POST /properties/write`` with ``sn`` and ``properties``: ``acMode`` 1 = charge, 2 = deliver, ``inputLimit`` /
  ``outputLimit`` in W. ``smartMode`` 1 keeps them out of the flash memory.

The local API is off on newer firmware until HEMS has been added and removed once in the Zendure app, and HEMS must stay
off: else the battery's own loop overrides what it is told. What it does when the bridge stops answering: it keeps its
last power.

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

from . import Driver, DriverError, field, number, to_watt
from .lan import host_of, request_json

CHARGE, DELIVER = 1, 2


class Zendure(Driver):
    ROLE = 'battery'
    TESTED = False
    HOLDS_LAST_POWER = True

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.base = f'http://{host_of(self.settings, "zendure")}'
        self._sn: str | None = None
        self._packs: list = []

    @classmethod
    def describe(cls) -> list[dict]:
        return [field('host', 'Address of the SolarFlow', 'text', None, True)]

    def _report(self) -> dict:
        data = request_json(f'{self.base}/properties/report')
        props = data.get('properties') if isinstance(data, dict) else None
        if not isinstance(props, dict):
            raise DriverError('this does not answer like a SolarFlow: is its local API on?')
        self._sn = str(data.get('sn') or '') or self._sn
        self._packs = data.get('packData') if isinstance(data.get('packData'), list) else []
        return props

    def read(self) -> dict:
        p = self._report()
        taken, given = number(p.get('gridInputPower')), number(p.get('outputHomePower'))
        # the coldest battery pack decides about charging in frost; hyperTmp is the enclosure
        packs = [number(x.get('maxTemp')) for x in self._packs if isinstance(x, dict)]
        heat = min((x for x in packs if x), default=None) or number(p.get('hyperTmp'))
        return {
            'soc': number(p.get('electricLevel')),
            'w': None if taken is None or given is None else taken - given,
            'temp': None if not heat else round((heat - 2731) / 10, 1),
            'silent_s': None,
            'noodstroom_w': number(p.get('gridOffPower')),
            'geladen_kwh': None,
            'ontladen_kwh': None,
        }

    def set_power(self, watt: int) -> None:
        watt = to_watt(watt)
        if not self._sn:
            self._report()
        if not self._sn:
            raise DriverError('the SolarFlow gave no serial number')
        wanted = {'acMode': CHARGE, 'inputLimit': watt} if watt > 0 else {'acMode': DELIVER, 'outputLimit': -watt}
        if not watt:
            wanted['inputLimit'] = 0
        request_json(f'{self.base}/properties/write', {'sn': self._sn, 'properties': {**wanted, 'smartMode': 1}})
