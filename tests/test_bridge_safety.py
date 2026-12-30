"""The safety rules of the bridge: shared cases (also run against the Homey script by tests/homey/run_cases.js)
and the report texts."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from bridge.safety import BatteryCfg, BatteryNow, decide

CASES = sorted((Path(__file__).parent / 'cases' / 'safety').glob('*.json'))
QUARTER = '2026-12-09T09:30'


def run_input(i: dict):
    batteries = [
        (
            BatteryCfg(b['name'], b['min_pct'], b['max_w'], b['method'], b.get('phase', 0)),
            BatteryNow(b['soc'], b['w'], b['temp'], b['silent_s']),
            b['previous'],
        )
        for b in i['batteries']
    ]
    return decide(
        now_minute=i['now_minute'],
        quarter=i['quarter'],
        net_w=i['net_w'],
        phases_a=i['phases_a'],
        batteries=batteries,
        answer=i['answer'],
        main_fuse_a=i.get('main_fuse_a', 25),
    )


def simple(*, net_w=800, soc=50, w=0, temp=4, silent_s=10, previous=None, min_pct=30, action='AUTO'):
    return run_input(
        {
            'now_minute': 31,
            'quarter': QUARTER,
            'net_w': net_w,
            'phases_a': [1, 1, 1],
            'batteries': [
                {
                    'name': 'accu-1',
                    'min_pct': min_pct,
                    'max_w': 2500,
                    'method': 'follow',
                    'soc': soc,
                    'w': w,
                    'temp': temp,
                    'silent_s': silent_s,
                    'previous': previous,
                }
            ],
            'answer': {'opdrachten': [{'naam': 'accu-1', 'actie': action, 'vermogen_w': 0}]},
        }
    )


def got_codes(case):
    return run_input(case['input']).codes


class SharedCases(unittest.TestCase):
    def test_cases_exist(self):
        self.assertGreaterEqual(len(CASES), 25)

    def test_cases_match(self):
        for path in CASES:
            case = json.loads(path.read_text())
            with self.subTest(case=path.stem):
                got = run_input(case['input']).commands
                self.assertEqual(
                    [{'name': c.name, 'action': c.action, 'kind': c.kind, 'power_w': c.power_w} for c in got],
                    case['expect']['commands'],
                    case['name'],
                )
                if 'reports' in case['expect']:
                    self.assertEqual(sorted(got_codes(case)), sorted(case['expect']['reports']), 'reports')


class Nonsense(unittest.TestCase):
    """Whatever the container says, the check gives a command and does not stop."""

    def test_an_absurd_power_is_capped_not_fatal(self):
        for watt in (10**400, -(10**400), float('inf'), 'veel', [], True):
            with self.subTest(watt=watt):
                i = {
                    'now_minute': 31,
                    'quarter': QUARTER,
                    'net_w': 800,
                    'phases_a': [1, 1, 1],
                    'batteries': [
                        {
                            'name': 'accu-1',
                            'min_pct': 30,
                            'max_w': 2500,
                            'method': 'follow',
                            'soc': 50,
                            'w': 0,
                            'temp': 4,
                            'silent_s': 10,
                            'previous': None,
                        }
                    ],
                    'answer': {'opdrachten': [{'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': watt}]},
                }
                (command,) = run_input(i).commands
                self.assertLessEqual(abs(command.power_w), 2500)


class Notes(unittest.TestCase):
    def test_follow_note_and_reserve_note(self):
        self.assertEqual(simple(net_w=1200).commands[0].note, ' volgt het huis 1080 W')
        self.assertEqual(simple(soc=30, action='ONTLADEN').commands[0].note, ' (reserve 30%)')


class Reports(unittest.TestCase):
    def test_report_reserve(self):
        d = simple(soc=30, action='ONTLADEN')
        self.assertEqual((d.commands[0].action, d.commands[0].power_w), ('VASTHOUDEN', 0))
        self.assertEqual(d.reports, [])

    def test_report_p1_missing(self):
        d = simple(net_w=None)
        self.assertEqual(d.commands[0].action, 'VASTHOUDEN')
        self.assertEqual(len(d.reports), 1)
        self.assertIn('meterwaarde', d.reports[0])

    def test_report_not_delivering(self):
        d = simple(net_w=800, previous='AUTO', soc=50, w=0)
        self.assertEqual(d.reports, ['accu-1 levert niet aan het huis terwijl dat wel de opdracht was'])
        self.assertEqual(simple(net_w=800, previous='AUTO', w=-600).reports, [])
        self.assertEqual(simple(net_w=300, previous='AUTO').reports, [])
        self.assertEqual(simple(net_w=800, previous='AUTO', soc=33).reports, [])

    def test_report_not_charging(self):
        d = simple(previous='LADEN', action='AUTO')
        self.assertEqual(d.reports, ['accu-1 laadt niet terwijl dat wel de opdracht was'])

    def test_report_silent(self):
        d = simple(silent_s=901)
        self.assertEqual(d.reports, ['accu-1 stuurt geen data meer, controleer wifi en de accu-app in Homey'])
        self.assertEqual(simple(silent_s=900).reports, [])

    def test_no_plan_uses_meter_for_reserve(self):
        d = simple(net_w=3000, soc=30)
        self.assertEqual(d.commands[0].action, 'VASTHOUDEN')


if __name__ == '__main__':
    unittest.main()
