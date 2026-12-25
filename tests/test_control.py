"""Control end to end: a v1 `stap` request over a real socket must give the commands the Homey script gave,
and must leave the dashboard storage filled. Offline: prices and weather come from the seeded cache."""

import base64
import http.client
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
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
from planner import control, core, sources  # noqa: E402
from planner.timeutil import QUARTER_MS, format_minute  # noqa: E402


def step_request(fixture: dict) -> dict:
    """What the Homey link would send for this test case."""
    inv = fixture['invoer']
    devices, previous = inv['apparaten'], inv['globals'].get('laadplan_actie', {})
    meter = devices[fa.METER]
    now = fa.parse_iso(inv['nu'])
    return {
        'v': 1,
        't': inv['nu'],
        'kwartier': format_minute(now // QUARTER_MS * QUARTER_MS),
        'koppeling': 'test 1.0',
        'meting': {
            'meter': {
                'net_w': meter.get('measure_power'),
                'afname_kwh': meter.get('meter_power.consumed'),
                'teruglevering_kwh': meter.get('meter_power.returned'),
                'fasen_a': [meter.get(f'measure_current.{phase}') for phase in ('l1', 'l2', 'l3')],
            },
            'zon': [
                {'naam': 'zon-garage', 'w': devices[fa.SOLAR_GARAGE].get('measure_power')},
                {'naam': 'zon-huis', 'w': devices[fa.SOLAR_HOUSE].get(fa.SOLAR_HOUSE_CAPABILITY)},
            ],
            'accus': [
                {
                    'naam': name,
                    'soc': caps.get('measure_battery'),
                    'w': caps.get('measure_power_ongrid'),
                    'noodstroom_w': caps.get('measure_power_offgrid'),
                    'temp': caps.get('measure_temperature'),
                    'stil_s': caps.get('last_message_received'),
                    'geladen_kwh': caps.get('meter_power.imported'),
                    'ontladen_kwh': caps.get('meter_power.exported'),
                    'laatste_opdracht': previous.get(device_id),
                }
                for name, device_id in fa.DEVICE_IDS.items()
                for caps in [devices[device_id]]
            ],
        },
        'historie': None,
    }


def offline():
    return mock.patch.multiple(
        sources,
        _post_json=mock.Mock(side_effect=OSError('offline')),
        _get_json=mock.Mock(side_effect=OSError('offline')),
    )


class ServerCase(unittest.TestCase):
    """A running server on a free port, and a database prepared from a test case."""

    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def prepare(self, fixture: dict) -> None:
        """The database as it is after phase 1: history from Homey, cached sources, tuned settings."""
        store = fixture['invoer']['globals']
        with storage.db() as con:
            for table in ('kwartier', 'voorspelling', 'shadow'):
                con.execute(f'DELETE FROM {table}')
            con.execute(
                "DELETE FROM kv WHERE k LIKE 'source_%' OR k IN ('plan', 'status', 'config', 'strategy', 'steer')"
            )
        ingest.verwerk(
            {
                'historie': {'accu_log': store.get('accu_log') or [], 'lp_log': store.get('lp_log') or []},
                'config': store.get('lp_config'),
            }
        )
        api, now = fixture['invoer']['api'], fa.parse_iso(fixture['invoer']['nu'])
        forecast = fa.price_forecast(api)
        prices = {
            k[len('frank:') :]: v['data']['marketPrices']['electricityPrices']
            for k, v in api.items()
            if k.startswith('frank:')
        }
        with storage.db() as con:
            storage.kv_zet(con, 'source_prices', prices)
            storage.kv_zet(con, 'source_forecast', {'t': now if forecast else 0, 'p': forecast or []})
            storage.kv_zet(
                con, 'source_irradiance', {'t': now, 'd': {str(k): v for k, v in fa.irradiance(api).items()}}
            )

    def post(self, request: dict, now_ms: int) -> tuple[int, dict]:
        body = json.dumps(request).encode()
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        try:
            with (
                offline(),
                mock.patch.object(control, '_now_ms', return_value=now_ms),
                mock.patch.object(sources.log, 'warning'),
            ):
                con.request(
                    'POST', '/api/v1/stap', body, {'Authorization': 'Bearer test', 'Content-Type': 'application/json'}
                )
                answer = con.getresponse()
                return answer.status, json.loads(answer.read())
        finally:
            con.close()


class Step(ServerCase):
    def run_fixture(self, name: str) -> tuple[dict, int, dict]:
        fixture = fa.load(name)
        self.prepare(fixture)
        status, answer = self.post(step_request(fixture), fa.parse_iso(fixture['invoer']['nu']))
        return fixture, status, answer

    def test_same_commands_as_the_homey_script(self):
        for name in fa.names():
            with self.subTest(name):
                fixture, status, answer = self.run_fixture(name)
                self.assertEqual(status, 200, answer)
                commands = [
                    core.Command(o['naam'], o['actie'], o['vermogen_w'], o['reden']) for o in answer['opdrachten']
                ]
                self.assertEqual(fa.as_cards(commands), fa.js_cards(fixture))
                js_rows = fixture['uitvoer']['plan']['regels']
                self.assertEqual(
                    [r[1] for r in answer['plan'][: fa.FIRST_HOURS]], [r[1] for r in js_rows[: fa.FIRST_HOURS]]
                )

    @unittest.skipUnless(shutil.which('node'), 'node is needed to run the Homey link')
    def test_link_and_container_together_act_like_the_homey_script(self):
        """The takeover itself: the real Homey link measures, asks this server and executes. The flow cards
        must be the ones the old Laadplanner script ran."""
        url = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        script = Path(__file__).parent / 'homey' / 'run_fixture.js'
        for name in fa.names():
            with self.subTest(name):
                fixture = fa.load(name)
                self.prepare(fixture)
                now = fa.parse_iso(fixture['invoer']['nu'])
                with (
                    offline(),
                    mock.patch.object(control, '_now_ms', return_value=now),
                    mock.patch.object(sources.log, 'warning'),
                ):
                    out = subprocess.run(
                        ['node', str(script), url, str(fa.PLANNER_FIXTURES / f'{name}.json')],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=True,
                    )
                result = json.loads(out.stdout)
                self.assertIn('| container |', result['summary'])
                # the batteries are commanded in parallel, so the order of the cards says nothing
                by_device = lambda cards: sorted(cards, key=lambda card: card['id'])  # noqa: E731
                got, old = by_device(result['cards']), by_device(fa.js_cards(fixture))
                if name in self.SHARED_FUSE:
                    self.check_shared_fuse(fixture, got, old)
                else:
                    self.assertEqual(got, old)

    # Two batteries charge and the old script gave each of them all the room on the fuse. The link lets them share it
    # (they may be on one phase), so there the power is lower on purpose.
    SHARED_FUSE = {
        'config_bijgesteld',
        'geen_prijsvoorspelling',
        'winter_avondpiek_middag',
        'winter_vlak_ochtend',
        'zekering_krap',
    }

    def check_shared_fuse(self, fixture, got, old):
        self.assertEqual([c['id'] for c in got], [c['id'] for c in old])
        amps, before = self.phase_amps(fixture)
        charge = [-c['args']['power'] for c in got]
        self.assertLess(sum(charge), sum(-c['args']['power'] for c in old))
        self.assertTrue(all(w >= 0 for w in charge))
        after = amps + sum(max(0, new - own) for new, own in zip(charge, before, strict=True)) / 230
        self.assertLessEqual(after, 25 * 0.9)
        self.assertGreater(after, 25 * 0.9 - 300 / 230)  # and the room is used, down to the smallest charging power

    def phase_amps(self, fixture):
        devices = fixture['invoer']['apparaten']
        amps = max(abs(devices[fa.METER].get(f'measure_current.l{i}') or 0) for i in (1, 2, 3))
        own = [devices[d].get('measure_power_ongrid') or 0 for d in sorted(fa.DEVICE_IDS.values())]
        return amps, own

    def test_answer_follows_the_protocol(self):
        _, _, answer = self.run_fixture('winter_avondpiek_middag')
        self.assertEqual((answer['v'], answer['strategie'], answer['adviezen']), (1, 'maximale_besparing', []))
        for command in answer['opdrachten']:
            self.assertIn(command['actie'], control.ACTIONS)
            self.assertRegex(command['geldig_tot'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:00Z$')
        first = answer['plan'][0]
        self.assertEqual(first[7], {o['naam']: o['actie'] for o in answer['opdrachten']})
        self.assertEqual(len(answer['plan'][1]), 7)

    def test_battery_names_in_any_case_and_aliases_get_an_answer_in_the_links_own_names(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        request = step_request(fixture)
        sent = {b['naam']: b['naam'].upper() for b in request['meting']['accus']}
        for b in request['meting']['accus']:
            b['naam'] = sent[b['naam']]
        status, answer = self.post(request, fa.parse_iso(fixture['invoer']['nu']))
        self.assertEqual(status, 200, answer)
        self.assertTrue({o['naam'] for o in answer['opdrachten']} <= set(sent.values()))
        self.assertEqual(set(answer['plan'][0][7]), {o['naam'] for o in answer['opdrachten']})
        with storage.db() as con:  # stored under the profile's names
            stored = {r[0] for r in con.execute('SELECT DISTINCT name FROM battery_reading')}
        self.assertTrue(stored and not any(n.isupper() for n in stored), stored)

    def test_dashboard_storage_is_filled(self):
        fixture, _, answer = self.run_fixture('winter_avondpiek_middag')
        quarter = step_request(fixture)['kwartier']
        with storage.db() as con:
            row = con.execute('SELECT * FROM kwartier WHERE t = ?', (quarter,)).fetchone()
            plan, _ = storage.kv_lees(con, 'plan')
            status, _ = storage.kv_lees(con, 'status')
            readings = {r['name']: r for r in con.execute('SELECT * FROM battery_reading WHERE t = ?', (quarter,))}
        self.assertEqual(row['actie'], answer['plan'][0][1])
        self.assertEqual(sorted(readings), ['accu-1', 'accu-2'])
        self.assertIsNotNone(readings['accu-1']['soc'])
        self.assertIsNotNone(readings['accu-2']['kwh_in'])
        self.assertEqual(len(plan['slots']), len(answer['plan']))
        self.assertEqual(len(plan['slots'][0]), 8)
        self.assertEqual([a['naam'] for a in status['accus']], ['accu-1', 'accu-2'])
        self.assertEqual(api.api_nu()['plan']['slots'][0][0], quarter)

    def test_zero_on_the_meter_strategy(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        with storage.db() as con:
            storage.kv_zet(con, 'strategy', control.STRATEGY_ZERO)
        _, answer = self.post(step_request(fixture), fa.parse_iso(fixture['invoer']['nu']))
        self.assertEqual({o['actie'] for o in answer['opdrachten']}, {'AUTO'})
        self.assertEqual(answer['strategie'], 'nul_op_de_meter')

    def test_steer_flag_is_only_in_the_answer_when_the_dashboard_set_it(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        now = fa.parse_iso(fixture['invoer']['nu'])
        _, answer = self.post(step_request(fixture), now)
        self.assertNotIn('sturen', answer)  # an old link keeps its own LIVE
        with storage.db() as con:
            control.set_state(con, storage.kv_lees, storage.kv_zet, {'sturen': False}, 'dashboard')
        _, answer = self.post(step_request(fixture), now)
        self.assertIs(answer['sturen'], False)
        with storage.db() as con:
            control.set_state(con, storage.kv_lees, storage.kv_zet, {'sturen': None}, 'dashboard')
            with self.assertRaises(control.BadRequest):
                control.set_state(con, storage.kv_lees, storage.kv_zet, {'sturen': 'ja'}, 'dashboard')
        _, answer = self.post(step_request(fixture), now)
        self.assertNotIn('sturen', answer)

    def test_no_prices_gives_an_error_code(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'source_prices'")
        status, answer = self.post(step_request(fixture), fa.parse_iso(fixture['invoer']['nu']))
        self.assertEqual(status, 503)
        self.assertIn('geen plan', answer['fout'])

    def test_bad_requests(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        now = fa.parse_iso(fixture['invoer']['nu'])
        good = step_request(fixture)
        for change, text in (
            ({'v': 2}, 'versie'),
            ({'t': 'gisteren'}, 'geen tijd'),
            ({'kwartier': '2020-01-01T00:00'}, 'kwartier'),
            ({'meting': {}}, 'meting.accus'),
        ):
            with self.subTest(change):
                status, answer = self.post(good | change, now)
                self.assertEqual(status, 400)
                self.assertIn(text, answer['fout'])
        status, answer = self.post(good, now + 10 * 60_000)
        self.assertEqual((status, 'klok' in answer['fout']), (400, True))

    def test_wrong_token(self):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.request('POST', '/api/v1/stap', b'{}', {'Authorization': 'Bearer fout'})
            self.assertEqual(con.getresponse().status, 401)
        finally:
            con.close()


class ManualControl(ServerCase):
    """Override and strategy from the dashboard and from Homey, and the status call that delivers them."""

    NAME = 'nacht_goedkoop_laden'  # the plan itself says VASTHOUDEN here

    def setUp(self):
        self.fixture = fa.load(self.NAME)
        self.prepare(self.fixture)
        self.now = fa.parse_iso(self.fixture['invoer']['nu'])
        with storage.db() as con:
            con.execute(
                "DELETE FROM kv WHERE k IN ('override', 'control_pending', 'last_measurement', 'homey_override')"
            )

    def until(self, minutes: int) -> str:
        return format_minute(self.now + minutes * 60_000) + ':00Z'

    def call(self, path: str, body: dict, headers: dict | None = None, password: str = 'geheim') -> tuple[int, dict]:
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        try:
            with (
                offline(),
                mock.patch.object(control, '_now_ms', return_value=self.now),
                mock.patch.object(sources.log, 'warning'),
                mock.patch.object(conf, 'WACHTWOORD', password),
            ):
                con.request('POST', path, json.dumps(body).encode(), headers or {'Authorization': 'Bearer test'})
                answer = con.getresponse()
                text = answer.read()
                return answer.status, json.loads(text) if text.startswith(b'{') else {}
        finally:
            con.close()

    def dashboard(self, body: dict, **kwargs) -> tuple[int, dict]:
        login = 'Basic ' + base64.b64encode(b'ik:geheim').decode()
        return self.call('/api/sturing', body, {'Authorization': login, 'X-Laadplanner': '1'}, **kwargs)

    def step(self) -> dict:
        status, answer = self.call('/api/v1/stap', step_request(self.fixture))
        self.assertEqual(status, 200, answer)
        return answer

    def status(self, **extra) -> dict:
        status, answer = self.call(
            '/api/v1/status', {'v': 1, 't': self.fixture['invoer']['nu'], 'koppeling': 'test'} | extra
        )
        self.assertEqual(status, 200, answer)
        return answer

    def recorded_live(self):
        with storage.db() as con:
            return storage.kv_lees(con, 'status')[0]['live']

    def test_a_link_on_trial_is_not_recorded_as_live(self):
        self.assertEqual(self.call('/api/v1/stap', step_request(self.fixture) | {'proef': True})[0], 200)
        self.assertIs(self.recorded_live(), False)
        self.step()
        self.assertIs(self.recorded_live(), True)

    def test_steering_switched_off_is_not_recorded_as_live(self):
        self.assertEqual(self.dashboard({'sturen': False})[0], 200)
        self.step()
        self.assertIs(self.recorded_live(), False)

    def test_a_status_call_updates_live_or_trial_within_a_minute(self):
        self.step()
        self.status(proef=True)
        self.assertIs(self.recorded_live(), False)
        self.status()
        self.assertIs(self.recorded_live(), True)
        self.dashboard({'sturen': False})
        self.status(proef=True)  # the change makes new commands: the replay keeps the flag
        self.assertIs(self.recorded_live(), False)

    def test_override_from_the_dashboard_reaches_the_link_at_the_next_status(self):
        self.assertEqual({o['actie'] for o in self.step()['opdrachten']}, {'VASTHOUDEN'})
        self.assertEqual(self.status(), {'opdrachten': None})  # nothing changed
        status, state = self.dashboard({'override': {'actie': 'LADEN', 'tot': self.until(120)}})
        self.assertEqual((status, state['override']['actie'], state['override']['bron']), (200, 'LADEN', 'dashboard'))
        answer = self.status()
        self.assertEqual({o['actie'] for o in answer['opdrachten']}, {'LADEN'})
        self.assertIn('handmatig', answer['opdrachten'][0]['reden'])
        self.assertEqual(self.status(), {'opdrachten': None})  # delivered once
        self.assertEqual(self.step()['plan'][0][1], 'LADEN')  # and it stays in force at the next quarter

    def test_override_ends_by_itself_and_can_be_withdrawn(self):
        self.dashboard({'override': {'actie': 'LADEN', 'tot': self.until(30)}})
        self.assertEqual(self.step()['override']['actie'], 'LADEN')
        self.now += 31 * 60_000
        self.fixture['invoer']['nu'] = format_minute(self.now) + ':00Z'
        self.assertIsNone(self.step()['override'])
        self.now -= 31 * 60_000
        self.fixture['invoer']['nu'] = format_minute(self.now) + ':00Z'
        self.assertEqual(self.dashboard({'override': None})[1]['override'], None)
        self.assertEqual({o['actie'] for o in self.step()['opdrachten']}, {'VASTHOUDEN'})

    def test_safety_still_applies_to_an_override(self):
        fixture = fa.load('te_koud')
        self.fixture = fixture
        self.prepare(fixture)
        self.now = fa.parse_iso(fixture['invoer']['nu'])
        self.dashboard({'override': {'actie': 'LADEN', 'tot': self.until(60)}})
        commands = self.step()['opdrachten']
        self.assertTrue(any(c['actie'] == 'VASTHOUDEN' and 'te koud' in c['reden'] for c in commands), commands)

    def test_override_from_homey(self):
        self.step()
        answer = self.status(override={'actie': 'LADEN', 'tot': self.until(60), 'bron': 'homey'})
        self.assertEqual(({o['actie'] for o in answer['opdrachten']}, answer['override']['bron']), ({'LADEN'}, 'homey'))
        self.assertEqual(self.status(override={'actie': 'LADEN', 'tot': self.until(60)}), {'opdrachten': None})
        answer = self.status()  # no longer sent: withdrawn in Homey
        self.assertEqual(({o['actie'] for o in answer['opdrachten']}, answer['override']), ({'VASTHOUDEN'}, None))

    def test_dashboard_ends_a_homey_override_for_good(self):
        """Homey repeats its override every minute; ending it in the dashboard must stick."""
        from_homey = {'actie': 'LADEN', 'tot': self.until(60), 'bron': 'homey'}
        self.step()
        self.assertEqual({o['actie'] for o in self.status(override=from_homey)['opdrachten']}, {'LADEN'})
        self.assertIsNone(self.dashboard({'override': None})[1]['override'])
        self.assertEqual({o['actie'] for o in self.status(override=from_homey)['opdrachten']}, {'VASTHOUDEN'})
        self.assertEqual(self.status(override=from_homey), {'opdrachten': None})
        self.assertIsNone(self.step()['override'])
        changed = from_homey | {'actie': 'AUTO'}  # a new override from Homey does count again
        self.assertEqual({o['actie'] for o in self.status(override=changed)['opdrachten']}, {'AUTO'})

    def test_status_does_not_keep_an_old_measurement_alive(self):
        self.step()
        with storage.db() as con:
            rows = con.execute('SELECT COUNT(*) FROM kwartier').fetchone()[0]
        self.now += 12 * 60_000
        self.dashboard({'override': {'actie': 'LADEN', 'tot': self.until(60)}})
        self.assertIsNotNone(self.status()['opdrachten'])
        with storage.db() as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM kwartier').fetchone()[0], rows)  # no new reading
        self.now += 12 * 60_000  # 24 minutes after the measurement
        self.dashboard({'override': None})
        self.assertEqual(self.status(), {'opdrachten': None})

    def test_status_with_a_malformed_override(self):
        status, answer = self.call('/api/v1/status', {'v': 1, 't': 'x', 'override': 'LADEN'})
        self.assertEqual((status, 'object' in answer['fout']), (400, True))
        self.assertEqual(self.status(override={'actie': 'BOEM', 'tot': self.until(5)}), {'opdrachten': None})

    def test_dashboard_tells_whether_the_container_is_in_control(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'laatste_stap'")
            self.assertFalse(ingest.sturing_staat(con)['stuurt'])
            storage.kv_zet(con, 'laatste_stap', datetime.now(UTC).isoformat())
            self.assertTrue(ingest.sturing_staat(con)['stuurt'])

    def test_status_carries_the_steer_flag_exactly_when_the_step_does(self):
        self.step()
        self.assertEqual(self.status(), {'opdrachten': None})  # not decided: no field, as in the step answer
        self.assertEqual(self.dashboard({'sturen': False})[0], 200)
        answer = self.status()
        self.assertIs(answer['sturen'], False)
        self.assertIsNotNone(answer['opdrachten'])  # a steering change is delivered within a minute
        self.assertEqual(self.status(), {'opdrachten': None, 'sturen': False})
        self.assertIs(self.step()['sturen'], False)
        self.dashboard({'sturen': True})
        self.assertIs(self.status()['sturen'], True)
        self.dashboard({'sturen': None})
        self.assertNotIn('sturen', self.status())

    def test_strategy_from_the_dashboard(self):
        self.fixture = fa.load('winter_avondpiek_middag')
        self.prepare(self.fixture)
        self.now = fa.parse_iso(self.fixture['invoer']['nu'])
        self.assertEqual({o['actie'] for o in self.step()['opdrachten']}, {'LADEN'})
        self.assertEqual(self.dashboard({'strategie': 'nul_op_de_meter'})[1]['strategie'], 'nul_op_de_meter')
        self.assertEqual({o['actie'] for o in self.status()['opdrachten']}, {'AUTO'})
        self.dashboard({'strategie': 'maximale_besparing'})

    def test_own_solar_strategy_never_charges_but_an_override_still_does(self):
        self.fixture = fa.load('winter_avondpiek_middag')  # the plan would charge from the grid here
        self.prepare(self.fixture)
        self.now = fa.parse_iso(self.fixture['invoer']['nu'])
        self.dashboard({'strategie': 'eigen_verbruik_zon'})
        answer = self.step()
        self.assertEqual(answer['strategie'], 'eigen_verbruik_zon')
        self.assertNotIn('LADEN', {row[1] for row in answer['plan']})
        self.dashboard({'override': {'actie': 'LADEN', 'tot': self.until(60)}})
        self.assertEqual({o['actie'] for o in self.step()['opdrachten']}, {'LADEN'})
        self.dashboard({'strategie': 'maximale_besparing', 'override': None})

    def test_status_without_a_recent_measurement_waits_for_the_next_step(self):
        self.dashboard({'override': {'actie': 'LADEN', 'tot': self.until(60)}})
        self.assertEqual(self.status(), {'opdrachten': None})

    def test_dashboard_changes_need_the_password_and_the_page(self):
        body = {'override': {'actie': 'LADEN', 'tot': self.until(60)}}
        login = 'Basic ' + base64.b64encode(b'ik:geheim').decode()
        self.assertEqual(self.dashboard(body, password='')[0], 403)  # no password configured: read only
        self.assertEqual(self.call('/api/sturing', body, {'X-Laadplanner': '1'})[0], 401)
        self.assertEqual(
            self.call('/api/sturing', body, {'Authorization': 'Bearer test', 'X-Laadplanner': '1'})[0], 401
        )
        self.assertEqual(self.call('/api/sturing', body, {'Authorization': login})[0], 403)  # not from the page
        for bad in (
            {'override': {'actie': 'ONTLADEN', 'tot': self.until(60)}},
            {'override': {'actie': 'LADEN', 'tot': self.until(-5)}},
            {'override': 'LADEN'},
            {'strategie': 'gokken'},
            {},
        ):
            self.assertEqual(self.dashboard(bad)[0], 400, bad)
        with storage.db() as con:
            self.assertIsNone(control.read_state(con, storage.kv_lees, self.now)['override'])

    def test_override_is_limited_to_a_day(self):
        _, state = self.dashboard({'override': {'actie': 'AUTO', 'tot': self.until(60 * 24 * 30)}})
        self.assertEqual(state['override']['tot'], self.until(60 * 24))


class Refresher(unittest.TestCase):
    def test_a_slow_source_does_not_hold_up_the_step(self):
        release, runs = threading.Event(), []

        def slow(now_ms, cfg):
            runs.append(now_ms)
            release.wait(5)

        refresher = control.SourceRefresher(slow)
        started = time.monotonic()
        refresher.refresh(1, None, wait_s=0.05)
        refresher.refresh(2, None, wait_s=0.05)  # still running: no second run
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(runs, [1])
        release.set()
        time.sleep(0.05)
        refresher.refresh(3, None, wait_s=1)
        self.assertEqual(runs, [1, 3])


if __name__ == '__main__':
    unittest.main()
