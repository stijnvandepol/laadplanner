"""Bridge runner and entry point: one cycle with fake drivers and a fake container, the loop with a fake clock, and
a full cycle against the real container in-process (no real devices, no real sleeping)."""

import io
import json
import logging
import os
import tempfile
import threading
import unittest
import unittest.mock
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')

import fixture_adapter as fa  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
import test_control  # noqa: E402
from bridge import __main__ as entry  # noqa: E402
from bridge import __version__, runner  # noqa: E402
from bridge.drivers import REGISTRY, Driver, DriverError  # noqa: E402
from bridge.protocol import CLOCK_MESSAGE, Container, ContainerError  # noqa: E402
from bridge.state import State  # noqa: E402
from planner import __version__ as planner_version  # noqa: E402
from planner import control  # noqa: E402

NOW = datetime(2026, 12, 9, 9, 31, 5, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
QUARTER = '2026-12-09T09:30'
NAMES = ['accu-1', 'accu-2']


class FakeDriver(Driver):
    """A device whose readings and failures the test sets; power commands are recorded."""

    def __init__(self, reading=None, error=None, power_error=None):
        super().__init__({})
        self.reading, self.error, self.power_error = reading, error, power_error
        self.reads, self.powers = 0, []

    def read(self):
        self.reads += 1
        if self.error:
            raise self.error
        return self.reading

    def set_power(self, watt):
        if self.power_error:
            raise self.power_error
        self.powers.append(watt)


def battery(soc=60, w=0):
    return {'soc': soc, 'w': w, 'temp': 15, 'silent_s': 10, 'noodstroom_w': 0, 'geladen_kwh': 1.5, 'ontladen_kwh': 2}


def meter(net_w=500, phases=(5, 5, 5)):
    return {'net_w': net_w, 'phases_a': list(phases), 'import_kwh': 100, 'export_kwh': 50}


def bridge_config(**battery_extra):
    return {
        'config': {
            'meter': {'driver': 'fake', 'settings': {}},
            'zon': [{'naam': 'zon-1', 'driver': 'fake', 'settings': {}}],
            'accus': [{'naam': n, 'driver': 'fake', 'settings': {}, 'max_w': None, **battery_extra} for n in NAMES],
        },
        'min': {'accu-1': 30, 'accu-2': 12},
        'max_w': {'accu-1': 2500, 'accu-2': 2500},
    }


def answer(**extra):
    out = {
        'v': 1,
        'opdrachten': [
            {'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': 2000},
            {'naam': 'accu-2', 'actie': 'ONTLADEN', 'vermogen_w': 800},
        ],
        'plan': [[QUARTER, 'LADEN', 0.1, 0, 0, 0, 0, {'accu-1': 'LADEN', 'accu-2': 'ONTLADEN'}]],
    }
    out.update(extra)
    return out


class FakeContainer:
    """Duck-typed protocol.Container: canned answers or exceptions per path, requests recorded."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.posts, self.gets = [], []

    def _reply(self, path):
        reply = self.routes.get(path, ContainerError('connection to the container refused'))
        if isinstance(reply, Exception):
            raise reply
        return json.loads(json.dumps(reply))

    def post(self, path, body):
        self.posts.append((path, body))
        return self._reply(path)

    def get(self, path):
        self.gets.append(path)
        return self._reply(path)


class Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'state.json')
        self.state = State(self.path)
        self.logs = Logs()
        log = logging.getLogger('bridge')
        old = (log.level, log.propagate)
        log.addHandler(self.logs)
        log.setLevel(logging.DEBUG)
        log.propagate = False

        def restore():
            log.removeHandler(self.logs)
            log.setLevel(old[0])
            log.propagate = old[1]

        self.addCleanup(restore)
        self.meter = FakeDriver(meter())
        self.solar = FakeDriver({'w': 1200})
        self.b1, self.b2 = FakeDriver(battery(60)), FakeDriver(battery(60))

    def drivers(self):
        return {'meter': self.meter, 'zon': {'zon-1': self.solar}, 'accus': {'accu-1': self.b1, 'accu-2': self.b2}}

    def cycle(self, container, mode='step', live=True, now=NOW, config=None, state=None):
        return runner.run_cycle(
            mode=mode,
            container=container,
            state=state or self.state,
            drivers=self.drivers(),
            config=config or bridge_config(),
            now=now,
            live=live,
            version='9.9',
        )

    def fresh_state(self):
        other = State(self.path)
        other.load()
        return other


class Step(Base):
    def test_a_trial_bridge_says_that_it_is_on_trial(self):
        fake = FakeContainer({'/api/v1/stap': answer(), '/api/v1/status': {'opdrachten': None}})
        self.cycle(fake, live=False)
        self.cycle(fake, live=False, mode='status')
        self.assertEqual([body.get('proef') for _, body in fake.posts], [True, True])
        fake.posts.clear()
        self.cycle(fake)
        self.assertNotIn('proef', fake.posts[0][1])

    def test_live_step_sends_the_measurement_and_sets_the_powers(self):
        fake = FakeContainer({'/api/v1/stap': answer()})
        summary = self.cycle(fake)
        self.assertEqual(self.b1.powers, [2000])
        self.assertEqual(self.b2.powers, [-800])
        self.assertEqual(summary, f'Bridge {QUARTER} UTC | LIVE | container | accu-1 LADEN 2000 W, accu-2 ONTLADEN')
        (path, body) = fake.posts[0]
        self.assertEqual(path, '/api/v1/stap')
        self.assertEqual((body['v'], body['kwartier'], body['koppeling']), (1, QUARTER, 'bridge 9.9'))
        self.assertEqual(body['t'], '2026-12-09T09:31:05.000Z')
        self.assertEqual(
            body['meting']['meter'], {'net_w': 500, 'afname_kwh': 100, 'teruglevering_kwh': 50, 'fasen_a': [5, 5, 5]}
        )
        self.assertEqual(body['meting']['zon'], [{'naam': 'zon-1', 'w': 1200}])
        self.assertEqual(
            body['meting']['accus'][0],
            {
                'naam': 'accu-1',
                'soc': 60,
                'w': 0,
                'noodstroom_w': 0,
                'temp': 15,
                'stil_s': 10,
                'geladen_kwh': 1.5,
                'ontladen_kwh': 2,
                'laatste_opdracht': None,
            },
        )
        self.assertIsNone(body['historie'])  # minute 31: no history
        stored = self.fresh_state()
        self.assertEqual(stored.previous, {'accu-1': 'LADEN', 'accu-2': 'ONTLADEN'})
        self.assertEqual(stored.cache, {'t_ms': NOW_MS, 'answer': answer()})
        self.assertIn(summary, self.logs.lines)

    def test_history_once_an_hour(self):
        fake = FakeContainer({'/api/v1/stap': answer(plan=[['2026-12-09T09:00', 'LADEN']])})
        self.cycle(fake, now=datetime(2026, 12, 9, 9, 0, 3, tzinfo=UTC))
        self.assertEqual(fake.posts[0][1]['historie'], {'accu_log': []})

    def test_previous_action_is_sent_back(self):
        self.state.previous = {'accu-1': 'AUTO', 'accu-2': 'VERKOPEN'}
        fake = FakeContainer({'/api/v1/stap': answer()})
        self.cycle(fake)
        accus = fake.posts[0][1]['meting']['accus']
        self.assertEqual([a['laatste_opdracht'] for a in accus], ['AUTO', None])

    def test_trial_measures_and_asks_but_sets_and_stores_nothing(self):
        fake = FakeContainer({'/api/v1/stap': answer()})
        summary = self.cycle(fake, live=False)
        self.assertEqual((self.b1.powers, self.b2.powers), ([], []))
        self.assertEqual(len(fake.posts), 1)
        self.assertEqual(
            summary,
            f'Bridge {QUARTER} UTC | PROEF, niets aangestuurd | container | accu-1 LADEN 2000 W, accu-2 ONTLADEN',
        )
        self.assertEqual((self.state.previous, self.state.cache), ({}, None))  # not even in memory
        self.state.save()
        stored = self.fresh_state()
        self.assertEqual((stored.previous, stored.cache), ({}, None))

    def test_dashboard_not_steering_forces_trial(self):
        fake = FakeContainer({'/api/v1/stap': answer(sturen=False)})
        summary = self.cycle(fake)
        self.assertEqual((self.b1.powers, self.b2.powers), ([], []))
        self.assertIn('PROEF, niets aangestuurd | container (proef: dashboard staat op niet sturen)', summary)
        self.assertEqual(self.fresh_state().previous, {})
        # the flag is remembered: a status change or a fallback in the meantime does not steer either
        fake = FakeContainer({'/api/v1/status': {'opdrachten': [{'naam': 'accu-1', 'actie': 'LADEN'}]}})
        self.assertIn('PROEF', self.cycle(fake, mode='status'))
        self.assertIn('PROEF', self.cycle(FakeContainer()))
        self.assertEqual((self.b1.powers, self.b2.powers), ([], []))
        # and cleared again by the next answer that does not carry it
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.assertEqual(self.b1.powers, [2000])

    def test_meter_failure_holds_follow_batteries_at_zero(self):  # Review Focus 1
        auto = answer(opdrachten=[{'naam': n, 'actie': 'AUTO', 'vermogen_w': 0} for n in NAMES])
        for broken in (FakeDriver(error=DriverError('P1 meter not reachable')), FakeDriver(meter(net_w=None))):
            with self.subTest(broken=broken.error):
                self.setUp()
                self.meter = broken
                self.b1.reading = battery(80, w=-900)  # it delivered last quarter: never repeat a stale value
                fake = FakeContainer({'/api/v1/stap': auto})
                summary = self.cycle(fake)
                self.assertEqual((self.b1.powers, self.b2.powers), ([0], [0]))
                self.assertIn('accu-1 VASTHOUDEN (meter onbekend)', summary)
                reports = self.fresh_state().reported
                self.assertIn('accu-1: geen meterwaarde, accu vastgehouden op 0 W', reports)
                self.assertIsNone(fake.posts[0][1]['meting']['meter']['net_w'])
                if broken.error:
                    self.assertIn('meter niet uitgelezen: P1 meter not reachable', reports)

    def test_a_safety_check_that_fails_holds_every_battery(self):
        fake = FakeContainer({'/api/v1/stap': answer()})
        with unittest.mock.patch.object(runner.safety, 'decide', side_effect=OverflowError('int too large')):
            summary = self.cycle(fake)
        self.assertEqual((self.b1.powers, self.b2.powers), ([0], [0]))
        self.assertIn('accu-1 VASTHOUDEN', summary)
        self.assertTrue(any('veiligheidscontrole mislukt' in r for r in self.fresh_state().reported))
        self.assertEqual(self.fresh_state().previous, {'accu-1': 'VASTHOUDEN', 'accu-2': 'VASTHOUDEN'})

    def test_one_battery_failing_does_not_stop_the_other(self):  # Review Focus 2
        self.b1.error = DriverError('battery did not answer ES.GetStatus in time')
        fake = FakeContainer({'/api/v1/stap': answer()})
        summary = self.cycle(fake)
        self.assertEqual(self.b2.powers, [-800])
        accus = fake.posts[0][1]['meting']['accus']
        self.assertEqual(accus[0]['naam'], 'accu-1')
        self.assertIsNone(accus[0]['soc'])  # unknown values pass through as None
        reports = self.fresh_state().reported
        self.assertIn('accu-1 niet uitgelezen: battery did not answer ES.GetStatus in time', reports)
        self.assertIn('accu-2 ONTLADEN', summary)

    def test_one_battery_command_failing_does_not_stop_the_other(self):  # Review Focus 2
        self.b1.power_error = DriverError('battery refused ES.SetMode')
        self.b2.error = RuntimeError('a bug in a driver')  # not even a DriverError
        self.state.previous = {'accu-1': 'AUTO'}
        summary = self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.assertIn('accu-1 MISLUKT', summary)
        self.assertEqual(self.b2.powers, [0])  # commanded, but held: its state of charge is unknown
        stored = self.fresh_state()
        # what the failed one does now is unknown: it counts as commanded, and nothing counts as sent
        self.assertEqual(stored.previous, {'accu-1': 'VASTHOUDEN', 'accu-2': 'VASTHOUDEN'})
        self.assertIn('accu-1 aansturen mislukt: battery refused ES.SetMode', stored.reported)

    def test_container_down_uses_the_cached_plan_also_after_a_restart(self):  # Review Focus 3
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), now=datetime(2026, 12, 9, 9, 16, tzinfo=UTC))
        self.b1.powers.clear()
        self.b2.powers.clear()
        restarted = self.fresh_state()
        down = FakeContainer()
        summary = self.cycle(down, state=restarted)
        self.assertIn('| cached plan of 09:16 UTC |', summary)
        self.assertEqual(self.b1.powers, [2500])  # cached command: the battery's max_w from the config
        self.assertEqual(self.b2.powers, [-2500])
        self.assertIn(
            'container niet gebruikt (connection to the container refused), verder met het bewaarde plan',
            self.fresh_state().reported,
        )

    def test_container_down_without_plan_follows_the_house(self):  # Review Focus 3
        self.meter.reading = meter(net_w=1000)
        summary = self.cycle(FakeContainer())
        self.assertIn('| fallback AUTO |', summary)
        self.assertEqual(self.b1.powers, [-450])  # 1000 W * 0.9 shared by two batteries, delivering
        self.assertEqual(self.b2.powers, [-450])

    def test_old_cache_is_not_used(self):
        self.state.cache = {'t_ms': NOW_MS - 121 * 60000, 'answer': answer()}
        self.assertIn('| fallback AUTO |', self.cycle(FakeContainer()))

    def test_invalid_answer_falls_back(self):
        for bad in ({'v': 2, 'opdrachten': [], 'plan': []}, {'v': 1, 'opdrachten': []}, ValueError('weird')):
            with self.subTest(bad=bad):
                self.assertIn('| fallback AUTO |', self.cycle(FakeContainer({'/api/v1/stap': bad})))

    def test_clock_error_is_reported_readably_and_still_falls_back(self):  # Review Focus 4
        fake = FakeContainer({'/api/v1/stap': ContainerError(CLOCK_MESSAGE, 400)})
        summary = self.cycle(fake)
        self.assertIn('fallback AUTO', summary)
        reports = self.fresh_state().reported
        self.assertTrue(any(CLOCK_MESSAGE in r for r in reports), reports)
        self.assertTrue(any(CLOCK_MESSAGE in line for line in self.logs.lines))
        self.assertEqual(self.fresh_state().last_report['text'], next(r for r in reports if CLOCK_MESSAGE in r))

    def test_reports_are_deduplicated_for_six_hours(self):
        self.meter.error = DriverError('P1 meter not reachable')
        auto = answer(opdrachten=[])
        self.cycle(FakeContainer({'/api/v1/stap': auto}))
        count = sum('meter niet uitgelezen' in line for line in self.logs.lines)
        self.cycle(FakeContainer({'/api/v1/stap': auto}), now=NOW + timedelta(hours=1))
        self.assertEqual(sum('meter niet uitgelezen' in line for line in self.logs.lines), count)
        self.assertEqual(self.state.last_report['t'], '2026-12-09T10:31:05.000Z')  # the last one is always kept
        self.cycle(FakeContainer({'/api/v1/stap': auto}), now=NOW + timedelta(hours=7))
        self.assertGreater(sum('meter niet uitgelezen' in line for line in self.logs.lines), count)

    def test_trial_reports_are_logged_but_not_stored(self):
        self.meter.error = DriverError('P1 meter not reachable')
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), live=False)
        lines = self.logs.lines
        self.assertTrue(any('trial, not stored' in line and 'meter niet uitgelezen' in line for line in lines))
        self.assertEqual((self.state.reported, self.state.last_report), ({}, None))

    def test_state_save_failure_is_logged_not_fatal(self):
        with unittest.mock.patch.object(State, 'save', side_effect=OSError('read-only file system')):
            summary = self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.assertIn('accu-1 LADEN', summary)
        self.assertTrue(any('read-only file system' in line for line in self.logs.lines))

    def test_limits_come_from_the_container(self):
        config = bridge_config()
        config['max_w']['accu-1'] = 1000
        config['min']['accu-2'] = 70
        self.b2.reading = battery(65)
        summary = self.cycle(FakeContainer({'/api/v1/stap': answer()}), config=config)
        self.assertEqual(self.b1.powers, [1000])
        self.assertEqual(self.b2.powers, [0])
        self.assertIn('accu-2 VASTHOUDEN (reserve 70%)', summary)

    def test_battery_without_limits_is_skipped_and_reported(self):
        config = bridge_config()
        del config['max_w']['accu-2']
        summary = self.cycle(FakeContainer({'/api/v1/stap': answer()}), config=config)
        self.assertEqual((self.b1.powers, self.b2.powers), ([2000], []))
        self.assertNotIn('accu-2', summary.split(' | ')[-1])
        self.assertTrue(any('accu-2' in r and 'profiel' in r for r in self.fresh_state().reported))

    def test_native_method_is_refused(self):
        fake = FakeContainer({'/api/v1/stap': answer()})
        summary = self.cycle(fake, config=bridge_config(methode='native'))
        self.assertIn('native AUTO is not available in the bridge', summary)
        self.assertEqual((fake.posts, self.b1.powers, self.b2.powers), ([], [], []))
        with self.assertRaises(runner.ConfigError) as ctx:
            runner.battery_configs(bridge_config(method='native'))
        self.assertIn('accu-1', str(ctx.exception))

    def test_no_configuration_does_nothing(self):
        fake = FakeContainer({'/api/v1/stap': answer()})
        for config in ({'config': None, 'min': {}, 'max_w': {}}, {'config': {'meter': None, 'zon': [], 'accus': []}}):
            with self.subTest(config=config):
                summary = runner.run_cycle(
                    mode='step',
                    container=fake,
                    state=self.state,
                    drivers={},
                    config=config,
                    now=NOW,
                    live=True,
                    version='9.9',
                )
                self.assertIn('no batteries configured', summary)
        self.assertEqual(fake.posts, [])


class Fuse(Base):
    """Stricter than the Homey script: without a known phase current the bridge never charges from the grid."""

    def charge(self, **kw):
        fake = FakeContainer({'/api/v1/stap': answer()})
        return self.cycle(fake, **kw)

    def test_no_meter_configured_holds_charging(self):
        self.meter = None
        summary = self.charge()
        self.assertEqual(self.b1.powers, [0])
        self.assertIn('accu-1 VASTHOUDEN (zekering onbekend)', summary)
        self.assertEqual(self.b2.powers, [-800])  # discharging is unchanged
        self.assertIn('zekering onbekend, laden gestopt', self.fresh_state().reported)

    def test_meter_without_phases_holds_charging(self):
        for phases in ((None, None, None), ()):
            with self.subTest(phases=phases):
                self.setUp()
                self.meter.reading = meter(phases=phases)
                summary = self.charge()
                self.assertEqual(self.b1.powers, [0])
                self.assertIn('(zekering onbekend)', summary)
        self.setUp()
        self.meter.reading = {**meter(), 'phases_a': None}
        self.charge()
        self.assertEqual(self.b1.powers, [0])

    def test_one_known_phase_is_enough(self):
        self.meter.reading = meter(phases=(None, 6, None))
        summary = self.charge()
        self.assertEqual(self.b1.powers, [2000])
        self.assertNotIn('zekering onbekend', summary)
        self.assertNotIn('zekering onbekend, laden gestopt', self.fresh_state().reported)

    def test_follow_is_unchanged_without_phases(self):
        self.meter.reading = meter(net_w=-1000, phases=(None, None, None))  # solar surplus: store it
        auto = answer(opdrachten=[{'naam': n, 'actie': 'AUTO', 'vermogen_w': 0} for n in NAMES])
        summary = self.cycle(FakeContainer({'/api/v1/stap': auto}))
        self.assertEqual((self.b1.powers, self.b2.powers), ([500], [500]))
        self.assertNotIn('zekering', summary)


class Secrets(Base):
    SECRET_ERROR = 'GET http://u:p@10.0.0.5/x?token=SECRET failed'

    def test_driver_errors_never_leak_url_secrets(self):
        self.meter.error = DriverError(self.SECRET_ERROR)
        self.b1.error = DriverError(self.SECRET_ERROR)
        self.b2.power_error = DriverError(self.SECRET_ERROR)
        self.solar.error = DriverError(self.SECRET_ERROR)
        summary = self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        stored = self.fresh_state()
        everything = json.dumps([summary, stored.reported, stored.last_report, self.logs.lines])
        self.assertNotIn('SECRET', everything)
        self.assertNotIn('u:p@', everything)
        self.assertIn('meter niet uitgelezen: GET http://10.0.0.5/x failed', stored.reported)
        self.assertIn('accu-2 aansturen mislukt: GET http://10.0.0.5/x failed', stored.reported)

    def test_other_exceptions_give_only_their_type(self):
        self.b1.error = RuntimeError('token=SECRET in a bug')
        self.cycle(FakeContainer({'/api/v1/stap': ValueError('SECRET')}))
        stored = self.fresh_state()
        everything = json.dumps([stored.reported, stored.last_report, self.logs.lines])
        self.assertNotIn('SECRET', everything)
        self.assertIn('accu-1 niet uitgelezen: RuntimeError', stored.reported)

    def test_broken_driver_construction_is_scrubbed(self):
        class Leaky(Driver):
            def __init__(self, settings):
                raise DriverError('bad url http://admin:pw@192.0.2.1/?key=SECRET')

        with unittest.mock.patch.dict(REGISTRY, {'leaky': Leaky}):
            config = bridge_config()
            config['config']['accus'][0]['driver'] = 'leaky'
            built = runner.build_drivers(config)
        with self.assertRaises(DriverError) as ctx:
            built['accus']['accu-1'].read()
        self.assertEqual(str(ctx.exception), 'bad url http://192.0.2.1/')


class Status(Base):
    def test_no_change_touches_no_device(self):
        fake = FakeContainer({'/api/v1/status': {'opdrachten': None}})
        summary = self.cycle(fake, mode='status')
        self.assertEqual(summary, 'Status 09:31 UTC | no change')
        self.assertEqual((self.meter.reads, self.b1.reads, self.b1.powers), (0, 0, []))
        path, body = fake.posts[0]
        self.assertEqual((path, body['koppeling']), ('/api/v1/status', 'bridge 9.9'))
        self.assertEqual(body['t'], '2026-12-09T09:31:05.000Z')
        self.assertNotIn('override', body)

    def test_container_down_leaves_the_fallback_to_the_quarter(self):
        summary = self.cycle(FakeContainer(), mode='status')
        self.assertIn('container not reachable (connection to the container refused)', summary)
        self.assertEqual((self.meter.reads, self.b1.powers), (0, []))

    def quiet(self, **kwargs):
        """A status minute in which the container has no news."""
        self.b1.powers.clear()
        self.b2.powers.clear()
        return self.cycle(FakeContainer({'/api/v1/status': {'v': 1}}), mode='status', now=NOW, **kwargs)

    def test_every_minute_the_last_commands_are_applied_to_fresh_figures(self):
        orders = [{'naam': 'accu-1', 'actie': 'VASTHOUDEN'}, {'naam': 'accu-2', 'actie': 'AUTO'}]
        self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=orders)}))
        self.assertEqual(self.b2.powers, [-450])  # the house takes 500 W
        self.b2.reading = battery(60, -450)
        self.meter.reading = meter(1550)  # the kettle goes on: the house takes 2000 W
        self.assertIn('refresh', self.quiet())
        self.assertEqual((self.b1.powers, self.b2.powers), ([0], [-1800]))
        self.cycle(FakeContainer(), mode='status')  # without the container it goes on too
        self.assertEqual(self.b2.powers[-1], -1800)

    def test_the_fuse_is_watched_every_minute_while_charging(self):
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.assertEqual(self.b1.powers, [2000])
        self.b1.reading = battery(60, 2000)
        self.b2.reading = battery(60, -800)
        self.meter.reading = meter(5000, (24, 5, 5))  # 1.5 A too much: 345 W less
        self.quiet()
        self.assertEqual(self.b1.powers, [1650])

    def test_a_refresh_does_not_ask_why_a_battery_is_still_starting(self):
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.quiet()  # commanded a minute ago, the reading still says 0 W
        self.assertFalse([line for line in self.logs.lines if 'laadt niet' in line])
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.assertTrue([line for line in self.logs.lines if 'laadt niet' in line])

    def test_a_meter_that_misses_one_minute_changes_nothing(self):
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.meter.error = DriverError('no answer')
        self.assertIn('what runs goes on', self.quiet())
        self.assertEqual((self.b1.powers, self.b2.powers), ([], []))
        self.quiet()  # the second minute in a row: the fuse is unknown, so no charging
        self.assertEqual(self.b1.powers, [0])
        self.meter.error = None
        self.quiet()
        self.assertEqual(self.b1.powers, [2000])

    def test_a_battery_that_misses_a_minute_is_left_alone_and_still_counted(self):
        orders = [{'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': 2000}, {'naam': 'accu-2', 'actie': 'AUTO'}]
        self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=orders)}))
        self.b1.error = DriverError('no answer')
        self.meter.reading = meter(2500)  # 500 W for the house, 2000 W for the battery that does not answer
        self.assertIn('accu-1 not read', self.quiet())
        self.assertEqual((self.b1.powers, self.b2.powers), ([], [-450]))  # never the one battery into the other
        self.assertFalse([line for line in self.logs.lines if 'soc onbekend' in line])

    def minutes(self, count):
        """The batteries do what they are told; the meter keeps what it says now. The power of accu-1 per minute."""
        out = []
        for _ in range(count):
            for b in (self.b1, self.b2):
                if b.powers:
                    b.reading = battery(60, b.powers[-1])
            self.quiet()
            for b in (self.b1, self.b2):  # nothing sent: it goes on
                b.powers = b.powers or [b.reading['w']]
            out.append(self.b1.powers[-1])
        return out

    def test_a_meter_that_stands_still_never_ramps_past_the_fuse(self):
        orders = [{'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': 2500}, {'naam': 'accu-2', 'actie': 'VASTHOUDEN'}]
        self.meter.reading = meter(5000, (20, 5, 5))
        self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=orders)}))
        self.assertEqual(self.b1.powers, [550])  # 22.5 A - 20 A
        self.assertEqual(self.minutes(6), [550, 0, 0, 0, 0, 0])
        self.assertTrue([line for line in self.logs.lines if 'steeds dezelfde waarde' in line])
        self.meter.reading = meter(3000, (12, 5, 5))  # it lives again
        self.assertEqual(self.minutes(1), [2400])

    def test_a_meter_that_stands_still_while_following_the_house(self):
        orders = [{'naam': 'accu-1', 'actie': 'AUTO'}, {'naam': 'accu-2', 'actie': 'VASTHOUDEN'}]
        for net, first in ((-500, 500), (500, -450)):
            with self.subTest(net):
                self.b1.powers.clear()
                self.state.meter_seen = None
                self.b1.reading = self.b2.reading = battery(60, 0)
                self.meter.reading = meter(net)
                self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=orders)}))
                self.assertEqual(self.b1.powers, [first])
                self.assertEqual(self.minutes(4), [first, 0, 0, 0])

    def test_no_battery_feeds_another_when_one_cannot_be_read(self):
        # told to charge but full, so it takes nothing; then it misses a reading, on a refresh and on a step
        orders = [{'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': 2000}, {'naam': 'accu-2', 'actie': 'AUTO'}]
        step = FakeContainer({'/api/v1/stap': answer(opdrachten=orders)})
        self.b1.reading = battery(100, 0)
        self.cycle(step)
        self.assertEqual(self.b2.powers, [-450])
        self.b2.reading = battery(60, -450)
        self.meter.reading = meter(51)
        self.b1.error = DriverError('no answer')
        self.quiet()
        self.assertEqual(self.b2.powers, [-450])
        self.b2.powers.clear()
        self.b1.reading = battery(60, 2000)
        self.b1.error = None
        self.meter.reading = meter(2050)
        self.quiet()  # it charges now
        self.b1.error = DriverError('no answer')
        self.b2.powers.clear()
        self.meter.reading = meter(2052)
        self.cycle(step)  # the step holds it and does not let the other one feed it
        self.assertEqual((self.b1.powers[-1], self.b2.powers), (0, [-450]))

    def test_a_battery_that_stays_away_does_not_stop_the_other_for_ever(self):
        orders = [{'naam': n, 'actie': 'AUTO'} for n in NAMES]
        self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=orders)}))
        self.b1.error = DriverError('no answer')
        self.b2.reading = battery(60, -225)
        for i in range(5):
            self.meter.reading = meter(1000 + i)
            self.quiet()
        self.assertEqual(self.b2.powers, [-553])  # its half of the house (1229 W) again, more than the 450 W before

    def test_own_zero_that_fails_leaves_no_old_charge_order_and_is_tried_again(self):
        self.b2.own_auto = True

        def cannot():
            raise DriverError('no such mode')

        self.b2.set_auto = cannot
        orders = [{'naam': 'accu-1', 'actie': 'VASTHOUDEN'}, {'naam': 'accu-2', 'actie': 'AUTO'}]
        step = FakeContainer({'/api/v1/stap': answer(opdrachten=orders)})
        self.state.previous = {'accu-2': 'AUTO'}
        self.cycle(step)
        self.assertEqual(self.b2.powers, [0])
        self.quiet()
        self.assertEqual(self.b2.powers, [0])  # tried again, never left on an old order
        self.assertNotIn('accu-2', self.state.native)

    def handed_over(self):
        """accu-1 with its own AUTO, after a real handover: the state is what that leaves behind."""
        self.b1.own_auto = self.b1.HOLDS_LAST_POWER = True
        self.b1.set_auto = lambda: None
        step = FakeContainer({'/api/v1/stap': answer(opdrachten=[{'naam': 'accu-1', 'actie': 'AUTO'}])})
        self.cycle(step)
        self.assertIn('accu-1', self.state.native)
        self.assertEqual(self.b1.powers, [])
        return step

    def test_own_zero_is_held_when_its_level_gets_unknown(self):
        step = self.handed_over()
        self.b1.reading = battery(None)
        self.cycle(step)  # minute 31: AUTO is not repeated
        self.assertEqual(self.b1.powers, [0])

    def test_own_zero_that_can_no_longer_be_read_is_held_at_the_next_step(self):
        step = self.handed_over()
        self.b1.error = DriverError('gone')
        self.cycle(step)
        self.assertEqual(self.b1.powers, [0])

    def test_own_zero_that_can_no_longer_be_read_is_held_within_the_quarter(self):
        self.handed_over()
        self.b1.error = DriverError('gone')
        self.quiet()
        self.assertEqual(self.b1.powers, [0])
        self.quiet()
        self.assertEqual(self.b1.powers, [])  # it holds already

    def test_a_group_of_batteries_counts_on_every_phase(self):
        self.b1.spans_phases = True
        config = bridge_config()
        config['fase'] = {'accu-1': 1, 'accu-2': 2}
        cfgs, _ = runner.battery_configs(config, self.drivers())
        self.assertEqual([c.phase for c in cfgs], [0, 2])

    def test_a_charge_that_only_takes_surplus_is_not_recorded_as_charging(self):
        self.b1.surplus_only = True
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.assertEqual(self.b1.powers, [2000])
        self.assertEqual(self.state.previous['accu-1'], 'VASTHOUDEN')

    def test_a_surplus_only_charge_is_not_written_again_every_minute(self):
        self.b1.surplus_only = self.b1.HOLDS_LAST_POWER = True
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.meter.reading = meter(600)  # the meter moved along: it is alive
        self.quiet()
        self.assertEqual(self.b1.powers, [])

    def test_own_zero_keeps_the_reserve(self):
        self.b1.own_auto = True
        self.b1.set_auto = lambda: None
        self.b1.reading = battery(20, -1500)  # below its 30% reserve, covering the house
        self.meter.reading = meter(0)
        self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=[{'naam': 'accu-1', 'actie': 'AUTO'}])}))
        self.assertEqual(self.b1.powers, [0])

    def test_a_battery_with_its_own_zero_on_the_meter(self):
        self.b2.own_auto = True
        self.b2.autos = 0
        self.b2.set_auto = lambda: setattr(self.b2, 'autos', self.b2.autos + 1)
        orders = [{'naam': 'accu-1', 'actie': 'VASTHOUDEN'}, {'naam': 'accu-2', 'actie': 'AUTO'}]
        self.cycle(FakeContainer({'/api/v1/stap': answer(opdrachten=orders)}))
        self.quiet()
        self.quiet()
        self.assertEqual((self.b2.autos, self.b2.powers), (1, []))  # handed over once, never told a power

    def test_a_battery_without_a_countdown_is_not_told_the_same_every_minute(self):
        self.b1.HOLDS_LAST_POWER = True
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.b1.reading = battery(60, 2000)
        self.meter.reading = meter(2500)  # the meter moved along: it is alive
        self.quiet()
        self.assertEqual((self.b1.powers, self.b2.powers), ([], [-800]))

    def test_no_refresh_in_trial_or_before_the_first_step(self):
        self.quiet()
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), live=False)
        self.meter.reads = 0
        self.quiet(live=False)
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}))
        self.meter.reads = 0
        self.quiet()
        self.assertEqual((self.meter.reads, self.b1.powers), (0, []))

    def test_dashboard_not_steering_makes_a_status_cycle_trial(self):
        status = {'opdrachten': [{'naam': n, 'actie': 'VASTHOUDEN'} for n in NAMES], 'sturen': False}
        summary = self.cycle(FakeContainer({'/api/v1/status': status}), mode='status')
        self.assertIn('PROEF, niets aangestuurd | container, gewijzigde sturing (proef: dashboard', summary)
        self.assertEqual((self.b1.powers, self.b2.powers), ([], []))
        self.assertIs(self.fresh_state().steer, False)

    def test_explicit_true_clears_a_remembered_false(self):
        self.state.steer = False
        # a status answer without the field changes nothing, also when nothing changed
        self.cycle(FakeContainer({'/api/v1/status': {'opdrachten': None}}), mode='status')
        self.assertIs(self.state.steer, False)
        self.cycle(FakeContainer({'/api/v1/status': {'opdrachten': None, 'sturen': True}}), mode='status')
        self.assertIs(self.state.steer, True)
        self.state.steer = False
        summary = self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=True)}))
        self.assertIn('| LIVE |', summary)
        self.assertEqual(self.b1.powers, [2000])
        self.assertIs(self.fresh_state().steer, True)

    def test_trial_does_not_store_the_flag(self):
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}), live=False)
        status = {'opdrachten': None, 'sturen': False}
        self.cycle(FakeContainer({'/api/v1/status': status}), mode='status', live=False)
        self.assertIsNone(self.state.steer)
        self.assertIsNone(self.fresh_state().steer)

    def test_changed_commands_are_carried_out(self):
        self.state.cache = {'t_ms': NOW_MS - 60000, 'answer': answer()}
        status = {'opdrachten': [{'naam': n, 'actie': 'VASTHOUDEN', 'vermogen_w': 0} for n in NAMES]}
        summary = self.cycle(FakeContainer({'/api/v1/status': status}), mode='status')
        self.assertEqual((self.b1.powers, self.b2.powers), ([0], [0]))
        self.assertIn('| LIVE | container, gewijzigde sturing | accu-1 VASTHOUDEN', summary)
        stored = self.fresh_state()
        self.assertEqual(stored.previous, {'accu-1': 'VASTHOUDEN', 'accu-2': 'VASTHOUDEN'})
        self.assertEqual(stored.cache['answer'], answer())  # a status answer is no plan to fall back on


class Drivers(Base):
    def test_build_drivers_isolates_a_bad_driver(self):
        class Good(FakeDriver):
            def __init__(self, settings):
                super().__init__(meter())

        with unittest.mock.patch.dict(REGISTRY, {'fake': Good}):
            config = bridge_config()
            config['config']['accus'][1]['driver'] = 'gone'
            built = runner.build_drivers(config)
        self.assertIsInstance(built['meter'], Good)
        self.assertIsInstance(built['accus']['accu-1'], Good)
        with self.assertRaises(DriverError) as ctx:
            built['accus']['accu-2'].read()
        self.assertIn('unknown driver: gone', str(ctx.exception))
        with self.assertRaises(DriverError):
            built['accus']['accu-2'].set_power(0)
        self.assertEqual(runner.build_drivers(None), {'meter': None, 'zon': {}, 'accus': {}})


class Loop(Base):
    def make(self, fake, live=False):
        return entry.Bridge(fake, self.state, live=live, version='9.9', make_drivers=lambda config: self.drivers())

    def test_step_at_start_and_once_per_quarter_status_every_minute(self):
        fake = FakeContainer(
            {
                '/api/v1/bridge': bridge_config(),
                '/api/v1/stap': answer(),
                '/api/v1/status': {'opdrachten': None},
            }
        )
        bridge = self.make(fake)
        times = [NOW + timedelta(minutes=m) for m in range(0, 16)]  # 09:31 .. 09:46
        for t in times:
            bridge.tick(t)
        paths = [p for p, _ in fake.posts if p != '/api/v1/bridge/drivers']  # the catalogue report is tested elsewhere
        self.assertEqual(paths[0], '/api/v1/stap')  # at start
        steps = [times[i] for i, p in enumerate(paths) if p == '/api/v1/stap']
        self.assertEqual([s.strftime('%H:%M') for s in steps], ['09:31', '09:45'])
        self.assertEqual(paths.count('/api/v1/status'), 14)
        self.assertEqual(fake.gets, ['/api/v1/bridge'] * 16)  # config refetched every minute

    def test_config_kept_in_state_when_the_container_is_down(self):
        self.state.config = bridge_config()
        self.state.save()
        state = self.fresh_state()
        fake = FakeContainer()
        bridge = entry.Bridge(fake, state, live=False, version='9.9', make_drivers=lambda config: self.drivers())
        summary = bridge.tick(NOW)
        self.assertIn('fallback AUTO', summary)
        self.assertEqual(self.fresh_state().config, bridge_config())

    def test_new_config_is_stored_and_drivers_rebuilt_only_on_change(self):
        built = []

        def make_drivers(config):
            built.append(config)
            return self.drivers()

        fake = FakeContainer({'/api/v1/bridge': bridge_config(), '/api/v1/status': {'opdrachten': None}})
        bridge = entry.Bridge(fake, self.state, live=False, version='9.9', make_drivers=make_drivers)
        bridge.tick(NOW)
        bridge.tick(NOW + timedelta(minutes=1))
        self.assertEqual(built, [None, bridge_config()])  # the stored (empty) one first, then the fetched one
        self.assertEqual(self.fresh_state().config, bridge_config())
        fake.routes['/api/v1/bridge'] = {'unexpected': True}  # a malformed answer keeps what we have
        bridge.tick(NOW + timedelta(minutes=2))
        self.assertEqual(len(built), 2)
        changed = bridge_config()
        changed['max_w']['accu-1'] = 1200
        fake.routes['/api/v1/bridge'] = changed
        bridge.tick(NOW + timedelta(minutes=3))
        self.assertEqual(len(built), 3)

    def test_a_crashing_cycle_does_not_stop_the_loop(self):
        bridge = self.make(FakeContainer({'/api/v1/bridge': bridge_config()}))
        with unittest.mock.patch.object(runner, 'run_cycle', side_effect=RuntimeError('boom')):
            self.assertIsNone(bridge.tick(NOW))
        self.assertTrue(any('boom' in line for line in self.logs.lines))

    def test_wake_is_just_after_the_next_minute(self):
        self.assertAlmostEqual(entry.seconds_to_next_tick(NOW), 55.5)
        self.assertAlmostEqual(entry.seconds_to_next_tick(NOW.replace(second=59, microsecond=900000)), 0.6)

    def test_run_stops_on_the_event(self):
        stop = threading.Event()
        clock = [NOW]
        waits = []
        ticks = []

        class Fake:
            def tick(self, now):
                ticks.append(now)

            def poll_job(self):
                return False  # no container: wait for the next tick (job polling is tested in test_bridge_jobs)

        def wait(seconds):
            waits.append(seconds)
            clock[0] += timedelta(seconds=seconds)
            if len(waits) == 4:
                stop.set()
            return stop.is_set()

        entry.run(Fake(), wait, lambda: clock[0])
        self.assertEqual(len(ticks), 2)
        self.assertEqual(waits[:2], [entry.JOB_POLL_S, 55.5 - entry.JOB_POLL_S])

    def test_main_needs_url_and_token_and_never_logs_the_token(self):
        out = io.StringIO()
        with redirect_stdout(out), unittest.mock.patch.dict(os.environ, {'BRIDGE_URL': '', 'BRIDGE_TOKEN': ''}):
            self.assertEqual(entry.main([]), 2)
        self.assertIn('BRIDGE_URL', out.getvalue())
        env = {
            'BRIDGE_URL': 'http://127.0.0.1:9',
            'BRIDGE_TOKEN': 'very-secret-token',
            'BRIDGE_LIVE': 'yes',  # anything but '1' is trial
            'BRIDGE_STATE': self.path,
        }
        out = io.StringIO()
        seen = {}

        def fake_run(bridge, wait, clock=None, stopped=None):
            seen['live'] = bridge.live
            bridge.tick(NOW)

        with (
            redirect_stdout(out),
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.object(entry, 'run', fake_run),
            unittest.mock.patch.object(entry.signal, 'signal') as sig,
        ):
            self.assertEqual(entry.main([]), 0)
        self.assertFalse(seen['live'])
        self.assertEqual(logging.getLogger('bridge').level, logging.DEBUG)  # main() restores what it changed
        self.assertEqual({c.args[0] for c in sig.call_args_list}, {entry.signal.SIGTERM, entry.signal.SIGINT})
        text = out.getvalue()
        self.assertIn('trial', text)
        self.assertNotIn('very-secret-token', text)


class Version(unittest.TestCase):
    def test_version_comes_from_the_planner(self):
        self.assertEqual(__version__, planner_version)


class StateFields(Base):
    def test_steer_and_reports_survive_a_restart(self):
        self.state.steer = False
        self.state.reported = {'x': NOW_MS}
        self.state.last_report = {'t': '2026-12-09T09:31:05.000Z', 'text': 'x'}
        self.state.save()
        other = self.fresh_state()
        self.assertEqual(
            (other.steer, other.reported, other.last_report), (False, {'x': NOW_MS}, self.state.last_report)
        )

    def test_wrong_types_are_dropped(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'steer': 'nee', 'reported': {'a': 'x', 'b': True, 'c': 5}, 'last_report': {'t': 1}}, f)
        other = self.fresh_state()
        self.assertEqual((other.steer, other.reported, other.last_report), (None, {'c': 5}, None))


class FakeBattery(Driver):
    """Registered as a driver for the smoke test only; records what the runner commanded, per name."""

    ROLE = 'battery'
    powers: dict = {}

    def read(self):
        return {**battery(70), 'silent_s': None}

    def set_power(self, watt):
        FakeBattery.powers.setdefault(self.settings['host'], []).append(watt)


class FakeMeter(Driver):
    ROLE = 'meter'

    def read(self):
        return meter(net_w=800, phases=(4, 3, 2))


class QuickServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # HTTPServer.server_bind calls socket.getfqdn(), which can take seconds
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()[:2]
        self.server_name, self.server_port = self.server_address


class Smoke(test_control.ServerCase, Base):
    """A full cycle against the real container: configuration over GET /api/v1/bridge, a real /api/v1/stap."""

    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = QuickServer(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def clean(self):
        with storage.db() as con:
            con.execute(
                "DELETE FROM kv WHERE k IN ('bridge_config', 'steer', 'override', 'homey_override', 'control_pending',"
                " 'strategy', 'last_measurement')"
            )

    def setUp(self):
        Base.setUp(self)
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        self.clean()
        self.addCleanup(self.clean)
        self.now_ms = fa.parse_iso(fixture['invoer']['nu'])
        self.now = datetime.fromtimestamp(self.now_ms / 1000, UTC)
        with storage.db() as con:
            storage.kv_zet(
                con,
                'bridge_config',
                {
                    'meter': {'driver': 'smoke_meter', 'settings': {}},
                    'zon': [],
                    'accus': [
                        {'naam': n, 'driver': 'smoke_battery', 'settings': {'host': n}, 'max_w': None} for n in NAMES
                    ],
                },
            )
        FakeBattery.powers = {}
        patches = [
            unittest.mock.patch.dict(REGISTRY, {'smoke_battery': FakeBattery, 'smoke_meter': FakeMeter}),
            unittest.mock.patch.object(control, '_now_ms', return_value=self.now_ms),
            test_control.offline(),
            unittest.mock.patch.object(test_control.sources.log, 'warning'),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.container = Container(f'http://127.0.0.1:{self.httpd.server_address[1]}', 'test', timeout=10)

    def full_cycle(self, live):
        config = self.container.get('/api/v1/bridge')
        self.assertEqual(sorted(config['max_w']), NAMES)
        return runner.run_cycle(
            mode='step',
            container=self.container,
            state=self.state,
            drivers=runner.build_drivers(config),
            config=config,
            now=self.now,
            live=live,
            version=__version__,
        )

    def test_live_step_reaches_the_container_and_the_batteries(self):
        summary = self.full_cycle(live=True)
        self.assertIn('| LIVE | container |', summary)
        with storage.db() as con:
            stored = storage.kv_lees(con, 'last_measurement')[0]
        self.assertEqual(stored['meting']['meter']['net_w'], 800)
        self.assertEqual(sorted(FakeBattery.powers), NAMES)
        self.assertEqual(self.fresh_state().cache['t_ms'], self.now_ms)
        for name in NAMES:
            self.assertEqual(len(FakeBattery.powers[name]), 1)
            self.assertIn(f'{name} ', summary)

    def test_trial_step_reaches_the_container_but_no_battery(self):
        summary = self.full_cycle(live=False)
        self.assertIn('| PROEF, niets aangestuurd | container |', summary)
        with storage.db() as con:
            self.assertIsNotNone(storage.kv_lees(con, 'last_measurement')[0])
        self.assertEqual(FakeBattery.powers, {})
        self.assertIsNone(self.fresh_state().cache)


class SocUnknown(Base):
    def test_unknown_soc_holds_whatever_the_command(self):
        for reading, error in ((battery(None), None), (None, DriverError('battery did not answer'))):
            with self.subTest(error=error):
                self.setUp()
                self.b1.reading, self.b1.error = reading, error
                summary = self.cycle(FakeContainer({'/api/v1/stap': answer()}))
                self.assertEqual((self.b1.powers, self.b2.powers), ([0], [-800]))
                self.assertIn('accu-1 VASTHOUDEN (soc onbekend)', summary)
                self.assertIn('accu-1: soc onbekend, accu vastgehouden', self.fresh_state().reported)

    def test_follow_is_held_too(self):
        self.b1.reading = battery(None)
        auto = answer(opdrachten=[{'naam': n, 'actie': 'AUTO', 'vermogen_w': 0} for n in NAMES])
        self.meter.reading = meter(net_w=1000)
        self.cycle(FakeContainer({'/api/v1/stap': auto}))
        self.assertEqual(self.b1.powers, [0])


class HoldsLastPower(Base):
    """A battery whose driver keeps its last power gets one 0 W hold when the bridge lets go of it."""

    def setUp(self):
        super().setUp()
        self.b1.HOLDS_LAST_POWER = True  # b2 expires by itself, like a Marstek
        self.state.previous = {'accu-1': 'LADEN', 'accu-2': 'LADEN'}  # this bridge commanded them before

    def test_dashboard_switching_a_live_bridge_to_trial(self):
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}))
        self.assertEqual((self.b1.powers, self.b2.powers), ([0], []))
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}), now=NOW + timedelta(minutes=15))
        self.assertEqual(self.b1.powers, [0])  # once, at the switch

    def test_status_without_changes_switching_to_trial_holds_and_is_remembered_at_once(self):
        self.cycle(FakeContainer({'/api/v1/status': {'opdrachten': None, 'sturen': False}}), mode='status')
        self.assertEqual((self.b1.powers, self.b2.powers), ([0], []))
        self.assertIs(self.fresh_state().steer, False)  # a restart now still knows it

    def test_a_trial_bridge_never_commands(self):
        self.state.previous = {}
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}), live=False)
        self.assertEqual(self.b1.powers, [])
        bridge = entry.Bridge(
            FakeContainer(), self.state, live=False, version='9.9', make_drivers=lambda c: self.drivers()
        )
        bridge.tick(NOW)
        bridge.stop(NOW)
        self.assertEqual(self.b1.powers, [])

    def test_battery_no_longer_commanded_is_held(self):
        self.state.previous = {'accu-1': 'LADEN', 'accu-2': 'LADEN'}
        config = bridge_config()
        del config['max_w']['accu-1']  # still configured, but no limits any more: not commanded
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), config=config)
        self.assertEqual(self.b1.powers, [0])
        self.assertNotIn('accu-1', self.fresh_state().previous)

    def test_battery_removed_from_the_configuration_is_held_through_its_old_driver(self):
        self.state.config = bridge_config()
        self.state.previous = {'accu-1': 'LADEN', 'accu-2': 'LADEN'}
        self.state.save()
        state = self.fresh_state()  # a restart: the stored configuration still has accu-1
        smaller = bridge_config()
        smaller['config']['accus'] = smaller['config']['accus'][1:]
        fake = FakeContainer({'/api/v1/bridge': smaller, '/api/v1/stap': answer()})
        bridge = entry.Bridge(fake, state, live=True, version='9.9', make_drivers=lambda c: self.drivers())
        bridge.tick(NOW)
        self.assertEqual(self.b1.powers, [0])
        self.assertNotIn('accu-1', self.fresh_state().previous)

    def test_graceful_stop_of_a_live_bridge(self):
        fake = FakeContainer({'/api/v1/bridge': bridge_config(), '/api/v1/stap': answer()})
        bridge = entry.Bridge(fake, self.state, live=True, version='9.9', make_drivers=lambda c: self.drivers())
        bridge.tick(NOW)
        self.assertEqual(self.b1.powers, [2000])
        bridge.stop(NOW + timedelta(seconds=20))
        self.assertEqual((self.b1.powers, self.b2.powers), ([2000, 0], [-800]))
        self.assertNotIn('accu-1', self.fresh_state().previous)  # let go of

    def test_a_failing_hold_is_reported_not_fatal(self):
        self.b1.power_error = DriverError('device not reachable')
        held = runner.hold_batteries({'accu-1': self.b1, 'accu-2': self.b2}, NAMES, self.state, NOW, 'bridge stopt')
        self.assertEqual(held, [])
        self.assertIn('accu-1 niet op 0 W gezet (bridge stopt): device not reachable', self.state.reported)

    def test_a_bridge_that_never_commanded_releases_nothing(self):
        self.state.previous = {}
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}))
        self.assertEqual((self.b1.powers, self.b2.powers), ([], []))

    def test_a_release_that_fails_is_tried_again_every_minute(self):
        self.b1.power_error = DriverError('no answer')
        self.cycle(FakeContainer({'/api/v1/stap': answer(sturen=False)}))
        self.assertEqual(self.state.releasing, {'accu-1'})
        self.assertEqual(self.fresh_state().releasing, {'accu-1'})  # also after a restart
        self.b1.power_error = None
        self.cycle(FakeContainer(), mode='status')
        self.assertEqual((self.b1.powers, self.state.releasing), ([0], set()))

    def test_a_hand_back_that_fails_ends_at_zero_watt(self):
        def cannot():
            raise DriverError('no such mode')

        self.b1.release = cannot
        held = runner.hold_batteries({'accu-1': self.b1}, ['accu-1'], self.state, NOW, 'bridge stopt')
        self.assertEqual((held, self.b1.powers, self.state.releasing), (['accu-1'], [0], set()))

    def bridge(self, fake, state=None, live=True):
        state = state or self.state
        return entry.Bridge(fake, state, live=live, version='9.9', make_drivers=self.make)

    def make(self, config):
        names = [a['naam'] for a in config['config']['accus']] if config else []
        all_of = self.drivers()
        return {**all_of, 'accus': {n: all_of['accus'].get(n, self.b2) for n in names}}

    def remove_while_unreachable(self, live=True):
        self.state.config = bridge_config()
        self.state.previous = {'accu-1': 'LADEN'}
        self.b1.power_error = DriverError('no answer')
        smaller = bridge_config()
        smaller['config']['accus'] = smaller['config']['accus'][1:]
        fake = FakeContainer({'/api/v1/bridge': smaller, '/api/v1/stap': answer()})
        bridge = self.bridge(fake, live=live)
        patch = unittest.mock.patch.object(runner, '_build', lambda item: self.b1)
        patch.start()
        self.addCleanup(patch.stop)
        bridge.tick(NOW)
        return bridge

    def test_a_removed_battery_that_could_not_be_released_is_tried_again(self):
        bridge = self.remove_while_unreachable()
        self.assertEqual([o['naam'] for o in self.fresh_state().orphans], ['accu-1'])  # also after a restart
        self.b1.power_error = None
        bridge.tick(NOW + timedelta(minutes=1))
        self.assertEqual((self.b1.powers, self.state.orphans, self.state.releasing), ([0], [], set()))

    def test_a_removed_battery_is_given_up_after_a_day(self):
        bridge = self.remove_while_unreachable()
        bridge.tick(NOW + timedelta(hours=25))
        self.assertEqual(len(self.state.orphans), 1)  # a bridge that was off a day has hardly tried yet
        for minute in range(runner.ORPHAN_TRIES):
            bridge.tick(NOW + timedelta(hours=25, minutes=minute))
        self.assertEqual(self.state.orphans, [])

    def test_a_release_through_a_broken_driver_keeps_waiting(self):
        broken = runner._Broken('driver file gone')
        self.state.releasing = {'accu-1'}
        runner.hold_batteries({'accu-1': broken}, ['accu-1'], self.state, NOW, 'x')
        self.assertEqual(self.state.releasing, {'accu-1'})

    def test_a_guessed_power_makes_no_room_on_the_fuse(self):
        charge = answer(opdrachten=[{'naam': n, 'actie': 'LADEN', 'vermogen_w': 2500} for n in NAMES])
        self.meter.reading = meter(net_w=5000, phases=(24, 24, 24))
        self.state.sent = {'accu-1': 2500}
        self.b1.reading = battery(60, None)
        self.cycle(FakeContainer({'/api/v1/stap': charge}))
        with_guess = self.b1.powers[-1]
        self.assertLess(with_guess, 1000)  # nothing is taken back that nobody measured

    def test_a_release_that_waits_is_finished_after_a_restart_in_trial(self):
        self.state.previous, self.state.releasing = {'accu-1': 'LADEN'}, {'accu-1'}
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), live=False)
        self.assertEqual((self.b1.powers, self.state.releasing), ([0], set()))

    def test_a_trial_start_after_a_crash_releases_what_was_commanded(self):
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), live=False)
        self.cycle(FakeContainer({'/api/v1/stap': answer()}), live=False, now=NOW + timedelta(minutes=15))
        self.assertEqual((self.b1.powers, self.b2.powers), ([0], []))

    def test_a_state_of_an_older_bridge_releases_nothing(self):
        Path(self.path).write_text(json.dumps({'previous': {'accu-1': 'LADEN'}}), encoding='utf-8')
        self.assertEqual(self.fresh_state().previous, {})

    def test_an_unread_battery_that_charges_is_told_to_stop_at_the_refresh(self):
        self.state.previous = {}
        self.cycle(FakeContainer({'/api/v1/stap': answer()}))
        self.b1.error = DriverError('no answer')
        self.cycle(FakeContainer({'/api/v1/status': {'opdrachten': None}}), mode='status')
        self.cycle(FakeContainer({'/api/v1/status': {'opdrachten': None}}), mode='status')
        self.assertEqual(self.b1.powers, [2000, 0])

    def test_a_power_that_is_too_old_counts_as_what_the_battery_was_told(self):
        auto = answer(opdrachten=[{'naam': n, 'actie': 'AUTO', 'vermogen_w': 0} for n in NAMES])
        self.meter.reading = meter(net_w=800)  # accu-1 takes it all
        self.state.previous, self.state.sent = {'accu-1': 'LADEN'}, {'accu-1': 800}
        self.b1.reading = battery(60, None)
        self.cycle(FakeContainer({'/api/v1/stap': auto}))
        self.assertEqual(self.b2.powers, [0])  # it does not discharge into the other one

    def test_a_battery_that_changed_driver_is_commanded_again(self):
        self.state.config = bridge_config()
        self.state.sent, self.state.previous = {'accu-1': 2000}, {'accu-1': 'LADEN'}
        other = bridge_config()
        other['config']['accus'][0]['settings'] = {'host': 'x'}
        self.b1.HOLDS_LAST_POWER = False
        bridge = self.bridge(FakeContainer())
        bridge.drivers = bridge.make_drivers(self.state.config)
        bridge._built_config, bridge._built_for = self.state.config, 'before'
        self.state.config = other
        bridge._ensure_drivers(NOW)
        self.assertEqual((self.state.sent, self.state.previous), ({}, {}))

    def test_compose_gives_the_holds_time_to_run(self):
        root = Path(__file__).resolve().parent.parent
        compose = (root / 'docker-compose.yml').read_text(encoding='utf-8')
        bridge = compose[compose.index('  bridge:') :]
        self.assertIn('stop_grace_period: 60s', bridge)
        self.assertIn('stop_grace_period', (root / 'docs' / 'bridge.md').read_text(encoding='utf-8'))

    def test_main_stops_the_bridge(self):
        env = {'BRIDGE_URL': 'http://127.0.0.1:9', 'BRIDGE_TOKEN': 't', 'BRIDGE_LIVE': '1', 'BRIDGE_STATE': self.path}
        with (
            redirect_stdout(io.StringIO()),
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.object(entry, 'run'),
            unittest.mock.patch.object(entry.signal, 'signal'),
            unittest.mock.patch.object(entry.Bridge, 'stop') as stop,
        ):
            self.assertEqual(entry.main([]), 0)
        stop.assert_called_once()


if __name__ == '__main__':
    unittest.main()
