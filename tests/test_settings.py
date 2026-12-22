"""Settings: the household profile, planner settings by hand, export/import and the example profiles."""

import base64
import http.client
import json
import os
import tempfile
import unittest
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
from planner import control, settings, sources  # noqa: E402
from planner.config import PlannerConfig  # noqa: E402
from test_control import ServerCase, offline, step_request  # noqa: E402

PROFILES = Path(conf.PROFIELEN)


class Checks(unittest.TestCase):
    def test_valid_changes(self):
        profile = settings.checked_profile(
            PlannerConfig(),
            {
                'main_fuse_a': 35, 'allow_selling': True, 'timezone': 'Europe/Brussels',
                'net_metering_until': '2027-01-01T00:00:00', 'energy_levels': 3, 'latitude': 1,
                'batteries': [{'name': 'thuis', 'min_pct': 10, 'capacity_kwh': 8, 'max_w': 3000}],
            },
        )  # fmt: skip
        self.assertEqual((profile.main_fuse_a, profile.allow_selling, profile.timezone), (35, True, 'Europe/Brussels'))
        self.assertEqual(profile.net_metering_until, '2027-01-01T00:00:00+01:00')
        self.assertEqual((profile.batteries[0].name, profile.log_batteries), ('thuis', ('thuis',)))
        self.assertEqual((profile.energy_levels, profile.latitude), (80, 52.1))  # not editable: ignored

    def test_history_follows_the_batteries_of_the_profile(self):
        three = [{'name': n, 'min_pct': 12, 'capacity_kwh': 5, 'max_w': 2500} for n in ('accu-2', 'accu-1', 'accu-3')]
        self.assertEqual(
            settings.checked_profile(PlannerConfig(), {'batteries': three}).log_batteries,
            ('accu-2', 'accu-1', 'accu-3'),
        )
        self.assertEqual(
            settings.checked_profile(PlannerConfig(), {'batteries': three[1:2]}).log_batteries, ('accu-1',)
        )
        too_many = [{**three[0], 'name': f'accu-{i}'} for i in range(settings.MAX_BATTERIES + 1)]
        with self.assertRaises(settings.Invalid):
            settings.checked_profile(PlannerConfig(), {'batteries': too_many})

    def test_invalid_changes_are_refused(self):
        battery = {'name': 'accu-1', 'min_pct': 12, 'capacity_kwh': 5, 'max_w': 2500}
        for change in (
            {'main_fuse_a': 500}, {'main_fuse_a': '25'}, {'main_fuse_a': True}, {'vat': float('nan')},
            {'allow_selling': 'ja'}, {'timezone': 'Mars/Olympus'}, {'net_metering_until': 'binnenkort'},
            {'batteries': []}, {'batteries': [battery] * 3}, {'batteries': [battery, battery]},
            {'batteries': [battery | {'name': 'Accu 1'}]}, {'batteries': [battery | {'capacity_kwh': 0}]},
            {'batteries': [battery | {'controlled': False}]},
            {'batteries': [battery | {'min_pct': 60}], 'soc_max_pct': 55},
            {'batteries': 'twee'},
        ):  # fmt: skip
            with self.subTest(change), self.assertRaises(settings.Invalid):
                settings.checked_profile(PlannerConfig(), change)
        for values in ({'ONBEKEND': 1}, {'SLIJTAGE': 9}, {'SLIJTAGE': 'x'}, 'x'):
            with self.subTest(values), self.assertRaises(settings.Invalid):
                settings.checked_tunables(values)


class Api(ServerCase):
    LOGIN = {'Authorization': 'Basic ' + base64.b64encode(b'ik:geheim').decode(), 'X-Laadplanner': '1'}

    def setUp(self):
        self.reset()
        self.addCleanup(self.reset)  # a changed profile must not leak into the tests of other modules

    @staticmethod
    def reset():
        with storage.db() as con:
            keys = ('planner_config', 'config', 'config_log', 'setup_klaar', 'strategy', 'override')
            con.execute(f'DELETE FROM kv WHERE k IN ({",".join("?" * len(keys))})', keys)

    def call(self, method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        try:
            with mock.patch.object(conf, 'WACHTWOORD', 'geheim'), mock.patch.object(server.log, 'info'):
                data = json.dumps(body).encode() if body is not None else None
                con.request(method, path, data, self.LOGIN if headers is None else headers)
                answer = con.getresponse()
                text = answer.read()
                return answer.status, json.loads(text) if text.startswith(b'{') else {}
        finally:
            con.close()

    def post(self, body: dict) -> tuple[int, dict]:
        return self.call('POST', '/api/instellingen', body)

    def test_screen_shows_profile_and_planner_settings(self):
        status, d = self.call('GET', '/api/instellingen')
        self.assertEqual((status, d['kan_wijzigen'], d['bevestigd']), (200, True, False))
        self.assertEqual([b['name'] for b in d['profiel']['batteries']], ['accu-2', 'accu-1'])
        self.assertEqual(len(d['instellingen']), 12)
        self.assertEqual({v['id'] for v in d['voorbeelden']}, {'referentiehuis', 'eenvoudig-huis'})
        self.assertNotIn('latitude', json.dumps(d))

    def test_save_is_checked_logged_and_all_or_nothing(self):
        status, d = self.post(
            {'profiel': {'main_fuse_a': 35}, 'instellingen': {'TERUGLEVERKOSTEN': 0.12}, 'bevestigd': True}
        )
        self.assertEqual((status, d['profiel']['main_fuse_a'], d['bevestigd']), (200, 35, True))
        self.assertEqual(next(t['waarde'] for t in d['instellingen'] if t['naam'] == 'TERUGLEVERKOSTEN'), 0.12)
        self.assertEqual([e['wie'] for e in d['logboek']], ['handmatig', 'handmatig'])
        self.assertEqual(d['logboek'][0]['wijzigingen'], {'main_fuse_a': {'oud': 25, 'nieuw': 35}})
        self.assertEqual(d['logboek'][1]['wijzigingen'], {'TERUGLEVERKOSTEN': {'oud': 0, 'nieuw': 0.12}})
        status, answer = self.post({'profiel': {'main_fuse_a': 40}, 'instellingen': {'SLIJTAGE': 9}})
        self.assertEqual((status, 'SLIJTAGE' in answer['fout']), (400, True))
        status, answer = self.post({'profiel': {'main_fuse_a': 999}, 'instellingen': {'SLIJTAGE': 0.03}})
        self.assertEqual(status, 400)
        d = self.call('GET', '/api/instellingen')[1]
        self.assertEqual(d['profiel']['main_fuse_a'], 35)  # neither half of the refused saves was kept
        self.assertEqual(next(t['waarde'] for t in d['instellingen'] if t['naam'] == 'SLIJTAGE'), 0.02)
        self.assertEqual(self.post({})[0], 400)

    def test_hand_set_values_survive_the_old_script(self):
        """The old Homey script delivers only its own settings every quarter; the rest must stay."""
        self.post({'instellingen': {'TERUGLEVERKOSTEN': 0.12, 'SLIJTAGE': 0.03}})
        ingest.verwerk({'config': {}})
        ingest.verwerk({'config': {'SLIJTAGE': 0.025}})
        values = {t['naam']: t['waarde'] for t in self.call('GET', '/api/instellingen')[1]['instellingen']}
        self.assertEqual((values['TERUGLEVERKOSTEN'], values['SLIJTAGE']), (0.12, 0.025))  # Homey wins on its own

    def test_profile_that_matches_no_measured_battery(self):
        """Names that differ from the link's give a clear 'no plan', never a crash."""
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        battery = {'name': 'anders', 'min_pct': 12, 'capacity_kwh': 5, 'max_w': 2500}
        self.assertEqual(self.post({'profiel': {'batteries': [battery]}})[0], 200)
        now = fa.parse_iso(fixture['invoer']['nu'])
        with (
            offline(),
            mock.patch.object(control, '_now_ms', return_value=now),
            mock.patch.object(sources.log, 'warning'),
            self.assertRaises(control.NoPlan) as caught,
        ):
            ingest.api_stap(step_request(fixture))
        self.assertIn('anders', str(caught.exception))

    def test_needs_the_password_and_the_page(self):
        body = {'profiel': {'main_fuse_a': 35}}
        self.assertEqual(self.call('POST', '/api/instellingen', body, {'X-Laadplanner': '1'})[0], 401)
        self.assertEqual(
            self.call('POST', '/api/instellingen', body, {'Authorization': self.LOGIN['Authorization']})[0], 403
        )
        self.assertEqual(
            self.call('POST', '/api/instellingen', body, {'Authorization': 'Bearer test', 'X-Laadplanner': '1'})[0], 401
        )
        with mock.patch.object(conf, 'WACHTWOORD', ''):
            self.assertEqual(api.api_instellingen()['kan_wijzigen'], False)

    def test_export_and_import_round_trip(self):
        self.post({'profiel': {'roof_tilt': 15, 'allow_selling': True}, 'instellingen': {'VOORZICHTIG': 0.2}})
        self.call('POST', '/api/sturing', {'strategie': 'eigen_verbruik_zon'})
        status, exported = self.call('GET', '/api/instellingen/export')
        self.assertEqual(
            (status, exported['laadplanner_export'], exported['strategie']), (200, 1, 'eigen_verbruik_zon')
        )
        for secret in ('latitude', 'longitude', 'token', 'wachtwoord', 'dagFactor'):
            self.assertNotIn(secret, json.dumps(exported).lower())
        self.setUp()  # a fresh installation
        status, d = self.post({'importeer': exported})
        self.assertEqual(
            (status, d['profiel']['roof_tilt'], d['profiel']['allow_selling'], d['strategie']),
            (200, 15, True, 'eigen_verbruik_zon'),
        )
        self.assertEqual(next(t['waarde'] for t in d['instellingen'] if t['naam'] == 'VOORZICHTIG'), 0.2)
        self.assertEqual(self.call('GET', '/api/instellingen/export')[1], exported)
        for bad in (
            {'x': 1}, {'laadplanner_export': 99, 'profiel': {}}, {'laadplanner_export': 1}, 'tekst',
            exported | {'instellingen': {'SLIJTAGE': 5}}, exported | {'profiel': {'main_fuse_a': 0}},
        ):  # fmt: skip
            self.assertEqual(self.post({'importeer': bad})[0], 400, bad)
        self.assertEqual(self.call('GET', '/api/instellingen/export')[1], exported)  # refused imports changed nothing

    def test_supplier_preset_sets_source_and_markup(self):
        data = json.loads(Path(conf.LEVERANCIERS).read_text(encoding='utf-8'))
        self.assertTrue(data['leveranciers'] and data['gecontroleerd'])
        for x in data['leveranciers']:  # every preset has a source and is within what the profile accepts
            self.assertTrue(x['bron'].startswith('https://'), x['id'])
            settings.checked_profile(PlannerConfig(), {'price_markup': x['markup']})
        first = data['leveranciers'][0]
        status, d = self.post({'leverancier': first['id']})
        self.assertEqual(status, 200)
        self.assertEqual((d['profiel']['price_source'], d['profiel']['price_markup']), ('energyzero', first['markup']))
        self.assertEqual(d['leveranciers']['leveranciers'][0]['id'], first['id'])
        self.assertEqual(self.post({'leverancier': 'bestaat-niet'})[0], 400)

    def test_example_profiles_load_and_plan(self):
        """Both examples must be importable as shipped, and the planner must work with each."""
        self.assertEqual(self.post({'voorbeeld': '../../geheim'})[0], 400)
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        now = fa.parse_iso(fixture['invoer']['nu'])
        actions = {}
        for name in sorted(p.stem for p in PROFILES.glob('*.json')):
            with self.subTest(name):
                status, d = self.post({'voorbeeld': name})
                self.assertEqual(status, 200, d)
                example = json.loads((PROFILES / f'{name}.json').read_text(encoding='utf-8'))
                self.assertEqual((d['profiel'], d['strategie']), (example['profiel'], example['strategie']))
                with (
                    offline(),
                    mock.patch.object(control, '_now_ms', return_value=now),
                    mock.patch.object(sources.log, 'warning'),
                ):
                    answer = ingest.api_stap(step_request(fixture))
                actions[name] = {row[1] for row in answer['plan']}
                self.assertEqual(
                    {c['naam'] for c in answer['opdrachten']}, {b['name'] for b in example['profiel']['batteries']}
                )
        # the simple house never charges from the grid; the reference household does here
        self.assertEqual(
            {n: 'LADEN' in a for n, a in actions.items()}, {'eenvoudig-huis': False, 'referentiehuis': True}
        )
        self.assertEqual(
            self.post({'voorbeeld': 'referentiehuis'})[1]['profiel'],
            json.loads(json.dumps(settings.profile_view(PlannerConfig()))),
        )


class SolarStart(unittest.TestCase):
    def test_kwp_replaces_the_fixed_start_only_when_known(self):
        from planner.config import PlannerConfig, solar_start_factor

        self.assertEqual(solar_start_factor(PlannerConfig()), PlannerConfig().pv_factor_start)
        self.assertAlmostEqual(solar_start_factor(PlannerConfig(pv_kwp=5)), 4.0)

    def test_kwp_is_a_checked_profile_field(self):
        from planner.config import PlannerConfig

        self.assertEqual(settings.checked_profile(PlannerConfig(), {'pv_kwp': 6.5}).pv_kwp, 6.5)
        with self.assertRaises(settings.Invalid):
            settings.checked_profile(PlannerConfig(), {'pv_kwp': 400})


class BatteryPhase(unittest.TestCase):
    BATTERY = {'name': 'accu-1', 'min_pct': 12, 'capacity_kwh': 5.12, 'max_w': 2500}

    def phase(self, **extra):
        change = {'batteries': [{**self.BATTERY, **extra}]}
        return settings.checked_profile(settings.PlannerConfig(), change).batteries[0].phase

    def test_optional_and_whole_from_0_to_3(self):
        self.assertEqual(self.phase(), 0)  # a profile or export from before the phase existed
        self.assertEqual([self.phase(phase=p) for p in (0, 1, 2.0, 3)], [0, 1, 2, 3])
        for bad in (4, -1, 1.5, '1', None, True):
            with self.subTest(bad), self.assertRaises(settings.Invalid):
                self.phase(phase=bad)


if __name__ == '__main__':
    unittest.main()
