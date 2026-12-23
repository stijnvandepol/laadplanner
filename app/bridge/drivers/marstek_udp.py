"""Marstek Venus battery over the device's local UDP JSON-RPC API (default port 30000).

Written from "Marstek Device Local API" (Rev 4.0; Rev 3.1.2 is no longer
published in the ha_marstek repository). Used methods: ``ES.GetStatus``
(``bat_soc``, ``bat_power``, ``offgrid_power``, ``total_grid_input_energy``,
``total_grid_output_energy`` in Wh), ``Bat.GetStatus`` (``bat_temp``) and
``ES.SetMode`` with ``config.mode = "Passive"`` and
``passive_cfg = {power, cd_time}`` (section 3.6.2: ``power`` in W, ``cd_time``
countdown in s, after which the battery leaves passive mode by itself).

What the document does not say, taken from published field reports (looked up 22 Dec 2026, see
docs/superpowers/specs/2026-12-22-setup-wizard-and-publish-design.md); none of it was run on hardware by this project,
so TESTED stays False:

* sign: passive ``power`` negative = charging, positive = discharging; ``bat_power`` + = charging; ``ongrid_power``
  is the AC port, + = delivering. ``bat_power`` is absent on a Venus E 3.0 with firmware 148 (and on 154+): then
  ``w = -ongrid_power``;
* the request ``id`` is kept in 16 bits, and a Venus E 2.0 was seen answering with another id;
* the device ignores requests for about 2 s after a reply, whoever asked, and loses some over Wi-Fi;
* some firmware only answers to source port 30000;
* energy counters can stay 0 and the temperature can come in tenths of a degree;
* a Venus E 2.0 answers ``ES.GetMode`` when ``ES.GetStatus`` stays silent; it has the level and ``ongrid_power`` too;
* a passive command can stop well before its countdown ends, and a Venus E 2.0 needs it renewed to get up to power. So
  the bridge renews it every minute (runner.py) and the countdown is short: COMMAND_SECONDS;
* a Venus A or D has solar panels of its own: ``ongrid_power`` = solar + battery. What counts for the house and the
  fuse is the AC side, so with solar on the battery ``w = -ongrid_power``.

Replies are accepted only from the configured host (and port), so two batteries on one LAN never swap data. The reply
with the ``id`` of the request wins; one with another id is only used on a socket opened for this one request, after
waiting OTHER_ID_S for the right one. On a fixed local port the ``id`` must always match.

``discover()`` broadcasts ``Marstek.GetDevice`` (section 2 of the document), repeats it because broadcasts over Wi-Fi
get lost, and lists the batteries that answer within DISCOVER_S seconds.
"""

from __future__ import annotations

import ipaddress
import json
import math
import random
import select
import socket
import time

from . import MAX_FOUND, TIMEOUT_S, Driver, DriverError, clean_found, field, number, to_watt

COMMAND_SECONDS = 300  # passive command lifetime; renewed every minute, so four renewals may be missed
TEMP_S = 600  # the temperature is asked again after this time: fewer requests for the battery
BROADCAST = '255.255.255.255'  # where discover() asks (module constants so a test can point them at 127.0.0.1)
DISCOVER_PORT = 30000
DISCOVER_S = 7.0
MAX_ID = 65535  # the device keeps 16 bits of a request id
QUIET_S = 2.2  # after a reply the device ignores requests for about 2 s
OTHER_ID_S = 0.5  # an answer with another id only counts when the right one did not follow within this time
RESEND_S = 2.5  # one more try when there was no answer, and the pause between broadcasts
SOURCE_PORT = 30000  # some firmware only answers to this source port; used for the second try when it is free
NO_ANSWER = 'is the Local API on in the Marstek app, and is the address right?'

# monotonic time of the last reply per (ip, port), shared by all driver instances (a test job builds its own)
_last_reply: dict[tuple, float] = {}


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
        self._temp: tuple[float, float] | None = None  # (monotonic time, value)

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the battery', 'text', None, True),
            field('port', 'UDP port (Local API)', 'number', 30000, False),
            field('local_port', 'Local UDP port to listen on (0 = any)', 'number', 0, False),
        ]

    @classmethod
    def discover(cls, settings: dict | None = None) -> list[dict]:
        """Marstek batteries on the local network: a UDP broadcast of ``Marstek.GetDevice`` to port 30000, repeated
        every RESEND_S, replies collected for DISCOVER_S seconds (at most MAX_FOUND batteries). Per reply: the source
        address of the datagram as host (a different ``result.ip`` is shown in info), ``device``, ``ver`` and
        ``wifi_name``. Not verified on hardware (TESTED stays False). A socket, bind or send error gives an empty
        list; garbage, absurdly nested JSON and replies for another id are ignored."""
        request_id = random.randint(1, MAX_ID)
        payload = json.dumps({'id': request_id, 'method': 'Marstek.GetDevice', 'params': {'ble_mac': '0'}}).encode()
        found: dict[tuple, dict] = {}
        socks: list[socket.socket] = []
        try:
            socks.append(_socket(0))
            fixed = _source_socket()
            if fixed is not None:
                socks.append(fixed)
            for sock in socks:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            begin = time.monotonic()
            sent = 0
            while len(found) < MAX_FOUND:
                now = time.monotonic()
                if now >= begin + DISCOVER_S:
                    break
                if now >= begin + sent * RESEND_S:
                    # by turns from a free port and from port 30000
                    socks[sent % len(socks)].sendto(payload, (BROADCAST, DISCOVER_PORT))
                    sent += 1
                until = min(begin + DISCOVER_S, begin + sent * RESEND_S)
                for sock in _readable(socks, until):
                    raw, addr = sock.recvfrom(65535)
                    entry = _device(raw, addr, request_id)
                    if entry is not None:
                        _last_reply[addr[:2]] = time.monotonic()
                        found.setdefault(entry.pop('key'), entry)
        except OSError:
            pass  # no network, no broadcast allowed: what was found so far
        finally:
            for sock in socks:
                sock.close()
        return clean_found(list(found.values()))

    def _call(self, method: str, params: dict) -> dict:
        """One request/response, sent a second time when no answer came (every request here may be repeated: reads,
        and a passive command that only restarts its countdown). Replies from another source are ignored."""
        try:
            target = (socket.gethostbyname(self.host), self.port)
        except OSError as exc:
            raise DriverError(f'battery address not found: {exc}') from exc
        quiet = _last_reply.get(target, -math.inf) + QUIET_S - time.monotonic()
        if quiet > 0:
            time.sleep(min(quiet, QUIET_S))
        request_id = random.randint(1, MAX_ID)
        payload = json.dumps({'id': request_id, 'method': method, 'params': params}).encode()
        socks: list[socket.socket] = []
        try:
            socks.append(_socket(self.local_port))
            socks[0].sendto(payload, target)
            begin = time.monotonic()
            again = False
            other, other_until = None, math.inf  # an answer with another id, and how long to wait for the right one
            while True:
                now = time.monotonic()
                if other is not None and now >= min(other_until, begin + TIMEOUT_S):
                    return _result(other, method)
                if now >= begin + TIMEOUT_S:
                    raise DriverError(f'battery did not answer {method} in time ({NO_ANSWER})')
                if not again and other is None and now >= begin + RESEND_S:
                    again = True
                    fixed = None if self.local_port else _source_socket()
                    if fixed is not None:
                        socks.append(fixed)
                    socks[-1].sendto(payload, target)
                until = begin + (TIMEOUT_S if again else min(RESEND_S, TIMEOUT_S))
                for sock in _readable(socks, until if other is None else min(other_until, begin + TIMEOUT_S)):
                    raw, addr = sock.recvfrom(65535)
                    reply = _reply(raw) if addr == target else None
                    if reply is None:
                        continue
                    _last_reply[target] = time.monotonic()
                    if reply.get('id') == request_id:
                        return _result(reply, method)
                    if other is None and sock is socks[0] and not self.local_port:
                        other, other_until = reply, time.monotonic() + OTHER_ID_S
        except OSError as exc:
            raise DriverError(f'battery not reachable: {exc}') from exc
        finally:
            for sock in socks:
                sock.close()

    def read(self) -> dict:
        try:
            es = self._call('ES.GetStatus', {'id': 0})
        except DriverError as exc:
            try:
                es = self._call('ES.GetMode', {'id': 0})
            except DriverError:
                raise exc from None
        if not es.get('bat_soc') and not _battery_power(es):
            # seen on a Venus A: a status of only zeros while the mode had the real figures; the level is never really 0
            es = self._call('ES.GetMode', {'id': 0})
            if not es.get('bat_soc'):
                raise DriverError('battery gave only zeros')
        temp = self._temperature()
        # some firmware leaves the counters at 0: that is unknown, not a reading
        grid_in = number(es.get('total_grid_input_energy')) or None
        grid_out = number(es.get('total_grid_output_energy')) or None
        return {
            'soc': number(es.get('bat_soc')),
            'w': _battery_power(es),
            'temp': temp,
            'silent_s': None,
            'noodstroom_w': number(es.get('offgrid_power')),
            'geladen_kwh': None if grid_in is None else grid_in / 1000.0,
            'ontladen_kwh': None if grid_out is None else grid_out / 1000.0,
        }

    def _temperature(self) -> float | None:
        if self._temp is None or time.monotonic() - self._temp[0] > TEMP_S:
            try:
                temp = _celsius(number(self._call('Bat.GetStatus', {'id': 0}).get('bat_temp')))
            except DriverError:
                temp = None  # temperature is optional; the status itself decides
            self._temp = None if temp is None else (time.monotonic(), temp)
        return self._temp[1] if self._temp else None

    def set_power(self, watt: int) -> None:
        cfg = {'mode': 'Passive', 'passive_cfg': {'power': -to_watt(watt), 'cd_time': COMMAND_SECONDS}}
        result = self._call('ES.SetMode', {'id': 0, 'config': cfg})
        if result.get('set_result') is not True:
            raise DriverError('battery did not accept the power command')


def _socket(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(('', port))
    except OSError:
        sock.close()
        raise
    return sock


def _source_socket() -> socket.socket | None:
    """A socket on source port 30000, or None when another program has it."""
    try:
        return _socket(SOURCE_PORT)
    except OSError:
        return None


def _readable(socks: list[socket.socket], until: float) -> list[socket.socket]:
    return select.select(socks, [], [], max(0.0, until - time.monotonic()))[0]


def _reply(raw: bytes) -> dict | None:
    """A JSON-RPC answer (it has a result or an error), or None."""
    try:
        reply = json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError):
        return None
    return reply if isinstance(reply, dict) and ('result' in reply or 'error' in reply) else None


def _result(reply: dict, method: str) -> dict:
    if reply.get('error'):
        raise DriverError(f'battery refused {method}: {reply["error"]}')
    result = reply.get('result')
    if not isinstance(result, dict):
        raise DriverError(f'battery gave no result for {method}')
    return result


def _battery_power(es: dict) -> float | None:
    """W, + = charging: ``bat_power``, or from the AC port (+ = delivering) when the firmware leaves that out."""
    power, ongrid = number(es.get('bat_power')), number(es.get('ongrid_power'))
    own_solar = (number(es.get('pv_power')) or 0) > 0 and ongrid is not None
    if power is not None and not own_solar:
        return power
    return None if ongrid is None else -ongrid


def _celsius(temp: float | None) -> float | None:
    """The battery works up to 55 degrees, so more than 80 is a value in tenths."""
    return temp / 10 if temp is not None and temp > 80 else temp


def _old_firmware(device: str, version) -> bool:
    """Owners report that the Local API switches itself off on older firmware. 1476 stands for 147.6."""
    try:
        ver = int(version)
    except ValueError:
        return False
    while ver >= 1000:
        ver //= 10
    name = device.lower().replace(' ', '')
    second_board = name in ('venuse', 'venusc') or name.startswith('hmg')  # Venus C and E 2.0
    return ver < (158 if second_board else 150)


def _device(raw: bytes, addr, request_id: int) -> dict | None:
    """One ``Marstek.GetDevice`` reply as ``{naam, host, info}``, or None for garbage or another request."""
    try:
        reply = json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError):  # garbage or absurdly nested JSON: skip this reply only
        return None
    if not isinstance(reply, dict) or not isinstance(reply.get('result'), dict):
        return None
    result = reply['result']
    # a Venus E 2.0 was seen answering with an id of its own; then only a Marstek by name counts
    name = str(result.get('device')).lower()
    if reply.get('id') != request_id and not name.startswith(('venus', 'vns')):
        return None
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
        old = _old_firmware(str(result.get('device')), result['ver'])
        parts.append(f'firmware {result["ver"]}' + (' (update it in the Marstek app)' if old else ''))
    if isinstance(result.get('wifi_name'), str) and result['wifi_name']:
        parts.append(f'wifi {result["wifi_name"]}')
    device = result.get('device')
    return {
        'naam': device if isinstance(device, str) else 'Marstek',
        'host': host,
        'info': ', '.join(parts),
        'key': (host, reported),
    }
