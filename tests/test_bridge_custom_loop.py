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
from bridge.drivers import REGISTRY, DriverError, custom  # noqa: E402
from bridge.state import State  # noqa: E402
from test_bridge_custom import BATTERY, GOOD, NOW, Fixture, write  # noqa: E402


class FakeContainer:
    def __init__(self, routes):
        self.routes, self.gets, self.posts, self.timeouts = routes, [], [], []

    def get(self, path, timeout=None):
        self.gets.append(path)
        self.timeouts.append(timeout)
        return self.routes[path]

    def post(self, path, body, timeout=None):
        self.posts.append((path, body))
        self.timeouts.append(timeout)
        return self.routes.get(path)


def bridge_config():
    accus = [
        {'naam': 'accu-1', 'driver': 'my_bat', 'settings': {}},
        {'naam': 'accu-2', 'driver': 'other_bat', 'settings': {}},
    ]
    return {
        'config': {'meter': None, 'zon': [], 'accus': accus},
        'min': {'accu-1': 10, 'accu-2': 10},
        'max_w': {'accu-1': 800, 'accu-2': 800},
    }


def battery_file(soc=50):
    """A battery driver that records its power commands on its class (``WRAPS.calls`` of the guarded class)."""
    text = BATTERY.replace('self.last = watt', 'type(self).calls.append(watt)').replace("'soc': 50", f"'soc': {soc}")
    return text.replace("ROLE = 'battery'", "ROLE = 'battery'\n    calls = []")


class Rescan(Fixture):
    def setUp(self):
        super().setUp()
        handler = logging.NullHandler()  # keeps the expected warnings of these cycles off stderr
        logging.getLogger('bridge').addHandler(handler)
        self.addCleanup(logging.getLogger('bridge').removeHandler, handler)
        self.mine = write(self.dir, 'my_bat.py', battery_file())
        self.other = write(self.dir, 'other_bat.py', battery_file(soc=60))

    def bridge(self, live=False):
        state = State(str(Path(self.tmp.name) / 'state.json'))
        self.fake = FakeContainer({'/api/v1/bridge': bridge_config(), '/api/v1/status': {'opdrachten': None}})
        bridge = entry.Bridge(self.fake, state, live=live, version='9.9', drivers_dir=self.dir)
        bridge.tick(NOW)  # a step: the fallback (the fake container gives no valid answer) commands both batteries
        return bridge

    def device(self, bridge, name):
        return bridge.drivers['accus'][name]

    def calls(self, bridge, name):
        calls = self.device(bridge, name).WRAPS.calls
        calls.clear()
        return calls

    def bump(self, path, text=None):
        """Write (or only touch) a file and move its mtime forward, so the change is seen on any file system."""
        if text is not None:
            path.write_text(text, encoding='utf-8')
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))

    def tick_paths(self, bridge, minutes):
        before = len(self.fake.posts)
        bridge.tick(NOW + timedelta(minutes=minutes))
        return [
            p for p, _ in self.fake.posts[before:] if p != '/api/v1/bridge/drivers'
        ]  # the catalogue report is tested elsewhere

    def test_removed_driver_breaks_only_its_device_and_a_broken_file_is_logged_once(self):
        bridge = self.bridge()
        self.assertEqual(self.device(bridge, 'accu-1').read()['soc'], 50)
        one, two = self.device(bridge, 'accu-1'), self.device(bridge, 'accu-2')
        bridge.tick(NOW + timedelta(minutes=1))  # nothing changed
        self.assertIs(self.device(bridge, 'accu-1'), one)
        self.mine.unlink()
        write(self.dir, 'broken.py', 'def x(:\n')
        with self.assertLogs('bridge', 'WARNING') as logs:
            bridge.tick(NOW + timedelta(minutes=2))
        self.assertTrue(any('broken.py' in line for line in logs.output))
        with self.assertRaises(DriverError) as ctx:
            self.device(bridge, 'accu-1').read()
        self.assertEqual(str(ctx.exception), 'unknown driver: my_bat')
        self.assertIs(self.device(bridge, 'accu-2'), two)  # the other device is not rebuilt
        self.bump(self.other, self.other.read_text() + '\n# edited\n')
        with self.assertNoLogs('bridge', 'WARNING'):  # a reload for another file does not log the same error again
            bridge.tick(NOW + timedelta(minutes=3))
        self.assertIsNot(self.device(bridge, 'accu-2'), two)

    def test_edited_file_rebuilds_only_its_device(self):
        bridge = self.bridge()
        two = self.device(bridge, 'accu-2')
        self.bump(self.mine, battery_file(soc=70))
        bridge.tick(NOW + timedelta(minutes=1))
        self.assertEqual(self.device(bridge, 'accu-1').read()['soc'], 70)
        self.assertIs(self.device(bridge, 'accu-2'), two)

    def test_touch_or_unrelated_edit_changes_nothing(self):
        bridge = self.bridge(live=True)
        one, two = self.device(bridge, 'accu-1'), self.device(bridge, 'accu-2')
        calls = self.calls(bridge, 'accu-1'), self.calls(bridge, 'accu-2')
        self.bump(self.mine)  # only touched: not even loaded again
        with unittest.mock.patch.object(custom, 'load', wraps=custom.load) as load:
            self.assertEqual(self.tick_paths(bridge, 1), ['/api/v1/status'])
        load.assert_not_called()
        self.bump(self.mine, self.mine.read_text())  # an editor save without a change
        unrelated = write(self.dir, 'unrelated.py', BATTERY)
        self.bump(unrelated, BATTERY + '\n# edited\n')
        self.assertEqual(self.tick_paths(bridge, 2), ['/api/v1/status'])  # no extra step
        self.assertIn('unrelated', drivers.registry())
        self.assertIs(self.device(bridge, 'accu-1'), one)
        self.assertIs(self.device(bridge, 'accu-2'), two)
        self.assertEqual(calls, ([], []))  # no hold, and a battery without a countdown is not told the same again

    def test_live_battery_on_a_removed_driver_is_held_then_commanded_again_in_the_same_tick(self):
        bridge = self.bridge(live=True)
        self.assertEqual(set(bridge.state.previous), {'accu-1', 'accu-2'})
        old = self.calls(bridge, 'accu-1')
        two = self.calls(bridge, 'accu-2')
        self.mine.unlink()
        paths = self.tick_paths(bridge, 1)  # a status minute, but the hold makes it a step
        self.assertEqual(old, [0])  # held through the old driver
        self.assertIsInstance(self.device(bridge, 'accu-1'), runner._Broken)
        self.assertEqual(paths, ['/api/v1/stap'])
        self.assertEqual(len(two), 1)  # the other battery is commanded by that step, never held on its own

    def test_scan_time_budget(self):
        self.timeouts(0.05)
        stop = (self.dir / 'STOP').as_posix()
        write(self.dir, 'a_hang.py', f'import os, time\nwhile not os.path.exists({stop!r}):\n    time.sleep(0.005)\n')
        with unittest.mock.patch.object(custom, 'SCAN_BUDGET_S', 0.05):
            result = custom.load(self.dir)
        errors = {e['bestand']: e['fout'] for e in result.errors}
        self.assertIn('timed out', errors['a_hang.py'])
        self.assertEqual(errors['my_bat.py'], custom.BUDGET_USED)
        self.assertEqual(errors['other_bat.py'], custom.BUDGET_USED)

    def test_without_a_folder_nothing_is_loaded(self):
        state = State(str(Path(self.tmp.name) / 'state.json'))
        fake = FakeContainer({'/api/v1/bridge': bridge_config(), '/api/v1/status': {'opdrachten': None}})
        bridge = entry.Bridge(fake, state, live=False, version='9.9')
        bridge.tick(NOW)
        self.assertEqual(set(drivers.registry()), set(REGISTRY))

    def test_main_uses_bridge_drivers(self):
        seen = {}

        def fake_run(bridge, wait, clock=None, stopped=None):
            seen['dir'] = bridge.drivers_dir
            # the signal handler's event reaches the job poll and the loop
            seen['stop'] = (wait == bridge.stop_event.wait, stopped == bridge.stop_event.is_set)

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
        self.assertEqual(seen['stop'], (True, True))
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
        self.assertIn('syntax error at line 1', text)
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
        for bad in ('nan', 'inf', '-inf', 'x'):
            code, text = self.run_check(str(good), 'host=h', f'offset={bad}')
            self.assertEqual(code, 1)
            self.assertIn('offset must be a number', text)
        skipped = write(self.dir, '_hidden.py', GOOD)
        code, text = self.run_check(str(skipped), 'host=x')
        self.assertEqual(code, 1)
        self.assertIn('skips this file', text)

    def test_driver_errors_never_print_setting_values(self):
        leaky = write(
            self.dir,
            'leaky.py',
            'from bridge.drivers import Driver, DriverError\n'
            'class X(Driver):\n'
            "    ROLE = 'meter'\n"
            '    def __init__(self, settings):\n'
            '        super().__init__(settings)\n'
            "        if settings.get('mode') == 'build':\n"
            "            raise DriverError('login ' + settings['token'] + ' at ' + settings['host'] + ' refused')\n"
            '    def read(self):\n'
            '        s = self.settings\n'
            "        raise DriverError('read with ' + s['token'] + ' at ' + s['host'] + ' fail')\n"
            'DRIVER = X\n',
        )
        for extra in (['mode=build'], []):
            code, text = self.run_check(str(leaky), 'token=hunter2', 'host=192.0.2.77', *extra)
            self.assertEqual(code, 1)
            self.assertIn('***', text)
            self.assertNotIn('hunter2', text)
            self.assertNotIn('192.0.2.77', text)  # every value from the command line, not only secret-looking ones

    def test_validate_runs_before_the_build(self):
        picky = write(
            self.dir,
            'picky.py',
            BATTERY.replace(
                "    ROLE = 'battery'\n",
                "    ROLE = 'battery'\n\n    @classmethod\n    def validate(cls, settings):\n"
                '        from bridge.drivers import DriverError\n'
                "        raise DriverError('validate says no for ' + settings.get('pin', ''))\n",
            ),
        )
        code, text = self.run_check(str(picky), 'pin=8642')
        self.assertEqual(code, 1)
        self.assertIn('validate says no for ***', text)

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
