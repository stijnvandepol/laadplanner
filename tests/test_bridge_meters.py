"""The meter drivers against devices that answer as the makers' documents and published captures say. No real device."""

import contextlib
import json
import socket
import threading
import unittest
import unittest.mock
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bridge.drivers import DriverError, make, marstek_ct, p1_telegram
from bridge.drivers.lan import phases_of

FIXTURES = Path(__file__).parent / 'fixtures' / 'meters'
READ_AT = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


class FakeCt:
    """A CT that is as strict as the firmware is said to be: whole packet, right checksum, its own type."""

    def __init__(self, kind='HME-3', values=(682, 632, -649, 665), counters=(10_000_000, 20_000_000, 500, 1500), **odd):
        self.kind, self.values, self.counters, self.odd = kind, values, counters, odd
        self.requests = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    @staticmethod
    def pack(fields):
        body = '|' + '|'.join(str(f) for f in fields)
        length = len(body) + 5
        while length != len(body) + 5 + len(str(length)):
            length = len(body) + 5 + len(str(length))
        raw = f'\x01\x02{length}{body}\x03'.encode()
        check = 0
        for b in raw:
            check ^= b
        return raw + f'{check:2X}'.encode()  # capitals, and a space for a small value

    def serve(self):
        with contextlib.suppress(OSError):
            while True:
                raw, addr = self.sock.recvfrom(4096)
                check = 0
                for b in raw[:-2]:
                    check ^= b
                length, *f = raw[2:-3].decode().split('|')
                assert raw[:2] == b'\x01\x02' and raw[-3] == 3 and int(length) == len(raw)
                assert int(raw[-2:], 16) == check and f[3] == '000000000000'
                self.requests.append(f)
                if f[2] != self.kind:
                    continue
                own = [self.kind, self.odd.get('mac', '009b01020304'), f[0], self.odd.get('to', f[1]), *self.values]
                reply = self.pack([*own, 1, 0, 0, 0, -61, 7, *[0] * 10, *self.counters])
                if self.odd.get('noise'):
                    self.sock.sendto(b'Hello', addr)
                    self.sock.sendto(reply[:-1] + b'z', addr)
                self.sock.sendto(reply, addr)


class MarstekCt(unittest.TestCase):
    def setUp(self):
        patch = unittest.mock.patch.object(marstek_ct, 'TRY_S', 0.15)
        patch.start()
        self.addCleanup(patch.stop)

    def meter(self, *args, **kwargs):
        ct = FakeCt(*args, **kwargs)
        self.addCleanup(ct.sock.close)
        return ct, make('marstek_ct', {'host': '127.0.0.1', 'port': ct.port})

    def test_a_ct003(self):
        ct, driver = self.meter(noise=True)
        self.assertEqual(
            driver.read(), {'net_w': 665, 'phases_a': [3.17, 2.94, -3.02], 'import_kwh': 3000, 'export_kwh': 0.2}
        )
        # no phase, no power, takes no part: the batteries that follow this meter notice nothing
        self.assertEqual(ct.requests[0][4:], ['0', '0', '0'])
        self.assertEqual(len(ct.requests), 1)

    def test_both_kinds_of_ct002_are_found_and_remembered(self):
        for kind, counters in (('TPM2-0', (5000, 0, 0, 0)), ('HME-4', ())):
            with self.subTest(kind):
                ct, driver = self.meter(kind, counters=counters)
                self.assertEqual(driver.read()['net_w'], 665)
                self.assertEqual(driver.read()['import_kwh'], 0.5 if counters else None)
                self.assertEqual(ct.requests[-2][2:3] + ct.requests[-1][2:3], [kind, kind])

    def test_without_the_p1_cable_it_is_no_reading(self):
        _, driver = self.meter(values=(0, 0, 0, 0), counters=(0, 0, 0, 0))
        with self.assertRaisesRegex(DriverError, 'P1 port'):
            driver.read()

    def test_a_meter_without_power_per_phase_gives_no_phases(self):
        _, driver = self.meter(values=(0, 0, 0, 1800))
        self.assertEqual(driver.read()['phases_a'], [None] * 3)

    def test_answers_that_do_not_count(self):
        for odd in ({'to': 'aabbccddeeff'}, {'mac': '000000000000'}):  # for a battery; from an imitation
            with self.subTest(odd):
                _, driver = self.meter(**odd)
                with self.assertRaisesRegex(DriverError, 'did not answer'):
                    driver.read()

    def test_search(self):
        ct, _ = self.meter()
        with unittest.mock.patch.multiple(marstek_ct, BROADCAST='127.0.0.1', PORT=ct.port, DISCOVER_S=0.4):
            found = marstek_ct.MarstekCt.discover()
        self.assertEqual(found, [{'naam': 'Marstek CT003', 'host': '127.0.0.1', 'info': 'HME-3'}])


class Telegram(unittest.TestCase):
    def setUp(self):
        self.raw = (FIXTURES / 'dsmr5.txt').read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        body = self.raw[: self.raw.rindex(b'!') + 1]
        self.whole = body + f'{p1_telegram.crc16(body):04X}\r\n'.encode()

    def test_checksum(self):
        self.assertEqual(p1_telegram.crc16(b'123456789'), 0xBB3D)  # the published check value of CRC-16/ARC
        self.assertIsNone(p1_telegram.cut(self.whole.replace(b'00.900', b'09.900')))

    def test_the_figures(self):
        found = p1_telegram.reading(p1_telegram.cut(b'half of one!12\r\n' + self.whole), READ_AT)
        # phase 2 delivers 1.1 kW (5 A); phase 1 says 2 A but takes 500 W: the larger counts
        self.assertEqual(
            found, {'net_w': -200, 'phases_a': [2.33, -5.12, 1.86], 'import_kwh': 3000.5, 'export_kwh': 1500.0}
        )

    def test_an_old_telegram_is_refused(self):
        with self.assertRaisesRegex(DriverError, 'P1 cable'):
            p1_telegram.reading(self.whole, READ_AT.replace(hour=10))
        summer = self.whole.replace(b'261223100000W', b'260723110000S')
        p1_telegram.reading(summer, datetime(2026, 7, 23, 9, 1, tzinfo=UTC))

    def test_an_old_meter_without_phases_or_checksum(self):
        text = b'/KMP5\r\n\r\n1-0:1.8.1(00100.000*kWh)\r\n1-0:1.8.2(00050.000*kWh)\r\n'
        text += b'1-0:1.7.0(0001.01*kW)\r\n1-0:2.7.0(0000.00*kW)\r\n!\r\n'
        found = p1_telegram.reading(p1_telegram.cut(text))
        self.assertEqual((found['net_w'], found['phases_a'], found['import_kwh']), (1010, [None] * 3, 150))

    def test_from_a_stream_in_pieces(self):
        server = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(server.close)

        def serve():
            con = server.accept()[0]
            with con, contextlib.suppress(OSError):
                data = self.whole[200:] + self.whole  # connected halfway a telegram
                for i in range(0, len(data), 97):
                    con.sendall(data[i : i + 97])
                threading.Event().wait(2)

        threading.Thread(target=serve, daemon=True).start()
        driver = make('p1_telegram', {'address': f'127.0.0.1:{server.getsockname()[1]}'})
        with unittest.mock.patch.object(p1_telegram, 'STALE_S', 10**10):
            self.assertEqual(driver.read()['net_w'], -200)

    def test_addresses(self):
        for good in ('192.0.2.1:82', 'p1.local:23', 'http://192.0.2.1/api/v2/sm/telegram'):
            make('p1_telegram', {'address': good})
        for bad in ('', '192.0.2.1', 'x:0', 'x:99999', 'ftp://x/y', 'http://', 'x:8²', 'http://a b'):
            with self.subTest(bad), self.assertRaises(DriverError):
                make('p1_telegram', {'address': bad})


class HttpMeters(unittest.TestCase):
    def device(self, pages):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                page = pages.get(self.path)
                body = page if isinstance(page, bytes) else json.dumps(page).encode()
                self.send_response(404 if page is None else 200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'127.0.0.1:{server.server_address[1]}'

    def read(self, driver, pages, **settings):
        return make(driver, settings or {'host': self.device(pages)}).read()

    def test_youless(self):
        energy = [{'tm': 1719966932, 'net': 9194.1, 'pwr': -218, 'p1': 4703.5, 'p2': 4490.6, 'n1': 0.029, 'n2': 0.0}]
        phases = {'tr': 2, 'i1': 1.0, 'i2': 2.0, 'i3': 1.0, 'v1': 233.9, 'l1': 50, 'l2': 199, 'l3': -218}
        found = self.read('youless', {'/e': energy, '/f': phases})
        self.assertEqual((found['net_w'], found['phases_a']), (-218, [1.0, 2.0, -1.01]))
        self.assertAlmostEqual(found['import_kwh'], 9194.1)
        self.assertEqual(self.read('youless', {'/e': energy})['phases_a'], [None] * 3)  # firmware before 1.5
        with self.assertRaisesRegex(DriverError, 'LS120'):
            self.read('youless', {'/e': [{}]})

    def test_shelly_pro(self):
        em = {'id': 0, 'total_act_power': 2484.8, 'total_current': 11.1}
        em |= {'a_current': 4.03, 'b_current': 4.0, 'c_current': 3.05}
        em |= {'a_act_power': 951.2, 'b_act_power': -951.1, 'c_act_power': 582.5}
        pages = {'/rpc/EM.GetStatus?id=0': em, '/rpc/EMData.GetStatus?id=0': {'total_act': 12500, 'total_act_ret': 500}}
        want = {'net_w': 2484.8, 'phases_a': [4.42, -4.42, 3.05], 'import_kwh': 12.5, 'export_kwh': 0.5}
        self.assertEqual(self.read('shelly_em', pages), want)
        del pages['/rpc/EMData.GetStatus?id=0']
        self.assertIsNone(self.read('shelly_em', pages)['import_kwh'])

    def test_first_shelly_3em(self):
        meters = [
            {'power': p, 'current': 2.5, 'is_valid': True, 'total': 1000, 'total_returned': 10} for p in (1, 2, -3)
        ]
        found = self.read('shelly_em', {'/status': {'emeters': meters, 'total_power': 0}})
        self.assertEqual((found['net_w'], found['phases_a']), (0, [2.5, 2.5, -2.5]))
        self.assertEqual((found['import_kwh'], found['export_kwh']), (3, 0.03))
        meters[1]['is_valid'] = False
        for wrong in ({'emeters': meters}, {'emeters': meters[:2]}, {'meters': []}):
            with self.assertRaises(DriverError):
                self.read('shelly_em', {'/status': wrong})

    def test_slimmelezer_old_and_new_paths(self):
        def sensor(value, unit):
            return {'id': 'x', 'value': value, 'state': f'{value} {unit}'}

        pages = {
            '/sensor/power_consumed': sensor(0.312, 'kW'),
            '/sensor/power_produced': sensor(0.0, 'kW'),
            '/sensor/current_phase_1': sensor(1, 'A'),
            '/sensor/energy_consumed_tariff_1': sensor(100.5, 'kWh'),
            '/sensor/energy_consumed_tariff_2': sensor(200, 'kWh'),
        }
        want = {'net_w': 312, 'phases_a': [1, None, None], 'import_kwh': 300.5, 'export_kwh': None}
        self.assertEqual(self.read('esphome_p1', pages), want)
        new = {'/sensor/Power%20Consumed': sensor(0, 'W'), '/sensor/Power%20Produced': sensor(950, 'W')}
        self.assertEqual(self.read('esphome_p1', new)['net_w'], -950)
        with self.assertRaisesRegex(DriverError, 'web server'):
            self.read('esphome_p1', {})

    def test_what_is_no_answer_is_an_error_not_a_reading(self):
        for driver in ('youless', 'shelly_em', 'esphome_p1'):
            for path in ('/e', '/rpc/EM.GetStatus?id=0', '/sensor/power_consumed'):
                pages = {path: b'<html>login</html>'}
                with self.subTest(driver=driver, path=path), self.assertRaises(DriverError):
                    self.read(driver, pages)
            with self.assertRaises(DriverError):
                make(driver, {'host': 'http://x/y'})


class Phases(unittest.TestCase):
    def test_the_larger_of_current_and_power_with_the_direction(self):
        self.assertEqual(phases_of(0, [1, 5, None], [2150, -215, None]), [10, -5, None])

    def test_zero_everywhere(self):
        self.assertEqual(phases_of(40, [0, 0, 0], [0, 0, 0]), [0, 0, 0])
        self.assertEqual(phases_of(2300, [0, 0, 0], [None] * 3), [None] * 3)


if __name__ == '__main__':
    unittest.main()
