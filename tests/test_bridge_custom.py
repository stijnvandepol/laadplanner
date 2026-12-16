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

from bridge import drivers, runner  # noqa: E402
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
        self.assertIn('SyntaxError', errors['a_syntax.py'])
        self.assertIn('line 1', errors['a_syntax.py'])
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
        self.timeouts(0.05)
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


class Guard(Fixture):
    def test_read_that_hangs_times_out_then_busy_then_works_again(self):
        gate = threading.Event()
        state = {'hang': True}

        class Slow(Driver):
            def read(self):
                if state['hang']:
                    gate.wait(5)
                return {'soc': 40}

        driver = custom.guarded(Slow)({})
        self.timeouts(0.05)
        with self.assertRaises(DriverError) as ctx:
            driver.read()
        self.assertEqual(str(ctx.exception), 'driver timed out')
        before = threading.active_count()
        for _ in range(3):
            with self.assertRaises(DriverError) as ctx:
                driver.read()
            self.assertEqual(str(ctx.exception), 'driver still busy')
        with self.assertRaises(DriverError) as ctx:
            driver.set_power(0)
        self.assertEqual(str(ctx.exception), 'driver still busy')
        self.assertLessEqual(threading.active_count(), before)  # no thread per refused call
        state['hang'] = False
        gate.set()
        self.assertEqual(self.until_free(driver.read), dict.fromkeys(drivers.READ_KEYS['battery']) | {'soc': 40})

    def test_hanging_constructor_has_one_slot_per_class(self):
        gate = threading.Event()

        class SlowInit(Driver):
            def __init__(self, settings):
                super().__init__(settings)
                gate.wait(5)

            def read(self):
                return {}

        cls = custom.guarded(SlowInit)
        self.timeouts(0.05)
        with self.assertRaises(DriverError) as ctx:
            cls({})
        self.assertEqual(str(ctx.exception), 'driver timed out')
        before = threading.active_count()
        for _ in range(3):
            with self.assertRaises(DriverError) as ctx:
                cls.validate({})
            self.assertEqual(str(ctx.exception), 'driver still busy')
        self.assertLessEqual(threading.active_count(), before)
        gate.set()
        self.until_free(lambda: cls.validate({}))

    def test_crash_shows_only_the_type(self):
        class Leaky(Driver):
            def __init__(self, settings):
                super().__init__(settings)
                if settings.get('boom'):
                    raise KeyError('password=hunter2')

            def read(self):
                raise ValueError('secret=hunter2')

            def set_power(self, watt):
                raise SystemExit('secret=hunter2')

        driver = custom.guarded(Leaky)({})
        for call in (driver.read, lambda: driver.set_power(0), lambda: custom.guarded(Leaky)({'boom': 1})):
            with self.assertRaises(DriverError) as ctx:
                call()
            self.assertNotIn('hunter2', str(ctx.exception))
            self.assertTrue(str(ctx.exception).startswith('driver crashed: '))
        with self.assertRaises(DriverError) as ctx:
            driver.read()
        self.assertEqual(str(ctx.exception), 'driver crashed: ValueError')

    def test_driver_error_text_is_kept_but_bounded(self):
        class Wordy(Driver):
            def read(self):
                raise DriverError('device says no ' + 'x' * 1000)

        with self.assertRaises(DriverError) as ctx:
            custom.guarded(Wordy)({}).read()
        self.assertTrue(str(ctx.exception).startswith('device says no'))
        self.assertLessEqual(len(str(ctx.exception)), 300)

    def test_nested_calls_are_not_busy(self):
        class Nested(Driver):
            @classmethod
            def validate(cls, settings):
                cls(settings)  # the default does this too

            def read(self):
                return {'soc': 10}

            def set_power(self, watt):
                self.read()  # a driver calling its own read
                self.last = watt

        cls = custom.guarded(Nested)
        cls.validate({})
        driver = cls({})
        driver.set_power(5)
        self.assertEqual(driver.read()['soc'], 10)

    def test_odd_results_reach_the_runner_as_none(self):
        results = iter(
            [
                ['not', 'a', 'dict'],
                {'soc': float('nan'), 'w': float('inf'), 'temp': 'hot', 'silent_s': 10**30, 'noodstroom_w': 5},
                {'soc': 'x' * 10**6, 'extra': object(), 'w': True},
            ]
        )

        class Odd(Driver):
            def read(self):
                return next(results)

        driver = custom.guarded(Odd)({})
        keys = drivers.READ_KEYS['battery']
        reading, error = runner._read(driver, keys)
        self.assertEqual((reading, error), (dict.fromkeys(keys), 'device gave no reading'))
        reading, error = runner._read(driver, keys)
        self.assertIsNone(error)
        self.assertEqual(reading, dict.fromkeys(keys) | {'noodstroom_w': 5})
        reading, error = runner._read(driver, keys)
        self.assertEqual(reading, dict.fromkeys(keys))

    def test_meter_phases_are_trimmed(self):
        class Meter(Driver):
            ROLE = 'meter'

            def read(self):
                return {'net_w': 5, 'phases_a': [1, 'x', float('nan'), 4, 5], 'import_kwh': 1e300}

        reading = custom.guarded(Meter)({}).read()
        self.assertEqual(reading['phases_a'], [1, None, None])
        self.assertIsNone(reading['import_kwh'])
        reading, error = runner._read(custom.guarded(Meter)({}), drivers.READ_KEYS['meter'])
        self.assertEqual(reading['phases_a'], [1, None, None])

    def test_set_power_gets_whole_watts(self):
        class Bat(Driver):
            def read(self):
                return {}

            def set_power(self, watt):
                self.got = watt

        driver = custom.guarded(Bat)({})
        driver.set_power(12.7)
        self.assertEqual(driver._inner.got, 12)
        self.assertIsInstance(driver._inner.got, int)
        with self.assertRaises(DriverError):
            driver.set_power(float('nan'))

    def test_flags(self):
        class Plain(Driver):
            ROLE = 'battery'
            TESTED = True

        class Explicit(Driver):
            ROLE = 'battery'
            HOLDS_LAST_POWER = False

        class Child(Explicit):
            pass

        class Meter(Driver):
            ROLE = 'meter'

        class ChosenRole(Driver):
            ROLE = 'meter'

            def __init__(self, settings):
                super().__init__(settings)
                self.ROLE = settings.get('role', 'meter')

        self.assertTrue(custom.guarded(Plain).HOLDS_LAST_POWER)
        self.assertFalse(custom.guarded(Plain).TESTED)
        self.assertFalse(custom.guarded(Plain)({}).TESTED)
        self.assertFalse(custom.guarded(Explicit).HOLDS_LAST_POWER)
        self.assertFalse(custom.guarded(Child).HOLDS_LAST_POWER)
        self.assertFalse(custom.guarded(Meter).HOLDS_LAST_POWER)
        self.assertTrue(custom.guarded(Plain)({}).HOLDS_LAST_POWER)
        self.assertTrue(custom.guarded(ChosenRole)({'role': 'battery'}).HOLDS_LAST_POWER)
        self.assertEqual(custom.guarded(ChosenRole)({'role': 'battery'}).ROLE, 'battery')
        self.assertFalse(custom.guarded(ChosenRole)({}).HOLDS_LAST_POWER)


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
        drivers.set_custom({'generic_http': object, 'mine': custom.guarded(Driver)})
        self.assertIs(drivers.registry()['generic_http'], REGISTRY['generic_http'])
        with unittest.mock.patch.dict(REGISTRY, {'patched': Driver}):
            self.assertIn('patched', drivers.registry())
        self.assertIn('mine', drivers.registry())


if __name__ == '__main__':
    unittest.main()
