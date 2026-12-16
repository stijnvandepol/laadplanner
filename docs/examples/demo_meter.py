"""ILLUSTRATION ONLY: a made-up meter, to show how a driver is built. It does not exist as a product.

The imaginary device answers ``GET http://<host>/status`` with JSON like this:

    {"power_w": 420, "currents_a": [1.8, 0.2, 0.2], "import_kwh": 1234.5, "export_kwh": 321.0}

Positive power is import from the grid, negative is export. Replace the URL, the keys and the checks with those of
your own device. Try it with:  python -m bridge.check demo_meter.py host=<address>   (run from app/)
"""

import http.client
import json

from bridge.drivers import OPENER, TIMEOUT_S, Driver, DriverError, field, number

NAME = 'demo_meter'


class DemoMeter(Driver):
    ROLE = 'meter'

    @classmethod
    def describe(cls):
        return [field('host', 'Address of the meter (host or host:port)', 'text', None, True)]

    def __init__(self, settings):
        super().__init__(settings)
        host = str(self.settings.get('host') or '').strip()
        if not host or any(c in host for c in '/?#@') or any(c.isspace() for c in host):
            raise DriverError('demo_meter needs a host (address or name, no path)')
        self.url = f'http://{host}/status'

    def read(self):
        try:
            with OPENER.open(self.url, timeout=TIMEOUT_S) as resp:
                data = json.loads(resp.read(1_000_000).decode('utf-8'))
        except (OSError, ValueError, http.client.HTTPException) as exc:  # HTTPException: a garbled answer
            raise DriverError(f'meter not reachable: {exc}') from exc
        if not isinstance(data, dict):
            raise DriverError('meter gave an unexpected answer')
        currents = data.get('currents_a')
        if not isinstance(currents, list):
            currents = []
        return {
            'net_w': number(data.get('power_w')),  # + = import from the grid, - = export
            'phases_a': [number(x) for x in currents[:3]],  # amperes per phase
            'import_kwh': number(data.get('import_kwh')),
            'export_kwh': number(data.get('export_kwh')),
        }


DRIVER = DemoMeter  # the bridge looks for this name
