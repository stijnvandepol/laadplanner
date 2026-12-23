"""Marstek CT002 / CT003 meter, read directly over its local UDP protocol (port 12345).

This is how a Marstek battery reads the meter. Marstek does not publish the protocol; this driver follows the
description the AstraMeter project made from captures and firmware (docs/ct002-ct003-protocol.md of
github.com/tomquist/AstraMeter, looked up 23 Dec 2026). A frame is ``SOH STX <length> |field|field|... ETX <checksum>``:
the length counts the whole packet, the checksum is the XOR of everything before it in hex.

* The meter only answers a request with its own type: ``HME-3`` (CT003), ``TPM2-0`` (newer CT002), ``HME-4`` (first
  CT002). They are tried in turn; the one that answered is remembered.
* It answers any battery id, without pairing. The request says phase 0, 0 W and "does not take part", so the figures
  other batteries get stay the same. It does take one of the meter's battery places (9 on a CT003) for up to a minute.
* The answer has the power per phase and in total (W, + = import) and, except on the first CT002, four energy counters
  in 0.1 Wh. There are no currents: they are worked out from the power (``lan.phases_of``).

NOT VERIFIED ON HARDWARE by this project (TESTED = False).
"""

from __future__ import annotations

import socket
import time
import uuid

from . import MAX_FOUND, Driver, DriverError, clean_found, field
from .lan import host_of, phases_of, port_of

PORT = 12345
TYPES = ('HME-3', 'TPM2-0', 'HME-4')
MODEL = {'HME-3': 'CT003', 'TPM2-0': 'CT002', 'HME-4': 'CT002'}
ANY_METER = '000000000000'
# who asks: this prefix marks a reader that is no battery (the AstraMeter imitation of a CT never answers it, so a
# reading always comes from a real meter), with a stable tail so the meter keeps using one place
READER = f'02a57e{uuid.getnode() & 0xFFFFFF:06x}'
TRY_S = 1.2  # wait for one answer; a current meter answers about twice a second, shared by all that ask
ROUNDS = 2
BROADCAST = '255.255.255.255'
DISCOVER_S = 5.0


def frame(fields: list[str]) -> bytes:
    body = ''.join('|' + f for f in fields).encode('ascii')
    size = len(body) + 5  # SOH, STX, ETX and two characters of checksum
    digits = next(n for n in range(1, 6) if len(str(size + n)) == n)
    packet = b'\x01\x02' + str(size + digits).encode() + body + b'\x03'
    return packet + f'{_xor(packet):02x}'.encode()


def _xor(data: bytes) -> int:
    out = 0
    for b in data:
        out ^= b
    return out


def parse(packet: bytes) -> list[str] | None:
    """The fields of an answer, or None when it is not a whole and correct one."""
    if len(packet) < 10 or packet[:2] != b'\x01\x02' or packet[-3:-2] != b'\x03':
        return None
    try:
        length, *fields = packet[2:-3].decode('ascii').split('|')
        if int(length) != len(packet) or int(packet[-2:].decode('ascii').strip(), 16) != _xor(packet[:-2]):
            return None
    except (ValueError, UnicodeDecodeError):
        return None
    return fields


def _request(kind: str) -> bytes:
    return frame(['VNSE3-0', READER, kind, ANY_METER, '0', '0', '0'])


def _answer(packet: bytes) -> list[str] | None:
    fields = parse(packet)
    # a real meter names its own id, never the wildcard
    if fields is None or len(fields) < 24 or fields[3].lower() != READER or fields[1].strip('0') == '':
        return None
    return fields


def reading(fields: list[str]) -> dict:
    try:
        *watts, net_w = (int(v) for v in fields[4:8])
        counters = [int(v) for v in fields[24:28]] if len(fields) >= 28 else []
    except ValueError as exc:
        raise DriverError('meter gave an answer that cannot be read') from exc
    used, returned = (sum(counters[:2]), sum(counters[2:])) if counters else (0, 0)
    if fields[0] == 'HME-3' and not used:  # counters at zero: it has not read the smart meter (yet)
        raise DriverError('the CT003 gives no meter figures: is it connected to the P1 port?')
    return {
        'net_w': net_w,
        'phases_a': phases_of(net_w, [None] * 3, watts),
        'import_kwh': used / 10_000 if used else None,
        'export_kwh': returned / 10_000 if used else None,
    }


class MarstekCt(Driver):
    ROLE = 'meter'
    TESTED = False

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.host = host_of(self.settings, 'marstek_ct')
        self.port = port_of(self.settings, PORT)
        self._type: str | None = None

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the CT002 or CT003', 'text', None, True),
            field('port', 'UDP port', 'number', PORT, False),
        ]

    @classmethod
    def discover(cls, settings: dict | None = None) -> list[dict]:
        """Asks the whole network once per type, a few times. Whether every meter hears a broadcast is not known; the
        address can always be typed."""
        found: dict[str, dict] = {}
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                begin, sent = time.monotonic(), 0
                while (now := time.monotonic()) < begin + DISCOVER_S and len(found) < MAX_FOUND:
                    if now >= begin + sent * 0.8:
                        sock.sendto(_request(TYPES[sent % len(TYPES)]), (BROADCAST, PORT))
                        sent += 1
                    sock.settimeout(0.2)
                    try:
                        packet, addr = sock.recvfrom(4096)
                    except TimeoutError:
                        continue
                    fields = _answer(packet)
                    if fields:
                        kind = fields[0]
                        found[addr[0]] = {'naam': f'Marstek {MODEL.get(kind, kind)}', 'host': addr[0], 'info': kind}
        except OSError:
            pass  # no network or no broadcast allowed: what was found so far
        return clean_found(list(found.values()))

    def read(self) -> dict:
        kinds = (self._type,) if self._type else TYPES
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                # connected: only answers from this address and port come in
                sock.connect((self.host, self.port))
                for kind in kinds * (ROUNDS + 1 if self._type else ROUNDS):
                    until = time.monotonic() + TRY_S
                    sock.send(_request(kind))
                    while (left := until - time.monotonic()) > 0:
                        sock.settimeout(left)
                        try:
                            fields = _answer(sock.recv(4096))
                        except TimeoutError:
                            break
                        if fields:
                            self._type = kind
                            return reading(fields)
        except OSError as exc:
            raise DriverError(f'meter not reachable: {exc}') from exc
        self._type = None  # replaced by another model, perhaps: try them all next time
        raise DriverError('CT002/CT003 did not answer (is the address right, and is it on this network?)')
