"""HomeWizard P1 meter, local API v1 (``GET http://<host>/api/v1/data``).

Maps ``active_power_w`` -> ``net_w`` (+ = import), ``active_current_l1_a`` ..
``l3_a`` -> ``phases_a`` (``None`` per absent phase) and
``total_power_import_kwh`` / ``total_power_export_kwh``.

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import TIMEOUT_S, Driver, DriverError, field


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


class HomeWizardP1(Driver):
    ROLE = 'meter'
    TESTED = False

    def __init__(self, settings: dict):
        super().__init__(settings)
        host = str(self.settings.get('host') or '').strip()
        if not host or '/' in host:
            raise DriverError('homewizard_p1 needs a host (address or name, no path)')
        self.url = f'http://{host}/api/v1/data'

    @classmethod
    def describe(cls) -> list[dict]:
        return [field('host', 'Address of the P1 meter (host or host:port)', 'text', None, True)]

    def read(self) -> dict:
        try:
            with urllib.request.urlopen(self.url, timeout=TIMEOUT_S) as resp:
                data = json.loads(resp.read(1_000_000).decode('utf-8'))
        except (OSError, ValueError, urllib.error.URLError) as exc:
            raise DriverError(f'P1 meter not reachable: {exc}') from exc
        if not isinstance(data, dict):
            raise DriverError('P1 meter gave an unexpected answer')
        return {
            'net_w': number(data.get('active_power_w')),
            'phases_a': [number(data.get(f'active_current_l{n}_a')) for n in (1, 2, 3)],
            'import_kwh': number(data.get('total_power_import_kwh')),
            'export_kwh': number(data.get('total_power_export_kwh')),
        }
