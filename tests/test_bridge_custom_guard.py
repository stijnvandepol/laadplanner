"""The guard around a custom driver: time limit and busy state, crash text that never leaks, odd results and hostile
objects kept inside the worker, the safe flags. Shares the fixture of test_bridge_custom."""

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from bridge import drivers, runner  # noqa: E402
from bridge.drivers import Driver, DriverError, custom  # noqa: E402
from test_bridge_custom import Fixture  # noqa: E402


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
        self.timeouts(5)  # the call that works after the release gets the generous limit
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
        self.timeouts(5)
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

    def test_hostile_error_text_stays_inside_the_guard(self):
        gate = threading.Event()

        class Hangs(DriverError):
            def __str__(self):
                gate.wait(5)
                return 'late'

        class Exits(DriverError):
            def __str__(self):
                raise SystemExit('secret=hunter2')

        class NotText(DriverError):
            def __str__(self):
                class Sneaky(str):
                    pass

                return Sneaky('secret=hunter2')

        errors = iter([Exits(), NotText(), Hangs()])

        class Bad(Driver):
            def read(self):
                raise next(errors)

        driver = custom.guarded(Bad)({})
        for _ in range(2):
            with self.assertRaises(DriverError) as ctx:
                driver.read()
            self.assertEqual(str(ctx.exception), 'driver crashed')
        self.timeouts(0.05)
        with self.assertRaises(DriverError) as ctx:
            driver.read()
        self.assertEqual(str(ctx.exception), 'driver timed out')
        gate.set()

    def test_role_must_be_a_plain_known_string(self):
        class Text(str):
            pass

        class Property(Driver):
            @property
            def ROLE(self):  # noqa: N802 - the attribute the bridge reads
                raise SystemExit('secret=hunter2')

        class SubclassRole(Driver):
            def __init__(self, settings):
                super().__init__(settings)
                self.ROLE = Text('battery')

        with self.assertRaises(DriverError) as ctx:
            custom.guarded(Property)
        self.assertIn('ROLE must be', str(ctx.exception))
        cls = custom.guarded(SubclassRole)
        with self.assertRaises(DriverError) as ctx:
            cls({})
        self.assertIn('ROLE must be', str(ctx.exception))

    def test_number_subclasses_are_refused(self):
        class Sneaky(float):
            def __abs__(self):
                raise SystemExit('boom')

        class Big(int):
            pass

        class Odd(Driver):
            def read(self):
                return {'soc': Sneaky(50.0), 'w': Big(5), 'temp': 12.5, 'silent_s': 3}

        reading = custom.guarded(Odd)({}).read()
        self.assertEqual((reading['soc'], reading['w'], reading['temp'], reading['silent_s']), (None, None, 12.5, 3))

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


if __name__ == '__main__':
    unittest.main()
