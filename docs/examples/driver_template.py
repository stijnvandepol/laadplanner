"""Template for a custom bridge driver. Copy it to the bridge's drivers folder (see docs/drivers.md), rename the
file, and fill in the places marked TODO.

As delivered it talks to nothing: read() returns only unknown values, so the bridge shows "unknown" and a battery
stays held at 0 W. Try it with:  python -m bridge.check driver_template.py host=192.0.2.1   (run from app/)
"""

# OPENER, TIMEOUT_S and number are for your own read(): an HTTP call that does not follow redirects, its time limit,
# and a helper that turns a value into a finite number or None.
from bridge.drivers import OPENER, TIMEOUT_S, Driver, DriverError, field, number  # noqa: F401

# The name of the driver as the dashboard shows it. Optional: the file name (without .py) is used when absent, so a
# copy named my_meter.py is the driver my_meter. Set it only when you want another name (and give every copy its own).
# Lowercase letters, digits and _, starting with a letter, at most 40 characters. A built-in name cannot be used.
# NAME = 'my_device'


class MyDevice(Driver):
    # 'meter', 'solar' or 'battery'. This decides which values read() may return, see docs/drivers.md.
    ROLE = 'battery'

    # Batteries only. True = the device keeps its last power until told otherwise (no timeout of its own); the bridge
    # then sends it a 0 W hold when it stops. Leave True when unsure: a custom battery defaults to True anyway.
    HOLDS_LAST_POWER = True

    # Always ignored for a custom driver: it is never marked tested. Keep it False.
    TESTED = False

    @classmethod
    def describe(cls):
        """The settings the dashboard asks for. kind: 'text', 'number' or 'password'."""
        return [
            field('host', 'Address of the device', 'text', None, True),
            # field('token', 'Access token', 'password', None, False),
            # field('port', 'Port', 'number', 80, False),
        ]

    def __init__(self, settings):
        # Check the settings here and raise DriverError with a readable message. Do not open a connection here:
        # connect in read(), so a device that is off does not break the driver.
        super().__init__(settings)
        self.host = str(self.settings.get('host') or '').strip()
        if not self.host:
            raise DriverError('host is required')

    def read(self):
        """Read the device once and return a dict. Unknown values are None. Raise DriverError when the device
        cannot be reached. Battery: + = charging, - = discharging."""
        # TODO: ask the device (for example with OPENER.open(url, timeout=TIMEOUT_S)) and fill these in.
        return {
            'soc': None,  # state of charge in percent, 0 to 100
            'w': None,  # power in W, + = charging, - = discharging
            'temp': None,  # temperature in degrees Celsius
        }

    def set_power(self, watt):
        """+ = charge with this power, - = discharge, 0 = hold. Raise DriverError when it fails."""
        # TODO: send the command to the device. Until then the driver refuses, so nothing is ever commanded.
        raise DriverError('set_power is not implemented yet')


DRIVER = MyDevice  # the bridge looks for this name
