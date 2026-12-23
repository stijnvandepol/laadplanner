"""Sessy home battery over the local API of its dongle.

From Sessy's own API description (api_docs_dongle.txt on sessy.nl, looked up 23 Dec 2026). The address answers with
the user name and password printed on the dongle.

* ``GET /api/v1/power/status``: ``sessy.state_of_charge`` (0 to 1) and ``sessy.power`` (W, + = delivering).
* ``GET /api/v1/energy/status``: ``sessy_energy.import_wh`` / ``export_wh``.
* ``POST /api/v1/power/active_strategy`` ``{"strategy": "POWER_STRATEGY_API"}`` and then
  ``POST /api/v1/power/setpoint`` ``{"setpoint": W}`` with + = delivering, - = charging. The description says the
  setpoint goes to 0 when the Sessy loses its network; it says nothing about the program that sets it stopping.
* Handing back sets ``POWER_STRATEGY_NOM``, Sessy's own zero on the meter (it needs a Sessy meter for that).

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import base64

from . import Driver, DriverError, field, number, to_watt
from .lan import host_of, request_json

API, NOM = 'POWER_STRATEGY_API', 'POWER_STRATEGY_NOM'
MAX_CHARGE_W, MAX_DISCHARGE_W = 2200, 1700
HINT = 'the user name and password are printed on the dongle'


class Sessy(Driver):
    ROLE = 'battery'
    TESTED = False
    HOLDS_LAST_POWER = True

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.base = f'http://{host_of(self.settings, "sessy")}/api/v1'
        user, password = str(self.settings.get('user') or ''), str(self.settings.get('password') or '')
        if not user or not password:
            raise DriverError('sessy needs the user name and password of the dongle')
        self.headers = {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()}
        self.own_auto = self.settings.get('eigen_regeling') == 'ja'

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the Sessy dongle', 'text', None, True),
            field('user', 'User name on the dongle', 'text', None, True),
            field('password', 'Password on the dongle', 'password', None, True),
            field('eigen_regeling', "AUTO: use the battery's own zero on the meter", 'bool', None, False),
        ]

    def _call(self, path: str, body=None):
        return request_json(self.base + path, body, headers=self.headers, hint=HINT)

    def _part(self, path: str, name: str) -> dict:
        data = self._call(path)
        part = data.get(name) if isinstance(data, dict) else None
        if not isinstance(part, dict):
            raise DriverError('this does not answer like a Sessy')
        return part

    def read(self) -> dict:
        status = self._part('/power/status', 'sessy')
        try:
            energy = self._part('/energy/status', 'sessy_energy')
        except DriverError:
            energy = {}  # the counters are extra
        soc, power = number(status.get('state_of_charge')), number(status.get('power'))
        charged, delivered = number(energy.get('import_wh')), number(energy.get('export_wh'))
        return {
            'soc': None if soc is None or not 0 <= soc <= 1 else round(soc * 100, 1),
            'w': None if power is None else -power,
            'temp': None,
            'silent_s': None,
            'noodstroom_w': None,
            'geladen_kwh': None if charged is None else charged / 1000,
            'ontladen_kwh': None if delivered is None else delivered / 1000,
        }

    def _strategy(self, wanted: str) -> None:
        data = self._call('/power/active_strategy')
        if not isinstance(data, dict) or data.get('strategy') != wanted:
            self._call('/power/active_strategy', {'strategy': wanted})

    def set_power(self, watt: int) -> None:
        watt = max(-MAX_DISCHARGE_W, min(MAX_CHARGE_W, to_watt(watt)))
        self._strategy(API)
        self._call('/power/setpoint', {'setpoint': -watt})

    def set_auto(self) -> None:
        self._strategy(NOM)

    def release(self) -> None:
        self.set_auto()
