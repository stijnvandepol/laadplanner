"""Custom drivers in the bridge: the loader (folder rules, errors as data), the guard (time limit, crash text, busy
state), the merged registry and catalogue, the rescan in the Bridge loop and the ``bridge.check`` CLI.

Temp folders only; timeouts patched to tens of milliseconds where a timeout is tested; stuck threads end at cleanup."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from bridge import drivers  # noqa: E402
from bridge.drivers import REGISTRY, Driver, DriverError, custom  # noqa: E402

NOW = datetime(2026, 12, 9, 9, 31, 5, tzinfo=UTC)

GOOD = '''
from bridge.drivers import Driver, DriverError, field

NAME = 'demo_meter'


class DemoMeter(Driver):
    """Template-like meter: reads a fixed value."""

    ROLE = 'meter'
    TESTED = True  # a custom driver is never verified; the guard forces False

    def __init__(self, settings):
        super().__init__(settings)
        if not self.settings.get('host'):
            raise DriverError('host is required')
        self.offset = float(self.settings.get('offset') or 0)

    @classmethod
    def describe(cls):
        return [
            field('host', 'Address', 'text', None, True),
            field('offset', 'Offset in W', 'number', 0, False),
            field('password', 'Password', 'password', None, False),
        ]

    def read(self):
        return {'net_w': 100 + self.offset, 'phases_a': [1.0, 2.0, 3.0], 'import_kwh': 5, 'export_kwh': 6}


DRIVER = DemoMeter
'''

BATTERY = """
from bridge.drivers import Driver


class Bat(Driver):
    ROLE = 'battery'

    def read(self):
        return {'soc': 50, 'w': 0}

    def set_power(self, watt):
        self.last = watt


DRIVER = Bat
"""


def write(folder, name, text):
    path = Path(folder) / name
    path.write_text(text, encoding='utf-8')
    return path


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / 'drivers'
        self.dir.mkdir()
        self.timeouts(5)  # generous: a call that works never waits for it; tests of a timeout set it short
        self.addCleanup(self._cleanup)

    def timeouts(self, seconds):
        for name in ('CALL_TIMEOUT_S', 'LOAD_TIMEOUT_S'):
            patch = unittest.mock.patch.object(custom, name, seconds)
            patch.start()
            self.addCleanup(patch.stop)

    def _cleanup(self):
        (self.dir / 'STOP').write_text('x')  # ends a module-level hang (see the hang test)
        for thread in list(custom._stuck.values()):
            thread.join(2)
        drivers.set_custom({})
        self.tmp.cleanup()

    def until_free(self, call):
        """The result of ``call`` once the driver is no longer busy (a released stuck thread ends)."""
        for _ in range(200):
            try:
                return call()
            except DriverError as e:
                if str(e) != 'driver still busy':
                    raise
            time.sleep(0.01)
        self.fail('driver stayed busy')

    def load(self):
        return custom.load(self.dir)

    def errors(self, result):
        return {e['bestand']: e['fout'] for e in result.errors}


class Loader(Fixture):
    def test_good_driver_loads_and_works_through_make(self):
        write(self.dir, 'demo.py', GOOD)
        result = self.load()
        self.assertEqual(result.errors, [])
        self.assertEqual(list(result.registry), ['demo_meter'])
        drivers.set_custom(result.registry)
        self.assertIn('demo_meter', drivers.registry())
        driver = drivers.make('demo_meter', {'host': 'x', 'offset': 5})
        self.assertEqual(driver.read()['net_w'], 105)
        self.assertEqual(driver.ROLE, 'meter')
        with self.assertRaises(DriverError) as ctx:
            drivers.make('demo_meter', {})
        self.assertEqual(str(ctx.exception), 'host is required')
        with self.assertRaises(DriverError):
            drivers.make('demo_meter', {}).validate({})
        self.assertNotIn('demo_meter', REGISTRY)

    def test_name_defaults_to_the_file_stem(self):
        write(self.dir, 'my_bat.py', BATTERY)
        self.assertEqual(list(self.load().registry), ['my_bat'])

    def test_broken_files_are_reported_as_data(self):
        write(self.dir, 'a_syntax.py', 'def broken(:\n')
        write(self.dir, 'b_import.py', 'import no_such_module_here\n')
        write(self.dir, 'c_nodriver.py', 'x = 1\n')
        write(self.dir, 'd_notdriver.py', 'class X:\n    pass\nDRIVER = X\n')
        write(self.dir, 'e_instance.py', 'from bridge.drivers import Driver\nDRIVER = Driver({})\n')
        write(self.dir, 'f_crash.py', "raise RuntimeError('secret=hunter2')\n")
        write(self.dir, 'h_runtime_syntax.py', "raise SyntaxError('secret=hunter2')\n")
        write(
            self.dir,
            'g_badrole.py',
            'from bridge.drivers import Driver\nclass X(Driver):\n    ROLE = "x"\nDRIVER = X\n',
        )
        result = self.load()
        self.assertEqual(result.registry, {})
        errors = self.errors(result)
        self.assertEqual(
            set(errors),
            {
                'a_syntax.py',
                'b_import.py',
                'c_nodriver.py',
                'd_notdriver.py',
                'e_instance.py',
                'f_crash.py',
                'g_badrole.py',
                'h_runtime_syntax.py',
            },
        )
        self.assertEqual(errors['a_syntax.py'], 'syntax error at line 1, column 12')
        self.assertIn('no_such_module_here', errors['b_import.py'])
        self.assertIn('DRIVER', errors['c_nodriver.py'])
        self.assertIn('Driver', errors['d_notdriver.py'])
        self.assertIn('Driver', errors['e_instance.py'])
        self.assertIn('RuntimeError', errors['f_crash.py'])
        self.assertNotIn('hunter2', json.dumps(result.errors))
        self.assertIn('ROLE', errors['g_badrole.py'])
        for e in result.errors:
            self.assertLessEqual(len(e['fout']), 300)
        self.assertFalse([m for m in sys.modules if m.startswith('laadplanner_driver_')])

    def test_load_errors_do_not_quote_the_file(self):
        write(self.dir, 'a.py', "password = 'hunter2' )\n")
        write(self.dir, 'b.py', "token = 'hunter2\n")
        write(self.dir, 'c.py', "__import__('secret = hunter2')\n")
        write(self.dir, 'd.py', "x = 1 \u20ac 'hunter2'\n")
        errors = self.errors(self.load())
        self.assertEqual(set(errors), {'a.py', 'b.py', 'c.py', 'd.py'})
        self.assertNotIn('hunter2', json.dumps(errors))
        self.assertTrue(errors['a.py'].startswith('syntax error at line 1'))
        self.assertEqual(errors['c.py'], 'ModuleNotFoundError')

    def test_bad_describe_is_refused(self):
        cases = {
            'a_notlist.py': 'return {"key": "x"}',
            'b_notdict.py': 'return ["x"]',
            'c_kind.py': 'return [{"key": "x", "label": "X", "kind": "file"}]',
            'd_nokey.py': 'return [{"label": "X", "kind": "text"}]',
            'e_longlabel.py': 'return [{"key": "x", "label": "X" * 1000, "kind": "text"}]',
            'f_many.py': 'return [{"key": f"k{i}", "label": "X", "kind": "text"} for i in range(41)]',
            'g_raises.py': 'raise ValueError("secret=hunter2")',
            'h_duplicate.py': 'return [{"key": "x", "label": "X"}, {"key": "x", "label": "Y"}]',
            'i_default.py': 'return [{"key": "x", "label": "X", "default": object()}]',
        }
        for name, body in cases.items():
            write(
                self.dir,
                name,
                'from bridge.drivers import Driver\nclass X(Driver):\n    @classmethod\n'
                f'    def describe(cls):\n        {body}\n    def read(self):\n        return {{}}\nDRIVER = X\n',
            )
        result = self.load()
        self.assertEqual(result.registry, {})
        self.assertEqual(set(self.errors(result)), set(cases))
        self.assertNotIn('hunter2', json.dumps(result.errors))

    def test_describe_is_normalised(self):
        write(
            self.dir,
            'norm.py',
            'from bridge.drivers import Driver\nclass X(Driver):\n    @classmethod\n    def describe(cls):\n'
            '        return [{"key": "host", "label": "Host"}]\n    def read(self):\n        return {}\nDRIVER = X\n',
        )
        cls = self.load().registry['norm']
        self.assertEqual(
            cls.describe(), [{'key': 'host', 'label': 'Host', 'kind': 'text', 'default': None, 'required': True}]
        )
        cls.describe()[0]['key'] = 'changed'  # a copy each time
        self.assertEqual(cls.describe()[0]['key'], 'host')

    def test_names(self):
        write(self.dir, 'a.py', BATTERY.replace('DRIVER = Bat', "DRIVER = Bat\nNAME = 'marstek_udp'"))
        write(self.dir, 'b.py', BATTERY.replace('DRIVER = Bat', "DRIVER = Bat\nNAME = 'twin'"))
        write(self.dir, 'c.py', BATTERY.replace('DRIVER = Bat', "DRIVER = Bat\nNAME = 'twin'"))
        write(self.dir, 'd.py', BATTERY.replace('DRIVER = Bat', "DRIVER = Bat\nNAME = 'Bad-Name'"))
        write(self.dir, 'Upper.py', BATTERY)
        write(self.dir, 'e.py', BATTERY.replace('DRIVER = Bat', "DRIVER = Bat\nNAME = 'x' * 41"))
        result = self.load()
        self.assertEqual(list(result.registry), ['twin'])
        errors = self.errors(result)
        self.assertEqual(set(errors), {'a.py', 'c.py', 'd.py', 'Upper.py', 'e.py'})
        self.assertIn('built-in', errors['a.py'])
        self.assertIn('b.py', errors['c.py'])  # first by sorted filename wins
        self.assertEqual(drivers.REGISTRY['marstek_udp'].__name__, 'MarstekUdp')

    def test_skipped_files(self):
        for name in ('__init__.py', 'notes.txt', '.hidden.py', '_private.py', 'x.pyc'):
            write(self.dir, name, 'raise SystemExit(1)\n')
        (self.dir / 'sub.py').mkdir()
        result = self.load()
        self.assertEqual((result.registry, result.errors), ({}, []))

    def test_symlink_outside_is_refused_inside_is_allowed(self):
        outside = write(self.tmp.name, 'outside.py', BATTERY)
        os.symlink(outside, self.dir / 'evil.py')
        target = write(self.dir, '_real.py', BATTERY)
        os.symlink(target, self.dir / 'alias.py')
        result = self.load()
        self.assertEqual(list(result.registry), ['alias'])
        self.assertIn('outside', self.errors(result)['evil.py'])

    def test_oversized_file_is_refused(self):
        write(self.dir, 'big.py', BATTERY + '#' * (custom.MAX_FILE_BYTES + 1))
        result = self.load()
        self.assertEqual(result.registry, {})
        self.assertIn('big.py', self.errors(result))

    def test_missing_or_no_folder_is_silent(self):
        for where in (None, '', self.dir / 'nope'):
            result = custom.load(where)
            self.assertEqual((result.registry, result.errors), ({}, []))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'no FIFOs on this platform')
    def test_a_fifo_named_like_a_driver_never_blocks_the_scan(self):
        os.mkfifo(self.dir / 'pipe.py')
        write(self.dir, 'ok.py', BATTERY)
        box = {}

        def scan():  # in a thread: if the FIFO blocked, the test fails instead of hanging the suite
            box['content'] = custom.content(self.dir)
            box['result'] = custom.load(self.dir)

        worker = threading.Thread(target=scan, daemon=True)
        worker.start()
        worker.join(10)
        self.assertFalse(worker.is_alive(), 'the scan blocked on the FIFO')
        self.assertEqual(box['content'][1][0], 'pipe.py')
        self.assertNotRegex(box['content'][1][1], r'^[0-9a-f]{64}$')  # an error marker, not a hash
        self.assertEqual(list(box['result'].registry), ['ok'])
        self.assertIn('not a regular file', self.errors(box['result'])['pipe.py'])

    def test_building_a_custom_device_runs_its_validate_first(self):
        from bridge import runner

        class Picky(Driver):
            ROLE = 'meter'

            @classmethod
            def validate(cls, settings):
                if 'port' not in settings:
                    raise DriverError('port is missing')

            def read(self):
                return {'net_w': 5}

        drivers.set_custom({'picky': custom.guarded(Picky)})
        self.assertEqual(runner._build({'driver': 'picky', 'settings': {'port': 1}}).read()['net_w'], 5)
        broken = runner._build({'driver': 'picky', 'settings': {}})
        with self.assertRaises(DriverError) as ctx:
            broken.read()
        self.assertIn('port is missing', str(ctx.exception))

    def test_too_many_drivers(self):
        for i in range(custom.MAX_DRIVERS + 2):
            write(self.dir, f'd{i:02d}.py', BATTERY)
        result = self.load()
        self.assertEqual(len(result.registry), custom.MAX_DRIVERS)
        self.assertEqual(len(result.errors), 2)

    def test_module_level_hang_times_out_and_is_not_rerun_while_stuck(self):
        stop = (self.dir / 'STOP').as_posix()
        write(self.dir, 'hang.py', f'import os, time\nwhile not os.path.exists({stop!r}):\n    time.sleep(0.005)\n')
        write(self.dir, 'ok.py', BATTERY)
        real = custom._load_one

        def short_for_the_hang(path, root, timeout, use_cache):  # ok.py keeps the generous limit: never flaky
            return real(path, root, 0.05 if path.name == 'hang.py' else timeout, use_cache)

        patch = unittest.mock.patch.object(custom, '_load_one', short_for_the_hang)
        patch.start()
        self.addCleanup(patch.stop)
        result = self.load()
        self.assertEqual(list(result.registry), ['ok'])
        self.assertIn('timed out', self.errors(result)['hang.py'])
        before = threading.active_count()
        again = self.load()  # a rescan does not start a second thread for the stuck file
        self.assertIn('hang.py', self.errors(again))
        self.assertLessEqual(threading.active_count(), before)
        self.assertFalse([m for m in sys.modules if m.startswith('laadplanner_driver_')])

    def test_repeated_load_does_not_grow_sys_modules(self):
        write(self.dir, 'demo.py', GOOD)
        before = len(sys.modules)
        for _ in range(5):
            self.assertEqual(list(self.load().registry), ['demo_meter'])
        self.assertEqual(len(sys.modules), before)


class Catalogue(Fixture):
    def test_catalogue_has_built_ins_and_custom(self):
        write(self.dir, 'demo.py', GOOD)
        write(
            self.dir,
            'scan.py',
            BATTERY.replace('DRIVER = Bat', 'Bat.discover = classmethod(lambda cls: [])\nDRIVER = Bat'),
        )
        drivers.set_custom(self.load().registry)
        cat = drivers.catalogue()
        self.assertEqual(set(cat), set(REGISTRY) | {'demo_meter', 'scan'})
        self.assertEqual(
            cat['demo_meter'],
            {
                'rol': 'meter',
                'verified': False,
                'eigen': True,
                'velden': custom.load(self.dir).registry['demo_meter'].describe(),
                'zoeken': False,
            },
        )
        self.assertTrue(cat['scan']['zoeken'])
        self.assertEqual(cat['scan']['rol'], 'battery')
        self.assertFalse(cat['marstek_udp']['eigen'])
        self.assertFalse(cat['homewizard_p1']['zoeken'])
        self.assertIsNone(Driver.discover())
        json.dumps(cat)  # JSON-safe

    def test_built_ins_win_and_registry_follows_patches(self):
        class Mine(Driver):
            pass

        drivers.set_custom({'generic_http': object, 'mine': custom.guarded(Mine)})
        self.assertIs(drivers.registry()['generic_http'], REGISTRY['generic_http'])
        with unittest.mock.patch.dict(REGISTRY, {'patched': Driver}):
            self.assertIn('patched', drivers.registry())
        self.assertIn('mine', drivers.registry())


if __name__ == '__main__':
    unittest.main()
