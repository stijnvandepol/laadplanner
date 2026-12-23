"""Score log and weekly review. The reference is the JavaScript that runs in Homey: the score log must match
what Laadplanner.js stored, and the review must match Laadplanner-Week.js on the same input."""

import itertools
import json
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import fixture_adapter as fa

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import conf  # noqa: E402
import ingest  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from planner import control, settings, sharing, sources, week  # noqa: E402
from planner.config import reference_household  # noqa: E402
from planner.core import make_plan  # noqa: E402
from planner.timeutil import QUARTER_MS, format_minute, get_tz, parse_iso  # noqa: E402
from test_control import ServerCase, offline, step_request  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
INGEST = ROOT / 'tests' / 'fixtures' / 'js_ingest'
NOW = '2026-12-14T04:35:00Z'  # Monday 05:35 local time
TZ = get_tz()


def day(offset: int) -> str:
    return (datetime(2026, 12, 14, tzinfo=UTC) + timedelta(days=offset)).strftime('%Y-%m-%d')


def weather() -> dict:
    """Open-Meteo answer: 14 days back and 7 ahead, colder and warmer days mixed."""
    days = [day(i) for i in range(-14, 8)]
    return {
        'daily': {
            'time': days,
            'temperature_2m_mean': [round(6 + 5 * math.sin(i * 1.3), 1) for i in range(len(days))],
            'shortwave_radiation_sum': [round(2.5 + 1.5 * math.cos(i * 0.9), 2) for i in range(len(days))],
        }
    }


def score_log(days: int = 12) -> dict:
    """A score log in which consumption follows the cold, as in a house heated with an air conditioner."""
    w = weather()['daily']
    temp = dict(zip(w['time'], w['temperature_2m_mean'], strict=True))
    radiation = dict(zip(w['time'], w['shortwave_radiation_sum'], strict=True))
    log = {}
    for i in range(-days, 1):
        d = day(i)
        solar = round(radiation[d] * 1.7, 3)
        use = 14 + 1.9 * max(0, 16 - temp[d]) + (1.5 if i % 7 in (5, 6) else 0)
        from_grid = round(use - solar + 0.6, 3)
        log[d] = {
            'vanaf': '00:05', 'vV': round(use * 0.9, 1), 'vPv': round(solar * 1.05, 1), 'n': 96 if i != -3 else 40,
            'pv': solar, 'afn': from_grid, 'ter': 0.2, 'acc': 0.4, 'k': round(from_grid * 0.27, 4),
            'kZ': round(from_grid * 0.31, 4), 'act': {'AUTO': 60, 'LADEN': 12, 'VASTHOUDEN': 24},
            'vsp': {day(i + 1): [0.29, 30.0, 4.0, 1], day(i + 2): [0.3, 31.0, 4.0, 0]}, 'p': 0.28,
        }  # fmt: skip
    return log


PROFILE = {'werkdag': [1.3] * 24, 'weekend': [1.45] * 24}
MODEL = {'pvFactor': 6.2, 'eta': 0.93}
KNOWN_PRICES = {
    day(0): [
        {'marketPrice': 0.09, 'marketPriceTax': 0.0189, 'sourcingMarkupPrice': 0.01815, 'energyTaxPrice': 0.11085}
    ] * 96
}  # fmt: skip
PRICE_FORECAST = {
    't': 0,
    'p': [[parse_iso(day(1) + 'T00:00:00+01:00') + q * QUARTER_MS, 0.08 + 0.02 * math.sin(q / 9)] for q in range(288)],
}
PREVIOUS_WEEK = {'t': 1, 'dagen': [{'dag': day(-2), 'verbruik': 30, 'opwek': 5, 'kosten': 7}, {'dag': day(-3)}]}


def run_js(claude: str | None, the_score: dict, config: dict | None = None) -> dict:
    """The reference weekly review on the same input."""
    payload = {
        'nu': NOW,
        'weer': weather(),
        'claude': claude,
        'globals': {
            'lp_score': the_score,
            'lp_config': config or {},
            'lp_week': PREVIOUS_WEEK,
            'lp_profiel': PROFILE,
            'laadplan': MODEL,
            'lp_voorspel': PRICE_FORECAST,
            'lp_prijzen': KNOWN_PRICES,
        },
    }
    done = subprocess.run(
        ['node', str(ROOT / 'tests' / 'homey' / 'run_week.js')],
        input=json.dumps(payload), capture_output=True, text=True, check=True, env={**os.environ, 'TZ': 'UTC'},
    )  # fmt: skip
    return json.loads(done.stdout)['globals']


CALLS: list = []  # the mocked calls to Claude, newest last


def run_python(claude: str | None, the_score: dict, config: dict | None = None) -> tuple[dict, dict]:
    daily = weather()['daily']
    by_day = {
        d: {'temp': daily['temperature_2m_mean'][i], 'straling': daily['shortwave_radiation_sum'][i]}
        for i, d in enumerate(daily['time'])
    }
    answer = {
        'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': claude}],
        'stop_reason': 'end_turn',
    }
    with mock.patch.object(week.urllib.request, 'urlopen') as urlopen:
        urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(answer).encode()
        CALLS.append(urlopen)
        return week.review(
            parse_iso(NOW), reference_household().with_overrides(config), the_score, by_day, PROFILE, MODEL,
            KNOWN_PRICES, PRICE_FORECAST, PREVIOUS_WEEK, api_key='test' if claude is not None else '',
        )  # fmt: skip


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the reference script')
class SameAsTheHomeyScript(unittest.TestCase):
    def compare(self, claude: str | None, config: dict | None = None, the_score: dict | None = None):
        the_score = score_log() if the_score is None else the_score
        js = run_js(claude, the_score, config)
        record, new_settings = run_python(claude, the_score, config)
        theirs = js['lp_week']
        for key in ('terugblik', 'dagen', 'dagFactor', 'wijzigingen', 'terugblikTekst', 'waarom', 'gemaakt'):
            self.assertEqual(record[key], theirs[key], key)
        for key in ('basis', 'perGraad', 'punten') if theirs['verbruikModel'] else ():
            self.assertAlmostEqual(record['verbruikModel'][key], theirs['verbruikModel'][key], places=9, msg=key)
        for name in week.LIMITS:
            self.assertEqual(new_settings[name], js['lp_config'][name], name)
        self.assertEqual(new_settings['dagFactor'], js['lp_config']['dagFactor'])
        self.assertEqual(week.log_entry(record, new_settings)['config'], js['lp_week_log'][-1]['config'])
        return record, new_settings

    def test_own_calculation(self):
        record, _ = self.compare(None)
        self.assertEqual((record['bron'], record['wijzigingen']), ('eigen berekening', []))
        self.assertTrue(record['verbruikModel']['gebruikt'])
        self.assertEqual(len(record['dagen']), 7)
        self.assertEqual({d['prijsBron'] for d in record['dagen']}, {'bekend', 'voorspeld', 'gemiddelde vorige week'})

    def test_claude_answer_is_checked_the_same_way(self):
        """Step limit, bounds, unknown names, implausible days and long texts."""
        answer = {
            'terugblik': 'T' * 900,
            'waarom': 'W' * 700,
            'dagen': [
                {'dag': day(0), 'verbruik': 33.333, 'opwek': 4.44, 'kosten': 6.666},
                {'dag': day(1), 'verbruik': 999, 'opwek': -1, 'kosten': 'veel'},
                {'dag': day(2), 'verbruik': 20},
                {'dag': '1999-01-01', 'verbruik': 1},
                'onzin',
            ],
            'config': {
                'SLIJTAGE': 0.06, 'MIN_MARGE': 0.004, 'VERBRUIK_FACTOR': 5, 'PV_SCHAAL': '0.9', 'KOUD_STOP': None,
                'LAAG_W': 'x', 'EEN_ACCU_ONDER_W': 100, 'TERUGLEVERKOSTEN': 0.2, 'ONBEKEND': 1,
            },
        }  # fmt: skip
        record, new_settings = self.compare('Hier is het: ' + json.dumps(answer) + ' Succes.')
        self.assertEqual(record['bron'], 'Claude (claude-sonnet-5-5)')
        self.assertEqual(new_settings['SLIJTAGE'], 0.035)  # one step of a quarter of the range
        self.assertNotIn('TERUGLEVERKOSTEN', new_settings)  # Claude may only adjust the original eight
        self.assertEqual(len(record['terugblikTekst']), 800)

    def test_starts_from_the_settings_in_force(self):
        self.compare(
            json.dumps({'config': {'SLIJTAGE': 0.0, 'VERBRUIK_FACTOR': 1.2}}), {'SLIJTAGE': 0.05, 'PV_SCHAAL': 0.8}
        )

    def test_few_days_uses_the_profile(self):
        log = {d: v for d, v in score_log().items() if d >= day(-3)}
        record, _ = self.compare(None, the_score=log)
        self.assertIsNone(record['verbruikModel'])


class OwnSolarScale(unittest.TestCase):
    """Without a key the review tunes PV_SCHAAL itself from measured against predicted solar."""

    def log(self, predicted_over_measured: float, days: int = 7) -> dict:
        log = score_log()
        for d in sorted(log)[-days - 1 : -1]:
            log[d] |= {'pv': 10.0, 'vPv': round(10.0 * predicted_over_measured, 1), 'n': 96}
        for d in sorted(log)[: -days - 1]:
            log[d] |= {'vPv': None}
        return log

    def test_a_forecast_that_is_too_low_raises_the_scale_within_the_step(self):
        record, new = run_python(None, self.log(0.25))  # predicted a quarter of what was measured
        self.assertEqual(new['PV_SCHAAL'], 1.675)  # one step of a quarter of the range (0.3 - 3), not x4
        self.assertEqual(record['wijzigingen'], ['PV_SCHAAL: 1 -> 1.675'])

    def test_it_builds_on_the_scale_in_force(self):
        _, new = run_python(None, self.log(2.0), {'PV_SCHAAL': 1.5})  # predicted twice the measurement
        self.assertEqual(new['PV_SCHAAL'], 0.825)  # 1.5 x 0.5 = 0.75, but one step is at most 0.675

    def test_a_forecast_within_ten_percent_is_left_alone(self):
        record, new = run_python(None, self.log(1.08))
        self.assertEqual((new['PV_SCHAAL'], record['wijzigingen']), (1, []))

    def test_too_few_days_changes_nothing(self):
        _, new = run_python(None, self.log(0.25, days=2))
        self.assertEqual(new['PV_SCHAAL'], 1)

    def test_what_claude_proposes_wins(self):
        _, new = run_python(json.dumps({'config': {'PV_SCHAAL': 1.1}}), self.log(0.25))
        self.assertEqual(new['PV_SCHAAL'], 1.1)


class Review(unittest.TestCase):
    def test_temperature_model_is_only_used_when_it_beats_the_profile(self):
        """Out of sample on the score log: consumption that does not follow the cold keeps the hour profile."""
        log = score_log()
        for d in log:  # exactly the hour profile: more in the weekend, whatever the temperature
            log[d] |= {
                'afn': sum(PROFILE['weekend' if week._is_weekend(d) else 'werkdag']),
                'pv': 0.0,
                'ter': 0.0,
                'acc': 0.0,
            }
        record, _ = run_python(None, log)
        model = record['verbruikModel']
        self.assertFalse(model['gebruikt'])
        self.assertLess(model['foutProfielPct'], model['foutModelPct'])
        workday = next(d for d in record['dagen'] if d['weekdag'] == 'di')
        self.assertEqual(workday['verbruik'], round(1.3 * 24, 1))

    def test_profile_days_keep_the_consumption_factor(self):
        """When the forecast is the hour profile itself, the day factor must not divide VERBRUIK_FACTOR away."""
        log = score_log()
        for d in log:
            log[d] |= {
                'afn': 1.2 * sum(PROFILE['weekend' if week._is_weekend(d) else 'werkdag']),
                'pv': 0.0,
                'ter': 0.0,
                'acc': 0.0,
            }
        record, new_settings = run_python(None, log, {'VERBRUIK_FACTOR': 1.2})
        self.assertFalse(record['verbruikModel']['gebruikt'])
        self.assertEqual((new_settings['VERBRUIK_FACTOR'], set(record['dagFactor'].values())), (1.2, {1.0}))
        advice = json.dumps({'dagen': [{'dag': day(1), 'verbruik': 46.8}]})  # a day Claude forecasts itself does scale
        record, _ = run_python(advice, log, {'VERBRUIK_FACTOR': 1.2})
        self.assertEqual(record['dagFactor'][day(1)], round(46.8 / (1.3 * 24 * 1.2), 2))

    def test_claude_failure_falls_back_to_the_own_calculation(self):
        own, _ = run_python(None, score_log())
        for failure in (OSError('geen netwerk'), ValueError('kapot')):
            with (
                mock.patch.object(week.urllib.request, 'urlopen', side_effect=failure),
                mock.patch.object(week.log, 'warning'),
            ):
                record, _ = week.review(
                    parse_iso(NOW),
                    reference_household(),
                    score_log(),
                    {},
                    PROFILE,
                    MODEL,
                    {},
                    None,
                    None,
                    api_key='geheim',
                )
            self.assertEqual(record['bron'], 'eigen berekening')
            self.assertNotIn('geheim', json.dumps(record))
        self.assertEqual(own['bron'], 'eigen berekening')

    def test_refusal_and_cut_off_answers_are_not_used(self):
        for reason in ('refusal', 'max_tokens'):
            body = json.dumps(
                {'stop_reason': reason, 'content': [{'type': 'text', 'text': '{"config":{"SLIJTAGE":0}}'}]}
            )
            with mock.patch.object(week.urllib.request, 'urlopen') as urlopen:
                urlopen.return_value.__enter__.return_value.read.return_value = body.encode()
                with self.assertRaises(RuntimeError):
                    week.ask_claude('k', 'm', 's', {})

    def test_request_to_claude(self):
        run_python('{}', score_log())
        request = CALLS[-1].call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, 'https://api.anthropic.com/v1/messages')
        self.assertEqual((request.get_header('X-api-key'), body['model']), ('test', 'claude-sonnet-5-5'))
        self.assertNotIn('thinking', body)  # the model decides; a disabled setting would be refused
        self.assertIn('2 thuisaccu(s), samen 10.2 kWh', body['system'])
        self.assertEqual(set(json.loads(body['messages'][0]['content'])['grenzen']), set(week.ADJUSTABLE))

    def test_due(self):
        at = lambda text: parse_iso(text)  # noqa: E731
        monday_run = at('2026-12-14T04:30:00Z')  # 05:30 local
        last = at('2026-12-07T04:31:00Z')
        self.assertFalse(week.due(at('2026-12-14T04:29:00Z'), last, None, TZ))
        self.assertTrue(week.due(monday_run, last, None, TZ))
        self.assertFalse(week.due(monday_run, last, monday_run - 3_600_000, TZ))  # tried an hour ago
        self.assertFalse(week.due(at('2026-12-14T09:00:00Z'), monday_run, None, TZ))  # done today
        self.assertFalse(week.due(at('2026-12-12T09:00:00Z'), last, None, TZ))  # Saturday
        self.assertTrue(week.due(at('2026-12-16T09:00:00Z'), last, None, TZ))  # missed Monday: catch up
        self.assertTrue(week.due(at('2026-12-12T09:00:00Z'), None, None, TZ))  # never ran
        self.assertTrue(week.due(at('2027-03-29T03:30:00Z'), at('2027-03-22T05:00:00Z'), None, TZ))  # summer time


class ScoreLog(ServerCase):
    """The container keeps the score log once the old Homey script no longer does."""

    def setUp(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k IN ('score', 'score_previous', 'homey_score_t', 'override')")

    def stored(self) -> dict:
        with storage.db() as con:
            return storage.kv_lees(con, 'score')[0]

    def step(self, fixture: dict, minutes: int = 0, **counters) -> None:
        request = step_request(fixture)
        now = fa.parse_iso(fixture['invoer']['nu']) + minutes * 60_000
        request |= {'t': format_minute(now) + ':00Z', 'kwartier': format_minute(now // QUARTER_MS * QUARTER_MS)}
        request['meting']['meter'] |= {k: v for k, v in counters.items() if k != 'geladen_kwh'}
        if 'geladen_kwh' in counters:
            request['meting']['accus'][0]['geladen_kwh'] += counters['geladen_kwh']
        with (
            offline(),
            mock.patch.object(control, '_now_ms', return_value=now),
            mock.patch.object(sources.log, 'warning'),
        ):
            ingest.api_stap(request)

    def test_first_plan_of_the_day_matches_the_homey_script(self):
        for path in sorted(INGEST.glob('*.json')):
            with self.subTest(path.stem):
                self.setUp()
                fixture = fa.load(path.stem)
                self.prepare(fixture)
                self.step(fixture)
                self.assertEqual(self.stored(), json.loads(path.read_text(encoding='utf-8'))['score'])

    def test_quarters_add_up_and_count_once(self):
        fixture = fa.load('nacht_goedkoop_laden')
        self.prepare(fixture)
        self.step(fixture)
        (today,) = self.stored()
        with storage.db() as con:
            first = storage.kv_lees(con, 'score_previous')[0]
        self.step(fixture, 15, afname_kwh=21401.3, teruglevering_kwh=18320.3, geladen_kwh=0.5)
        self.step(fixture, 16, afname_kwh=21409.9, teruglevering_kwh=18320.3)  # same quarter again: not counted
        d = self.stored()[today]
        self.assertEqual((d['n'], d['afn'], d['ter'], d['acc']), (1, 0.8, 0.1, 0.5))
        self.assertAlmostEqual(d['k'], round(0.8 * first['koop'] - 0.1 * first['verkoop'], 4))
        self.assertAlmostEqual(d['kZ'], round((0.8 - 0.1 - 0.5) * first['koop'], 4))  # without the batteries
        self.assertEqual(sum(d['act'].values()), 2)
        self.step(fixture, 30, afname_kwh=21490.0, teruglevering_kwh=18320.3)  # counter jump: left out
        self.assertEqual(self.stored()[today]['n'], 1)

    def test_status_replay_does_not_touch_the_score(self):
        fixture = fa.load('nacht_goedkoop_laden')
        self.prepare(fixture)
        self.step(fixture)
        before = self.stored()
        now = fa.parse_iso(fixture['invoer']['nu']) + 20 * 60_000
        request = step_request(fixture) | {
            't': format_minute(now) + ':00Z',
            'kwartier': format_minute(now // QUARTER_MS * QUARTER_MS),
        }
        with (
            offline(),
            mock.patch.object(control, '_now_ms', return_value=now),
            mock.patch.object(sources.log, 'warning'),
        ):
            ingest.api_stap(request, gemeten=False)
        self.assertEqual(self.stored(), before)

    def test_score_counts_what_was_commanded_and_rollback_keeps_the_days(self):
        fixture = fa.load('nacht_goedkoop_laden')  # the plan says VASTHOUDEN
        self.prepare(fixture)
        with storage.db() as con:
            storage.kv_zet(con, 'strategy', 'nul_op_de_meter')
        self.step(fixture)
        with storage.db() as con:
            storage.kv_zet(con, 'strategy', 'maximale_besparing')
        ((today, entry),) = self.stored().items()
        self.assertEqual(entry['act'], {'AUTO': 1})
        ingest.verwerk({'score': {'2026-12-01': {'n': 96}}})  # the old script is put back
        self.assertEqual(set(self.stored()), {'2026-12-01', today})

    def test_homey_keeps_its_own_score_while_it_delivers_one(self):
        fixture = fa.load('nacht_goedkoop_laden')
        self.prepare(fixture)
        homey_score = {'2026-12-01': {'n': 96}}
        ingest.verwerk({'score': homey_score})
        with storage.db() as con:  # the fixture time is not "now": make the delivery recent in fixture time
            storage.kv_zet(con, 'homey_score_t', fa.parse_iso(fixture['invoer']['nu']) - 60_000)
        self.step(fixture)
        self.assertEqual(self.stored(), homey_score)
        with storage.db() as con:  # Homey has been silent for an hour: the container continues the same log
            storage.kv_zet(con, 'homey_score_t', fa.parse_iso(fixture['invoer']['nu']) - 3_600_000)
        self.step(fixture)
        self.assertEqual(
            set(self.stored()), {'2026-12-01', *json.loads((INGEST / 'nacht_goedkoop_laden.json').read_text())['score']}
        )


class Sharing(unittest.TestCase):
    """What leaves the container is what the user ticked, and nothing else."""

    ANSWER = {
        'terugblik': 'x',
        'dagen': [{'dag': day(0), 'verbruik': 33.3, 'opwek': 4.4, 'kosten': 6.6}],
        'config': {'VERBRUIK_FACTOR': 1.1, 'PV_SCHAAL': 0.9, 'SLIJTAGE': 0.03, 'LAAG_W': 300},
    }

    def run_shared(self, share, the_score=None):
        """(what was sent or None, the week record, the new settings)"""
        figures = {
            'score': the_score or score_log(),
            'weather': {day(i): {'temp': 5.0, 'straling': 4.0} for i in range(-12, 8)},
            'profile': PROFILE,
            'model_info': MODEL,
            'known_prices': KNOWN_PRICES,
            'price_forecast': PRICE_FORECAST,
            'previous_week': PREVIOUS_WEEK,
        }
        args = (parse_iso(NOW), reference_household())
        with mock.patch.object(week, 'ask_claude', return_value=json.loads(json.dumps(self.ANSWER))) as ask:
            record, new = week.review(*args, **figures, api_key='k', share=share)
        sent = ask.call_args.args[2:] if ask.called else None
        shown = week.preview(share, *args, **figures)
        self.assertEqual(sent, shown and (shown['opdracht'], shown['gegevens']))  # the view never differs
        return sent, record, new

    @staticmethod
    def keys(data) -> set[str]:
        if isinstance(data, dict):
            return set(data) | {k for v in data.values() for k in Sharing.keys(v)}
        return {k for v in data for k in Sharing.keys(v)} if isinstance(data, list) else set()

    def test_every_figure_of_the_review_has_a_place(self):
        """With everything shared nothing gets lost: a new field must be added to sharing.py on purpose."""
        a = week._analyse(
            parse_iso(NOW), reference_household(), score_log(), {}, PROFILE, MODEL, {}, None, PREVIOUS_WEEK
        )
        (_, data), _, _ = self.run_shared(None)
        self.assertEqual(set(data['historie'][0]), set(a.history[0]))
        self.assertEqual(set(data['eigenVoorspelling'][0]), set(a.own[0]))
        self.assertEqual(set(data['terugblik']), set(a.look_back))
        self.assertTrue(a.look_back['vorigeWeekvoorspelling'])
        self.assertEqual(data['terugblik']['vorigeWeekvoorspelling'], a.look_back['vorigeWeekvoorspelling'])
        self.assertEqual(set(data['grenzen']), set(week.ADJUSTABLE))

    def test_a_field_nobody_listed_stays_inside(self):
        row = {'dag': day(0), 'adres': 'Dorpsstraat 1'}
        self.assertEqual(sharing._pick(row, sharing.DAY_FIELDS, frozenset(sharing.ITEMS)), {'dag': day(0)})

    def test_every_combination_sends_only_what_is_ticked(self):
        fields = {**sharing.DAY_FIELDS, **sharing.LOOK_BACK_FIELDS, **sharing.SETTING_ITEMS}
        fields |= {'verbruikModel': 'verbruik', 'rendementPerRichting': 'installatie', 'grenzen': 'instellingen'}
        for bits in itertools.product((True, False), repeat=len(sharing.ITEMS)):
            share = dict(zip(sharing.ITEMS, bits, strict=True))
            sent, record, new = self.run_shared(share)
            if not (share['verbruik'] or share['opwek']):
                self.assertIsNone(sent)
                self.assertEqual((record['bron'], record['gedeeld']), ('eigen berekening', []))
                continue
            system, data = sent
            present = self.keys(data)
            for field, item in fields.items():
                if item and not share[item]:
                    self.assertNotIn(field, present, share)
            self.assertEqual('verbruikModel' in present, share['verbruik'] and share['weer'], share)
            if not (share['verbruik'] and share['opwek'] and share['kosten'] and share['prijzen']):
                self.assertFalse(present & {'kosten', 'kostenVoorspeld', 'kostenZonderAccu', 'SLIJTAGE'}, share)
                self.assertFalse('besparing' in present, share)
                self.assertEqual(new['SLIJTAGE'], 0.02, share)
            self.assertEqual('10.2 kWh' in system, share['installatie'])
            self.assertEqual('deelt niet' in system, not all(bits))
            # and Claude decides nothing about what it could not see
            self.assertEqual(record['dagen'][0]['verbruik'] == 33.3, share['verbruik'])
            self.assertEqual(record['dagen'][0]['opwek'] == 4.4, share['opwek'])
            if not (share['verbruik'] and share['instellingen']):
                self.assertEqual(new['VERBRUIK_FACTOR'], 1)

    def test_what_is_off_cannot_be_worked_out(self):
        """Costs = (consumption - solar) x price and consumption = base + slope x cold: never all but one."""
        everything = dict.fromkeys(sharing.ITEMS, True)
        for off in ('verbruik', 'opwek', 'prijzen'):
            (_, data), _, _ = self.run_shared({**everything, off: False})
            self.assertFalse(self.keys(data) & {'kosten', 'kostenVoorspeld', 'kostenZonderAccu', 'besparing'}, off)
        (_, data), _, _ = self.run_shared({**everything, 'weer': False})
        self.assertFalse(self.keys(data) & {'temp', 'straling', 'basis', 'perGraad'})

    def test_own_solar_scale_still_works_when_solar_is_not_shared(self):
        log = score_log()
        for d in log:
            log[d] |= {'pv': 10.0, 'vPv': 5.0, 'n': 96}
        _, record, new = self.run_shared({'opwek': False}, log)
        self.assertEqual(record['eigenBijgesteld'], ['PV_SCHAAL'])
        self.assertGreater(new['PV_SCHAAL'], 1)  # not Claude's 0.9


class SharingChoice(ServerCase):
    """The choice in the dashboard: stored per item, and followed by the review."""

    def forget(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'ai_delen'")

    def setUp(self):
        self.forget()
        self.addCleanup(self.forget)
        with storage.db() as con:
            storage.kv_zet(con, 'score', score_log())
            storage.kv_zet(con, 'profiel', PROFILE)

    def test_everything_until_changed_and_one_item_at_a_time(self):
        self.assertTrue(all(x['aan'] and x['mee'] for x in api.api_ai()['delen']))
        api.api_ai_zet({'delen': {'opwek': False}})
        view = {x['id']: x for x in api.api_ai_zet({'delen': {'weer': False}})['delen']}
        self.assertEqual({k for k, x in view.items() if not x['aan']}, {'opwek', 'weer'})
        self.assertEqual((view['kosten']['aan'], view['kosten']['mee']), (True, False))  # would give solar away

    @unittest.skipUnless(shutil.which('node'), 'node is needed to run the dashboard script')
    def test_the_card_in_a_fake_browser(self):
        script = str(ROOT / 'tests' / 'static' / 'test_ai.js')
        done = subprocess.run(['node', script], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_nonsense_is_refused_and_changes_nothing(self):
        for body in ({}, {'delen': {}}, {'delen': []}, {'delen': {'adres': True}}, {'delen': {'weer': 'nee'}}):
            with self.assertRaises(control.BadRequest):
                api.api_ai_zet(body)
        self.assertTrue(all(x['aan'] for x in api.api_ai()['delen']))

    def test_an_item_unticked_while_the_weather_is_fetched_is_not_sent(self):
        def slow_weather(_cfg):
            api.api_ai_zet({'delen': {'opwek': False}})
            return {}

        with (
            mock.patch.object(sources, 'daily_weather', side_effect=slow_weather),
            mock.patch.object(conf, 'CLAUDE_API_KEY', 'geheim'),
            mock.patch.object(week, 'ask_claude', return_value={}) as ask,
            mock.patch.object(server.log, 'info'),
        ):
            ingest.weekcontrole(handmatig=True)
        self.assertNotIn('opwek', Sharing.keys(ask.call_args.args[3]))

    def test_the_view_and_the_review_follow_the_choice(self):
        api.api_ai_zet({'delen': {'verbruik': False}})
        with (
            mock.patch.object(sources, 'daily_weather', return_value={}),
            mock.patch.object(conf, 'CLAUDE_API_KEY', 'geheim'),
            mock.patch.object(week, 'ask_claude', return_value={}) as ask,
            mock.patch.object(server.log, 'info'),
        ):
            shown = api.api_ai_voorbeeld()['voorbeeld']
            ask.assert_not_called()  # looking sends nothing
            ingest.weekcontrole(handmatig=True)
            self.assertNotIn('verbruik', Sharing.keys(ask.call_args.args[3]))
            self.assertNotIn('verbruik', Sharing.keys(shown['gegevens']))
            self.assertNotIn('geheim', json.dumps(shown))
            api.api_ai_zet({'delen': {'opwek': False}})
            self.assertIsNone(api.api_ai_voorbeeld()['voorbeeld'])
            ask.reset_mock()
            ingest.weekcontrole(handmatig=True)
            ask.assert_not_called()


class WeeklyRun(ServerCase):
    """The scheduled run in the server: who may run it, and what it stores."""

    NOW = parse_iso(NOW)

    def setUp(self):
        with storage.db() as con:
            con.execute(
                "DELETE FROM kv WHERE k IN ('week', 'week_log', 'week_poging', 'homey_score_t', 'config', 'config_log')"
            )
            storage.kv_zet(con, 'score', score_log())
            storage.kv_zet(con, 'profiel', PROFILE)
            storage.kv_zet(con, 'laatste_stap', datetime.now(UTC).isoformat())

    def run_review(self, **kwargs):
        with mock.patch.object(sources, 'daily_weather', return_value={}), mock.patch.object(server.log, 'info'):
            return ingest.weekcontrole(self.NOW, **kwargs)

    def test_runs_on_monday_and_stores_the_result(self):
        with storage.db() as con:
            storage.kv_zet(con, 'config', {'TERUGLEVERKOSTEN': 0.12, 'SLIJTAGE': 0.03})
        record = self.run_review()
        self.assertEqual(record['bron'], 'eigen berekening')
        self.assertIsNone(self.run_review())  # not again within 6 hours
        with storage.db() as con:
            config = storage.kv_lees(con, 'config')[0]
            self.assertEqual(len(storage.kv_lees(con, 'week_log')[0]), 1)
        self.assertEqual((config['TERUGLEVERKOSTEN'], config['SLIJTAGE']), (0.12, 0.03))  # other settings are kept
        self.assertEqual(set(config['dagFactor']), {d['dag'] for d in record['dagen']})
        self.assertEqual(api.api_week()['week']['samenvatting'], record['samenvatting'])
        self.assertEqual(api.api_week()['config_log'], [])  # nothing changed, so nothing is logged

    def test_not_while_homey_still_reviews_or_the_container_is_not_in_control(self):
        with storage.db() as con:
            storage.kv_zet(con, 'homey_score_t', self.NOW - 60_000)
        self.assertIsNone(self.run_review())
        with self.assertRaises(control.BadRequest):
            self.run_review(handmatig=True)
        with storage.db() as con:
            storage.kv_zet(con, 'homey_score_t', None)
            storage.kv_zet(con, 'laatste_stap', (datetime.now(UTC) - timedelta(hours=2)).isoformat())
        self.assertIsNone(self.run_review())
        self.assertIsNotNone(self.run_review(handmatig=True))  # by hand it runs anyway

    def test_the_own_solar_change_is_not_logged_as_claudes(self):
        log = score_log()
        for d in log:
            log[d] |= {'pv': 10.0, 'vPv': 5.0, 'n': 96}
        with storage.db() as con:
            storage.kv_zet(con, 'score', log)
        advice = {'config': {'SLIJTAGE': 0.03}, 'waarom': 'x'}
        with (
            mock.patch.object(week, 'ask_claude', return_value=advice),
            mock.patch.object(conf, 'CLAUDE_API_KEY', 'geheim'),
        ):
            self.run_review()
        with storage.db() as con:
            entries = storage.kv_lees(con, settings.LOG_KEY)[0]
            stored = storage.kv_lees(con, 'config')[0]
        self.assertEqual(
            [(e['wie'], set(e['wijzigingen'])) for e in entries],
            [('Claude', {'SLIJTAGE'}), ('weekcontrole', {'PV_SCHAAL'})],
        )
        self.assertEqual(stored['SLIJTAGE'], 0.03)
        self.assertGreater(stored['PV_SCHAAL'], 1)

    def test_a_setting_changed_by_hand_during_the_review_stays(self):
        def slow_claude(*_args, **_kwargs):  # meanwhile the user saves two settings
            with storage.db() as con:
                storage.kv_zet(con, 'config', {'SLIJTAGE': 0.05, 'TERUGLEVERKOSTEN': 0.12})
            return {'config': {'SLIJTAGE': 0.03, 'VERBRUIK_FACTOR': 1.1}, 'waarom': 'x'}

        with (
            mock.patch.object(week, 'ask_claude', side_effect=slow_claude),
            mock.patch.object(conf, 'CLAUDE_API_KEY', 'geheim'),
        ):
            record = self.run_review()
        with storage.db() as con:
            stored = storage.kv_lees(con, 'config')[0]
            entries = storage.kv_lees(con, settings.LOG_KEY)[0]
            weekly = storage.kv_lees(con, 'week_log')[0][-1]
        self.assertEqual((stored['SLIJTAGE'], stored['TERUGLEVERKOSTEN'], stored['VERBRUIK_FACTOR']), (0.05, 0.12, 1.1))
        self.assertEqual([set(e['wijzigingen']) for e in entries], [{'VERBRUIK_FACTOR'}])
        self.assertEqual([x.split(':')[0] for x in record['wijzigingen']], ['VERBRUIK_FACTOR'])
        self.assertNotIn('SLIJTAGE', record['samenvatting'])
        self.assertEqual(weekly['config']['SLIJTAGE'], 0.05)

    def test_changes_are_logged_with_who_and_why(self):
        advice = {'config': {'SLIJTAGE': 0.03}, 'waarom': 'Kleine prijsverschillen leverden niets op.'}
        with (
            mock.patch.object(week, 'ask_claude', return_value=advice),
            mock.patch.object(conf, 'CLAUDE_API_KEY', 'geheim'),
        ):
            self.run_review()
        with storage.db() as con:
            entry = storage.kv_lees(con, settings.LOG_KEY)[0][-1]
            everything = json.dumps([row[0] for row in con.execute('SELECT v FROM kv')])
        self.assertEqual((entry['wie'], entry['waarom']), ('Claude', advice['waarom']))
        self.assertEqual(entry['wijzigingen'], {'SLIJTAGE': {'oud': 0.02, 'nieuw': 0.03}})
        self.assertNotIn('geheim', everything + json.dumps(api.api_week()))  # the key is stored nowhere


class OwnSolarStrategy(unittest.TestCase):
    def test_never_charges_from_the_grid_and_keeps_the_fixtures_by_default(self):
        fixture = fa.load('winter_avondpiek_middag')
        plan_input = fa.plan_input(fixture)
        self.assertIn('LADEN', {row[1] for row in make_plan(plan_input).rows})
        from dataclasses import replace

        own = make_plan(replace(plan_input, config=replace(plan_input.config, grid_charging=False)))
        self.assertNotIn('LADEN', {row[1] for row in own.rows})
        self.assertIn('VASTHOUDEN', {row[1] for row in own.rows})  # it still chooses when to use what it has


if __name__ == '__main__':
    unittest.main()
