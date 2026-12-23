"""Indevolt SolidFlex / PowerFlex over its local HTTP API (port 8080).

From Indevolt's own Home Assistant integration (github.com/INDEVOLT/homeassistant-indevolt, looked up 23 Dec 2026).
Set the API to *HTTP* (not HTTP Digest) in the Indevolt app.

* ``POST /rpc/Indevolt.GetData?config={"t":[points]}``: 6000 battery power (W, + = delivering), 6002 level (%),
  9012 temperature, 6006 / 6007 charged / delivered in kWh, 7101 work mode (4 = real-time control).
* ``POST /rpc/Indevolt.SetData?config={"f":16,"t":point,"v":[...]}``: 47005 = 4 switches to real-time control; 47015 =
  [action, W, level where it stops] with action 0 = stand still, 1 = charge, 2 = deliver.

In real-time mode the battery has no regulation of its own. When the bridge stops answering it keeps its last command,
until it reaches the level given with it.

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import json
import time
import urllib.parse

from . import Driver, DriverError, field, number, to_watt
from .lan import host_of, port_of, request_json

PORT = 8080
REALTIME_MODE = 4
POINTS = (6000, 6002, 7101, 9012, 6006, 6007)
GAP_S = 1.0  # Indevolt asks for at least a second between two requests


class Indevolt(Driver):
    ROLE = 'battery'
    TESTED = False
    HOLDS_LAST_POWER = True

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.base = f'http://{host_of(self.settings, "indevolt")}:{port_of(self.settings, PORT)}/rpc'
        self._last = 0.0
        self._mode = None

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the battery', 'text', None, True),
            field('port', 'Port of its API', 'number', PORT, False),
        ]

    def _call(self, name: str, config: dict):
        wait = self._last + GAP_S - time.monotonic()
        if wait > 0:
            time.sleep(min(wait, GAP_S))
        query = urllib.parse.quote(json.dumps(config, separators=(',', ':')), safe='')
        try:
            return request_json(f'{self.base}/{name}?config={query}', method='POST')
        finally:
            self._last = time.monotonic()

    def read(self) -> dict:
        data = self._call('Indevolt.GetData', {'t': list(POINTS)})
        if not isinstance(data, dict) or number(data.get('6002')) is None:
            raise DriverError('this does not answer like an Indevolt battery')
        self._mode = number(data.get('7101'))
        power = number(data.get('6000'))
        return {
            'soc': number(data.get('6002')),
            'w': None if power is None else -power,
            'temp': number(data.get('9012')),
            'silent_s': None,
            'noodstroom_w': None,
            'geladen_kwh': number(data.get('6006')),
            'ontladen_kwh': number(data.get('6007')),
        }

    def _set(self, point: int, values: list[int]) -> None:
        data = self._call('Indevolt.SetData', {'f': 16, 't': point, 'v': values})
        if not isinstance(data, dict) or data.get('result') is not True:
            raise DriverError('the battery did not accept the command')

    def set_power(self, watt: int) -> None:
        watt = to_watt(watt)
        if self._mode != REALTIME_MODE:
            self.read()
        if self._mode != REALTIME_MODE:
            self._set(47005, [REALTIME_MODE])
            self._mode = REALTIME_MODE
        # the level where it stops by itself; the reserve of the household profile is kept by the bridge
        self._set(47015, [0, 0, 0] if not watt else [1, watt, 100] if watt > 0 else [2, -watt, 5])
