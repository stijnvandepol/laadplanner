"""Bridge configuration: validation, storage in the container and the two views of it."""

import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
from http.server import ThreadingHTTPServer

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import bridgeconf  # noqa: E402
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from bridge import drivers  # noqa: E402

NAMES = ['accu-1', 'accu-2']
CONFIG = {
    'meter': {'driver': 'homewizard_p1', 'settings': {'host': '192.0.2.10'}},
    'zon': [
        {
            'naam': 'zon-dak',
            'driver': 'generic_http',
            'settings': {'role': 'solar', 'read_url': 'http://192.0.2.20/p', 'json_paths': '{"w": "power"}'},
        }
    ],
    'accus': [
        {'naam': 'accu-1', 'driver': 'marstek_udp', 'settings': {'host': '192.0.2.30', 'port': 30000}, 'max_w': 1800},
        {'naam': 'accu-2', 'driver': 'marstek_udp', 'settings': {'host': '192.0.2.31'}},
    ],
}


class QuickServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # HTTPServer.server_bind calls socket.getfqdn(), which can take seconds
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()[:2]
        self.server_name, self.server_port = self.server_address


class WithPassword(drivers.Driver):
    ROLE = 'battery'

    @classmethod
    def describe(cls):
        return [drivers.field('host', 'Host'), drivers.field('secret', 'Secret', 'password', None, False)]


class Unit(unittest.TestCase):
    def test_valid_config_is_normalised(self):
        out = bridgeconf.clean(CONFIG, NAMES)
        self.assertEqual(out['meter'], CONFIG['meter'])
        self.assertEqual([a['naam'] for a in out['accus']], NAMES)
        self.assertEqual(out['accus'][0]['max_w'], 1800)
        self.assertIsNone(out['accus'][1]['max_w'])
        self.assertEqual(bridgeconf.clean({}, NAMES), {'meter': None, 'zon': [], 'accus': []})

    def test_bad_input_is_refused(self):
        def accu(**kw):
            return {'accus': [{'naam': 'accu-1', 'driver': 'marstek_udp', 'settings': {'host': 'h'}, **kw}]}

        bad = [
            {'meter': {'driver': 'nope', 'settings': {}}},
            {'meter': {'driver': 'homewizard_p1', 'settings': {}}},  # required host missing
            {'meter': {'driver': 'homewizard_p1', 'settings': {'host': 'h', 'extra': 1}}},  # unknown key
            {'meter': {'driver': 'homewizard_p1', 'settings': {'host': ['h']}}},
            {'meter': {'driver': 'homewizard_p1', 'settings': {'host': True}}},
            {'meter': {'driver': 'homewizard_p1', 'settings': {'host': 'x' * 1001}}},
            {'meter': {'driver': 'marstek_udp', 'settings': {'host': 'h'}}},  # a battery driver as meter
            {'zon': [{'driver': 'generic_http', 'settings': {'read_url': 'http://h', 'json_paths': '{}'}}]},  # battery
            accu(naam='accu-9'),
            accu(max_w=0),
            accu(max_w=drivers.MAX_WATT + 1),
            accu(max_w='veel'),
            accu(max_w=float('nan')),
            {'accus': accu()['accus'] * 2},  # more than ... and a duplicate
            {'accus': 'x'},
            {'meter': 'x'},
        ]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(bridgeconf.Invalid):
                bridgeconf.clean(payload, ['accu-1'] if 'accus' in payload else NAMES)

    def test_driver_specific_settings_are_validated(self):
        generic = {'role': 'solar', 'read_url': 'http://192.0.2.20/p', 'json_paths': '{"w": "power"}'}
        bad = [
            {'read_url': 'ftp://192.0.2.20/p'},
            {'read_url': 'file:///etc/passwd'},
            {'write_url': 'ftp://192.0.2.20/w'},
            {'json_paths': '{"soc": "x"}'},  # a battery name for a solar role
            {'json_paths': '[1]'},
            {'json_paths': 'geen json'},
            {'role': 'iets'},
        ]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(bridgeconf.Invalid) as ctx:
                bridgeconf.clean({'zon': [{'driver': 'generic_http', 'settings': {**generic, **change}}]}, NAMES)
            self.assertTrue(str(ctx.exception).startswith('Zon 1:'))
        with self.assertRaises(bridgeconf.Invalid):
            batt = {'read_url': 'http://h/p', 'json_paths': '{"w": "p"}', 'write_method': 'DELETE'}
            bridgeconf.clean({'accus': [{'naam': 'accu-1', 'driver': 'generic_http', 'settings': batt}]}, NAMES)
        for host in ('a/b', 'a b', 'x@y', 'h?q'):
            with self.subTest(host=host):
                with self.assertRaises(bridgeconf.Invalid):
                    bridgeconf.clean({'meter': {'driver': 'homewizard_p1', 'settings': {'host': host}}}, NAMES)
                with self.assertRaises(bridgeconf.Invalid):
                    bridgeconf.clean(
                        {'accus': [{'naam': 'accu-1', 'driver': 'marstek_udp', 'settings': {'host': host}}]}, NAMES
                    )
        for port in (70000, -5, 'abc'):
            with self.subTest(port=port), self.assertRaises(bridgeconf.Invalid):
                bridgeconf.clean(
                    {'accus': [{'naam': 'accu-1', 'driver': 'marstek_udp', 'settings': {'host': 'h', 'port': port}}]},
                    NAMES,
                )

    def test_watt_in_the_write_url_is_checked_at_save_time(self):
        def battery(url):
            settings = {'read_url': 'http://192.0.2.20/s', 'json_paths': '{"soc": "soc"}', 'write_url': url}
            return {'accus': [{'naam': 'accu-1', 'driver': 'generic_http', 'settings': settings}]}

        out = bridgeconf.clean(battery('http://192.0.2.20/set?w={watt}'), NAMES)
        self.assertEqual(out['accus'][0]['settings']['write_url'], 'http://192.0.2.20/set?w={watt}')
        with self.assertRaises(bridgeconf.Invalid):
            bridgeconf.clean(battery('ftp://192.0.2.20/{watt}'), NAMES)

    def test_masked_value_without_stored_secret_is_refused(self):
        new = {'accus': [{'naam': 'accu-1', 'driver': 'with_password', 'settings': {'host': 'h', 'secret': '***'}}]}
        old = {'accus': [{'naam': 'accu-1', 'driver': 'marstek_udp', 'settings': {'host': 'h', 'secret': 'pw'}}]}
        with unittest.mock.patch.dict(drivers.REGISTRY, {'with_password': WithPassword}):
            with self.assertRaises(bridgeconf.Invalid):
                bridgeconf.restore_masked(new, None)  # new slot
            with self.assertRaises(bridgeconf.Invalid):
                bridgeconf.restore_masked(new, old)  # same key, but the driver changed
            with self.assertRaises(bridgeconf.Invalid):
                bridgeconf.restore_masked(
                    new, {'accus': [{**old['accus'][0], 'driver': 'with_password', 'settings': {'host': 'h'}}]}
                )  # key never stored

    def test_unknown_stored_driver_is_fully_masked(self):
        stored = {
            'meter': None,
            'zon': [],
            'accus': [{'naam': 'accu-1', 'driver': 'verdwenen', 'settings': {'a': 'x'}}],
        }
        self.assertEqual(bridgeconf.settings_for_dashboard(stored)['accus'][0]['settings'], {'a': '***'})

    def test_no_native_method_field(self):
        out = bridgeconf.clean({**CONFIG, 'methode': 'native'}, NAMES)
        self.assertNotIn('methode', out)

    def test_passwords_are_masked_for_the_dashboard_only(self):
        with unittest.mock.patch.dict(drivers.REGISTRY, {'with_password': WithPassword}):
            config = bridgeconf.clean(
                {'accus': [{'naam': 'accu-1', 'driver': 'with_password', 'settings': {'host': 'h', 'secret': 'pw'}}]},
                NAMES,
            )
            self.assertEqual(config['accus'][0]['settings']['secret'], 'pw')
            seen = bridgeconf.settings_for_dashboard(config)
            self.assertEqual(seen['accus'][0]['settings'], {'host': 'h', 'secret': '***'})
            self.assertEqual(config['accus'][0]['settings']['secret'], 'pw')  # the original is untouched
            back = bridgeconf.restore_masked({'accus': seen['accus']}, config)
            self.assertEqual(back['accus'][0]['settings']['secret'], 'pw')


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = QuickServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'bridge_config'")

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

    def test_empty_config(self):
        status, answer = self.call('GET', '/api/v1/bridge', token=True)
        self.assertEqual(status, 200)
        self.assertIsNone(answer['config'])
        self.assertEqual(sorted(answer['min']), sorted(answer['max_w']))

    def test_store_and_fetch(self):
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            self.assertEqual(self.call('POST', '/api/v1/bridge', CONFIG, password='geheim')[0], 403)  # no header
            self.assertEqual(self.call('POST', '/api/v1/bridge', CONFIG, token=True, dashboard=True)[0], 401)
            status, answer = self.call('POST', '/api/v1/bridge', CONFIG, password='geheim', dashboard=True)
            self.assertEqual(status, 200, answer)
            # the bridge has no password: bearer only, also while a password is set
            status, bridge = self.call('GET', '/api/v1/bridge', token=True)
            self.assertEqual(status, 200)
            self.assertEqual(bridge['config']['meter'], CONFIG['meter'])
            self.assertEqual(bridge['max_w']['accu-1'], 1800)
            self.assertGreater(bridge['max_w']['accu-2'], 0)
            self.assertEqual(self.call('GET', '/api/v1/bridge')[0], 401)
            self.assertEqual(self.call('GET', '/api/v1/bridge', password='geheim')[0], 401)
            # the dashboard view needs the password and never holds the token
            self.assertEqual(self.call('GET', '/api/bridge')[0], 401)
            status, view = self.call('GET', '/api/bridge', password='geheim')
            self.assertEqual(status, 200)
            self.assertNotIn(conf.TOKEN, json.dumps(view))
            self.assertIn('marstek_udp', view['drivers'])

    def test_bridge_works_without_a_password(self):
        with unittest.mock.patch.object(conf, 'WACHTWOORD', ''):
            self.assertEqual(self.call('GET', '/api/v1/bridge', token=True)[0], 200)
            self.assertEqual(self.call('GET', '/api/v1/bridge')[0], 401)

    def test_refused_input_is_a_400_and_stores_nothing(self):
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            for bad in (
                {'meter': {'driver': 'nope', 'settings': {}}},
                {'accus': [{'naam': 'niet-in-profiel', 'driver': 'marstek_udp', 'settings': {'host': 'h'}}]},
            ):
                status, answer = self.call('POST', '/api/v1/bridge', bad, password='geheim', dashboard=True)
                self.assertEqual(status, 400, answer)
                self.assertIn('fout', answer)
        self.assertIsNone(self.call('GET', '/api/v1/bridge', token=True)[1]['config'])

    def test_auth_edges(self):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            with unittest.mock.patch.object(conf, 'TOKEN', ''):
                con.request('GET', '/api/v1/bridge', headers={'Authorization': 'Bearer '})
                self.assertEqual(con.getresponse().status, 401)  # an empty token never matches an empty bearer
        finally:
            con.close()
        with unittest.mock.patch.object(conf, 'WACHTWOORD', ''):
            self.assertEqual(self.call('POST', '/api/v1/bridge', CONFIG, dashboard=True)[0], 403)

    def test_oversized_body_is_refused(self):
        headers = {
            'Authorization': 'Basic ' + base64.b64encode(b'x:geheim').decode(),
            'X-Laadplanner': '1',
            'Content-Length': str(conf.MAX_BODY + 1),  # declared only: the server refuses before reading
        }
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
            try:
                con.putrequest('POST', '/api/v1/bridge')
                for k, v in headers.items():
                    con.putheader(k, v)
                con.endheaders()
                self.assertEqual(con.getresponse().status, 413)
            finally:
                con.close()

    def test_password_roundtrip_through_the_dashboard(self):
        payload = {'accus': [{'naam': 'accu-1', 'driver': 'with_password', 'settings': {'host': 'h', 'secret': 'pw'}}]}
        with (
            unittest.mock.patch.dict(drivers.REGISTRY, {'with_password': WithPassword}),
            unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'),
        ):
            self.assertEqual(self.call('POST', '/api/v1/bridge', payload, password='geheim', dashboard=True)[0], 200)
            _, view = self.call('GET', '/api/bridge', password='geheim')
            self.assertEqual(view['config']['accus'][0]['settings']['secret'], '***')
            self.assertNotIn('"pw"', json.dumps(view))
            _, bridge = self.call('GET', '/api/v1/bridge', token=True)
            self.assertEqual(bridge['config']['accus'][0]['settings']['secret'], 'pw')
            # saving the masked form again keeps the password
            self.call('POST', '/api/v1/bridge', view['config'], password='geheim', dashboard=True)
            _, bridge = self.call('GET', '/api/v1/bridge', token=True)
            self.assertEqual(bridge['config']['accus'][0]['settings']['secret'], 'pw')


class SearchWithSettings(unittest.TestCase):
    """A Homey search needs the address and key; a saved key only goes along to the saved device."""

    STORED = {'meter': {'driver': 'homey_meter', 'settings': {'host': 'h', 'api_key': 'geheim', 'device': 'abcdefgh'}}}

    def ask(self, settings, stored=None):
        payload = {'soort': 'zoek', 'driver': 'homey_meter', 'slot': 'meter', 'settings': settings}
        return bridgeconf.job_request(payload, stored)

    def test_only_what_the_search_needs_goes_along_and_is_hidden_from_the_result(self):
        job = self.ask({'host': 'h', 'api_key': 'geheim'})
        self.assertEqual((job['settings'], job['verberg']), ({'host': 'h', 'api_key': 'geheim'}, ['geheim']))

    def test_the_saved_key(self):
        job = self.ask({'host': 'h', 'api_key': '***', 'device': 'abcdefgh'}, self.STORED)
        self.assertEqual(job['settings']['api_key'], 'geheim')
        with self.assertRaisesRegex(bridgeconf.Invalid, 'opnieuw'):  # never to another address
            self.ask({'host': 'elders', 'api_key': '***', 'device': 'abcdefgh'}, self.STORED)

    def test_missing_settings(self):
        with self.assertRaisesRegex(bridgeconf.Invalid, 'API key'):
            self.ask({'host': 'h'})


if __name__ == '__main__':
    unittest.main()
