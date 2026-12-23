"""Devices of a Homey Pro, read and commanded over Homey's local Web API with an API key.

* Make the key at my.homey.app, *Settings* → *API Keys*, with the rights to view and control devices.
* ``GET /api/manager/devices/device/`` lists the devices with their ``capabilitiesObj``;
  ``PUT /api/manager/devices/device/{id}/capability/{capability}`` with ``{"value": ...}`` sets one.
* Meter: ``measure_power`` (W, + = import), ``measure_current.l1..l3``, ``meter_power.consumed`` / ``.returned``.
* Solar: ``measure_power``.
* Battery: ``measure_battery``, ``measure_power`` (+ = charging), ``target_power`` (+ = charging, Homey 12.13 or newer)
  and, when the app has it, ``target_power_mode`` ('homey' = Homey decides, another value = the battery itself).
  An app without ``target_power`` can be read but not commanded; the Marstek apps are such apps (use the Marstek
  driver, or the Homey script).

Homey keeps showing the last value of a device whose app has stopped. So a device that Homey marks unavailable is not
read, and a meter whose power was not updated for METER_STALE_S is refused (a meter changes every few seconds). A
battery at rest may not change for hours; a power that is not zero and old, or from before the last order and not what
was ordered, counts as unknown.

Written from Homey's documentation. NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from . import Driver, DriverError, clean_found, field, number
from .lan import host_of, phases_of, request_json

METER_STALE_S = 180
BATTERY_STALE_S = 180  # an older battery power that is not zero is not believed: the fuse check adds it back
SAME_W = 200
HINT = 'check the API key and its rights'
DEVICE_ID = re.compile(r'[A-Za-z0-9-]{8,64}')


def _url(host: str, device: str = '', capability: str = '') -> str:
    path = f'http://{host}/api/manager/devices/device/'
    if device:
        path += device + (f'/capability/{capability}' if capability else '')
    return path


def _get(host: str, key: str, device: str = ''):
    data = request_json(_url(host, device), headers={'Authorization': f'Bearer {key}'}, hint=HINT)
    if not isinstance(data, dict):
        raise DriverError('this is not the API of a Homey Pro')
    return data


def _key_of(settings: dict) -> str:
    key = str(settings.get('api_key') or '').strip()
    if not key or any(c.isspace() or ord(c) > 126 for c in key):
        raise DriverError('an API key of Homey is needed')  # without the value: it must not reach a message
    return key


class _Homey(Driver):
    TESTED = False
    SEARCH_SETTINGS = ('host', 'api_key')
    FOUND_FIELD = 'device'

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.host = host_of(self.settings, 'Homey')
        self.key = _key_of(self.settings)
        self.device = str(self.settings.get('device') or '').strip()
        if not DEVICE_ID.fullmatch(self.device):
            raise DriverError('choose a device with Search')

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the Homey Pro', 'text', None, True),
            field('api_key', 'API key', 'password', None, True),
            field('device', 'Device (use Search)', 'text', None, True),
        ]

    @classmethod
    def wanted(cls, device: dict, caps: dict) -> bool:
        raise NotImplementedError

    @classmethod
    def discover(cls, settings: dict | None = None) -> list[dict]:
        """The devices of this Homey that fit: the name, and the id as the value to fill in."""
        settings = settings or {}
        host = host_of(settings, 'Homey')
        devices = _get(host, _key_of(settings))
        found = []
        for key, d in devices.items():
            if not isinstance(d, dict):
                continue
            caps = d.get('capabilitiesObj')
            if isinstance(caps, dict) and cls.wanted(d, caps):
                found.append({'naam': d.get('name'), 'host': str(d.get('id') or key), 'info': cls.about(d, caps)})
        return clean_found(found)

    @classmethod
    def about(cls, device: dict, caps: dict) -> str:
        return str(device.get('class') or '')

    def _read(self) -> dict:
        d = _get(self.host, self.key, self.device)
        if d.get('available') is False:
            raise DriverError(f'Homey says this device is not available: {d.get("unavailableMessage") or ""}')
        caps = d.get('capabilitiesObj')
        if not isinstance(caps, dict):
            raise DriverError('Homey gave no values for this device')
        return caps


def value(caps: dict, *names: str):
    for name in names:
        cap = caps.get(name)
        if isinstance(cap, dict) and cap.get('value') is not None:
            return number(cap['value'])
    return None


def age_s(cap, now: datetime | None = None) -> float | None:
    try:
        at = datetime.fromisoformat(str(cap['lastUpdated']).replace('Z', '+00:00'))
        return ((now or datetime.now(UTC)) - at).total_seconds()
    except (KeyError, TypeError, ValueError):
        return None


class HomeyMeter(_Homey):
    ROLE = 'meter'

    @classmethod
    def wanted(cls, device, caps):
        return 'measure_power' in caps and ('meter_power.consumed' in caps or 'measure_current.l1' in caps)

    def read(self) -> dict:
        caps = self._read()
        net_w = value(caps, 'measure_power')
        if net_w is None:
            raise DriverError('this device gives no power')
        old = age_s(caps['measure_power'])
        if old is None or old > METER_STALE_S:
            raise DriverError('Homey has had no new value from this meter for a while: is its app still running?')
        amps = [value(caps, f'measure_current.l{n}') for n in (1, 2, 3)]
        return {
            'net_w': net_w,
            'phases_a': phases_of(net_w, amps, [value(caps, f'measure_power.l{n}') for n in (1, 2, 3)]),
            'import_kwh': value(caps, 'meter_power.consumed', 'meter_power.imported'),
            'export_kwh': value(caps, 'meter_power.returned', 'meter_power.exported'),
        }


class HomeySolar(_Homey):
    ROLE = 'solar'

    @classmethod
    def wanted(cls, device, caps):
        return 'measure_power' in caps and 'solarpanel' in (device.get('class'), device.get('virtualClass'))

    def read(self) -> dict:
        return {'w': value(self._read(), 'measure_power')}


class HomeyBattery(_Homey):
    ROLE = 'battery'
    HOLDS_LAST_POWER = True  # target_power has no end time

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.own_auto = self.settings.get('eigen_regeling') == 'ja'
        self.own_mode = str(self.settings.get('eigen_stand') or 'device').strip()
        self._ordered: tuple[datetime, int] | None = None

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            *super().describe(),
            field('eigen_regeling', "AUTO: use the battery's own zero on the meter", 'bool', None, False),
            field('eigen_stand', "Name of the battery's own mode", 'text', 'device', False),
        ]

    @classmethod
    def wanted(cls, device, caps):
        return 'measure_battery' in caps and 'battery' in (device.get('class'), device.get('virtualClass'))

    @classmethod
    def about(cls, device, caps):
        return 'can be controlled' if 'target_power' in caps else 'can only be read'

    def read(self) -> dict:
        caps = self._read()
        power = value(caps, 'measure_power')
        old = None
        if power is not None and abs(power) > 50:
            old = age_s(caps.get('measure_power'))
            behind = self._ordered is not None and abs(power - self._ordered[1]) > SAME_W
            behind = behind and old is not None and old > (datetime.now(UTC) - self._ordered[0]).total_seconds()
            if old is None or old > BATTERY_STALE_S or behind:
                power = None
        return {
            'soc': value(caps, 'measure_battery'),
            'w': power,
            'temp': value(caps, 'measure_temperature'),
            'silent_s': old if power is None else None,
            'noodstroom_w': None,
            'geladen_kwh': value(caps, 'meter_power.charged', 'meter_power.imported'),
            'ontladen_kwh': value(caps, 'meter_power.discharged', 'meter_power.exported'),
        }

    def _set(self, capability: str, new) -> None:
        url = _url(self.host, self.device, capability)
        request_json(url, {'value': new}, 'PUT', {'Authorization': f'Bearer {self.key}'}, hint=HINT)

    def set_power(self, watt: int) -> None:
        caps = self._read()
        if 'target_power' not in caps:
            raise DriverError('the app of this battery has no power control in Homey (target_power)')
        if 'target_power_mode' in caps and caps['target_power_mode'].get('value') != 'homey':
            self._set('target_power_mode', 'homey')
        self._ordered = (datetime.now(UTC), int(watt))
        self._set('target_power', int(watt))

    def set_auto(self) -> None:
        caps = self._read()
        if 'target_power_mode' not in caps:
            raise DriverError('this battery has no control of its own in Homey')
        known = [v.get('id') for v in caps['target_power_mode'].get('values') or [] if isinstance(v, dict)]
        if known and self.own_mode not in known:
            raise DriverError(f'this battery has no mode {self.own_mode}; it knows: {", ".join(map(str, known))}')
        self._ordered = None
        if caps['target_power_mode'].get('value') != self.own_mode:
            self._set('target_power_mode', self.own_mode)

    def release(self) -> None:
        if 'target_power_mode' in self._read():
            self.set_auto()
        else:
            self.set_power(0)
