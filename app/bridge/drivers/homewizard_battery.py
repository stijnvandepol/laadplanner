"""HomeWizard Plug-In Battery through the P1 meter, local API v2.

From HomeWizard's documentation (api-documentation.homewizard.com, docs/v2 batteries, measurement and authorization,
looked up 25 Dec 2026). All plug-ins of a home are one group: the P1 meter takes a mode and two permissions for them,
no power in watts. One driver therefore is all of them.

* ``GET /api/batteries`` on the P1 meter: ``mode``, ``permissions``, ``battery_count``, ``power_w``,
  ``max_consumption_w``. ``PUT`` sets ``mode`` (``zero``, ``to_full``) and ``permissions``.
* ``GET /api/measurement`` on each battery: ``state_of_charge_pct``, ``energy_import_kwh``, ``energy_export_kwh``.
* HTTPS with a certificate of HomeWizard's CA, a token per device (``python -m bridge.homewizard <address>``).

Charging from the grid only at the group's full power (``to_full``); less than that charges solar surplus only.
Discharging follows the house and never feeds the grid. The documentation does not say what the sign of ``power_w``
is for a battery: taken as + = charging, check it in a trial.

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

from . import Driver, DriverError, field, number, to_watt
from .homewizard_tls import opener
from .lan import host_of, request_json

MAX_BATTERIES = 4
ZERO, TO_FULL = 'zero', 'to_full'
CHARGE, DISCHARGE = 'charge_allowed', 'discharge_allowed'
HINT = 'make a new token with python -m bridge.homewizard'


class HomeWizardBattery(Driver):
    ROLE = 'battery'
    TESTED = False
    HOLDS_LAST_POWER = True  # a mode stays until another one is set
    SCHEME = 'https'
    own_auto = True  # AUTO is HomeWizard's own zero on the meter
    ONE_PER_HOME = True  # the meter steers all plug-ins together: a second one would steer the same group
    surplus_only = False  # the last charge order was below full power, so only solar surplus goes in

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.meter = self._device('host', 'token')
        self.batteries = []
        for n in range(1, MAX_BATTERIES + 1):
            if n == 1 or self.settings.get(f'battery_host_{n}') or self.settings.get(f'battery_token_{n}'):
                self.batteries.append(self._device(f'battery_host_{n}', f'battery_token_{n}'))
        self.spans_phases = len(self.batteries) > 1

    def _device(self, host_key: str, token_key: str) -> tuple[str, dict]:
        host = host_of({'host': self.settings.get(host_key)}, f'homewizard_battery ({host_key})')
        token = str(self.settings.get(token_key) or '').strip()
        if not token:
            raise DriverError(f'homewizard_battery needs {token_key}: {HINT}')
        return f'{self.SCHEME}://{host}', {'Authorization': f'Bearer {token}', 'X-Api-Version': '2'}

    @classmethod
    def describe(cls) -> list[dict]:
        fields = [
            field('host', 'Address of the P1 meter', 'text', None, True),
            field('token', 'Token of the P1 meter', 'password', None, True),
        ]
        for n in range(1, MAX_BATTERIES + 1):
            fields.append(field(f'battery_host_{n}', f'Address of battery {n}', 'text', None, n == 1))
            fields.append(field(f'battery_token_{n}', f'Token of battery {n}', 'password', None, n == 1))
        return fields

    def _call(self, device: tuple[str, dict], path: str, body=None) -> dict:
        base, headers = device
        data = request_json(
            base + path, body, method=None if body is None else 'PUT', headers=headers, hint=HINT, opener=opener(base)
        )
        if not isinstance(data, dict):
            raise DriverError('this does not answer like a HomeWizard device')
        return data

    def read(self) -> dict:
        group = self._call(self.meter, '/api/batteries')
        if 'mode' not in group:
            raise DriverError('the meter knows no batteries')
        linked = number(group.get('battery_count'))
        if linked is not None and linked != len(self.batteries):
            raise DriverError(f'the meter has {int(linked)} batteries, {len(self.batteries)} are filled in here')
        levels, charged, delivered = [], [], []
        for device in self.batteries:
            one = self._call(device, '/api/measurement')
            levels.append(number(one.get('state_of_charge_pct')))
            charged.append(number(one.get('energy_import_kwh')))
            delivered.append(number(one.get('energy_export_kwh')))
        # the lowest level: then no battery goes under the reserve
        soc = None if None in levels else min(levels)
        return {
            'soc': soc if soc is None or 0 <= soc <= 100 else None,
            'w': number(group.get('power_w')),
            'temp': None,
            'silent_s': None,
            'noodstroom_w': None,
            'geladen_kwh': None if None in charged else sum(charged),
            'ontladen_kwh': None if None in delivered else sum(delivered),
        }

    def _set(self, *permissions: str) -> None:
        self._call(self.meter, '/api/batteries', {'mode': ZERO, 'permissions': list(permissions)})

    def set_power(self, watt: int) -> None:
        watt = to_watt(watt)
        self.surplus_only = False
        if watt > 0:
            full = number(self._call(self.meter, '/api/batteries').get('max_consumption_w'))
            if full and watt >= full:
                self._call(self.meter, '/api/batteries', {'mode': TO_FULL})
            else:
                self._set(CHARGE)  # solar surplus only: nothing extra on the fuse
                self.surplus_only = True
        elif watt < 0:
            self._set(DISCHARGE)
        else:
            self._set()

    def set_auto(self) -> None:
        self._set(CHARGE, DISCHARGE)

    def release(self) -> None:
        self.set_auto()
