"""Marstek Venus battery over the device's local UDP JSON-RPC API (default port 30000).

Written from "Marstek Device Local API" (Rev 4.0; Rev 3.1.2 is no longer
published in the ha_marstek repository). Used methods: ``ES.GetStatus``
(``bat_soc``, ``bat_power``, ``offgrid_power``, ``total_grid_input_energy``,
``total_grid_output_energy`` in Wh), ``Bat.GetStatus`` (``bat_temp``) and
``ES.SetMode`` with ``config.mode = "Passive"`` and
``passive_cfg = {power, cd_time}`` (section 3.6.2: ``power`` in W, ``cd_time``
countdown in s, after which the battery leaves passive mode by itself).

SIGN CONVENTION - NOT VERIFIED ON HARDWARE (TESTED = False). The document
does not state the direction of ``power`` or ``bat_power`` in words. Its
GetStatus example (bat_power 729, ongrid_power -796, soc 9) reads as
bat_power > 0 = charging, and the Homey Marstek driver in
homey/Accu-Uitvoerder.js passes -w in passive mode (negative = charging,
tested 8 Dec 2026). This driver therefore assumes:

* read():      w = bat_power              (+ = charging, as documented by example)
* set_power(): passive_cfg.power = -w     (negative = charging, positive = discharging)

Check both with a small power on the real device before trusting them.

Replies are accepted only when ``id`` equals the request id and they come from
the configured host (and port), so two batteries on one LAN never swap data.
"""

from __future__ import annotations

import json
import random
import socket
import time

from . import TIMEOUT_S, Driver, DriverError, field

COMMAND_SECONDS = 960  # passive command lifetime; same as the Homey script


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


class MarstekUdp(Driver):
    ROLE = 'battery'
    TESTED = False

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.host = str(self.settings.get('host') or '').strip()
        if not self.host:
            raise DriverError('marstek_udp needs a host')
        try:
            self.port = int(self.settings.get('port') or 30000)
            self.local_port = int(self.settings.get('local_port') or 0)
        except (TypeError, ValueError) as exc:
            raise DriverError('port must be a number') from exc
        if not 1 <= self.port <= 65535 or not 0 <= self.local_port <= 65535:
            raise DriverError('port out of range')

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the battery', 'text', None, True),
            field('port', 'UDP port (Local API)', 'number', 30000, False),
            field('local_port', 'Local UDP port to listen on (0 = any)', 'number', 0, False),
        ]

    def _call(self, method: str, params: dict) -> dict:
        """One request/response; replies with another id or source are ignored."""
        try:
            target = (socket.gethostbyname(self.host), self.port)
        except OSError as exc:
            raise DriverError(f'battery address not found: {exc}') from exc
        request_id = random.randrange(1, 2**31)
        payload = json.dumps({'id': request_id, 'method': method, 'params': params}).encode()
        deadline = time.monotonic() + TIMEOUT_S
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.bind(('', self.local_port))
                sock.sendto(payload, target)
            except OSError as exc:
                raise DriverError(f'battery not reachable: {exc}') from exc
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise DriverError(f'battery did not answer {method} in time')
                sock.settimeout(left)
                try:
                    raw, addr = sock.recvfrom(65535)
                except TimeoutError:
                    continue
                except OSError as exc:
                    raise DriverError(f'battery not reachable: {exc}') from exc
                if addr != target:
                    continue
                try:
                    reply = json.loads(raw.decode('utf-8'))
                except ValueError:
                    continue
                if not isinstance(reply, dict) or reply.get('id') != request_id:
                    continue
                if reply.get('error'):
                    raise DriverError(f'battery refused {method}: {reply["error"]}')
                result = reply.get('result')
                if not isinstance(result, dict):
                    raise DriverError(f'battery gave no result for {method}')
                return result

    def read(self) -> dict:
        es = self._call('ES.GetStatus', {'id': 0})
        try:
            temp = number(self._call('Bat.GetStatus', {'id': 0}).get('bat_temp'))
        except DriverError:
            temp = None  # temperature is optional; the status itself decides
        grid_in, grid_out = number(es.get('total_grid_input_energy')), number(es.get('total_grid_output_energy'))
        return {
            'soc': number(es.get('bat_soc')),
            'w': number(es.get('bat_power')),
            'temp': temp,
            'silent_s': None,
            'noodstroom_w': number(es.get('offgrid_power')),
            'geladen_kwh': None if grid_in is None else grid_in / 1000.0,
            'ontladen_kwh': None if grid_out is None else grid_out / 1000.0,
        }

    def set_power(self, watt: int) -> None:
        cfg = {'mode': 'Passive', 'passive_cfg': {'power': -int(watt), 'cd_time': COMMAND_SECONDS}}
        result = self._call('ES.SetMode', {'id': 0, 'config': cfg})
        if result.get('set_result') is not True:
            raise DriverError('battery did not accept the power command')
