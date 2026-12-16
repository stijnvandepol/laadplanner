"""Custom drivers in the bridge loop and on the command line: the rescan of the drivers folder in the Bridge (rebuild
on change, a removed driver breaks only its device, live 0 W hold through the old driver) and ``bridge.check``.

Shares the fixture of test_bridge_custom (temp folder, patched timeouts, cleanup)."""

import io
import logging
import os
import sys
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from bridge import __main__ as entry  # noqa: E402
from bridge import check, drivers, runner  # noqa: E402
from bridge.drivers import REGISTRY, DriverError  # noqa: E402
from bridge.state import State  # noqa: E402
from test_bridge_custom import BATTERY, GOOD, NOW, Fixture, write  # noqa: E402


class FakeContainer:
    def __init__(self, routes):
        self.routes, self.gets, self.posts = routes, [], []

    def get(self, path):
        self.gets.append(path)
        return self.routes[path]

    def post(self, path, body):
        self.posts.append((path, body))
        return self.routes.get(path)


def bridge_config(driver):
    return {
        'config': {'meter': None, 'zon': [], 'accus': [{'naam': 'accu-1', 'driver': driver, 'settings': {}}]},
        'min': {'accu-1': 10},
        'max_w': {'accu-1': 800},
    }


class Rescan(Fixture):
    def setUp(self):
        super().setUp()
        handler = logging.NullHandler()  # keeps the expected warnings of these cycles off stderr
        logging.getLogger('bridge').addHandler(handler)
        self.addCleanup(logging.getLogger('bridge').removeHandler, handler)

    def bridge(self, built):
        state = State(str(Path(self.tmp.name) / 'state.json'))

        def make_drivers(config):
            built.append(runner.build_drivers(config))
            return built[-1]

        fake = FakeContainer({'/api/v1/bridge': bridge_config('my_bat'), '/api/v1/status': {'opdrachten': None}})
        return entry.Bridge(fake, state, live=False, version='9.9', make_drivers=make_drivers, drivers_dir=self.dir)

    def test_rescan_on_change_rebuilds_and_a_removed_driver_breaks_only_that_device(self):
        write(self.dir, 'my_bat.py', BATTERY)
        built = []
        bridge = self.bridge(built)
        with self.assertLogs('bridge', 'INFO'):
            bridge.tick(NOW)
        self.assertIn('my_bat', drivers.registry())
        self.assertEqual(built[-1]['accus']['accu-1'].read()['soc'], 50)
        count = len(built)
        bridge.tick(NOW + timedelta(minutes=1))  # nothing changed: no reload, no rebuild
        self.assertEqual(len(built), count)
        (self.dir / 'my_bat.py').unlink()
        write(self.dir, 'broken.py', 'def x(:\n')
        with self.assertLogs('bridge', 'WARNING') as logs:
            bridge.tick(NOW + timedelta(minutes=2))
        self.assertTrue(any('broken.py' in line for line in logs.output))
        self.assertEqual(len(built), count + 1)
        with self.assertRaises(DriverError) as ctx:
            built[-1]['accus']['accu-1'].read()
        self.assertEqual(str(ctx.exception), 'unknown driver: my_bat')
        with self.assertNoLogs('bridge', 'WARNING'):  # the same broken file is not reloaded or logged again
            bridge.tick(NOW + timedelta(minutes=3))
        self.assertEqual(len(built), count + 1)

    def test_edited_file_with_the_same_name_rebuilds(self):
        path = write(self.dir, 'my_bat.py', BATTERY)
        built = []
        bridge = self.bridge(built)
        bridge.tick(NOW)
        count = len(built)
        path.write_text(BATTERY.replace("'soc': 50", "'soc': 70"), encoding='utf-8')
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
        bridge.tick(NOW + timedelta(minutes=1))
        self.assertEqual(len(built), count + 1)
        self.assertEqual(built[-1]['accus']['accu-1'].read()['soc'], 70)

    def test_live_battery_on_a_removed_custom_driver_is_held_through_the_old_driver(self):
        text = BATTERY.replace('self.last = watt', 'type(self).calls.append(watt)')
        write(self.dir, 'my_bat.py', text.replace("ROLE = 'battery'", "ROLE = 'battery'\n    calls = []"))
        built = []
        bridge = self.bridge(built)
        bridge.live = True
        bridge.tick(NOW)  # live step (container answer invalid: fallback AUTO commands the battery)
        old = built[-1]['accus']['accu-1']
        calls = old.WRAPS.calls = []
        self.assertIn('accu-1', bridge.state.previous)
        (self.dir / 'my_bat.py').unlink()
        bridge.tick(NOW + timedelta(minutes=1))  # status minute: only the hold touches the battery
        self.assertEqual(calls, [0])
        self.assertIsInstance(built[-1]['accus']['accu-1'], runner._Broken)

    def test_without_a_folder_nothing_is_loaded(self):
        state = State(str(Path(self.tmp.name) / 'state.json'))
        fake = FakeContainer({'/api/v1/bridge': bridge_config('my_bat'), '/api/v1/status': {'opdrachten': None}})
        bridge = entry.Bridge(fake, state, live=False, version='9.9')
        bridge.tick(NOW)
        self.assertEqual(set(drivers.registry()), set(REGISTRY))

    def test_main_uses_bridge_drivers(self):
        seen = {}

        def fake_run(bridge, wait, clock=None):
            seen['dir'] = bridge.drivers_dir

        env = {
            'BRIDGE_URL': 'http://127.0.0.1:9',
            'BRIDGE_TOKEN': 't',
            'BRIDGE_STATE': str(Path(self.tmp.name) / 's.json'),
            'BRIDGE_DRIVERS': str(self.dir),
        }
        with (
            redirect_stdout(io.StringIO()),
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.object(entry, 'run', fake_run),
            unittest.mock.patch.object(entry.signal, 'signal'),
        ):
            entry.main([])
        self.assertEqual(seen['dir'], str(self.dir))
        env.pop('BRIDGE_DRIVERS')
        with (
            redirect_stdout(io.StringIO()),
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.object(entry, 'run', fake_run),
            unittest.mock.patch.object(entry.signal, 'signal'),
        ):
            os.environ.pop('BRIDGE_DRIVERS', None)
            entry.main([])
        self.assertEqual(seen['dir'], entry.DEFAULT_DRIVERS)


class Cli(Fixture):
    def run_check(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = check.main(list(args))
        return code, out.getvalue() + err.getvalue()

    def test_good_driver(self):
        path = write(self.dir, 'demo.py', GOOD)
        code, text = self.run_check(str(path), 'host=1.2.3.4', 'offset=5', 'password=hunter2')
        self.assertEqual(code, 0, text)
        self.assertIn('demo_meter', text)
        self.assertIn('meter', text)
        self.assertIn('host', text)
        self.assertIn('105', text)
        self.assertNotIn('hunter2', text)

    def test_failing_drivers_exit_1(self):
        bad = write(self.dir, 'bad.py', 'def x(:\n')
        code, text = self.run_check(str(bad))
        self.assertEqual(code, 1)
        self.assertIn('SyntaxError', text)
        good = write(self.dir, 'demo.py', GOOD)
        code, text = self.run_check(str(good))  # no host: the constructor refuses
        self.assertEqual(code, 1)
        self.assertIn('host is required', text)
        crash = write(
            self.dir,
            'crash.py',
            'from bridge.drivers import Driver\nclass X(Driver):\n    def read(self):\n'
            "        raise ValueError('secret=hunter2')\nDRIVER = X\n",
        )
        code, text = self.run_check(str(crash))
        self.assertEqual(code, 1)
        self.assertIn('driver crashed: ValueError', text)
        self.assertNotIn('hunter2', text)
        self.assertEqual(self.run_check()[0], 1)
        self.assertEqual(self.run_check(str(self.dir / 'missing.py'))[0], 1)
        self.assertEqual(self.run_check(str(good), 'novalue')[0], 1)
        skipped = write(self.dir, '_hidden.py', GOOD)
        code, text = self.run_check(str(skipped), 'host=x')
        self.assertEqual(code, 1)
        self.assertIn('skips this file', text)

    def test_never_calls_set_power(self):
        path = write(
            self.dir,
            'bat.py',
            BATTERY.replace('self.last = watt', "raise AssertionError('set_power called')"),
        )
        code, text = self.run_check(str(path))
        self.assertEqual(code, 0, text)
        self.assertNotIn('set_power called', text)


if __name__ == '__main__':
    unittest.main()
