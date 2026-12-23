"""Any P1 reader that passes on the raw telegram of the smart meter (DSMR 2.2 to 5, and the Belgian eMUCS).

``address`` is either ``host:port`` for a TCP stream (ser2net, a P1-to-network converter, port 82 of a Smartstuff
dongle) or an http(s) URL that gives the last telegram (``http://<dongle>/api/v2/sm/telegram``). The checksum of the
telegram is checked when it has one, and a telegram that is older than STALE_S is refused, so a dongle that lost its
cable does not feed old figures to the fuse check.

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import re
import socket
import time
from datetime import UTC, datetime, timedelta

from . import Driver, DriverError, field
from .lan import fetch, phases_of, total

TELEGRAM_S = 11.0  # an older meter sends one every 10 seconds
STALE_S = 120  # the meter's clock is set by the grid operator
MAX_BYTES = 200_000
VALUE = re.compile(r'^\d-\d:(\d+\.\d+\.\d+)(?:\.255)?\((\d+(?:\.\d+)?)\*(kWh|kW|Wh|W|A)\)', re.M)
TIME = re.compile(r'^0-0:1\.0\.0(?:\.255)?\((\d{12})([SW])\)', re.M)
TO_BASE = {'kW': 1000, 'W': 1, 'kWh': 1, 'Wh': 0.001, 'A': 1}


def crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def cut(data: bytes) -> bytes | None:
    """The last whole and correct telegram in ``data``: from '/' to '!' and its checksum line."""
    for match in reversed(list(re.finditer(rb'/[^/!]*!([0-9A-Fa-f]{4})?(?=\s|$)', data))):
        body = match.group(0)
        given = match.group(1)
        if given is None or int(given, 16) == crc16(body[:-4]):
            return body
    return None


def reading(telegram: bytes, now: datetime | None = None) -> dict:
    text = telegram.decode('ascii', 'replace').replace('\r', '')
    at = TIME.search(text)
    if at:
        try:
            # W and S: winter and summer time in the Netherlands and Belgium
            made = datetime.strptime(at[1], '%y%m%d%H%M%S') - timedelta(hours=2 if at[2] == 'S' else 1)
        except ValueError:
            made = None
        if made and (now or datetime.now(UTC)) - made.replace(tzinfo=UTC) > timedelta(seconds=STALE_S):
            raise DriverError('the telegram is old: is the P1 cable still in the meter?')
    v = {code: float(value) * TO_BASE[unit] for code, value, unit in VALUE.findall(text)}
    used, back = v.get('1.7.0'), v.get('2.7.0')
    if used is None and back is None:
        raise DriverError('no power in the telegram: is this a P1 telegram, and not an encrypted one?')
    net_w = round((used or 0) - (back or 0))

    def watt(n: int) -> float | None:
        a, b = v.get(f'{n}1.7.0'), v.get(f'{n}2.7.0')
        return None if a is None and b is None else (a or 0) - (b or 0)

    def kwh(n: int) -> float | None:
        # per tariff, or one counter for all
        return total(v.get(f'{n}.8.1'), v.get(f'{n}.8.2')) if f'{n}.8.1' in v else v.get(f'{n}.8.0')

    return {
        'net_w': net_w,
        'phases_a': phases_of(net_w, [v.get(f'{n}1.7.0') for n in (3, 5, 7)], [watt(n) for n in (2, 4, 6)]),
        'import_kwh': kwh(1),
        'export_kwh': kwh(2),
    }


class P1Telegram(Driver):
    ROLE = 'meter'
    TESTED = False

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.address = str(self.settings.get('address') or '').strip()
        self.target = None
        if re.match(r'https?://[^/\s]+', self.address) and not re.search(r'\s', self.address):
            return
        host, _, port = self.address.rpartition(':')
        if '://' in self.address or not re.fullmatch(r'[A-Za-z0-9._-]+', host) or not port.isascii():
            raise DriverError('p1_telegram needs host:port or an http(s) URL')
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise DriverError('port out of range')
        self.target = (host, int(port))

    @classmethod
    def describe(cls) -> list[dict]:
        return [field('address', 'host:port of the stream, or the URL of the telegram', 'text', None, True)]

    def _stream(self) -> bytes | None:
        until, data = time.monotonic() + TELEGRAM_S, b''
        try:
            with socket.create_connection(self.target, timeout=5) as sock:
                while (left := until - time.monotonic()) > 0 and len(data) < MAX_BYTES:
                    sock.settimeout(left)
                    try:
                        chunk = sock.recv(4096)
                    except TimeoutError:
                        break
                    if not chunk:
                        break
                    data += chunk
                    # the end of the line behind '!': the checksum is complete
                    if re.search(rb'![0-9A-Fa-f]*\r?\n', data) and (whole := cut(data)):
                        return whole
        except OSError as exc:
            raise DriverError(f'meter not reachable: {exc}') from exc
        return cut(data)

    def read(self) -> dict:
        telegram = self._stream() if self.target else cut(fetch(self.address) or b'')
        if telegram is None:
            raise DriverError('no whole P1 telegram received')
        return reading(telegram)
