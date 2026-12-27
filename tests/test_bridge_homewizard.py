"""The HomeWizard Plug-In Battery against a device that answers as HomeWizard's API v2 documentation says.
No real device; plain HTTP stands in for its HTTPS."""

import io
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.error
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import bridgeconf
from bridge import homewizard as pairing
from bridge.drivers import DriverError, homewizard_battery, homewizard_tls, make
from test_bridge_brands import Fake

ZERO, BOTH = 'zero', ['charge_allowed', 'discharge_allowed']


class Battery(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(homewizard_battery.HomeWizardBattery, 'SCHEME', 'http')
        patch.start()
        self.addCleanup(patch.stop)
        self.group = {'mode': ZERO, 'permissions': BOTH, 'battery_count': 2, 'power_w': -404, 'max_consumption_w': 1600}
        self.p1 = Fake(self, lambda method, path, body: (200, self.group))
        self.one, self.two = self.plugin(64, 10, 8), self.plugin(41, 5, 4)

    def plugin(self, soc, charged, delivered):
        data = {'state_of_charge_pct': soc, 'energy_import_kwh': charged, 'energy_export_kwh': delivered, 'power_w': 1}
        return Fake(self, lambda method, path, body: (200, data))

    def driver(self, **more):
        settings = {'host': self.p1.host, 'token': 'P' * 32, 'battery_host_1': self.one.host, 'battery_token_1': 'A'}
        settings |= {'battery_host_2': self.two.host, 'battery_token_2': 'B'}
        return make('homewizard_battery', settings | more)

    def test_read_takes_the_lowest_level_and_adds_the_counters(self):
        reading = self.driver().read()
        self.assertEqual((reading['soc'], reading['w']), (41, -404))
        self.assertEqual((reading['geladen_kwh'], reading['ontladen_kwh']), (15, 12))
        self.assertEqual(self.p1.headers, ['Bearer ' + 'P' * 32])
        self.assertEqual(self.two.headers, ['Bearer B'])

    def test_another_number_of_batteries_than_filled_in_counts_as_unreadable(self):
        self.group['battery_count'] = 3
        with self.assertRaisesRegex(DriverError, '3'):
            self.driver().read()

    def test_the_modes(self):
        driver = self.driver()
        for watt, sent in (
            (1600, {'mode': 'to_full'}),
            (1550, {'mode': ZERO, 'permissions': ['charge_allowed']}),
            (0, {'mode': ZERO, 'permissions': []}),
            (-800, {'mode': ZERO, 'permissions': ['discharge_allowed']}),
        ):
            with self.subTest(watt):
                driver.set_power(watt)
                self.assertEqual(self.p1.writes()[-1], ('/api/batteries', sent))
        driver.release()
        self.assertEqual(self.p1.writes()[-1][1], {'mode': ZERO, 'permissions': BOTH})
        self.assertEqual((driver.own_auto, driver.HOLDS_LAST_POWER, driver.TESTED), (True, True, False))

    def test_an_unknown_full_power_never_charges_from_the_grid(self):
        del self.group['max_consumption_w']
        self.driver().set_power(3000)
        self.assertEqual(self.p1.writes()[-1][1], {'mode': ZERO, 'permissions': ['charge_allowed']})

    def test_it_says_when_it_only_takes_surplus_and_that_it_spans_phases(self):
        driver = self.driver()
        self.assertTrue(driver.spans_phases)
        driver.set_power(1000)
        self.assertTrue(driver.surplus_only)
        driver.set_power(1600)
        self.assertFalse(driver.surplus_only)

    def test_the_container_takes_one_group_only(self):
        one = {'host': '10.0.0.2', 'token': 'A', 'battery_host_1': '10.0.0.3', 'battery_token_1': 'B'}
        item = {'driver': 'homewizard_battery', 'settings': one}
        form = {'accus': [{'naam': 'accu-1', **item}, {'naam': 'accu-2', **item}]}
        with self.assertRaisesRegex(bridgeconf.Invalid, 'één'):
            bridgeconf.clean(form, ['accu-1', 'accu-2'])

    def test_a_battery_without_its_token_is_refused(self):
        with self.assertRaises(DriverError):
            self.driver(battery_token_2='')


def der(tag, content):
    """One DER element."""
    size = len(content)
    if size < 0x80:
        return bytes([tag, size]) + content
    length = size.to_bytes((size.bit_length() + 7) // 8, 'big')
    return bytes([tag, 0x80 | len(length)]) + length + content


def der_parts(element):
    """The elements inside a DER element, each with its own tag and length."""

    def split(data):
        count = data[1] & 0x7F if data[1] & 0x80 else 0
        size = int.from_bytes(data[2 : 2 + count], 'big') if count else data[1]
        return 2 + count, 2 + count + size

    start, end = split(element)
    content, parts = element[start:end], []
    while content:
        _, stop = split(content)
        parts.append(content[:stop])
        content = content[stop:]
    return parts


@unittest.skipUnless(shutil.which('openssl'), 'openssl makes the throwaway certificates')
class Tls(unittest.TestCase):
    """A handshake with certificates like HomeWizard's: an old-style (v1) CA, the device in the common name."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.ca, self.cert = self.authority('ca'), self.dir / 'device.pem'
        self.run_openssl(
            'req',
            '-newkey',
            'rsa:2048',
            '-nodes',
            '-subj',
            r'/CN=appliance\/p1dongle\/0123456789ab',
            '-keyout',
            'device.key',
            '-out',
            'device.csr',
        )
        self.run_openssl(
            'x509',
            '-req',
            '-in',
            'device.csr',
            '-CA',
            'ca.pem',
            '-CAkey',
            'ca.key',
            '-set_serial',
            '1',
            '-days',
            '2',
            '-out',
            'device.pem',
        )

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.handle_error = lambda *args: None  # a refused handshake is what one test is about
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, self.dir / 'device.key')
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'https://127.0.0.1:{server.server_address[1]}/api'

    def run_openssl(self, *args):
        subprocess.run(['openssl', *args], cwd=self.dir, check=True, capture_output=True)

    def authority(self, name):
        self.run_openssl(
            'req',
            '-newkey',
            'rsa:2048',
            '-nodes',
            '-subj',
            f'/CN={name}',
            '-keyout',
            f'{name}.key',
            '-out',
            f'{name}.csr',
        )
        self.run_openssl(
            'x509', '-req', '-in', f'{name}.csr', '-signkey', f'{name}.key', '-days', '2', '-out', f'{name}.pem'
        )
        self.make_version_1(name)
        return self.dir / f'{name}.pem'

    def make_version_1(self, name):
        """Rewrite a self-signed certificate as X.509 v1, the kind HomeWizard's CA is.

        LibreSSL makes v1 by itself; OpenSSL 3 adds extensions, which gives a v3 certificate that is not a CA. So the
        version and the extensions are cut out and the rest is signed again.
        """
        pem = self.dir / f'{name}.pem'
        certificate = ssl.PEM_cert_to_DER_cert(pem.read_text())
        body, algorithm, _ = der_parts(certificate)
        signed = der(0x30, b''.join(part for part in der_parts(body) if part[0] not in (0xA0, 0xA3)))
        (self.dir / f'{name}.tbs').write_bytes(signed)
        self.run_openssl('dgst', '-sha256', '-sign', f'{name}.key', '-out', f'{name}.sig', f'{name}.tbs')
        signature = der(0x03, b'\0' + (self.dir / f'{name}.sig').read_bytes())
        pem.write_text(ssl.DER_cert_to_PEM_cert(der(0x30, signed + algorithm + signature)))

    def get(self, ca):
        with mock.patch.object(homewizard_tls, 'CA_FILE', ca), homewizard_tls.opener(self.url).open(self.url) as answer:
            return answer.read()

    def test_a_device_signed_by_the_ca_is_accepted(self):
        self.assertEqual(self.get(self.ca), b'{}')

    def test_the_ca_of_this_test_is_of_the_same_kind_as_homewizards(self):
        text = subprocess.run(
            ['openssl', 'x509', '-in', str(self.ca), '-noout', '-text'], check=True, capture_output=True, text=True
        ).stdout
        self.assertIn('Version: 1 ', text)

    def test_a_device_of_another_ca_is_refused(self):
        with self.assertRaises(urllib.error.URLError):
            self.get(self.authority('other'))

    def test_the_ca_of_homewizard_is_shipped(self):
        context = ssl.create_default_context(cafile=str(homewizard_tls.CA_FILE))
        names = [dict(x[0] for x in c['subject']).get('commonName') for c in context.get_ca_certs()]
        self.assertIn('Appliance Access CA', names)


class Pairing(unittest.TestCase):
    def test_waits_for_the_button_and_prints_the_token(self):
        answers = iter([(403, {'error': 'user:creation-not-enabled'}), (200, {'token': 'F' * 32})])
        device = Fake(self, lambda method, path, body: next(answers))
        out = io.StringIO()
        with mock.patch.object(pairing, 'SCHEME', 'http'), redirect_stdout(out):
            self.assertEqual(pairing.main([device.host], pause=0), 0)
        self.assertIn('F' * 32, out.getvalue())
        self.assertEqual(device.requests[0][:2], ('POST', '/api/user'))
        self.assertEqual(device.requests[0][2], {'name': 'local/laadplanner'})


if __name__ == '__main__':
    unittest.main()
