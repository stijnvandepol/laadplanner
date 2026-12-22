"""Discovery of Homey devices and the script that is generated from the choice."""

import base64
import http.client
import json
import os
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
import conf  # noqa: E402
import discovery  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from planner.config import BatteryConfig  # noqa: E402

DEVICES = [
    {
        'id': 'p1-id',
        'naam': 'P1',
        'klasse': 'other',
        'driver': 'p1',
        'capabilities': ['measure_power', 'meter_power.consumed'],
    },
    {'id': 'pv-1', 'naam': 'Dak', 'klasse': 'solarpanel', 'driver': 'inv', 'capabilities': ['measure_power']},
    {
        'id': 'bat-1',
        'naam': 'Venus',
        'klasse': 'battery',
        'driver': 'homey:app:marstek',
        'capabilities': ['measure_battery'],
    },
    {
        'id': 'bat-2',
        'naam': 'Andere',
        'klasse': 'battery',
        'driver': 'x',
        'capabilities': ['measure_battery', 'target_power'],
    },
    {'id': 'lamp', 'naam': 'Lamp', 'klasse': 'light', 'driver': 'hue', 'capabilities': ['onoff']},
]
CHOICE = {
    'meter': 'p1-id',
    'zon': [{'id': 'pv-1', 'capability': 'measure_power', 'naam': 'zon-dak'}],
    'accus': [
        {'naam': 'accu-1', 'id': 'bat-1', 'driver': 'marstek_venus'},
        {'naam': 'accu-2', 'id': 'bat-2', 'driver': 'homey_target_power'},
    ],
}


class Unit(unittest.TestCase):
    def test_only_known_fields_are_kept(self):
        raw = [{**DEVICES[0], 'geheim': 'x', 'capabilities': ['measure_power', 'bad cap!', 5]}, {'id': 'bad id'}, 7]
        (device,) = discovery.clean_devices({'apparaten': raw})
        self.assertEqual(sorted(device), ['capabilities', 'driver', 'id', 'klasse', 'naam'])
        self.assertEqual(device['capabilities'], ['measure_power'])
        with self.assertRaises(discovery.Invalid):
            discovery.clean_devices({})

    def test_guesses(self):
        roles = {d['id']: discovery.guess(d) for d in DEVICES}
        self.assertEqual(roles['p1-id'], {'rol': 'meter'})
        self.assertEqual(roles['pv-1']['rol'], 'zon')
        self.assertEqual(roles['bat-1'], {'rol': 'accu', 'driver': 'marstek_venus'})
        self.assertEqual(roles['bat-2']['driver'], 'homey_target_power')
        self.assertIsNone(roles['lamp']['rol'])

    def test_mapping_is_checked(self):
        ok = discovery.checked_mapping(CHOICE, DEVICES, ['accu-1', 'accu-2'])
        self.assertEqual([b['naam'] for b in ok['accus']], ['accu-1', 'accu-2'])
        for bad in (
            {**CHOICE, 'meter': 'nergens'},
            {**CHOICE, 'accus': []},
            {**CHOICE, 'accus': [{'id': 'bat-1', 'driver': 'onzin'}]},
            {**CHOICE, 'accus': [{'id': 'bat-1', 'driver': 'marstek_venus'}] * 2},
            {**CHOICE, 'zon': [{'id': 'pv-1', 'capability': 'bestaat_niet'}]},
        ):
            with self.assertRaises(discovery.Invalid, msg=bad):
                discovery.checked_mapping(bad, DEVICES, ['accu-1', 'accu-2'])
        with self.assertRaises(discovery.Invalid):  # more batteries than the profile has
            discovery.checked_mapping(CHOICE, DEVICES, ['accu-1'])

    def test_generated_script_uses_the_choice_and_still_parses(self):
        mapping = discovery.checked_mapping(CHOICE, DEVICES, ['accu-1', 'accu-2'])
        text = Path(conf.SCRIPT_PATH).read_text(encoding='utf-8')
        out = discovery.fill_script(text, mapping, {'accu-1': BatteryConfig('accu-1', 30, max_w=800, phase=2)})
        self.assertIn("const METER = { id: 'p1-id' };", out)
        self.assertIn("{ name: 'accu-1', id: 'bat-1', driver: 'marstek_venus', min: 30, maxW: 800, phase: 2 }", out)
        self.assertIn("{ name: 'zon-dak', id: 'pv-1', capability: 'measure_power' }", out)
        self.assertNotIn('homey-id-venus1', out)
        self.assertEqual(out.count('const BATTERIES = ['), 1)
        if shutil.which('node'):
            with tempfile.NamedTemporaryFile('w', suffix='.mjs', delete=False) as f:
                f.write('(async () => {' + out + '\n})')
            self.assertEqual(subprocess.run(['node', '--check', f.name], capture_output=True).returncode, 0)

    def test_a_script_without_the_blocks_is_refused(self):
        with self.assertRaises(RuntimeError):
            discovery.fill_script(
                'const METER = 1;', discovery.checked_mapping(CHOICE, DEVICES, ['accu-1', 'accu-2']), {}
            )


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, method, path, body=None, token=False, password=None, dashboard=False):
        headers = {}
        if token:
            headers['Authorization'] = f'Bearer {conf.TOKEN}'
        if password:
            headers['Authorization'] = 'Basic ' + base64.b64encode(f'x:{password}'.encode()).decode()
        if dashboard:
            headers['X-Laadplanner'] = '1'
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.request(method, path, json.dumps(body) if body is not None else None, headers)
            r = con.getresponse()
            raw = r.read()
            return r.status, (json.loads(raw) if raw.startswith(b'{') else raw.decode())
        finally:
            con.close()

    def test_flow_from_script_to_generated_script(self):
        self.assertEqual(self.call('POST', '/api/v1/ontdek', {'apparaten': DEVICES}, token=False)[0], 401)
        self.assertEqual(self.call('POST', '/api/v1/ontdek', {'apparaten': DEVICES}, token=True)[0], 200)
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            status, seen = self.call('GET', '/api/v1/ontdek', password='geheim')
            self.assertEqual(status, 200)
            self.assertEqual([a['id'] for a in seen['apparaten']][:2], ['p1-id', 'pv-1'])
            self.assertEqual(seen['apparaten'][0]['gok']['rol'], 'meter')
            self.assertEqual(sorted(seen['accus']), ['accu-1', 'accu-2'])
            self.assertEqual(self.call('POST', '/api/v1/koppeling', CHOICE, password='geheim')[0], 403)  # no header
            status, answer = self.call('POST', '/api/v1/koppeling', CHOICE, password='geheim', dashboard=True)
            self.assertEqual(status, 200, answer)
            status, script = self.call('GET', '/api/v1/script', password='geheim')
            self.assertIn("{ name: 'accu-2', id: 'bat-2', driver: 'homey_target_power'", script)
            status, answer = self.call(
                'POST', '/api/v1/koppeling', {**CHOICE, 'meter': 'x'}, password='geheim', dashboard=True
            )
            self.assertEqual(status, 400)


if __name__ == '__main__':
    unittest.main()
