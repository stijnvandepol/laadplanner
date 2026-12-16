"""The glance data: current state, batteries, today's saving, health verdict and data age."""

import json
import math
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import ingest  # noqa: E402
import overview  # noqa: E402
import storage  # noqa: E402

NOW = datetime(2026, 12, 14, 10, 7, tzinfo=UTC)  # inside the quarter 10:00
BATTERIES = [('accu-1', 5.0), ('accu-2', 10.0)]


def slots(*actions: str, start: str = '2026-12-14T09:45') -> dict:
    """A stored plan with one slot per quarter starting at `start`."""
    t0 = datetime.fromisoformat(start)
    rows = [
        [(t0 + timedelta(minutes=15 * i)).strftime('%Y-%m-%dT%H:%M'), a, 0, 50, 0.2, 100, 0, 0]
        for i, a in enumerate(actions)
    ]
    return {'gemaakt': '2026-12-14T09:50:00+00:00', 'slots': rows}


def build(**kwargs) -> dict:
    args = {
        'now': NOW,
        'plan': None,
        'status': None,
        'score_today': None,
        'batteries': BATTERIES,
        'checks': [],
        'last_receipt': None,
        'override': None,
        'strategy': 'maximale_besparing',
    }
    return overview.build(**(args | kwargs))


def has_nan(value) -> bool:
    if isinstance(value, float):
        return math.isnan(value)
    if isinstance(value, dict):
        return any(has_nan(v) for v in value.values())
    if isinstance(value, list):
        return any(has_nan(v) for v in value)
    return False


class Overview(unittest.TestCase):
    def test_empty_input_gives_empty_fields(self):
        out = build(batteries=[])
        self.assertEqual(
            out['toestand'], {'actie': None, 'reden': None, 'tot': None, 'handmatig': False, 'plan': False}
        )
        self.assertEqual(out['accus'], [])
        self.assertIsNone(out['totaal_soc'])
        self.assertEqual(out['vandaag'], {'besparing': None, 'kosten': None, 'zonder_accu': None, 'kwartieren': 0})
        self.assertEqual(out['gezondheid'], {'staat': 'wacht', 'aantal_open': 0, 'eerste': None})
        self.assertEqual(out['actueel'], {'minuten': None, 'oud': True})
        json.dumps(out, allow_nan=False)

    def test_empty_input_with_batteries_lists_them_without_values(self):
        out = build()
        self.assertEqual([a['naam'] for a in out['accus']], ['accu-1', 'accu-2'])
        self.assertTrue(all(a['soc'] is None and a['w'] is None and a['richting'] is None for a in out['accus']))
        self.assertIsNone(out['totaal_soc'])
        self.assertEqual((out['accus_gemeten'], out['accus_totaal']), (0, 2))

    def test_current_action_runs_until_the_next_change(self):
        out = build(
            plan=slots('VASTHOUDEN', 'LADEN', 'LADEN', 'LADEN', 'VASTHOUDEN', 'ONTLADEN'),
            status={'reden': 'goedkoop', 't': '2026-12-14T10:01:00+00:00'},
        )
        self.assertEqual(out['toestand']['actie'], 'LADEN')
        self.assertEqual(out['toestand']['tot'], '2026-12-14T10:45')
        self.assertEqual(out['toestand']['reden'], 'goedkoop')
        self.assertFalse(out['toestand']['handmatig'])

    def test_reason_only_when_the_status_is_from_the_current_quarter(self):
        plan = slots('LADEN', 'LADEN', 'LADEN')
        current = build(plan=plan, status={'reden': 'goedkoop', 't': '2026-12-14T10:03:00+00:00'})
        self.assertEqual(current['toestand']['reden'], 'goedkoop')
        for t in ('2026-12-14T09:58:00+00:00', None, 'x'):
            old = build(plan=plan, status={'reden': 'goedkoop', 't': t})
            self.assertIsNone(old['toestand']['reden'])

    def test_plan_flag_says_whether_the_current_quarter_has_a_row(self):
        self.assertTrue(build(plan=slots('LADEN', 'LADEN'))['toestand']['plan'])
        self.assertFalse(build(plan=slots('LADEN', start='2026-12-14T03:00'))['toestand']['plan'])
        self.assertFalse(build(strategy='nul_op_de_meter')['toestand']['plan'])

    def test_no_change_in_the_plan_gives_no_end(self):
        out = build(plan=slots('VASTHOUDEN', 'LADEN', 'LADEN'))
        self.assertEqual((out['toestand']['actie'], out['toestand']['tot']), ('LADEN', None))

    def test_an_old_plan_without_the_current_quarter_is_not_shown_as_current(self):
        out = build(plan=slots('LADEN', 'LADEN', start='2026-12-14T03:00'))
        self.assertIsNone(out['toestand']['actie'])

    def test_malformed_plan_does_not_raise(self):
        for plan in ({'slots': 'x'}, {'slots': [None, [], ['2026-12-14T10:00']]}, 'x', {}):
            self.assertIsNone(build(plan=plan)['toestand']['actie'])

    def test_override_wins_and_is_marked_manual(self):
        override = {'actie': 'VASTHOUDEN', 'tot': '2026-12-14T11:30:00Z', 'bron': 'dashboard'}
        out = build(plan=slots('VASTHOUDEN', 'LADEN', 'LADEN'), override=override)
        self.assertEqual(out['toestand']['actie'], 'VASTHOUDEN')
        self.assertTrue(out['toestand']['handmatig'])
        self.assertEqual(out['toestand']['tot'], '2026-12-14T11:30')

    def test_an_expired_override_is_ignored(self):
        override = {'actie': 'LADEN', 'tot': '2026-12-14T09:00:00Z', 'bron': 'dashboard'}
        out = build(plan=slots('VASTHOUDEN', 'VASTHOUDEN', 'ONTLADEN'), override=override)
        self.assertFalse(out['toestand']['handmatig'])
        self.assertEqual(out['toestand']['actie'], 'VASTHOUDEN')

    def test_zero_strategy_without_plan_is_auto(self):
        self.assertEqual(build(strategy='nul_op_de_meter')['toestand']['actie'], 'AUTO')

    def test_two_batteries_once_each_and_capacity_weighted_total(self):
        status = {
            'accus': [
                {'naam': 'accu-2', 'soc': 80, 'w': -500},
                {'naam': 'accu-1', 'soc': 20, 'w': 1200},
                {'naam': 'accu-1', 'soc': 25, 'w': 1300},
                {'naam': 'onbekend', 'soc': 99},
            ]
        }
        out = build(status=status)
        self.assertEqual([a['naam'] for a in out['accus']], ['accu-1', 'accu-2'])
        self.assertEqual([a['richting'] for a in out['accus']], ['laden', 'ontladen'])
        self.assertEqual(out['accus'][0]['soc'], 25)  # one entry per battery, the last one counts
        self.assertAlmostEqual(out['totaal_soc'], (25 * 5 + 80 * 10) / 15)

    def test_small_power_is_idle_and_missing_soc_is_left_out_of_the_total(self):
        out = build(status={'accus': [{'naam': 'accu-1', 'soc': 40, 'w': 10}, {'naam': 'accu-2', 'soc': None}]})
        self.assertEqual(out['accus'][0]['richting'], 'stil')
        self.assertEqual(out['totaal_soc'], 40)

    def test_saving_is_cost_without_batteries_minus_cost_and_may_be_negative(self):
        out = build(score_today={'k': 1.25, 'kZ': 2.0, 'n': 30})
        self.assertEqual(out['vandaag'], {'besparing': 0.75, 'kosten': 1.25, 'zonder_accu': 2.0, 'kwartieren': 30})
        out = build(score_today={'k': 2.5, 'kZ': 2.0, 'n': 10})
        self.assertEqual(out['vandaag']['besparing'], -0.5)

    def test_a_fresh_score_day_with_nothing_measured_has_no_saving(self):
        zeros = {'k': 0, 'kZ': 0, 'n': 0}
        expected = {'besparing': None, 'kosten': None, 'zonder_accu': None, 'kwartieren': 0}
        self.assertEqual(build(score_today=zeros)['vandaag'], expected)
        self.assertEqual(build(score_today={'k': 0, 'kZ': 0})['vandaag'], expected)
        measured = build(score_today={'k': 0.4, 'kZ': 0.1, 'n': 2})['vandaag']
        self.assertEqual((measured['besparing'], measured['kwartieren']), (-0.3, 2))

    def test_partial_total_is_counted(self):
        out = build(status={'accus': [{'naam': 'accu-1', 'soc': 40}]})
        self.assertEqual((out['accus_gemeten'], out['accus_totaal']), (1, 2))

    def test_saving_with_missing_or_bad_numbers_is_none(self):
        for score in ({}, {'k': 1}, {'k': None, 'kZ': 2}, {'k': float('nan'), 'kZ': 1}, {'k': 'x', 'kZ': 1}):
            out = build(score_today=score)
            self.assertIsNone(out['vandaag']['besparing'])
            self.assertFalse(has_nan(out))

    def test_data_age(self):
        fresh = (NOW - timedelta(minutes=29)).isoformat()
        self.assertEqual(build(last_receipt=fresh)['actueel'], {'minuten': 29.0, 'oud': False})
        old = (NOW - timedelta(minutes=31)).isoformat()
        self.assertEqual(build(last_receipt=old)['actueel'], {'minuten': 31.0, 'oud': True})
        self.assertEqual(build(last_receipt='rommel')['actueel'], {'minuten': None, 'oud': True})
        naive = (NOW - timedelta(minutes=5)).replace(tzinfo=None).isoformat()
        self.assertEqual(build(last_receipt=naive)['actueel']['minuten'], 5.0)

    def test_health_verdict(self):
        def staat(*states):
            return build(checks=[{'id': f'c{i}', 'staat': s} for i, s in enumerate(states)])['gezondheid']

        self.assertEqual(staat('ok', 'ok')['staat'], 'ok')
        self.assertEqual(staat('ok', 'wacht')['staat'], 'wacht')
        self.assertEqual(staat('wacht', 'waarschuwing', 'ok')['staat'], 'waarschuwing')
        self.assertEqual(staat('waarschuwing', 'fout', 'wacht')['staat'], 'fout')
        self.assertEqual(staat('ok', 'ok')['eerste'], None)
        worst = staat('ok', 'waarschuwing', 'fout', 'wacht', 'fout')
        self.assertEqual(worst, {'staat': 'fout', 'aantal_open': 4, 'eerste': {'id': 'c2', 'staat': 'fout'}})


class OverviewApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        with storage.db() as con:
            con.execute(
                "DELETE FROM kv WHERE k IN ('planner_config', 'status', 'model', 'fout', 'plan', 'score',"
                " 'laatste_ontvangst', 'override', 'strategy')"
            )

    def test_fresh_install_answers_with_empty_fields(self):
        out = api.api_overzicht()
        self.assertEqual(
            out['toestand'], {'actie': None, 'reden': None, 'tot': None, 'handmatig': False, 'plan': False}
        )
        self.assertEqual(
            sorted((a['naam'], a['soc'], a['w'], a['richting']) for a in out['accus']),
            [('accu-1', None, None, None), ('accu-2', None, None, None)],
        )
        self.assertEqual((out['totaal_soc'], out['accus_gemeten'], out['accus_totaal']), (None, 0, 2))
        self.assertEqual(out['vandaag'], {'besparing': None, 'kosten': None, 'zonder_accu': None, 'kwartieren': 0})
        # nothing ever received: the script check is an error, and it is the first open item
        self.assertEqual(out['gezondheid']['staat'], 'fout')
        self.assertEqual(out['gezondheid']['eerste'], {'id': 'script', 'staat': 'fout'})
        self.assertEqual(out['actueel'], {'minuten': None, 'oud': True})
        json.dumps(out, allow_nan=False)

    def test_aliased_batteries_show_once_under_the_profile_name(self):
        now = datetime.now(UTC)
        ingest.verwerk(
            {
                'status': {
                    't': now.isoformat(),
                    'pv_w': 0,
                    'accus': [{'naam': 'Venus2', 'soc': 60, 'w': 500}, {'naam': 'Venus1', 'soc': 40}],
                },
                'model': {'cap_kwh': 5.12},
            }
        )
        out = api.api_overzicht()
        self.assertEqual(sorted(a['naam'] for a in out['accus']), ['accu-1', 'accu-2'])
        self.assertEqual({a['naam']: a['soc'] for a in out['accus']}, {'accu-1': 40, 'accu-2': 60})
        self.assertFalse(out['actueel']['oud'])


if __name__ == '__main__':
    unittest.main()
