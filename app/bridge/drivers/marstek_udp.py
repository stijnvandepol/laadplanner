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

``discover()`` broadcasts ``Marstek.GetDevice`` (section 2 of the document) and
lists the batteries that answer within DISCOVER_S seconds. Also NOT VERIFIED ON
HARDWARE.
"""

from __future__ import annotations

import ipaddress
import json
import random
import socket
import time

from . import MAX_FOUND, TIMEOUT_S, Driver, DriverError, clean_found, field, number, to_watt

COMMAND_SECONDS = 960  # passive command lifetime; same as the Homey script
BROADCAST = '255.255.255.255'  # where discover() asks (module constants so a test can point them at 127.0.0.1)
DISCOVER_PORT = 30000
DISCOVER_S = 3.0


def _valid_host(host: str) -> bool:
    return bool(host) and not any(c in host for c in '/?#@') and not any(c.isspace() for c in host)


class MarstekUdp(Driver):
    ROLE = 'battery'
    TESTED = False

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.host = str(self.settings.get('host') or '').strip()
        if not _valid_host(self.host):
            raise DriverError('marstek_udp needs a host (address or name, no path)')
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

    @classmethod
    def discover(cls) -> list[dict]:
        """Marstek batteries on the local network: one UDP broadcast of ``Marstek.GetDevice`` to port 30000, replies
        collected for DISCOVER_S seconds (at most MAX_FOUND batteries). Per reply: the source address of the
        datagram as host (a different ``result.ip`` is shown in info), ``device``, ``ver`` and ``wifi_name``. Not
        verified on hardware (TESTED stays False). A socket, bind or send error gives an empty list; garbage, absurdly
        nested JSON and replies for another id are ignored."""
        request_id = random.randrange(1, 2**31)
        payload = json.dumps({'id': request_id, 'method': 'Marstek.GetDevice', 'params': {'ble_mac': '0'}}).encode()
        found: dict[tuple, dict] = {}
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind(('', 0))
                sock.sendto(payload, (BROADCAST, DISCOVER_PORT))
                deadline = time.monotonic() + DISCOVER_S
                while len(found) < MAX_FOUND:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    sock.settimeout(left)
                    try:
                        raw, addr = sock.recvfrom(65535)
                    except TimeoutError:
                        break
                    entry = _device(raw, addr, request_id)
                    if entry is not None:
                        found.setdefault(entry.pop('key'), entry)
        except OSError:
            pass  # no network, no broadcast allowed: nothing found
        return clean_found(list(found.values()))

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
        cfg = {'mode': 'Passive', 'passive_cfg': {'power': -to_watt(watt), 'cd_time': COMMAND_SECONDS}}
        result = self._call('ES.SetMode', {'id': 0, 'config': cfg})
        if result.get('set_result') is not True:
            raise DriverError('battery did not accept the power command')


def _device(raw: bytes, addr, request_id: int) -> dict | None:
    """One ``Marstek.GetDevice`` reply as ``{naam, host, info}``, or None for garbage or another request."""
    try:
        reply = json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError):  # garbage or absurdly nested JSON: skip this reply only
        return None
    if not isinstance(reply, dict) or reply.get('id') != request_id or not isinstance(reply.get('result'), dict):
        return None
    result = reply['result']
    host = str(addr[0])  # where the datagram came from; a reported ip that differs goes into info
    if not _valid_host(host):
        return None
    reported = result.get('ip')
    try:
        reported = str(ipaddress.ip_address(reported)) if isinstance(reported, str) else None
    except ValueError:
        reported = None
    parts = [f'reports ip {reported}'] if reported and reported != host else []
    if isinstance(result.get('ver'), (str, int)) and not isinstance(result.get('ver'), bool):
        parts.append(f'firmware {result["ver"]}')
    if isinstance(result.get('wifi_name'), str) and result['wifi_name']:
        parts.append(f'wifi {result["wifi_name"]}')
    device = result.get('device')
    return {
        'naam': device if isinstance(device, str) else 'Marstek',
        'host': host,
        'info': ', '.join(parts),
        'key': (host, reported),
    }
