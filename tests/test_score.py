"""The gross battery energy in the score log: charge and discharge are kept apart, not netted."""

import unittest
from datetime import UTC, datetime
from types import SimpleNamespace

import fixture_adapter  # noqa: F401  (puts app/ on the path)
from planner import score
from planner.timeutil import get_tz

TZ = get_tz('Europe/Amsterdam')
T0 = int(datetime(2026, 12, 14, 10, 0, tzinfo=UTC).timestamp() * 1000)


def result() -> SimpleNamespace:
    row = ['2026-12-14T10:00', 'AUTO', 0, 0, 0, 0, 0, 0]
    return SimpleNamespace(rows=[row], forecast=[(0.1, 0.0, 0.2, 0.1)], solar_now_w=0, action='AUTO')


def measurement(afn: float, ter: float, charged: float, discharged: float) -> dict:
    return {
        'meter': {'afname_kwh': afn, 'teruglevering_kwh': ter},
        'accus': [{'geladen_kwh': charged, 'ontladen_kwh': discharged}],
    }


def run(steps: list[tuple[float, float, float, float]], log: dict | None = None) -> dict:
    previous = None
    for i, (afn, ter, charged, discharged) in enumerate(steps):
        now = T0 + i * 900_000
        log, previous = score.update(
            log, previous, now, f'q{i}', TZ, measurement(afn, ter, charged, discharged), result(), []
        )
    return log['2026-12-14']


class GrossBatteryEnergy(unittest.TestCase):
    def test_charge_then_discharge_is_not_netted(self):
        day = run([(100, 50, 10, 5), (100.5, 50, 11.5, 5), (100.5, 50, 11.5, 6.5)])
        self.assertAlmostEqual(day['lad'], 1.5)
        self.assertAlmostEqual(day['ont'], 1.5)
        self.assertAlmostEqual(day['acc'], 0)

    def test_fields_start_with_the_first_measured_quarter(self):
        self.assertNotIn('lad', run([(100, 50, 10, 5)]))  # the first plan of the day equals the reference script's
        day = run([(100, 50, 10, 5), (100, 50, 10, 5)])
        self.assertEqual((day['lad'], day['ont']), (0, 0))

    def test_a_day_from_before_the_fields_stays_without_them(self):
        old = {
            '2026-12-14': {
                'vanaf': '10:00',
                'vV': 1,
                'vPv': 1,
                'n': 5,
                'pv': 0,
                'afn': 0,
                'ter': 0,
                'acc': 0,
                'k': 0,
                'kZ': 0,
                'act': {},
                'vsp': {},
                'p': 0.2,
            }
        }
        day = run([(100, 50, 10, 5), (100, 50, 11, 5)], old)
        self.assertNotIn('lad', day)
        self.assertAlmostEqual(day['acc'], 1)

    def test_a_counter_jump_adds_nothing(self):
        day = run([(100, 50, 10, 5), (100, 50, 10, 5), (100, 50, 99, 5)])
        self.assertEqual((day['lad'], day['ont']), (0, 0))


if __name__ == '__main__':
    unittest.main()
