"""Try one custom driver: ``python -m bridge.check FILE [key=value ...]`` (run from ``app/``).

Loads the file with the same rules and guard as the bridge, prints its name, role and settings fields, builds the
driver with the given settings (its ``validate`` first, as the bridge does) and reads it once, showing the values as
the bridge would see them. It never sets a power. Exit code 0 when the read worked, 1 otherwise. Setting values are
never printed: every value given on the command line is replaced by ``***`` in a driver's error text too (a password
stays out of the terminal output).
"""

from __future__ import annotations

import json
import math
import sys

from bridge import jobs, runner
from bridge.drivers import READ_KEYS, DriverError, custom

USAGE = 'usage: python -m bridge.check FILE [key=value ...]'


def _number(text: str):
    """An int, or a finite float; ValueError otherwise (no nan or inf)."""
    try:
        return int(text)
    except ValueError:
        value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        print(USAGE, file=sys.stderr)
        return 1
    path, pairs = args[0], args[1:]
    settings = {}
    for i, pair in enumerate(pairs, 1):
        key, sep, value = pair.partition('=')
        if not sep or not key:
            print(f'setting {i} is not of the form key=value', file=sys.stderr)
            return 1
        settings[key] = value
    try:
        name, cls = custom.load_file(path)
    except DriverError as e:
        print(f'not loaded: {e}', file=sys.stderr)
        return 1
    fields = cls.describe()
    print(f'driver {name}: role {cls.ROLE}, custom driver (not verified on hardware)')
    print('settings:' if fields else 'settings: none')
    for f in fields:
        extra = ', required' if f['required'] else ''
        print(f'  {f["key"]}: {f["label"]} [{f["kind"]}{extra}]')
    kinds = {f['key']: f['kind'] for f in fields}
    for key in settings:
        if key not in kinds:
            print(f'note: {key} is not a setting this driver describes', file=sys.stderr)
        elif kinds[key] == 'number':
            try:
                settings[key] = _number(settings[key])
            except ValueError:
                print(f'{key} must be a number', file=sys.stderr)
                return 1
    hidden = sorted({str(v).strip() for v in settings.values()} - {''}, key=len, reverse=True)
    try:
        if getattr(cls, 'VALIDATES', False):  # the driver's own checks first, as the bridge does
            cls.validate(dict(settings))
        driver = cls(settings)
    except DriverError as e:
        print(f'not built: {jobs._redact(str(e), hidden)}', file=sys.stderr)
        return 1
    reading, error = runner._read(driver, READ_KEYS[driver.ROLE])
    if error:
        print(f'read failed: {jobs._redact(error, hidden)}', file=sys.stderr)
        return 1
    print(f'reading ({driver.ROLE}, unknown = null):')
    print(json.dumps(reading, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
