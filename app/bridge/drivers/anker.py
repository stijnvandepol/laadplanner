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

import struct

from . import Driver, DriverError, field, to_watt
from .lan import host_of, port_of
from .modbus import PORT, READ_HOLDING, READ_INPUT, Modbus, unit_of

MODE_REG, SETPOINT_REG = 10064, 10071
SELF_CONSUMPTION, THIRD_PARTY = 0, 3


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
        self.unit = unit_of(self.settings)
        self.modbus = Modbus(self.host, self.port, self.unit)
        self.own_auto = self.settings.get('eigen_regeling') == 'ja'

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('host', 'Address of the Solarbank', 'text', None, True),
            field('port', 'Modbus port', 'number', PORT, False),
            field('unit', 'Modbus unit', 'number', 1, False),
            field('eigen_regeling', "AUTO: use the battery's own zero on the meter", 'bool', None, False),
        ]

    def read(self) -> dict:
        power = signed32(self.modbus.read(READ_INPUT, 10008, 2))
        soc = self.modbus.read(READ_INPUT, 10014, 1)[0]
        try:
            a, b, c, d = self.modbus.read(READ_INPUT, 10262, 4)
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
        if self.modbus.read(READ_HOLDING, MODE_REG, 1)[0] != wanted:
            self.modbus.write(MODE_REG, wanted)

    def set_power(self, watt: int) -> None:
        watt = to_watt(watt)
        self._mode(THIRD_PARTY)
        self.modbus.write_many(SETPOINT_REG, list(struct.unpack('>HH', struct.pack('>i', -watt))))

    def set_auto(self) -> None:
        self._mode(SELF_CONSUMPTION)

    def release(self) -> None:
        self.set_auto()
