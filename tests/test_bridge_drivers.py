"""Bridge drivers against local fakes on 127.0.0.1 (ephemeral ports, no real devices)."""

import json
import socket
import sys
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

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
                route = outer.routes.get(self.path, {})
                status, headers = 200, {'Content-Type': 'application/json'}
                if isinstance(route, tuple):  # (status, headers, raw body)
                    status, headers, data = route[0], route[1], route[2]
                else:
                    data = json.dumps(route).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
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


def setUpModule():
    # the pause a real battery needs is tested on its own; the fakes below answer at once. Port 30000 of the machine
    # that runs the tests stays free.
    for name, value in (('QUIET_S', 0), ('SOURCE_PORT', 0)):
        patch = unittest.mock.patch.object(drivers.marstek_udp, name, value)
        patch.start()
        unittest.addModuleCleanup(patch.stop)


class FakeMarstek:
    """UDP JSON-RPC fake. `mode`: 'ok', 'wrong_id' (id + 1), 'other_source' (reply from a second socket), 'silent',
    'lossy' (the first copy of every request is lost). `status`: ES.GetStatus fields to replace (None = left out);
    `quiet_s`: ignore what comes within this time after a reply, as the real device."""

    def __init__(self, mode='ok', status=None, temp=21.5, quiet_s=0):
        self.mode, self.status, self.temp, self.quiet_s = mode, status or {}, temp, quiet_s
        self.ignored, self.last, self.sources = 0, None, []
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
            full = {
                'id': 0,
                'bat_soc': 55,
                'bat_power': 729,
                'ongrid_power': -796,
                'offgrid_power': 12,
                'total_grid_input_energy': 272368,
                'total_grid_output_energy': 197389,
                **self.status,
            }
            return {k: v for k, v in full.items() if v is not None}
        if method == 'Bat.GetStatus':
            return {'id': 0, 'bat_temp': self.temp}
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
            if self.last is not None and time.monotonic() - self.last < self.quiet_s:
                self.ignored += 1
                continue
            req = json.loads(raw)
            again = any(r['id'] == req['id'] for r in self.requests)
            self.requests.append(req)
            self.sources.append(addr[1])
            if self.mode == 'silent' or (self.mode == 'lossy' and not again):
                continue
            req['id'] %= 65536  # the device keeps 16 bits
            rid = req['id'] + 1 if self.mode == 'wrong_id' else req['id']
            if self.mode == 'stale':  # an old reply (other id) arrives before the real one
                self.sock.sendto(json.dumps({'id': req['id'] - 1, 'result': {'bat_soc': 1}}).encode(), addr)
            if self.mode == 'garbage':
                self.sock.sendto(b'\xff not json', addr)
            body = {'id': rid, 'src': 'fake', 'result': self._result(req)}
            if self.mode == 'error':
                body = {'id': rid, 'error': {'code': -32601, 'message': 'Method not found'}}
            out = json.dumps(body).encode()
            (self.other if self.mode == 'other_source' else self.sock).sendto(out, addr)
            self.last = time.monotonic()

    def close(self):
        self.stop.set()
        self.thread.join(5)
        self.sock.close()
        self.other.close()


class RegistryTest(unittest.TestCase):
    def test_registry_and_defaults(self):
        meters = {'esphome_p1', 'homewizard_p1', 'marstek_ct', 'p1_telegram', 'shelly_em', 'youless'}
        meters |= {'homey_meter'}
        batteries = {
            'anker_solix',
            'homewizard_battery',
            'homey_battery',
            'indevolt',
            'marstek_udp',
            'sessy',
            'zendure',
        }
        self.assertEqual(set(drivers.REGISTRY), {'generic_http', 'homey_solar'} | batteries | meters)
        self.assertEqual({n for n, c in drivers.REGISTRY.items() if c.ROLE == 'meter'}, meters)
        self.assertEqual({n for n, c in drivers.REGISTRY.items() if c.ROLE == 'battery'}, batteries | {'generic_http'})
        for cls in drivers.REGISTRY.values():
            self.assertFalse(cls.TESTED)
            for f in cls.describe():
                self.assertEqual(set(f), {'key', 'label', 'kind', 'default', 'required'})
                self.assertIn(f['kind'], ('text', 'number', 'password', 'bool'))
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
            'json_paths': {'soc': 'data.soc', 'w': 'data.power', 'temp': 'data.list.0.t', 'silent_s': 'data.nope'},
            'write_url': self.fake.url + '/set',
            'write_method': 'POST',
            'write_body': '{"power": {watt}, "unit": "{unit}"}',
        }
        base.update(kw)
        return base

    def test_read_paths_and_unknowns(self):
        r = make('generic_http', self.settings()).read()
        self.assertEqual((r['soc'], r['w'], r['temp'], r['silent_s']), (40, -300, 7, None))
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

    def test_watt_in_the_write_url(self):
        d = make('generic_http', self.settings(write_url=self.fake.url + '/set?w={watt}&x={y}', write_method='GET'))
        d.set_power(-1200.4)
        self.assertEqual(self.fake.requests[-1][:2], ('GET', '/set?w=-1200&x={y}'))
        for bad in ('ftp://127.0.0.1/{watt}', '{watt}://h/x', 'http:///{watt}'):
            with self.subTest(bad=bad), self.assertRaises(DriverError):
                make('generic_http', self.settings(write_url=bad))

    def test_holds_last_power(self):
        self.assertTrue(drivers.REGISTRY['generic_http'].HOLDS_LAST_POWER)
        self.assertFalse(drivers.REGISTRY['marstek_udp'].HOLDS_LAST_POWER)  # passive mode expires by itself

    def test_meter_phases_one_by_one(self):
        self.fake.routes['/meter'] = {'p': 900, 'l1': 3.5, 'l3': 'x'}
        paths = {'net_w': 'p', 'phase_l1_a': 'l1', 'phase_l2_a': 'nope', 'phase_l3_a': 'l3'}
        meter = make('generic_http', {'role': 'meter', 'read_url': self.fake.url + '/meter', 'json_paths': paths})
        r = meter.read()
        self.assertEqual((r['net_w'], r['phases_a']), (900, [3.5, None, None]))
        self.assertNotIn('phase_l1_a', r)
        plain = make(
            'generic_http', {'role': 'meter', 'read_url': self.fake.url + '/meter', 'json_paths': {'net_w': 'p'}}
        )
        self.assertIsNone(plain.read()['phases_a'])
        with self.assertRaises(DriverError):  # phase keys are for a meter only
            make('generic_http', self.settings(json_paths={'phase_l1_a': 'l1'}))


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
        self.assertTrue(all(c['passive_cfg']['cd_time'] == COMMAND_SECONDS == 300 for c in sent))

    def fake(self, *args, **kwargs):
        fake = FakeMarstek(*args, **kwargs)
        self.addCleanup(fake.close)
        return fake

    def patch(self, **values):
        for name, value in values.items():
            patch = unittest.mock.patch.object(drivers.marstek_udp, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_another_id_is_used_when_the_right_one_does_not_come(self):
        # seen on a Venus E 2.0; the source address still has to match
        self.patch(OTHER_ID_S=0.05)
        self.assertEqual(self.driver(self.fake('wrong_id')).read()['soc'], 55)

    def test_another_id_is_refused_on_a_fixed_local_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(('', 0))
            free = s.getsockname()[1]
        d = make('marstek_udp', {'host': '127.0.0.1', 'port': self.fake('wrong_id').port, 'local_port': free})
        with unittest_timeout(0.5), self.assertRaises(DriverError):
            d.read()

    def test_waiting_for_the_right_id_does_not_spin(self):
        self.patch(RESEND_S=0.05, OTHER_ID_S=0.3)
        driver = self.driver(self.fake('wrong_id'))
        with unittest.mock.patch.object(drivers.marstek_udp, '_readable', wraps=drivers.marstek_udp._readable) as look:
            driver.set_power(0)
        self.assertLess(look.call_count, 20)

    def test_ids_fit_in_sixteen_bits(self):
        fake = self.fake()
        d = self.driver(fake)
        for _ in range(20):
            d.set_power(0)
        self.assertTrue(all(1 <= r['id'] <= 65535 for r in fake.requests))

    def test_firmware_148_without_bat_power_and_counters(self):
        # a Venus E 3.0 on firmware 148: no bat_power, counters at 0
        status = {'bat_power': None, 'pv_power': 0, 'total_grid_input_energy': 0, 'total_grid_output_energy': 0}
        for ongrid, w in ((-2491, 2491), (300, -300), (0, 0)):
            r = self.driver(self.fake(status={**status, 'ongrid_power': ongrid})).read()
            self.assertEqual(r['w'], w)
            self.assertIsNone(r['geladen_kwh'])
            self.assertIsNone(r['ontladen_kwh'])
            self.assertEqual(r['soc'], 55)

    def test_no_power_at_all_is_unknown(self):
        self.assertIsNone(self.driver(self.fake(status={'bat_power': None, 'ongrid_power': None})).read()['w'])

    def test_temperature_in_tenths(self):
        for raw, temp in ((253, 25.3), (25.3, 25.3), (0, 0), (-4, -4), (None, None)):
            self.assertEqual(self.driver(self.fake(temp=raw)).read()['temp'], temp)

    def test_waits_for_the_quiet_time_after_a_reply(self):
        self.patch(QUIET_S=0.3)
        fake = self.fake(quiet_s=0.2)
        self.assertEqual(self.driver(fake).read()['temp'], 21.5)
        self.driver(fake).set_power(500)  # another driver object (a test job) waits as well
        self.assertEqual(fake.ignored, 0)
        self.assertEqual(len(fake.requests), 3)

    def test_a_lost_request_is_sent_once_more_with_the_same_id(self):
        self.patch(RESEND_S=0.1)
        fake = self.fake('lossy')
        self.driver(fake).set_power(800)
        self.assertEqual(len(fake.requests), 2)
        self.assertEqual(fake.requests[0], fake.requests[1])

    def test_the_second_try_comes_from_the_marstek_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(('', 0))
            free = s.getsockname()[1]
        self.patch(RESEND_S=0.1, SOURCE_PORT=free)
        fake = self.fake('lossy')
        self.driver(fake).set_power(0)
        self.assertNotEqual(fake.sources[0], free)
        self.assertEqual(fake.sources[1], free)

    def test_the_second_try_works_when_that_port_is_taken(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(('', 0))
            self.patch(RESEND_S=0.1, SOURCE_PORT=s.getsockname()[1])
            self.driver(self.fake('lossy')).set_power(0)

    def replies(self, **results):
        """A driver whose battery answers these results; a method that is not named stays silent."""
        d = make('marstek_udp', {'host': '192.0.2.1'})
        asked = []

        def call(method, params):
            asked.append(method)
            if method not in results:
                raise DriverError('no answer')
            return results[method]

        d._call = call
        return d, asked

    def test_the_mode_is_read_when_the_status_stays_silent(self):
        d, _ = self.replies(**{'ES.GetMode': {'mode': 'Passive', 'bat_soc': 61, 'ongrid_power': -298}})
        self.assertEqual({k: d.read()[k] for k in ('soc', 'w', 'temp')}, {'soc': 61, 'w': 298, 'temp': None})

    def test_a_status_of_only_zeros_is_no_reading(self):
        zeros = {'bat_soc': 0, 'ongrid_power': 0, 'offgrid_power': 0}
        mode = {'bat_soc': 61, 'ongrid_power': 0}
        self.assertEqual(self.replies(**{'ES.GetStatus': zeros, 'ES.GetMode': mode})[0].read()['soc'], 61)
        with self.assertRaisesRegex(DriverError, 'only zeros'):
            self.replies(**{'ES.GetStatus': zeros, 'ES.GetMode': zeros})[0].read()

    def test_solar_on_the_battery_itself_does_not_count_as_charging_from_the_house(self):
        # Venus A or D: the panels give 900 W, 300 W of it goes to the house
        es = {'bat_soc': 50, 'bat_power': 600, 'pv_power': 900, 'ongrid_power': 300}
        self.assertEqual(self.replies(**{'ES.GetStatus': es})[0].read()['w'], -300)
        self.assertEqual(self.replies(**{'ES.GetStatus': es | {'pv_power': 0}})[0].read()['w'], 600)

    def test_the_temperature_is_not_asked_every_minute(self):
        d, asked = self.replies(**{'ES.GetStatus': {'bat_soc': 50}, 'Bat.GetStatus': {'bat_temp': 19}})
        self.assertEqual([d.read()['temp'] for _ in range(3)], [19] * 3)
        self.assertEqual(asked.count('Bat.GetStatus'), 1)
        d._temp = (d._temp[0] - drivers.marstek_udp.TEMP_S - 1, 19)
        d.read()
        self.assertEqual(asked.count('Bat.GetStatus'), 2)

    def test_old_firmware_is_pointed_out(self):
        old = drivers.marstek_udp._old_firmware
        for device, ver, want in (
            ('VenusE 3.0', 148, True),
            ('VNSE3-0', 1476, True),
            ('VenusE 3.0', '150', False),
            ('VenusE', 156, True),
            ('VenusE', 1581, False),
            ('VNSD-0', 151, False),
            ('VenusE', 'x', False),
        ):
            with self.subTest(device=device, ver=ver):
                self.assertIs(old(device, ver), want)

    def test_silence_points_at_the_local_api(self):
        fake = self.fake('silent')
        self.patch(RESEND_S=0.1)
        with unittest_timeout(0.3), self.assertRaises(DriverError) as ctx:
            self.driver(fake).read()
        self.assertIn('Local API', str(ctx.exception))
        # one resend each, not more: the status, and the mode that some firmware answers when the status does not
        self.assertEqual([r['method'] for r in fake.requests], ['ES.GetStatus'] * 2 + ['ES.GetMode'] * 2)

    def test_other_source_is_ignored(self):
        fake = FakeMarstek('other_source')
        self.addCleanup(fake.close)
        d = self.driver(fake)
        with unittest_timeout(0.5), self.assertRaises(DriverError):
            d.read()


class HardeningTest(unittest.TestCase):
    def test_redirects_are_refused(self):
        other = FakeHttp({'/': {'soc': 1}})
        self.addCleanup(other.close)
        fake = FakeHttp({})
        self.addCleanup(fake.close)
        fake.routes['/ftp'] = (302, {'Location': 'ftp://127.0.0.1/x', 'Content-Length': '0'}, b'')
        fake.routes['/host'] = (302, {'Location': other.url + '/', 'Content-Length': '0'}, b'')
        for path in ('/ftp', '/host'):
            d = make('generic_http', {'read_url': fake.url + path, 'json_paths': {'soc': 'soc'}})
            with self.assertRaises(DriverError):
                d.read()
        self.assertEqual(other.requests, [])
        fake.routes['/secret'] = (
            302,
            {'Location': 'http://u:p@192.0.2.9/x?token=SECRET#f', 'Content-Length': '0'},
            b'',
        )
        with self.assertRaises(DriverError) as ctx:
            make('generic_http', {'read_url': fake.url + '/secret', 'json_paths': {'soc': 'soc'}}).read()
        self.assertIn('http://192.0.2.9/x', str(ctx.exception))
        self.assertNotIn('SECRET', str(ctx.exception))
        self.assertNotIn('u:p@', str(ctx.exception))
        p1 = make('homewizard_p1', {'host': fake.url[len('http://') :]})
        fake.routes['/api/v1/data'] = (302, {'Location': other.url + '/', 'Content-Length': '0'}, b'')
        with self.assertRaises(DriverError):
            p1.read()
        self.assertEqual(other.requests, [])

    def test_http_500_and_non_json(self):
        fake = FakeHttp(
            {
                '/500': (500, {'Content-Length': '2'}, b'no'),
                '/text': (200, {'Content-Length': '5'}, b'hello'),
                '/api/v1/data': (200, {'Content-Length': '5'}, b'hello'),
            }
        )
        self.addCleanup(fake.close)
        for path in ('/500', '/text'):
            with self.assertRaises(DriverError):
                make('generic_http', {'read_url': fake.url + path, 'json_paths': {'w': 'w'}}).read()
        with self.assertRaises(DriverError):
            make('homewizard_p1', {'host': fake.url[len('http://') :]}).read()

    def test_dotted_path_digits_and_non_finite(self):
        self.assertIsNone(drivers.dig({'a': [1]}, 'a.\u00b2'))
        self.assertEqual(drivers.dig({'a': [5]}, 'a.0'), 5)
        self.assertIsNone(drivers.number(float('nan')))
        self.assertIsNone(drivers.number(float('inf')))
        fake = FakeHttp({'/s': {'p': 1e999}})  # json.dumps writes Infinity
        self.addCleanup(fake.close)
        d = make('generic_http', {'read_url': fake.url + '/s', 'json_paths': {'w': 'p'}})
        self.assertIsNone(d.read()['w'])
        self.assertIsNone(drivers.number(10**400))
        huge = FakeHttp(
            {'/h': (200, {'Content-Length': str(len(b'{"p": ' + b'9' * 400 + b'}'))}, b'{"p": ' + b'9' * 400 + b'}')}
        )
        self.addCleanup(huge.close)
        d = make('generic_http', {'read_url': huge.url + '/h', 'json_paths': {'w': 'p'}})
        self.assertIsNone(d.read()['w'])
        self.assertEqual(drivers.to_watt(100000), 100000)

    def test_bad_watt_values(self):
        fake = FakeHttp({})
        self.addCleanup(fake.close)
        g = make('generic_http', {'read_url': fake.url + '/s', 'write_url': fake.url + '/w', 'write_body': '{watt}'})
        m = FakeMarstek()
        self.addCleanup(m.close)
        b = make('marstek_udp', {'host': '127.0.0.1', 'port': m.port})
        for bad in (float('nan'), float('inf'), -float('inf'), 'x', None, True, 10**400, -(10**400), 1e308, 100001):
            for d in (g, b):
                with self.assertRaises(DriverError):
                    d.set_power(bad)
        self.assertEqual(fake.requests, [])
        self.assertEqual(m.requests, [])

    def test_construction_checks(self):
        with self.assertRaises(DriverError):
            make('generic_http', {'read_url': 'http://127.0.0.1/x', 'json_paths': {'bogus': 'a'}})
        with self.assertRaises(DriverError):
            make('generic_http', {'read_url': 'http://127.0.0.1/x', 'role': 'meter', 'json_paths': {'soc': 'a'}})
        for host in ('a/b', 'a?x', 'a#x', 'u@h', 'a b', ''):
            with self.assertRaises(DriverError):
                make('homewizard_p1', {'host': host})


class ScrubTest(unittest.TestCase):
    def test_scrub(self):
        text = "GET http://u:p@10.0.0.5:8080/x?token=SECRET#frag failed; also 'https://h/a?k=v' and plain words"
        self.assertEqual(drivers.scrub(text), "GET http://10.0.0.5:8080/x failed; also 'https://h/a' and plain words")
        self.assertEqual(drivers.scrub('no url here'), 'no url here')


class MarstekHardeningTest(unittest.TestCase):
    def test_stale_garbage_and_error_replies(self):
        for mode in ('stale', 'garbage'):
            fake = FakeMarstek(mode)
            self.addCleanup(fake.close)
            r = make('marstek_udp', {'host': '127.0.0.1', 'port': fake.port}).read()
            self.assertEqual(r['soc'], 55, mode)
        fake = FakeMarstek('error')
        self.addCleanup(fake.close)
        with self.assertRaises(DriverError) as ctx:
            make('marstek_udp', {'host': '127.0.0.1', 'port': fake.port}).read()
        self.assertIn('Method not found', str(ctx.exception))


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
