"""Modbus TCP, as far as the battery drivers need it: read registers, write one or a few. One connection per request.

Standard library only. 32-bit values: the callers say which word comes first.
"""

from __future__ import annotations

import socket
import struct

from . import TIMEOUT_S, DriverError

PORT = 502
READ_HOLDING, READ_INPUT, WRITE_ONE, WRITE_MANY = 3, 4, 6, 16


def _exact(sock: socket.socket, size: int) -> bytes:
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise DriverError('the battery closed the connection')
        data += chunk
    return data


class Modbus:
    def __init__(self, host: str, port: int, unit: int):
        self.host, self.port, self.unit = host, port, unit

    def request(self, pdu: bytes) -> bytes:
        """One request and its answer (without the unit byte)."""
        try:
            with socket.create_connection((self.host, self.port), timeout=TIMEOUT_S) as sock:
                sock.sendall(struct.pack('>HHHB', 1, 0, len(pdu) + 1, self.unit) + pdu)
                tid, proto, size, _unit = struct.unpack('>HHHB', _exact(sock, 7))
                if tid != 1 or proto != 0 or not 2 <= size <= 260:
                    raise DriverError('this does not answer like a Modbus device')
                answer = _exact(sock, size - 1)
        except OSError as exc:
            raise DriverError(f'battery not reachable: {exc}') from exc
        if answer[0] != pdu[0]:
            raise DriverError(f'the battery refused the request (Modbus error {answer[1:2].hex()})')
        return answer

    def read(self, function: int, address: int, count: int) -> list[int]:
        answer = self.request(struct.pack('>BHH', function, address, count))
        if len(answer) != 2 + 2 * count:
            raise DriverError('the battery gave a short answer')
        return list(struct.unpack(f'>{count}H', answer[2:]))

    def write(self, address: int, value: int) -> None:
        self.request(struct.pack('>BHH', WRITE_ONE, address, value))

    def write_many(self, address: int, words: list[int]) -> None:
        self.request(struct.pack(f'>BHHB{len(words)}H', WRITE_MANY, address, len(words), 2 * len(words), *words))


def unit_of(settings: dict, default: int = 1) -> int:
    try:
        unit = int(settings.get('unit') if settings.get('unit') not in (None, '') else default)
    except (TypeError, ValueError) as exc:
        raise DriverError('unit must be a number') from exc
    if not 0 <= unit <= 255:
        raise DriverError('unit out of range')
    return unit
