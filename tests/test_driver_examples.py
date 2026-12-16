"""The example drivers in docs/examples load through the real loader and pass the logic of ``bridge.check``."""

import contextlib
import http.client
import io
import json
import sys
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))

from bridge import check  # noqa: E402
from bridge.drivers import custom  # noqa: E402

EXAMPLES = ROOT / 'docs' / 'examples'
STATUS = {'power_w': 420, 'currents_a': [1.8, 0.2, 0.2], 'import_kwh': 1234.5, 'export_kwh': 321.0}


class _Status(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(STATUS).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def run_check(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = check.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ExampleDrivers(unittest.TestCase):
    def test_both_load_with_the_real_loader(self):
        for file, name, role in (
            ('driver_template.py', 'driver_template', 'battery'),  # no NAME: the file name
            ('demo_meter.py', 'demo_meter', 'meter'),
        ):
            with self.subTest(file=file):
                loaded, cls = custom.load_file(EXAMPLES / file)
                self.assertEqual(loaded, name)
                self.assertEqual(cls.ROLE, role)
                self.assertFalse(cls.TESTED)

    def test_template_passes_check_and_reports_unknowns(self):
        code, out, err = run_check(str(EXAMPLES / 'driver_template.py'), 'host=192.0.2.1')
        self.assertEqual(code, 0, err)
        self.assertIn('driver driver_template: role battery', out)
        self.assertIn('"soc": null', out)

    def test_template_never_commands(self):
        _, cls = custom.load_file(EXAMPLES / 'driver_template.py')
        with self.assertRaises(custom.DriverError):
            cls({'host': '192.0.2.1'}).set_power(100)

    def test_demo_meter_passes_check_against_a_local_fake(self):
        server = HTTPServer(('127.0.0.1', 0), _Status)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            code, out, err = run_check(str(EXAMPLES / 'demo_meter.py'), f'host=127.0.0.1:{server.server_port}')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)
        self.assertEqual(code, 0, err)
        self.assertIn('driver demo_meter: role meter', out)
        self.assertIn('"net_w": 420', out)

    def test_demo_meter_reports_a_garbled_answer_as_its_own_error(self):
        _, cls = custom.load_file(EXAMPLES / 'demo_meter.py')
        driver = cls({'host': '192.0.2.1'})
        inner = driver._inner
        opener = unittest.mock.Mock()
        opener.open.side_effect = http.client.BadStatusLine('garbage')
        with (
            unittest.mock.patch.dict(type(inner).read.__globals__, {'OPENER': opener}),
            self.assertRaises(custom.DriverError) as ctx,
        ):
            driver.read()
        self.assertIn('meter not reachable', str(ctx.exception))

    def test_demo_meter_unreachable_fails_check(self):
        code, _, err = run_check(str(EXAMPLES / 'demo_meter.py'), 'host=127.0.0.1:9')
        self.assertEqual(code, 1)
        self.assertIn('read failed', err)


if __name__ == '__main__':
    unittest.main()
