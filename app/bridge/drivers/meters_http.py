"""Three meters with a JSON page of their own on the local network, without a password:

* ``youless``: YouLess LS120 on the P1 port. ``/e`` has the net power (W, + = import) and the counters, ``/f`` the
  phases (firmware 1.5 and up; ``i1`` in A without a direction, ``l1`` in W with one).
* ``shelly_em``: Shelly Pro 3EM (``/rpc/EM.GetStatus``, three-phase profile) or the first Shelly 3EM (``/status``), with
  its clamps on the main supply.
* ``esphome_p1``: a SlimmeLezer(+), or another ESPHome P1 reader with the same names and its web server on.

Field names from the makers' documentation and from published integrations. NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import urllib.parse

from . import Driver, DriverError, field, number
from .lan import fetch_json, host_of, phases_of, total


class _HttpMeter(Driver):
    ROLE = 'meter'
    TESTED = False
    NAME = ''
    WHAT = ''

    def __init__(self, settings: dict):
        super().__init__(settings)
        self.base = f'http://{host_of(self.settings, self.NAME)}'

    @classmethod
    def describe(cls) -> list[dict]:
        return [field('host', f'Address of the {cls.WHAT} (host or host:port)', 'text', None, True)]


def _kwh(wh) -> float | None:
    return None if number(wh) is None else wh / 1000


class YouLess(_HttpMeter):
    NAME, WHAT = 'youless', 'YouLess LS120'

    def read(self) -> dict:
        data = fetch_json(f'{self.base}/e')
        data = data[0] if isinstance(data, list) and data else data
        net_w = number(data.get('pwr')) if isinstance(data, dict) else None
        if net_w is None:
            raise DriverError('YouLess gave no power: is it an LS120 on the P1 port?')
        phase = fetch_json(f'{self.base}/f', missing_ok=True)
        phase = phase if isinstance(phase, dict) else {}
        amps, watts = ([phase.get(f'{k}{n}') for n in (1, 2, 3)] for k in 'il')
        return {
            'net_w': net_w,
            'phases_a': phases_of(net_w, amps, watts),
            'import_kwh': total(data.get('p1'), data.get('p2')),
            'export_kwh': total(data.get('n1'), data.get('n2')),
        }


class ShellyEm(_HttpMeter):
    NAME, WHAT = 'shelly_em', 'Shelly Pro 3EM or 3EM'

    def read(self) -> dict:
        em = fetch_json(f'{self.base}/rpc/EM.GetStatus?id=0', missing_ok=True)
        if isinstance(em, dict) and 'total_act_power' in em:
            net_w = number(em['total_act_power'])
            amps = [em.get(f'{p}_current') for p in 'abc']
            watts = [em.get(f'{p}_act_power') for p in 'abc']
            try:
                sums = fetch_json(f'{self.base}/rpc/EMData.GetStatus?id=0', missing_ok=True)
            except DriverError:
                sums = None  # the counters are extra; the power decides
            sums = sums if isinstance(sums, dict) else {}
            used, returned = sums.get('total_act'), sums.get('total_act_ret')
        else:
            old = fetch_json(f'{self.base}/status', missing_ok=True)
            meters = old.get('emeters') if isinstance(old, dict) else None
            if not isinstance(meters, list) or len(meters) != 3 or not all(isinstance(m, dict) for m in meters):
                raise DriverError('no three-phase Shelly meter here (a Pro 3EM must be on the three-phase profile)')
            good = [m if m.get('is_valid') is not False else {} for m in meters]
            amps, watts = [m.get('current') for m in good], [m.get('power') for m in good]
            net_w = total(*watts) if all(number(w) is not None for w in watts) else None
            used, returned = (total(*(m.get(k) for m in good)) for k in ('total', 'total_returned'))
        if net_w is None:
            raise DriverError('Shelly gave no power')
        return {
            'net_w': net_w,
            'phases_a': phases_of(net_w, amps, watts),
            'import_kwh': _kwh(used),
            'export_kwh': _kwh(returned),
        }


class EsphomeP1(_HttpMeter):
    NAME, WHAT = 'esphome_p1', 'SlimmeLezer'

    def _sensor(self, name: str) -> tuple[float | None, str]:
        """The value and the unit of one sensor; older ESPHome has it at power_consumed, newer at Power%20Consumed."""
        old = name.lower().replace(' ', '_')
        for path in (old, urllib.parse.quote(name)):
            data = fetch_json(f'{self.base}/sensor/{path}', missing_ok=True)
            if isinstance(data, dict):
                return number(data.get('value')), str(data.get('state') or '').rpartition(' ')[2]
        return None, ''

    def _watt(self, name: str) -> float | None:
        value, unit = self._sensor(name)
        return None if value is None else value * (1 if unit == 'W' else 1000)

    def read(self) -> dict:
        used, back = self._watt('Power Consumed'), self._watt('Power Produced')
        if used is None or back is None:
            raise DriverError('no "Power Consumed" and "Power Produced" here: is the web server of the reader on?')
        net_w = round(used - back)
        amps = [self._sensor(f'Current Phase {n}')[0] for n in (1, 2, 3)]
        kwh = {k: total(*(self._sensor(f'Energy {k} Tariff {n}')[0] for n in (1, 2))) for k in ('Consumed', 'Produced')}
        return {
            'net_w': net_w,
            'phases_a': phases_of(net_w, amps, [None] * 3),
            'import_kwh': kwh['Consumed'],
            'export_kwh': kwh['Produced'],
        }
