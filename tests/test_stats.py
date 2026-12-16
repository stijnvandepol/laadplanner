"""Statistics from the score log: totals only over complete days, no NaN, no division by zero."""

import json
import math
import os
import tempfile
import unittest
from datetime import date, timedelta

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import stats  # noqa: E402
import storage  # noqa: E402

TODAY = '2026-12-14'


def day(back: int) -> str:
    return (date.fromisoformat(TODAY) - timedelta(days=back)).isoformat()


def record(**over) -> dict:
    base = {
        'n': 96,
        'pv': 10,
        'afn': 12,
        'ter': 4,
        'acc': 1,
        'k': 1.5,
        'kZ': 2.5,
        'vV': 18,
        'vPv': 11,
        'lad': 5,
        'ont': 4,
    }  # measured consumption = 12 - 4 - 1 + 10 = 17
    return {**base, **over}


def build(score: dict, capacity: float = 10, days: int = 30) -> dict:
    return stats.build(score=score, today=TODAY, capacities_kwh=capacity, days=days)


def no_nan(value) -> bool:
    return not any(isinstance(v, float) and not math.isfinite(v) for v in _walk(value))


def _walk(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)
    else:
        yield value


class Definitions(unittest.TestCase):
    def test_one_day(self):
        d = build({day(1): record()})['dagen'][0]
        self.assertEqual(d['dag'], day(1))
        self.assertAlmostEqual(d['besparing'], 1.0)
        self.assertEqual((d['kosten'], d['zonder_accu']), (1.5, 2.5))
        self.assertEqual((d['zon_kwh'], d['afname_kwh'], d['teruglevering_kwh']), (10, 12, 4))
        self.assertAlmostEqual(d['eigen_verbruik_pct'], 60.0)
        self.assertAlmostEqual(d['cycli'], 0.45)  # (5 + 4) / 2 / 10
        self.assertEqual((d['kwartieren'], d['volledig']), (96, True))
        self.assertAlmostEqual(d['verbruik_fout_pct'], (18 - 17) / 17 * 100, places=1)
        self.assertAlmostEqual(d['zon_fout_pct'], 10.0)

    def test_a_day_without_measured_quarters_has_no_figures(self):
        for n in (0, None):
            d = build({day(1): record(n=n, afn=0, ter=0, k=0, kZ=0)})['dagen'][0]
            for key in ('afname_kwh', 'teruglevering_kwh', 'kosten', 'zonder_accu', 'besparing'):
                self.assertIsNone(d[key], key)
            self.assertFalse(d['volledig'])

    def test_equal_charge_and_discharge_still_counts_as_cycles(self):
        d = build({day(1): record(acc=0, lad=3, ont=3)})['dagen'][0]
        self.assertAlmostEqual(d['cycli'], 0.3)

    def test_negative_saving_is_kept(self):
        d = build({day(1): record(k=3, kZ=2)})['dagen'][0]
        self.assertAlmostEqual(d['besparing'], -1.0)

    def test_division_by_zero_gives_none(self):
        d = build({day(1): record(pv=0, vPv=0, afn=0, ter=0, acc=0)})['dagen'][0]
        self.assertIsNone(d['eigen_verbruik_pct'])
        self.assertIsNone(d['zon_fout_pct'])
        self.assertIsNone(d['verbruik_fout_pct'])
        self.assertTrue(no_nan(d))

    def test_zero_capacity_gives_no_cycles(self):
        self.assertIsNone(build({day(1): record()}, capacity=0)['dagen'][0]['cycli'])


class Completeness(unittest.TestCase):
    def test_days_with_92_and_100_quarters_are_complete(self):
        out = build({day(1): record(n=92), day(2): record(n=100), day(3): record(n=80), day(4): record(n=79)})
        self.assertEqual([d['volledig'] for d in out['dagen']], [False, True, True, True])  # sorted by day

    def test_totals_only_count_complete_days(self):
        score = {day(1): record(), day(2): record(n=40, k=0, kZ=50), day(0): record(k=0, kZ=9)}
        out = build(score)
        self.assertEqual([d['volledig'] for d in out['dagen']], [False, True, False])  # days 2, 1, 0
        week = out['totalen']['week']
        self.assertAlmostEqual(week['besparing'], 1.0)
        self.assertEqual(week['kwartieren'], 96)

    def test_today_is_listed_but_flagged(self):
        d = build({TODAY: record()})['dagen'][0]
        self.assertFalse(d['volledig'])
        self.assertIsNone(build({TODAY: record()})['totalen']['week']['besparing'])

    def test_week_and_month_windows(self):
        score = {day(i): record() for i in range(1, 41)}
        out = build(score, days=40)
        self.assertEqual(out['totalen']['week']['kwartieren'], 7 * 96 - 96)  # today has no row: days 1..6
        self.assertEqual(out['totalen']['maand']['kwartieren'], 29 * 96)
        self.assertAlmostEqual(out['totalen']['maand']['besparing'], 29.0)
        self.assertEqual(len(build(score, days=10)['dagen']), 9)  # today has no row

    def test_windows_are_explicit(self):
        out = build({day(1): record(), day(2): record(n=40), day(10): record()})
        self.assertEqual((out['totalen']['week']['dagen'], out['totalen']['week']['venster_dagen']), (1, 7))
        self.assertEqual((out['totalen']['maand']['dagen'], out['totalen']['maand']['venster_dagen']), (2, 30))
        self.assertEqual(out['totalen']['week']['tot'], TODAY)

    def test_totals(self):
        out = build({day(1): record(), day(2): record(pv=20, ter=4, lad=10, ont=10)})
        week = out['totalen']['week']
        self.assertAlmostEqual(week['eigen_verbruik_pct'], 100 * (30 - 8) / 30, places=1)
        self.assertAlmostEqual(week['cycli'], 0.45 + 1.0)


class MissingData(unittest.TestCase):
    def test_empty_score(self):
        out = build({})
        self.assertEqual(out['dagen'], [])
        self.assertEqual(
            out['totalen']['week'],
            {
                'dagen': 0,
                'venster_dagen': 7,
                'tot': TODAY,
                'besparing': None,
                'cycli': None,
                'eigen_verbruik_pct': None,
                'kwartieren': 0,
            },
        )
        self.assertEqual((out['totalen']['maand']['venster_dagen'], out['totalen']['maand']['tot']), (30, TODAY))
        self.assertIsNone(out['zon_gemiddelde_fout_pct'])

    def test_day_without_gross_fields_has_no_cycles_and_breaks_nothing(self):
        old = record()
        del old['lad'], old['ont']
        out = build({day(1): old, day(2): record()})
        self.assertIsNone(out['dagen'][1]['cycli'])
        self.assertAlmostEqual(out['totalen']['week']['cycli'], 0.45)
        self.assertAlmostEqual(out['totalen']['week']['besparing'], 2.0)

    def test_nothing_measured_gives_no_saving(self):
        d = build({day(1): record(n=0)})['dagen'][0]
        self.assertIsNone(d['besparing'])
        self.assertIsNone(d['verbruik_fout_pct'])

    def test_garbage_is_ignored(self):
        out = build({'nonsense': record(), day(1): 'x', day(2): {'n': 90}, day(3): record(pv=float('nan'))})
        self.assertTrue(no_nan(out))
        json.dumps(out, allow_nan=False)

    def test_bad_today(self):
        self.assertEqual(stats.build(score={day(1): record()}, today='?', capacities_kwh=10)['dagen'], [])

    def test_mean_solar_error_is_absolute_over_complete_days(self):
        score = {day(1): record(vPv=11), day(2): record(vPv=8), day(3): record(vPv=20, n=10)}
        self.assertAlmostEqual(build(score)['zon_gemiddelde_fout_pct'], 15.0)  # (10 + 20) / 2


class Endpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def test_api_cijfers_is_plain_json(self):
        out = api.api_cijfers()
        self.assertEqual(set(out), {'dagen', 'totalen', 'zon_gemiddelde_fout_pct'})
        json.dumps(out, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
