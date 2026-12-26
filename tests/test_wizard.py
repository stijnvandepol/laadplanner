"""The installation wizard: when it shows, what the server remembers, the battery presets, and the screens."""

import base64
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import unittest.mock
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from bridge import drivers  # noqa: E402
from planner import control, settings, sources  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / 'app' / 'static'
NODE = shutil.which('node')


class FreshDatabase(unittest.TestCase):
    def setUp(self):
        path = os.path.join(tempfile.mkdtemp(), 'wizard.db')
        patch = unittest.mock.patch.multiple(conf, DB_PAD=path, WACHTWOORD='geheim')
        patch.start()
        self.addCleanup(patch.stop)
        storage.init_db()

    def kv(self, key):
        with storage.db() as con:
            return storage.kv_lees(con, key)[0]

    def put(self, key, value):
        with storage.db() as con:
            storage.kv_zet(con, key, value)


class State(FreshDatabase):
    def test_shows_on_a_fresh_installation_only(self):
        view = api.api_wizard()
        self.assertTrue(view['tonen'])
        self.assertEqual((view['stap'], view['route'], view['bevestigd']), ('welkom', None, False))
        for key, value in (
            ('laatste_ontvangst', '2026-12-01T10:00:00+00:00'),
            ('bridge_config', {'meter': None, 'zon': [], 'accus': []}),
            ('koppeling_keuze', {'meter': 'x'}),
        ):
            with self.subTest(key):
                self.put(key, value)
                self.assertFalse(api.api_wizard()['tonen'])
                self.put(key, None)
        self.put('setup_klaar', True)  # a prepared profile, not connected yet
        self.assertEqual((api.api_wizard()['tonen'], api.api_wizard()['bevestigd']), (True, True))

    def test_remembers_and_stays_until_done(self):
        api.api_wizard_zet({'stap': 'koppeling'})
        api.api_wizard_zet({'route': 'bridge', 'accu': 'marstek-venus-e'})
        self.put('setup_klaar', True)  # the profile was saved halfway: the wizard goes on
        view = api.api_wizard()
        self.assertEqual((view['tonen'], view['stap'], view['route']), (True, 'koppeling', 'bridge'))
        self.assertEqual(view['accu'], 'marstek-venus-e')
        self.assertFalse(api.api_wizard_zet({'klaar': True})['tonen'])
        self.assertTrue(api.api_wizard_zet({'klaar': False, 'stap': 'welkom'})['tonen'])

    def test_a_fresh_installation_starts_on_trial(self):
        self.assertIsNone(self.kv('steer'))
        api.api_wizard_zet({'stap': 'koppeling'})
        self.assertIs(self.kv('steer'), False)

    def test_an_installation_that_controls_is_left_alone(self):
        self.put('laatste_ontvangst', '2026-12-01T10:00:00+00:00')
        self.put('steer', True)
        api.api_wizard_zet({'klaar': False, 'stap': 'welkom'})
        self.assertIs(self.kv('steer'), True)

    def test_a_choice_to_go_live_survives_the_rest_of_the_wizard(self):
        api.api_wizard_zet({'stap': 'koppeling'})
        self.put('steer', True)
        api.api_wizard_zet({'stap': 'controle'})
        self.assertIs(self.kv('steer'), True)

    def test_a_home_that_runs_on_the_built_in_profile_counts_as_configured(self):
        self.put('laatste_ontvangst', '2026-12-01T10:00:00+00:00')  # it reports, but never saved a setting
        view = api.api_wizard()
        self.assertEqual((view['tonen'], view['bevestigd'], view['proef']), (False, True, False))
        self.assertFalse(api.api_wizard_zet({'klaar': False, 'stap': 'welkom'})['proef'])

    def test_refuses_nonsense_and_stores_nothing(self):
        for bad in (
            {},
            {'x': 1},
            {'stap': 'weg'},
            {'stap': ['welkom']},
            {'route': 'zigbee'},
            {'route': None},
            {'accu': 'onbekend'},
            {'accu': {}},
            {'klaar': 1},
            {'stap': 'accus', 'route': 'x'},
        ):
            with self.subTest(bad), self.assertRaises(control.BadRequest):
                api.api_wizard_zet(bad)
        self.assertIsNone(self.kv('wizard'))
        self.assertIsNone(self.kv('steer'))


class Presets(unittest.TestCase):
    def test_every_preset_makes_a_valid_profile_and_names_a_battery_driver(self):
        presets = api.accu_presets()
        self.assertEqual(presets[0]['id'], 'marstek-venus-e')  # the one that is preselected
        for p in presets:
            self.assertEqual(drivers.REGISTRY[p['bridge_driver']].ROLE, 'battery')
            self.assertTrue(p['bron'].startswith('https://'))
            for watt in p['vermogens'].values():
                kwh = p['capacity_kwh'] + p.get('extension_kwh', p['capacity_kwh']) * (p.get('max_modules', 1) - 1)
                battery = {'name': 'accu-1', 'min_pct': p['min_pct'], 'capacity_kwh': kwh, 'max_w': watt}
                change = {'batteries': [battery], 'hardware_min_pct': p['hardware_min_pct']}
                settings.checked_profile(settings.PlannerConfig(), change)

    def test_every_battery_brand_of_the_bridge_has_a_preset(self):
        # the generic drivers need no figures of a brand
        generic = {'generic_http', 'homey_battery'}
        brands = {n for n, c in drivers.REGISTRY.items() if c.ROLE == 'battery'} - generic
        self.assertEqual(brands - {p['bridge_driver'] for p in api.accu_presets()}, set())

    def test_a_reserve_the_link_keeps_for_a_battery_without_the_marstek_floor(self):
        # both links only hold a reserve above 12%: below it they count on the battery, which only a Marstek does
        for p in api.accu_presets():
            if p['hardware_min_pct'] < 12:
                self.assertGreater(p['min_pct'], 12, p['id'])

    def test_only_the_battery_that_ran_on_hardware_is_marked_tested(self):
        presets = api.accu_presets()
        self.assertEqual({p['id'] for p in presets if p['getest'] is True}, {'marstek-venus-e'})
        self.assertTrue(all(isinstance(p['getest'], bool) for p in presets))

    def test_the_marstek_figures(self):
        p = api.accu_presets()[0]
        self.assertEqual((p['capacity_kwh'], p['hardware_min_pct']), (5.12, 12))
        self.assertEqual(p['vermogens'], {'groep': 2500, 'stopcontact': 800})
        self.assertEqual(p['bridge_driver'], 'marstek_udp')


class Http(FreshDatabase):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, method, body=None, password='geheim', own=True):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        self.addCleanup(con.close)
        headers = {'Content-Type': 'application/json'} | ({'X-Laadplanner': '1'} if own else {})
        if password:
            headers['Authorization'] = 'Basic ' + base64.b64encode(f'x:{password}'.encode()).decode()
        con.request(method, '/api/wizard', json.dumps(body) if body is not None else None, headers)
        r = con.getresponse()
        return r.status, r.read()

    def test_behind_the_password_and_only_from_the_own_page(self):
        self.assertEqual(self.call('GET', password=None)[0], 401)
        self.assertEqual(self.call('POST', {'stap': 'huis'}, password=None)[0], 401)
        self.assertEqual(self.call('POST', {'stap': 'huis'}, own=False)[0], 403)
        self.assertEqual(self.call('POST', {'stap': 'onzin'})[0], 400)
        self.assertEqual(self.call('POST', {'stap': 'huis'})[0], 200)
        self.assertEqual(json.loads(self.call('GET')[1])['stap'], 'huis')

    def test_without_a_password_it_shows_but_changes_nothing(self):
        with unittest.mock.patch.object(conf, 'WACHTWOORD', ''):
            view = json.loads(self.call('GET', password=None)[1])
            self.assertEqual((view['tonen'], view['kan_wijzigen']), (True, False))
            self.assertEqual(self.call('POST', {'stap': 'huis'}, password=None)[0], 403)


class Page(unittest.TestCase):
    def test_the_first_messages_do_not_assume_homey(self):
        # someone who uses the bridge, or has chosen nothing yet, must not be told about the script
        for code in ('nl', 'en'):
            known = json.loads((STATIC / 'i18n' / f'{code}.json').read_text(encoding='utf-8'))
            for key in ('status.geen', 'melding.niets'):
                self.assertNotIn('Homey', known[key], f'{code} {key}')
                self.assertNotIn('DASHBOARD_URL', known[key], f'{code} {key}')

    def test_wiring(self):
        loader = (STATIC / 'i18n.js').read_text(encoding='utf-8')
        self.assertLess(loader.index("laad('start.js')"), loader.index("laad('wizard.js')"))
        self.assertLess(loader.index("laad('wizard.js')"), loader.index("laad('app.js')"))
        self.assertIn("'/wizard.js'", (STATIC / 'sw.js').read_text(encoding='utf-8'))
        workflow = (ROOT / '.github' / 'workflows' / 'image.yml').read_text(encoding='utf-8')
        self.assertIn("'app/static/wizard.js'", workflow)

    def test_the_page_and_the_server_know_the_same_steps_and_sources(self):
        js = (STATIC / 'wizard.js').read_text(encoding='utf-8')
        steps = re.search(r'const STAPPEN = \[([^\]]+)\]', js).group(1)
        self.assertEqual(tuple(re.findall(r"'(\w+)'", steps)), api.WIZARD_STEPS)
        self.assertLessEqual({'frank', 'vast'}, set(sources.PRICE_SOURCES))
        self.assertEqual(len(sources.PRICE_SOURCES), 3)  # the page takes the third one for "another supplier"
        self.assertNotIn('innerHTML', js)

    def test_texts_that_are_put_together_exist(self):
        keys = {f'wiz.kop.{s}' for s in api.WIZARD_STEPS}
        for route in api.WIZARD_LINKS:
            keys |= {f'wiz.live.{route}_{i}' for i in (1, 2, 3)} | {f'wiz.c.link_{route}{x}' for x in ('', '_nee')}
        keys |= {f'wiz.c.{k}{x}' for k in ('meter', 'accu') for x in ('', '_nee')} | {'wiz.c.bron_nee'}
        keys |= {f'wiz.richting.{r}' for r in ('noord', 'oost', 'zuidoost', 'zuid', 'zuidwest', 'west')}
        for name, cls in drivers.REGISTRY.items():
            keys |= {f'bt.driver.{name}'}
            if name != 'generic_http':
                keys |= {f'bt.uitleg.{name}'} | {f'bt.label.{name}.{f["key"]}' for f in cls.describe()}
        keys |= {f'wiz.let_op.{p["let_op"]}' for p in api.accu_presets() if 'let_op' in p}
        for code in ('nl', 'en'):
            known = json.loads((STATIC / 'i18n' / f'{code}.json').read_text(encoding='utf-8'))
            self.assertEqual(sorted(keys - set(known)), [], code)

    @unittest.skipUnless(NODE, 'node is not installed')
    def test_screens_in_a_fake_browser(self):
        script = str(ROOT / 'tests' / 'static' / 'test_wizard.js')
        out = subprocess.run([NODE, script], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertRegex(out.stdout, r'(\d+)/\1 passed')


if __name__ == '__main__':
    unittest.main()
