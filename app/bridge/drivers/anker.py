"""Anker SOLIX Solarbank Max AC, Max and XE over Modbus TCP (port 502).

Registers from Anker's own Home Assistant integration (github.com/anker-charging/ha-anker-solix-official, looked up
23 Dec 2026). Switch *Modbus TCP* on in the Anker app (*Three-party control*).

* Input registers: 10008 battery power (INT32, W, + = delivering), 10014 level (%), 10262 / 10264 charged / delivered
  (UINT32, 0.1 kWh).
* Holding registers: 10064 work mode (0 = self-consumption, 3 = third-party control), 10071 power setpoint (INT32,
  - = charging).
* 32-bit values have the high word first.

What it does when the bridge stops answering is not documented: it is taken to keep its last power. Meant for the
AC-coupled models; with solar panels on the battery itself the power includes what the panels give.

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import socket
import struct

from . import TIMEOUT_S, Driver, DriverError, field, number, to_watt
from .lan import host_of, port_of

PORT = 502
MODE_REG, SETPOINT_REG = 10064, 10071
SELF_CONSUMPTION, THIRD_PARTY = 0, 3


def _exact(sock: socket.socket, size: int) -> bytes:
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise DriverError('the battery closed the connection')
        data += chunk
    return data


def signed32(regs: list[int]) -> int:
    return struct.unpack('>i', struct.pack('>HH', *regs))[0]


class AnkerSolix(Driver):
    ROLE = 'battery'
    TESTED = False
    HOLDS_LAST_POWER = True

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.host = host_of(self.settings, 'anker_solix')
        self.port = port_of(self.settings, PORT)
        try:
            self.unit = int(number(self.settings.get('unit')) or self.settings.get('unit') or 1)
        except (TypeError, ValueError) as exc:
            raise DriverError('unit must be a number') from exc
        if not 0 <= self.unit <= 255:
            raise DriverError('unit out of range')
        self.own_auto = self.settings.get('eigen_regeling') == 'ja'

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the Solarbank', 'text', None, True),
            field('port', 'Modbus port', 'number', PORT, False),
            field('unit', 'Modbus unit', 'number', 1, False),
            field('eigen_regeling', "AUTO: use the battery's own zero on the meter", 'bool', None, False),
        ]

    def _modbus(self, pdu: bytes) -> bytes:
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

    def _registers(self, function: int, address: int, count: int) -> list[int]:
        answer = self._modbus(struct.pack('>BHH', function, address, count))
        if len(answer) != 2 + 2 * count:
            raise DriverError('the battery gave a short answer')
        return list(struct.unpack(f'>{count}H', answer[2:]))

    def read(self) -> dict:
        power = signed32(self._registers(4, 10008, 2))
        soc = self._registers(4, 10014, 1)[0]
        try:
            a, b, c, d = self._registers(4, 10262, 4)
            charged, delivered = ((a << 16) | b) / 10, ((c << 16) | d) / 10
        except DriverError:
            charged = delivered = None
        return {
            'soc': soc if 0 <= soc <= 100 else None,
            'w': -power,
            'temp': None,
            'silent_s': None,
            'noodstroom_w': None,
            'geladen_kwh': charged,
            'ontladen_kwh': delivered,
        }

    def _mode(self, wanted: int) -> None:
        if self._registers(3, MODE_REG, 1)[0] != wanted:
            self._modbus(struct.pack('>BHH', 6, MODE_REG, wanted))

    def set_power(self, watt: int) -> None:
        watt = to_watt(watt)
        self._mode(THIRD_PARTY)
        words = struct.pack('>i', -watt)
        self._modbus(struct.pack('>BHHB', 16, SETPOINT_REG, 2, 4) + words)

    def set_auto(self) -> None:
        self._mode(SELF_CONSUMPTION)

    def release(self) -> None:
        self.set_auto()
