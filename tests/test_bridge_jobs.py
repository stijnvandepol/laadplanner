"""Jobs in the bridge: "test this device" (build + one read, never a power command) and "search" (``discover``),
the Marstek UDP search against a local responder, and the loop that polls for a job between minute ticks.

Fast: timeouts patched to tens of milliseconds where a timeout is tested, a fake clock for the loop, UDP on
127.0.0.1 only."""

import json
import logging
import socket
import sys
import threading
import time
import unittest
import unittest.mock
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from bridge import __main__ as entry  # noqa: E402
from bridge import drivers, jobs  # noqa: E402
from bridge.drivers import Driver, DriverError, custom, field, marstek_udp  # noqa: E402
from bridge.drivers.marstek_udp import MarstekUdp  # noqa: E402
from bridge.state import State  # noqa: E402
from test_bridge_custom import NOW, Fixture  # noqa: E402
from test_bridge_custom_loop import FakeContainer  # noqa: E402


class FakeBat(Driver):
    """A battery whose behaviour is chosen by the ``mode`` setting; it fails loudly when commanded."""

    ROLE = 'battery'
    commanded: list = []

    def __init__(self, settings):
        super().__init__(settings)
        if self.settings.get('mode') == 'build':
            raise DriverError(f'cannot log in with {self.settings.get("password")} at http://u:pw@h/x?token=abc')
        if self.settings.get('mode') == 'build_crash':
            raise ValueError('secret=hunter2')

    @classmethod
    def describe(cls):
        return [
            field('host', 'Address'),
            field('mode', 'Mode', 'text', None, False),
            field('port', 'Port', 'number', 80, False),
            field('password', 'Password', 'password', None, False),
            field('apikey', 'API key', 'text', None, False),
        ]

    def read(self):
        mode = self.settings.get('mode')
        s = self.settings
        if mode == 'error':
            raise DriverError(
                f'login {s.get("password")} {s.get("apikey")} {s.get("extra")} failed at http://h/a?token=abc'
            )
        if mode == 'crash':
            raise ValueError('secret=hunter2')
        if mode == 'junk':
            return {'soc': 50, 'w': float('nan'), 'temp': 'hot', 'extra': 5, 'silent_s': 1e12, 'noodstroom_w': True}
        if mode == 'none':
            return 'not a dict'
        if mode == 'hang':
            time.sleep(0.5)
        return {'soc': 50.5, 'w': -300, 'temp': 21, 'geladen_kwh': 1.5}

    def set_power(self, watt):
        type(self).commanded.append(watt)
        raise AssertionError('a test job must never command a battery')


class FakeMeter(Driver):
    ROLE = 'meter'

    def read(self):
        return {'net_w': 120, 'phases_a': [1, None, 3, 4], 'import_kwh': 'x'}


class Finder(Driver):
    ROLE = 'battery'
    answer: object = None

    @classmethod
    def discover(cls):
        if isinstance(cls.answer, Exception):
            raise cls.answer
        return cls.answer


REG = {'fake_bat': FakeBat, 'fake_meter': FakeMeter, 'finder': Finder}


def test_job(driver='fake_bat', slot='accus', **settings):
    return {'id': 'j1', 'soort': 'test', 'driver': driver, 'slot': slot, 'settings': {'host': 'h', **settings}}


class TestJob(unittest.TestCase):
    def setUp(self):
        FakeBat.commanded = []

    def test_reads_once_filters_the_reading_and_never_commands(self):
        out = jobs.run(test_job(), REG)
        self.assertTrue(out['ok'], out)
        self.assertEqual(
            out['lezing'],
            {
                'soc': 50.5,
                'w': -300,
                'temp': 21,
                'silent_s': None,
                'noodstroom_w': None,
                'geladen_kwh': 1.5,
                'ontladen_kwh': None,
            },
        )
        self.assertIsInstance(out['ms'], int)
        self.assertEqual(FakeBat.commanded, [])

    def test_extra_keys_strings_nan_and_huge_numbers_are_dropped(self):
        out = jobs.run(test_job(mode='junk'), REG)
        self.assertTrue(out['ok'])
        lezing = out['lezing']
        self.assertEqual(sorted(lezing), sorted(drivers.READ_KEYS['battery']))
        self.assertEqual(lezing['soc'], 50)
        for key in ('w', 'temp', 'silent_s', 'noodstroom_w'):
            self.assertIsNone(lezing[key], key)
        json.dumps(out, allow_nan=False)

    def test_meter_phases_are_cut_to_three(self):
        out = jobs.run(test_job('fake_meter', 'meter'), REG)
        self.assertEqual(
            out['lezing'], {'net_w': 120, 'phases_a': [1, None, 3], 'import_kwh': None, 'export_kwh': None}
        )

    def test_no_reading(self):
        out = jobs.run(test_job(mode='none'), REG)
        self.assertEqual(out, {'ok': False, 'fout': 'device gave no reading'})

    def test_driver_error_is_scrubbed_and_secrets_are_hidden(self):
        out = jobs.run(test_job(mode='error', password='hunter2', apikey='k3y-value', extra='undeclared'), REG)
        self.assertFalse(out['ok'])
        text = out['fout']
        for secret in ('hunter2', 'k3y-value', 'undeclared', 'token=abc'):
            self.assertNotIn(secret, text)
        self.assertIn('http://h/a', text)
        self.assertLessEqual(len(text), 300)

    def test_a_secret_cut_off_at_the_length_limit_is_hidden_too(self):
        text = 'x' * 296 + 'hunter2'  # the guard cuts error texts to 300 characters: 'hunt' would be left
        self.assertEqual(jobs._redact(text[:300], ['hunter2']), 'x' * 296 + '***')
        self.assertEqual(jobs._redact('ends with hu', ['hunter2']), 'ends with hu')  # two characters say nothing

    def test_secret_pattern_matches_the_container(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))
        import bridgeconf

        self.assertEqual(jobs.SECRET_KEY.pattern, bridgeconf.SECRET_KEY.pattern)

    def test_constructor_errors_are_reported_without_secrets(self):
        out = jobs.run(test_job(mode='build', password='hunter2'), REG)
        self.assertFalse(out['ok'])
        self.assertNotIn('hunter2', out['fout'])
        self.assertNotIn('pw@', out['fout'])
        out = jobs.run(test_job(mode='build_crash'), REG)
        self.assertEqual(out, {'ok': False, 'fout': 'driver crashed: ValueError'})

    def test_crash_in_read_shows_the_type_only(self):
        self.assertEqual(jobs.run(test_job(mode='crash'), REG), {'ok': False, 'fout': 'driver crashed: ValueError'})

    def test_role_must_match_the_slot(self):
        out = jobs.run(test_job('fake_meter', 'accus'), REG)
        self.assertFalse(out['ok'])
        self.assertIn('battery', out['fout'])

    def test_bad_jobs(self):
        for job in (
            test_job('nope'),
            {**test_job(), 'soort': 'write'},
            {**test_job(), 'settings': 'x'},
            {**test_job(), 'slot': 'garage'},
            {**test_job(), 'driver': 5},
            'not a job',
        ):
            with self.subTest(job=job):
                out = jobs.run(job, REG)
                self.assertFalse(out['ok'])
                self.assertIsInstance(out['fout'], str)

    def test_builtin_time_limit_leaves_room_for_three_network_calls(self):
        self.assertEqual(jobs.JOB_TIMEOUT_S, 3 * (drivers.TIMEOUT_S + marstek_udp.QUIET_S) + 2)
        self.assertGreater(jobs.JOB_TIMEOUT_S, marstek_udp.DISCOVER_S)

    def test_a_hanging_builtin_read_is_bounded(self):
        with unittest.mock.patch.object(jobs, 'JOB_TIMEOUT_S', 0.05):
            out = jobs.run(test_job(mode='hang'), REG)
        self.assertEqual(out, {'ok': False, 'fout': 'driver timed out'})
        slot = jobs._builtin_slot(FakeBat)
        self.assertEqual(jobs.run(test_job(), REG), {'ok': False, 'fout': 'driver still busy'})
        for _ in range(300):  # the 0.5 s read ends by itself; then the driver can be tested again
            if not slot.busy():
                break
            time.sleep(0.01)
        self.assertTrue(jobs.run(test_job(), REG)['ok'])


class GuardedJob(Fixture):
    def setUp(self):
        super().setUp()
        FakeBat.commanded = []

    def test_a_custom_driver_is_tested_through_its_guard_and_stays_usable(self):
        reg = {'my_bat': custom.guarded(FakeBat)}
        out = jobs.run(test_job('my_bat'), reg)
        self.assertTrue(out['ok'], out)
        self.assertEqual(FakeBat.commanded, [])
        # the class slot is free again: the bridge can build the same driver right after (no 'driver still busy')
        reg['my_bat']({'host': 'h'}).read()
        self.assertTrue(jobs.run(test_job('my_bat'), reg)['ok'])

    def test_a_hanging_custom_read_times_out_in_its_guard(self):
        self.timeouts(0.05)
        out = jobs.run(test_job('my_bat', mode='hang'), {'my_bat': custom.guarded(FakeBat)})
        self.assertEqual(out, {'ok': False, 'fout': 'driver timed out'})

    def test_a_test_job_calls_validate_through_the_guard(self):
        class Picky(FakeBat):
            @classmethod
            def validate(cls, settings):
                if settings.get('port') == 0:
                    raise DriverError(f'port 0 is not allowed for {settings.get("password")}')

        reg = {'my_bat': custom.guarded(Picky)}
        self.assertTrue(jobs.run(test_job('my_bat', port=8), reg)['ok'])
        out = jobs.run(test_job('my_bat', port=0, password='hunter2'), reg)
        self.assertEqual(out, {'ok': False, 'fout': 'port 0 is not allowed for ***'})

    def test_without_an_own_validate_the_driver_is_built_once(self):
        builds = []

        class Counted(FakeBat):
            def __init__(self, settings):
                super().__init__(settings)
                builds.append(1)

        self.assertTrue(jobs.run(test_job('my_bat'), {'my_bat': custom.guarded(Counted)})['ok'])
        self.assertEqual(len(builds), 1)

    def test_a_hanging_read_is_not_started_again_while_its_thread_lives(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        class Stuck(FakeBat):
            def __init__(self, settings):
                super().__init__(settings)
                if settings.get('mode') == 'short':  # from here only read is short (no own validate: built once)
                    custom.CALL_TIMEOUT_S = 0.05  # (the limit of this constructor call was read before it started)

            def read(self):
                gate.wait(5)
                return {'soc': 1}

        reg = {'my_bat': custom.guarded(Stuck)}
        with unittest.mock.patch.object(custom, 'CALL_TIMEOUT_S', 5):
            self.assertEqual(jobs.run(test_job('my_bat', mode='short'), reg)['fout'], 'driver timed out')
        before = threading.active_count()
        for _ in range(3):  # each click: refused at once, no new thread
            self.assertEqual(jobs.run(test_job('my_bat'), reg), {'ok': False, 'fout': 'driver still busy'})
        self.assertLessEqual(threading.active_count(), before)
        gate.set()
        self.assertTrue(self.until_ok(lambda: jobs.run(test_job('my_bat'), reg)))

    def test_a_hanging_builtin_read_is_not_started_again_while_its_thread_lives(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        class StuckBuiltin(FakeBat):
            def read(self):
                gate.wait(5)
                return {'soc': 1}

        reg = {'stuck': StuckBuiltin}
        with unittest.mock.patch.object(jobs, 'JOB_TIMEOUT_S', 0.05):
            self.assertEqual(jobs.run(test_job('stuck'), reg)['fout'], 'driver timed out')
        before = threading.active_count()
        self.assertEqual(jobs.run(test_job('stuck'), reg), {'ok': False, 'fout': 'driver still busy'})
        self.assertLessEqual(threading.active_count(), before)
        gate.set()
        self.assertTrue(self.until_ok(lambda: jobs.run(test_job('stuck'), reg)))

    def until_ok(self, call):
        for _ in range(300):
            out = call()
            if out['ok']:
                return True
            self.assertEqual(out['fout'], 'driver still busy')
            time.sleep(0.01)
        return False

    def test_custom_discover_output_is_cleaned_inside_the_guard(self):
        class Evil(str):
            pass

        Finder.answer = [{'naam': Evil('x'), 'host': '192.0.2.1', 'info': 'ok'}, {'naam': 'b', 'host': '192.0.2.2'}]
        out = jobs.run({'id': 'j', 'soort': 'zoek', 'driver': 'finder'}, {'finder': custom.guarded(Finder)})
        self.assertTrue(out['ok'], out)
        self.assertEqual(
            out['gevonden'],
            [{'naam': '', 'host': '192.0.2.1', 'info': 'ok'}, {'naam': 'b', 'host': '192.0.2.2', 'info': ''}],
        )
        self.assertIs(type(out['gevonden'][0]['naam']), str)


class TestSearch(unittest.TestCase):
    def search(self, answer, driver='finder'):
        Finder.answer = answer
        return jobs.run({'id': 'j', 'soort': 'zoek', 'driver': driver}, REG)

    def test_driver_without_discover_gives_a_clear_error(self):
        out = self.search(None, 'fake_bat')
        self.assertFalse(out['ok'])
        self.assertIn('cannot search', out['fout'])
        self.assertIn('cannot search', self.search(None)['fout'])

    def test_results_are_bounded_and_scrubbed(self):
        many = [{'naam': f'n{i}', 'host': f'192.0.2.{i}', 'info': 'x'} for i in range(30)]
        out = self.search(many)
        self.assertEqual(len(out['gevonden']), 20)
        odd = [
            'junk',
            {'naam': 'a' * 500, 'host': 'h\x1b\u202e', 'info': 'see http://u:pw@h/x?token=abc'},
            {'naam': 'no host'},
            {'host': 5},
        ]
        out = self.search(odd)
        self.assertEqual(len(out['gevonden']), 1)
        item = out['gevonden'][0]
        self.assertLessEqual(len(item['naam']), 60)
        self.assertEqual(item['host'], 'h')
        self.assertNotIn('token', item['info'])
        self.assertNotIn('pw', item['info'])

    def test_errors(self):
        self.assertFalse(self.search('not a list')['ok'])
        out = self.search(ValueError('secret=hunter2'))
        self.assertEqual(out, {'ok': False, 'fout': 'driver crashed: ValueError'})
        self.assertEqual(self.search(DriverError('no network'))['fout'], 'no network')

    def test_marstek_can_search_and_others_cannot(self):
        cat = drivers.catalogue()
        self.assertTrue(cat['marstek_udp']['zoeken'])
        self.assertFalse(cat['homewizard_p1']['zoeken'])
        self.assertFalse(cat['generic_http']['zoeken'])


class Responder:
    """A fake Marstek on 127.0.0.1: answers the first request with garbage, a reply for another id and real replies."""

    def __init__(self, replies):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.settimeout(2)
        self.port = self.sock.getsockname()[1]
        self.replies, self.request = replies, None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        try:
            raw, addr = self.sock.recvfrom(65535)
        except OSError:
            return
        self.request = json.loads(raw)
        for reply in self.replies(self.request['id']):
            self.sock.sendto(reply if isinstance(reply, bytes) else json.dumps(reply).encode(), addr)

    def close(self):
        self.thread.join(3)
        self.sock.close()


class MarstekDiscover(unittest.TestCase):
    def setUp(self):
        # the search window is the work itself: wide enough that a busy machine still gets the replies in
        for name, value in (('DISCOVER_S', 1.0), ('BROADCAST', '127.0.0.1'), ('SOURCE_PORT', 0)):
            patch = unittest.mock.patch.object(marstek_udp, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_against(self, replies):
        responder = Responder(replies)
        self.addCleanup(responder.close)
        with unittest.mock.patch.object(marstek_udp, 'DISCOVER_PORT', responder.port):
            found = MarstekUdp.discover()
        return found, responder

    def test_parses_replies_and_ignores_garbage(self):
        def replies(request_id):
            good = {'ip': '192.0.2.7', 'device': 'VenusE', 'ver': 155, 'wifi_name': 'home'}
            return [
                b'\xff\xfe not json',
                [1, 2],
                {'id': request_id + 1, 'result': {'ip': '192.0.2.99', 'device': 'other'}},
                {'id': request_id, 'result': 'x'},
                {'id': request_id, 'result': good},
                {'id': request_id, 'result': good},  # the same battery twice
                {'id': request_id, 'result': {'ip': 'a/b?c', 'device': 'VenusC'}},  # bad ip: the source address
            ]

        found, responder = self.run_against(replies)
        self.assertEqual(responder.request['method'], 'Marstek.GetDevice')
        self.assertEqual(responder.request['params'], {'ble_mac': '0'})
        self.assertEqual([f['host'] for f in found], ['127.0.0.1', '127.0.0.1'])  # the source address of the datagram
        self.assertEqual(found[0]['naam'], 'VenusE')
        self.assertIn('reports ip 192.0.2.7', found[0]['info'])
        self.assertIn('155', found[0]['info'])
        self.assertIn('home', found[0]['info'])
        self.assertEqual(found[1]['naam'], 'VenusC')
        self.assertNotIn('reports ip', found[1]['info'])

    def test_deeply_nested_reply_is_skipped(self):
        # too big for one datagram on macOS, so checked on the reply parser: RecursionError must not end the search
        self.assertIsNone(marstek_udp._device(b'[' * 60000, ('127.0.0.1', 30000), 1))
        ok = json.dumps({'id': 1, 'result': {'device': 'VenusE'}}).encode()
        self.assertEqual(marstek_udp._device(ok, ('127.0.0.1', 30000), 1)['naam'], 'VenusE')
        self.assertEqual(marstek_udp._device(ok, ('127.0.0.1', 30000), 2)['naam'], 'VenusE')  # an id of its own

    def test_at_most_twenty(self):
        def replies(request_id):
            return [{'id': request_id, 'result': {'ip': f'192.0.2.{i}', 'device': 'V'}} for i in range(1, 30)]

        found, _ = self.run_against(replies)
        self.assertEqual(len(found), 20)

    def test_send_error_gives_an_empty_list(self):
        with unittest.mock.patch.object(marstek_udp, 'BROADCAST', '256.1.1.1'):
            self.assertEqual(MarstekUdp.discover(), [])
        with unittest.mock.patch.object(marstek_udp.socket, 'socket', side_effect=OSError('no')):
            self.assertEqual(MarstekUdp.discover(), [])

    def test_still_untested(self):
        self.assertFalse(MarstekUdp.TESTED)


class Loop(unittest.TestCase):
    """``run`` with a fake clock: polls every JOB_POLL_S between ticks, never skips a tick."""

    def setUp(self):
        self.clock = [NOW]  # 09:31:05
        self.events = []
        self.waits = []

    def make(self, poll=None, stop_after=40):
        test = self

        class Fake:
            def tick(self, now):
                test.events.append(('tick', now))

            def poll_job(self):
                test.events.append(('poll', test.clock[0]))
                return poll(test) if poll else True

        def wait(seconds):
            self.waits.append(seconds)
            self.clock[0] += timedelta(seconds=seconds)
            return len(self.waits) >= stop_after

        return Fake(), wait

    def ticks(self):
        return [t for kind, t in self.events if kind == 'tick']

    def test_polls_between_ticks_and_ticks_just_after_the_minute(self):
        bridge, wait = self.make(stop_after=24)
        entry.run(bridge, wait, lambda: self.clock[0])
        self.assertTrue(all(0 < w <= entry.JOB_POLL_S for w in self.waits))
        ticks = self.ticks()
        self.assertEqual(ticks[0], NOW)
        self.assertEqual(ticks[1], NOW.replace(minute=32, second=0, microsecond=500000))
        polls = [t for kind, t in self.events if kind == 'poll' and ticks[0] < t < ticks[1]]
        self.assertEqual(len(polls), 11)

    def test_a_long_job_across_the_minute_does_not_skip_the_tick(self):
        def poll(test):
            test.clock[0] += timedelta(seconds=20)  # a job that took 20 s, the last one across 09:32:00.5
            return True

        bridge, wait = self.make(poll, stop_after=5)
        entry.run(bridge, wait, lambda: self.clock[0])
        ticks = self.ticks()
        self.assertGreaterEqual(len(ticks), 2)
        self.assertEqual(ticks[1], NOW.replace(minute=32, second=20))  # right after the job, not a minute later

    def test_a_clock_step_back_does_not_stall_the_ticks(self):
        bridge, wait = self.make(stop_after=40)
        jumped = []

        def stepping(seconds):
            if len(self.waits) == 2 and not jumped:
                self.clock[0] -= timedelta(minutes=10)  # NTP corrects the clock during a wait
                jumped.append(self.clock[0])
            return wait(seconds)

        entry.run(bridge, stepping, lambda: self.clock[0])
        after = [t for t in self.ticks() if t < NOW]
        self.assertTrue(after)
        self.assertLessEqual((after[0] - jumped[0]).total_seconds(), 61)

    def test_no_poll_starts_shortly_before_a_quarter_tick(self):
        self.clock = [NOW.replace(minute=44)]  # 09:44:05; the next tick (09:45:00.5) runs a step
        bridge, wait = self.make(stop_after=14)
        entry.run(bridge, wait, lambda: self.clock[0])
        due = NOW.replace(minute=45, second=0, microsecond=500000)
        polls = [t for kind, t in self.events if kind == 'poll' and t < due]
        self.assertTrue(polls)
        self.assertTrue(all((due - t).total_seconds() >= jobs.job_reserve_s() for t in polls))
        self.assertEqual(self.ticks()[1], due)

    def test_a_failing_poll_stops_polling_until_the_next_tick(self):
        bridge, wait = self.make(lambda test: False, stop_after=4)
        entry.run(bridge, wait, lambda: self.clock[0])
        kinds = [k for k, _ in self.events]
        self.assertEqual(kinds[:4], ['tick', 'poll', 'tick', 'poll'])
        self.assertEqual(self.waits[1], 50.5)  # straight to the next tick after the failed poll

    def test_a_raising_poll_does_not_stop_the_loop(self):
        def poll(test):
            raise RuntimeError('boom')

        bridge, wait = self.make(poll, stop_after=4)
        with self.assertLogs('bridge', 'DEBUG'):
            entry.run(bridge, wait, lambda: self.clock[0])
        self.assertEqual(len(self.ticks()), 2)

    def test_no_tick_after_a_poll_during_which_stop_was_requested(self):
        stopped = []

        def poll(test):
            test.clock[0] += timedelta(seconds=60)  # the job ran past the minute, and SIGTERM came meanwhile
            stopped.append(True)
            return True

        bridge, wait = self.make(poll, stop_after=40)
        entry.run(bridge, wait, lambda: self.clock[0], stopped=lambda: bool(stopped))
        self.assertEqual(len(self.ticks()), 1)  # the start-up tick only: straight on to the 0 W holds

    def test_stop_ends_the_wait_between_polls(self):
        bridge, wait = self.make(stop_after=1)
        entry.run(bridge, wait, lambda: self.clock[0])
        self.assertEqual(self.waits, [entry.JOB_POLL_S])


JOB_PATH = '/api/v1/bridge/job'


class PollJob(unittest.TestCase):
    def setUp(self):
        FakeBat.commanded = []
        patch = unittest.mock.patch.dict(drivers.REGISTRY, {'fake_bat': FakeBat})
        patch.start()
        self.addCleanup(patch.stop)

    def bridge(self, routes):
        container = FakeContainer(routes)
        state = unittest.mock.Mock(spec=State)
        return entry.Bridge(container, state, live=True, version='9.9'), container

    def test_runs_the_job_and_posts_the_result(self):
        job = test_job(password='hunter2')
        bridge, container = self.bridge({JOB_PATH: {'job': job}})
        self.assertTrue(bridge.poll_job())
        ((path, body),) = container.posts
        self.assertEqual(path, JOB_PATH)
        self.assertEqual(body['id'], 'j1')
        self.assertIs(body['ok'], True)
        self.assertEqual(body['resultaat']['lezing']['soc'], 50.5)
        self.assertNotIn('hunter2', json.dumps(body))
        self.assertEqual(FakeBat.commanded, [])
        self.assertEqual(container.timeouts, [jobs.JOB_HTTP_TIMEOUT_S, jobs.JOB_HTTP_TIMEOUT_S])

    def test_failure_is_posted_with_fout(self):
        bridge, container = self.bridge({JOB_PATH: {'job': test_job(mode='crash')}})
        bridge.poll_job()
        ((_, body),) = container.posts
        self.assertEqual(body, {'id': 'j1', 'ok': False, 'fout': 'driver crashed: ValueError'})

    def test_no_job_posts_nothing(self):
        for answer in ({'job': None}, {}, {'job': 'x'}, {'job': {'id': 5}}, []):
            with self.subTest(answer=answer):
                bridge, container = self.bridge({JOB_PATH: answer})
                self.assertTrue(bridge.poll_job())
                self.assertEqual(container.posts, [])

    def test_no_job_is_fetched_once_stop_is_requested(self):
        bridge, container = self.bridge({JOB_PATH: {'job': test_job()}})
        bridge.stop_event.set()
        self.assertFalse(bridge.poll_job())
        self.assertEqual((container.gets, container.posts), ([], []))

    def test_a_job_fetched_as_the_stop_comes_is_not_run(self):
        bridge, container = self.bridge({})
        built = []

        class Stopping(FakeContainer):
            def get(self, path, timeout=None):
                bridge.stop_event.set()  # SIGTERM while the GET was under way
                return {'job': test_job(mode='record')}

        bridge.container = Stopping({})
        with unittest.mock.patch.object(FakeBat, '__init__', lambda self, s: built.append(s)):
            self.assertFalse(bridge.poll_job())
        self.assertEqual((built, bridge.container.posts), ([], []))

    def test_a_running_job_is_left_behind_when_stop_is_requested(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        class Hangs(FakeBat):
            def read(self):
                gate.wait(10)
                return {'soc': 1}

        bridge, container = self.bridge({JOB_PATH: {'job': test_job('hangs')}})
        timer = threading.Timer(0.1, bridge.stop_event.set)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with unittest.mock.patch.dict(drivers.REGISTRY, {'hangs': Hangs}):
            self.assertFalse(bridge.poll_job())
        self.assertLess(time.monotonic() - started, 2)  # not the 12 s of the read's time limit
        self.assertEqual(container.posts, [])

    def test_failing_poll_or_post_is_quiet(self):
        bridge, _ = self.bridge({})  # FakeContainer raises KeyError for an unknown path
        with self.assertNoLogs('bridge', 'INFO'):
            self.assertFalse(bridge.poll_job())

        class Refusing(FakeContainer):
            def post(self, path, body, timeout=None):
                raise OSError('down')

        bridge.container = Refusing({JOB_PATH: {'job': test_job()}})
        with self.assertLogs('bridge', 'DEBUG') as logs:
            self.assertTrue(bridge.poll_job())
        self.assertFalse([r for r in logs.records if r.levelno >= logging.WARNING])


if __name__ == '__main__':
    unittest.main()
