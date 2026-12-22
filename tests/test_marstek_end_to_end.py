"""The whole chain for a home with two Marstek Venus E and no Homey: the wizard's profile over HTTP, the real server,
the real bridge and its drivers, against fake devices that behave as a Venus E 3.0 on firmware 148 is reported to
behave (no bat_power, counters at 0, 16-bit request ids, deaf for a while after each reply) and a fake P1 meter."""

import base64
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from bridge.__main__ import Bridge  # noqa: E402
from bridge.drivers import marstek_udp  # noqa: E402
from bridge.protocol import Container  # noqa: E402
from bridge.state import State  # noqa: E402
from planner import sources  # noqa: E402

DEAF_S = 0.15


class Venus:
    """A Venus E 3.0, firmware 148. ``w``: the battery power, + = charging; a passive command sets it."""

    def __init__(self, soc):
        self.soc, self.w, self.mode, self.commands, self.dropped = soc, 0, 'Auto', [], 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.deaf_until = 0.0
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                raw, addr = self.sock.recvfrom(65535)
            except OSError:
                return
            if time.monotonic() < self.deaf_until:
                self.dropped += 1
                continue
            request = json.loads(raw)
            reply = {'id': request['id'] % 65536, 'src': 'VenusE-test', 'result': self.answer(request)}
            self.sock.sendto(json.dumps(reply).encode(), addr)
            self.deaf_until = time.monotonic() + DEAF_S

    def answer(self, request):
        if request['method'] == 'ES.GetStatus':
            return {
                'id': 0,
                'bat_soc': self.soc,
                'bat_cap': 5120,
                'pv_power': 0,
                'ongrid_power': -self.w,
                'offgrid_power': 0,
                'total_pv_energy': 0,
                'total_grid_output_energy': 0,
                'total_grid_input_energy': 0,
                'total_load_energy': 0,
            }
        if request['method'] == 'Bat.GetStatus':
            return {'id': 0, 'soc': self.soc, 'bat_temp': 21.0, 'charg_flag': True, 'dischrg_flag': True}
        if request['method'] == 'ES.SetMode':
            cfg = request['params']['config']
            self.mode = cfg['mode']
            self.w = -cfg['passive_cfg']['power']  # negative = charging, as measured by several users
            self.commands.append(self.w)
            return {'id': 0, 'set_result': True}
        return {}


class P1(ThreadingHTTPServer):
    def __init__(self, house_w, batteries):
        meter = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                net = meter.house_w + sum(b.w for b in batteries)
                data = {
                    'active_power_w': net,
                    'active_current_l1_a': net / 230,
                    'active_current_l2_a': 0.4,
                    'active_current_l3_a': 0.2,
                    'total_power_import_kwh': 1234.5,
                    'total_power_export_kwh': 67.8,
                }
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        super().__init__(('127.0.0.1', 0), Handler)
        self.house_w = house_w
        threading.Thread(target=self.serve_forever, daemon=True).start()


class TwoMarsteks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        for patch in (
            unittest.mock.patch.multiple(
                conf, DB_PAD=os.path.join(folder, 'e2e.db'), WACHTWOORD='geheim', TOKEN='tok', TOKEN_FROM_ENV=True
            ),
            unittest.mock.patch.multiple(marstek_udp, QUIET_S=DEAF_S * 1.5, SOURCE_PORT=0),
            # no internet in a test: a fixed tariff needs no prices, the weather is simply missing
            unittest.mock.patch.object(sources.urllib.request, 'urlopen', side_effect=OSError('offline')),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        storage.init_db()
        api._contact_at = None
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        self.b1, self.b2 = Venus(60), Venus(40)
        self.p1 = P1(900, [self.b1, self.b2])
        for close in (
            self.httpd.server_close,
            self.httpd.shutdown,
            self.p1.server_close,
            self.p1.shutdown,
            self.b1.sock.close,
            self.b2.sock.close,
        ):
            self.addCleanup(close)
        self.state = os.path.join(folder, 'bridge.json')

    def call(self, path, body=None):
        headers = {
            'Content-Type': 'application/json',
            'X-Laadplanner': '1',
            'Authorization': 'Basic ' + base64.b64encode(b'x:geheim').decode(),
        }
        request = urllib.request.Request(self.url + path, json.dumps(body).encode() if body else None, headers)
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as r:
            return json.loads(r.read())

    def bridge(self, live):
        return Bridge(Container(self.url, 'tok'), State(self.state), live=live, version='test')

    def tick(self, bridge):
        bridge.last_step_quarter = None  # every tick here is a new step
        return bridge.tick(datetime.now(UTC))

    def install(self):
        """What the wizard does, in its order."""
        self.assertTrue(self.call('/api/wizard')['tonen'])
        self.call('/api/wizard', {'stap': 'koppeling'})
        view = self.call('/api/wizard', {'route': 'bridge', 'accu': 'marstek-venus-e'})
        preset = view['accus'][0]
        batteries = [
            {'name': n, 'min_pct': preset['min_pct'], 'capacity_kwh': preset['capacity_kwh'], 'max_w': 2500}
            for n in ('accu-1', 'accu-2')
        ]
        profile = {'batteries': batteries, 'hardware_min_pct': 12, 'main_fuse_a': 25, 'price_source': 'vast'}
        self.call('/api/instellingen', {'profiel': profile})
        self.call('/api/wizard', {'stap': 'verbinden'})
        devices = {
            'meter': {'driver': 'homewizard_p1', 'settings': {'host': f'127.0.0.1:{self.p1.server_address[1]}'}},
            'zon': [],
            'accus': [
                {'naam': n, 'driver': 'marstek_udp', 'settings': {'host': '127.0.0.1', 'port': b.port}}
                for n, b in (('accu-1', self.b1), ('accu-2', self.b2))
            ],
        }
        self.call('/api/v1/bridge', devices)
        return devices

    def checks(self):
        found = self.call('/api/status')['controles']
        return {c['id'] + (':' + c['naam'] if c['id'] == 'accu' else ''): c for c in found}

    def test_from_the_wizard_to_batteries_that_follow_the_house(self):
        bridge = self.bridge(live=True)
        self.tick(bridge)  # the bridge reports before anything is configured
        self.assertIsNotNone(self.call('/api/bridge')['bridge_gezien'])
        self.install()
        # the first batteries: measured in the same quarter, so the wizard's last screen fills within a minute
        quarter = bridge.last_step_quarter
        self.assertIn('container', bridge.tick(datetime.now(UTC)))
        self.assertIsNotNone(quarter)
        self.assertEqual(self.checks()['accu:accu-1']['staat'], 'ok')

        # the test button reads the battery as this firmware answers
        settings = {'host': '127.0.0.1', 'port': self.b1.port}
        self.b1.w = 740
        job = {'soort': 'test', 'slot': 'accus', 'naam': 'accu-1', 'driver': 'marstek_udp', 'settings': settings}
        job_id = self.call('/api/bridge/job', job)['id']
        self.assertTrue(bridge.poll_job())
        result = self.call(f'/api/bridge/job?id={job_id}')['resultaat']
        self.assertTrue(result['ok'], result)
        self.assertEqual((result['lezing']['soc'], result['lezing']['w']), (60, 740))
        self.assertEqual(result['lezing']['temp'], 21)
        self.b1.w = 0

        # 1. the wizard left steering on trial: even a bridge that was started live commands nothing
        summary = self.tick(bridge)
        self.assertIn('container', summary)
        self.assertEqual(self.b1.commands + self.b2.commands, [])
        checks = self.checks()
        for name in ('script', 'meter', 'accu:accu-1', 'accu:accu-2'):
            self.assertEqual(checks[name]['staat'], 'ok', checks)
        self.assertEqual(checks['accu:accu-1']['soc'], 60)
        self.assertEqual(checks['script'].get('link'), 'bridge')

        # 2. live, charging by hand: the batteries charge, within the main fuse
        self.call('/api/wizard', {'klaar': True})
        self.call('/api/sturing', {'sturen': True, 'strategie': 'nul_op_de_meter'})
        until = datetime.fromtimestamp(time.time() + 3600, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.call('/api/sturing', {'override': {'actie': 'LADEN', 'tot': until}})
        self.tick(bridge)
        self.assertGreater(self.b1.w + self.b2.w, 1000)
        self.assertLessEqual((self.p1.house_w + self.b1.w + self.b2.w) / 230, 25 * 0.9 + 0.1)

        # 3. zero on the meter: they deliver what the house draws, not more
        self.call('/api/sturing', {'override': None})
        self.tick(bridge)
        self.tick(bridge)
        delivered = -(self.b1.w + self.b2.w)
        self.assertGreater(delivered, 0.7 * self.p1.house_w)
        self.assertLessEqual(delivered, self.p1.house_w)

        # 4. back to trial from the dashboard: no command any more
        self.call('/api/sturing', {'sturen': False})
        self.tick(bridge)
        sent = len(self.b1.commands) + len(self.b2.commands)
        self.tick(bridge)
        self.assertEqual(len(self.b1.commands) + len(self.b2.commands), sent)
        self.assertEqual((self.b1.dropped, self.b2.dropped), (0, 0))  # never asked while the battery is deaf

    def test_a_battery_at_its_reserve_does_not_deliver_and_a_silent_one_stops_nothing(self):
        self.install()
        self.call('/api/sturing', {'sturen': True, 'strategie': 'nul_op_de_meter'})
        self.b1.soc = 12
        bridge = self.bridge(live=True)
        self.tick(bridge)
        self.assertGreaterEqual(self.b1.w, 0)
        self.assertLess(self.b2.w, 0)
        self.b1.sock.close()
        with unittest.mock.patch.object(marstek_udp, 'TIMEOUT_S', 0.3):
            before = len(self.b2.commands)
            self.tick(bridge)
        self.assertGreater(len(self.b2.commands), before)


if __name__ == '__main__':
    unittest.main()
