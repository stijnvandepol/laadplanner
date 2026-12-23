"""Homey and the battery brands against devices that answer as the makers' documents and code say. No real device."""

import contextlib
import json
import socket
import struct
import threading
import unittest
import urllib.parse
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bridge.drivers import DriverError, indevolt, make
from bridge.drivers.homey import HomeyBattery, HomeyMeter


class Fake:
    """An HTTP device: ``answer(method, path, body)`` gives (status, data); every request is kept."""

    def __init__(self, case, answer):
        self.requests = []
        self.headers = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.serve()

            do_POST = do_PUT = do_GET

            def serve(self):
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                body = json.loads(raw) if raw else None
                fake.requests.append((self.command, self.path, body))
                fake.headers.append(self.headers.get('Authorization'))
                status, data = answer(self.command, self.path, body)
                out = json.dumps(data).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        self.host = f'127.0.0.1:{server.server_address[1]}'

    def writes(self):
        return [(path, body) for method, path, body in self.requests if method != 'GET']


def cap(value, age=1):
    at = datetime.now(UTC) - timedelta(seconds=age)
    return {'value': value, 'lastUpdated': at.isoformat().replace('+00:00', 'Z')}


METER_ID, BATTERY_ID = 'aaaaaaaa-meter', 'bbbbbbbb-battery'


def homey_devices(meter_age=1, **battery):
    caps = {'measure_battery': cap(61, 7200), 'measure_power': cap(-300), 'target_power': cap(0)}
    caps |= {'target_power_mode': cap('device'), 'meter_power.charged': cap(100), 'meter_power.discharged': cap(80)}
    meter = {'measure_power': cap(-500, meter_age), 'measure_current.l1': cap(2.5), 'measure_current.l2': cap(1)}
    meter |= {'measure_power.l1': cap(-575), 'meter_power.consumed': cap(10), 'meter_power.returned': cap(3)}
    return {
        METER_ID: {'id': METER_ID, 'name': 'P1', 'class': 'sensor', 'capabilitiesObj': meter},
        BATTERY_ID: {
            'id': BATTERY_ID,
            'name': 'Thuisaccu',
            'class': 'battery',
            'capabilitiesObj': caps | battery,
        },
    }


class Homey(unittest.TestCase):
    def homey(self, devices):
        def answer(method, path, body):
            if method == 'PUT':
                return 200, {}
            key = path.rstrip('/').rsplit('/', 1)[-1]
            return 200, devices.get(key, devices) if key != 'device' else devices

        return Fake(self, answer)

    def device(self, fake, kind, ident, **more):
        return make(kind, {'host': fake.host, 'api_key': 'geheime-sleutel', 'device': ident, **more})

    def test_meter(self):
        fake = self.homey(homey_devices())
        found = self.device(fake, 'homey_meter', METER_ID).read()
        self.assertEqual((found['net_w'], found['phases_a']), (-500, [-2.67, 1, None]))
        self.assertEqual((found['import_kwh'], found['export_kwh']), (10, 3))
        self.assertEqual(fake.headers, ['Bearer geheime-sleutel'])

    def test_a_meter_that_homey_stopped_updating_is_refused(self):
        fake = self.homey(homey_devices(meter_age=600))
        with self.assertRaisesRegex(DriverError, 'no new value'):
            self.device(fake, 'homey_meter', METER_ID).read()

    def test_battery_takes_over_and_hands_back(self):
        fake = self.homey(homey_devices())
        battery = self.device(fake, 'homey_battery', BATTERY_ID)
        self.assertEqual(battery.read()['w'], -300)
        battery.set_power(-800)
        path = f'/api/manager/devices/device/{BATTERY_ID}/capability/'
        self.assertEqual(
            fake.writes(), [(path + 'target_power_mode', {'value': 'homey'}), (path + 'target_power', {'value': -800})]
        )

    def test_handing_back(self):
        for mode, writes in (('homey', 1), ('device', 0)):
            with self.subTest(mode):
                fake = self.homey(homey_devices(target_power_mode=cap(mode)))
                self.device(fake, 'homey_battery', BATTERY_ID).release()
                self.assertEqual([b for _, b in fake.writes()], [{'value': 'device'}] * writes)

    def test_what_cannot_be_done_says_so(self):
        devices = homey_devices()
        del devices[BATTERY_ID]['capabilitiesObj']['target_power']
        fake = self.homey(devices)
        with self.assertRaisesRegex(DriverError, 'target_power'):
            self.device(fake, 'homey_battery', BATTERY_ID).set_power(500)
        devices[BATTERY_ID]['available'] = False
        with self.assertRaisesRegex(DriverError, 'not available'):
            self.device(fake, 'homey_battery', BATTERY_ID).read()

    def test_an_old_battery_power_is_not_believed(self):
        for age, watt, want in ((600, 2000, None), (600, 0, 0), (5, 2000, 2000)):
            with self.subTest(age=age, watt=watt):
                fake = self.homey(homey_devices(measure_power=cap(watt, age)))
                self.assertEqual(self.device(fake, 'homey_battery', BATTERY_ID).read()['w'], want)

    def test_a_power_from_before_the_order_is_not_believed(self):
        fake = self.homey(homey_devices(measure_power=cap(2000, 20)))
        battery = self.device(fake, 'homey_battery', BATTERY_ID)
        battery.set_power(0)
        self.assertIsNone(battery.read()['w'])

    def test_a_mode_the_battery_does_not_have(self):
        mode = cap('homey') | {'values': [{'id': 'homey'}, {'id': 'self_use'}]}
        fake = self.homey(homey_devices(target_power_mode=mode))
        with self.assertRaisesRegex(DriverError, 'self_use'):
            self.device(fake, 'homey_battery', BATTERY_ID).set_auto()

    def test_a_broken_key_is_not_repeated_in_the_error(self):
        with self.assertRaises(DriverError) as ctx:
            HomeyBattery.discover({'host': '127.0.0.1:9', 'api_key': 'SECRET\nKEY'})
        self.assertNotIn('SECRET', str(ctx.exception))

    def test_search_lists_the_devices_that_fit(self):
        fake = self.homey(homey_devices())
        settings = {'host': fake.host, 'api_key': 'k'}
        self.assertEqual(
            HomeyBattery.discover(settings), [{'naam': 'Thuisaccu', 'host': BATTERY_ID, 'info': 'can be controlled'}]
        )
        self.assertEqual([d['host'] for d in HomeyMeter.discover(settings)], [METER_ID])

    def test_a_wrong_key(self):
        fake = Fake(self, lambda *a: (401, {}))
        with self.assertRaisesRegex(DriverError, 'API key'):
            self.device(fake, 'homey_meter', METER_ID).read()


class Sessy(unittest.TestCase):
    def test_read_command_and_hand_back(self):
        state = {'strategy': 'POWER_STRATEGY_NOM'}

        def answer(method, path, body):
            if path.endswith('/power/status'):
                return 200, {'sessy': {'state_of_charge': 0.6, 'power': 1000}}
            if path.endswith('/energy/status'):
                return 200, {'sessy_energy': {'import_wh': 2000, 'export_wh': 1500}}
            if path.endswith('/active_strategy') and method == 'POST':
                state.update(body)
            return 200, dict(state)

        fake = Fake(self, answer)
        sessy = make('sessy', {'host': fake.host, 'user': 'U', 'password': 'p'})
        found = sessy.read()
        self.assertEqual((found['soc'], found['w'], found['geladen_kwh']), (60, -1000, 2))  # Sessy: + = delivering
        sessy.set_power(3000)  # more than it can
        sessy.set_power(-500)
        sessy.release()
        api, nom = 'POWER_STRATEGY_API', 'POWER_STRATEGY_NOM'
        self.assertEqual(
            [b for _, b in fake.writes()],
            [{'strategy': api}, {'setpoint': -2200}, {'setpoint': 500}, {'strategy': nom}],
        )
        self.assertTrue(fake.headers[0].startswith('Basic '))


class Zendure(unittest.TestCase):
    def test_read_and_command(self):
        props = {'electricLevel': 55, 'gridInputPower': 0, 'outputHomePower': 400, 'hyperTmp': 3011}
        packs = [{'maxTemp': 2981}, {'maxTemp': 2991}]  # the coldest pack counts, not the enclosure
        fake = Fake(self, lambda m, p, b: (200, {'sn': 'ABC', 'properties': props, 'packData': packs}))
        driver = make('zendure', {'host': fake.host})
        found = driver.read()
        self.assertEqual((found['soc'], found['w'], found['temp']), (55, -400, 25))
        for watt in (600, -300, 0):
            driver.set_power(watt)
        driver.release()  # it has no control of its own to go back to
        sent = [b['properties'] for _, b in fake.writes()]
        self.assertTrue(all(b['sn'] == 'ABC' for _, b in fake.writes()))
        self.assertTrue(all(p.pop('smartMode') == 1 for p in sent))  # never into the flash memory
        idle = {'acMode': 2, 'outputLimit': 0, 'inputLimit': 0}
        self.assertEqual(sent, [{'acMode': 1, 'inputLimit': 600}, {'acMode': 2, 'outputLimit': 300}, idle, idle])


class Indevolt(unittest.TestCase):
    def test_read_command_and_pause_between_requests(self):
        points = {'6000': -900, '6002': 70, '7101': 1, '9012': 21, '6006': 12.5, '6007': 10}

        def answer(method, path, body):
            return 200, points if 'GetData' in path else {'result': True}

        fake = Fake(self, answer)
        self.addCleanup(setattr, indevolt, 'GAP_S', indevolt.GAP_S)
        indevolt.GAP_S = 0.05
        host, port = fake.host.split(':')
        driver = make('indevolt', {'host': host, 'port': int(port)})
        found = driver.read()
        self.assertEqual((found['soc'], found['w'], found['temp']), (70, 900, 21))  # Indevolt: + = delivering
        driver.set_power(500)
        driver.set_power(0)
        sent = [json.loads(urllib.parse.unquote(p.split('config=')[1])) for p, _ in fake.writes() if 'SetData' in p]
        self.assertEqual([(x['t'], x['v']) for x in sent], [(47005, [4]), (47015, [1, 500, 100]), (47015, [0, 0, 0])])


class FakeModbus:
    def __init__(self, case):
        self.input = {10008: 0xFFFF, 10009: 0xFC18, 10014: 48, 10262: 0, 10263: 123, 10264: 0, 10265: 100}
        self.holding = {10064: 0}
        self.writes = []
        server = socket.create_server(('127.0.0.1', 0))
        case.addCleanup(server.close)
        self.port = server.getsockname()[1]

        def serve():
            with contextlib.suppress(OSError):
                while True:
                    con = server.accept()[0]
                    with con:
                        head = con.recv(7)
                        tid, _, size, unit = struct.unpack('>HHHB', head)
                        pdu = con.recv(size - 1)
                        answer = self.handle(pdu)
                        con.sendall(struct.pack('>HHHB', tid, 0, len(answer) + 1, unit) + answer)

        threading.Thread(target=serve, daemon=True).start()

    def handle(self, pdu):
        function, address = struct.unpack('>BH', pdu[:3])
        if function in (3, 4):
            count = struct.unpack('>H', pdu[3:5])[0]
            table = self.holding if function == 3 else self.input
            if address not in table:
                return bytes([function | 0x80, 2])
            return struct.pack(f'>BB{count}H', function, count * 2, *(table.get(address + i, 0) for i in range(count)))
        if function == 6:
            self.holding[address] = struct.unpack('>H', pdu[3:5])[0]
            self.writes.append((address, self.holding[address]))
            return pdu
        self.writes.append((address, struct.unpack('>i', pdu[6:10])[0]))
        return pdu[:5]


class Anker(unittest.TestCase):
    def test_read_command_and_hand_back(self):
        fake = FakeModbus(self)
        driver = make('anker_solix', {'host': '127.0.0.1', 'port': fake.port})
        found = driver.read()
        # Anker: + = delivering; -1000 W in the register is charging
        self.assertEqual((found['soc'], found['w'], found['geladen_kwh']), (48, 1000, 12.3))
        driver.set_power(800)
        driver.set_power(-600)
        driver.release()
        self.assertEqual(fake.writes, [(10064, 3), (10071, -800), (10071, 600), (10064, 0)])

    def test_a_refusal(self):
        fake = FakeModbus(self)
        del fake.input[10014]
        with self.assertRaisesRegex(DriverError, 'refused'):
            make('anker_solix', {'host': '127.0.0.1', 'port': fake.port}).read()


if __name__ == '__main__':
    unittest.main()
