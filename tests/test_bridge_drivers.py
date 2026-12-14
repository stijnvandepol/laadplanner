"""Bridge drivers against local fakes on 127.0.0.1 (ephemeral ports, no real devices)."""

import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bridge import drivers
from bridge.drivers import (
    DriverError,
    make,
    marstek_udp,  # noqa: F401  (makes drivers.marstek_udp explicit)
)
from bridge.drivers.marstek_udp import COMMAND_SECONDS

P1_DATA = {
    'active_power_w': 543,
    'active_current_l1_a': 2.1,
    'active_current_l2_a': 0.4,
    'total_power_import_kwh': 1234.5,
    'total_power_export_kwh': 321.0,
}


class FakeHttp:
    """HTTP server on 127.0.0.1:<ephemeral>; records requests, serves `routes`."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                n = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(n).decode() if n else ''
                outer.requests.append((self.command, self.path, body))
                data = json.dumps(outer.routes.get(self.path, {})).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = _serve

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class FakeMarstek:
    """UDP JSON-RPC fake. `mode`: 'ok', 'wrong_id' (id + 1) or 'other_source' (reply from a second socket)."""

    def __init__(self, mode='ok'):
        self.mode = mode
        self.requests = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.settimeout(0.1)
        self.other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.other.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _result(self, req):
        method = req['method']
        if method == 'ES.GetStatus':
            return {
                'id': 0,
                'bat_soc': 55,
                'bat_power': 729,
                'ongrid_power': -796,
                'offgrid_power': 12,
                'total_grid_input_energy': 272368,
                'total_grid_output_energy': 197389,
            }
        if method == 'Bat.GetStatus':
            return {'id': 0, 'bat_temp': 21.5}
        if method == 'ES.SetMode':
            return {'id': 0, 'set_result': req['params']['config'].get('mode') == 'Passive'}
        return {}

    def _run(self):
        while not self.stop.is_set():
            try:
                raw, addr = self.sock.recvfrom(65535)
            except TimeoutError:
                continue
            except OSError:
                return
            req = json.loads(raw)
            self.requests.append(req)
            rid = req['id'] + 1 if self.mode == 'wrong_id' else req['id']
            out = json.dumps({'id': rid, 'src': 'fake', 'result': self._result(req)}).encode()
            (self.other if self.mode == 'other_source' else self.sock).sendto(out, addr)

    def close(self):
        self.stop.set()
        self.thread.join(5)
        self.sock.close()
        self.other.close()


class RegistryTest(unittest.TestCase):
    def test_registry_and_defaults(self):
        self.assertEqual(set(drivers.REGISTRY), {'generic_http', 'homewizard_p1', 'marstek_udp'})
        for cls in drivers.REGISTRY.values():
            self.assertFalse(cls.TESTED)
            for f in cls.describe():
                self.assertEqual(set(f), {'key', 'label', 'kind', 'default', 'required'})
                self.assertIn(f['kind'], ('text', 'number', 'password'))
        self.assertEqual(drivers.REGISTRY['homewizard_p1'].ROLE, 'meter')
        self.assertEqual(drivers.REGISTRY['marstek_udp'].ROLE, 'battery')

    def test_unknown_driver(self):
        with self.assertRaises(DriverError):
            make('nope', {})


class HomeWizardTest(unittest.TestCase):
    def test_read_maps_fields_and_missing_phase_is_none(self):
        fake = FakeHttp({'/api/v1/data': P1_DATA})
        self.addCleanup(fake.close)
        d = make('homewizard_p1', {'host': fake.url[len('http://') :]})
        self.assertEqual(
            d.read(),
            {'net_w': 543, 'phases_a': [2.1, 0.4, None], 'import_kwh': 1234.5, 'export_kwh': 321.0},
        )

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(DriverError):
            make('homewizard_p1', {'host': f'127.0.0.1:{port}'}).read()


class GenericHttpTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeHttp({'/state': {'data': {'soc': 40, 'power': -300, 'list': [{'t': 7}]}}})
        self.addCleanup(self.fake.close)

    def settings(self, **kw):
        base = {
            'read_url': self.fake.url + '/state',
            'json_paths': {'soc': 'data.soc', 'w': 'data.power', 'temp': 'data.list.0.t', 'x': 'data.nope'},
            'write_url': self.fake.url + '/set',
            'write_method': 'POST',
            'write_body': '{"power": {watt}, "unit": "{unit}"}',
        }
        base.update(kw)
        return base

    def test_read_paths_and_unknowns(self):
        r = make('generic_http', self.settings()).read()
        self.assertEqual((r['soc'], r['w'], r['temp'], r['x']), (40, -300, 7, None))
        self.assertIsNone(r['silent_s'])

    def test_write_substitutes_integer_only(self):
        make('generic_http', self.settings()).set_power(-1200.7)
        method, path, body = self.fake.requests[-1]
        self.assertEqual((method, path), ('POST', '/set'))
        self.assertEqual(body, '{"power": -1200, "unit": "{unit}"}')

    def test_rejects_other_schemes(self):
        for url in ('file:///etc/passwd', 'ftp://127.0.0.1/x', 'javascript:1', '127.0.0.1/x'):
            with self.assertRaises(DriverError):
                make('generic_http', self.settings(read_url=url))
            with self.assertRaises(DriverError):
                make('generic_http', self.settings(write_url=url))

    def test_set_power_without_write_url(self):
        with self.assertRaises(DriverError):
            make('generic_http', self.settings(write_url=None)).set_power(0)


class MarstekTest(unittest.TestCase):
    def driver(self, fake):
        return make('marstek_udp', {'host': '127.0.0.1', 'port': fake.port})

    def test_read(self):
        fake = FakeMarstek()
        self.addCleanup(fake.close)
        r = self.driver(fake).read()
        self.assertEqual(r['soc'], 55)
        self.assertEqual(r['w'], 729)  # bat_power, + = charging (NOT VERIFIED ON HARDWARE, see driver docstring)
        self.assertEqual(r['temp'], 21.5)
        self.assertEqual(r['noodstroom_w'], 12)
        self.assertAlmostEqual(r['geladen_kwh'], 272.368)
        self.assertAlmostEqual(r['ontladen_kwh'], 197.389)
        self.assertIsNone(r['silent_s'])

    def test_request_ids_are_fresh(self):
        fake = FakeMarstek()
        self.addCleanup(fake.close)
        d = self.driver(fake)
        d.read()
        d.read()
        ids = [r['id'] for r in fake.requests]
        self.assertEqual(len(ids), len(set(ids)))

    def test_set_power_sign_and_expiry(self):
        # NOT VERIFIED ON HARDWARE. The Local API document does not state the direction of
        # passive_cfg.power; we follow the tested Homey driver: negative = charging.
        fake = FakeMarstek()
        self.addCleanup(fake.close)
        d = self.driver(fake)
        d.set_power(-1200)  # w < 0 = discharging -> passive power +1200
        d.set_power(1200)
        d.set_power(0)
        sent = [r['params']['config'] for r in fake.requests if r['method'] == 'ES.SetMode']
        self.assertEqual([c['mode'] for c in sent], ['Passive'] * 3)
        self.assertEqual([c['passive_cfg']['power'] for c in sent], [1200, -1200, 0])
        self.assertTrue(all(c['passive_cfg']['cd_time'] == COMMAND_SECONDS == 960 for c in sent))

    def test_wrong_id_is_ignored(self):
        fake = FakeMarstek('wrong_id')
        self.addCleanup(fake.close)
        d = self.driver(fake)
        with unittest_timeout(0.5), self.assertRaises(DriverError):
            d.read()

    def test_other_source_is_ignored(self):
        fake = FakeMarstek('other_source')
        self.addCleanup(fake.close)
        d = self.driver(fake)
        with unittest_timeout(0.5), self.assertRaises(DriverError):
            d.read()


class unittest_timeout:
    """Shorten the driver timeout so the 'ignored reply' tests do not wait 5 s."""

    def __init__(self, seconds):
        self.seconds = seconds

    def __enter__(self):
        self.old = drivers.marstek_udp.TIMEOUT_S
        drivers.marstek_udp.TIMEOUT_S = self.seconds

    def __exit__(self, *exc):
        drivers.marstek_udp.TIMEOUT_S = self.old


if __name__ == '__main__':
    unittest.main()
