"""Bridge protocol client, state file and fallback, against a 127.0.0.1 fake (no real container)."""

import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from bridge.protocol import Container, ContainerError, fallback_answer, status_request, step_request, valid_answer
from bridge.state import State

NOW = datetime(2026, 12, 9, 9, 31, 5, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
QUARTER = '2026-12-09T09:30'
TOKEN = 'secret-token-123'
CLOCK_ERROR = 'de klok van de koppeling wijkt meer dan 5 minuten af'  # exact text of planner/control.py


class QuickServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # HTTPServer.server_bind calls socket.getfqdn(), which can take seconds
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()[:2]
        self.server_name, self.server_port = self.server_address


class FakeContainer:
    """Serves one canned (status, body) per path and records the requests."""

    def __init__(self, routes):
        outer = self
        self.routes = routes
        self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length) if length else b''
                outer.seen.append((self.command, self.path, self.headers.get('Authorization'), body))
                status, payload, extra = outer.routes.get(self.path, (404, {'fout': 'onbekend'}, {}))
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _answer

            def log_message(self, *args):
                pass

        self.server = QuickServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def good_answer(**extra):
    answer = {
        'v': 1,
        'opdrachten': [
            {'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': 2000, 'geldig_tot': '2026-12-09T09:45:00.000Z'}
        ],
        'plan': [[QUARTER, 'LADEN', 0.1, 0, 0, 0, 0, {'accu-1': 'LADEN'}]],
    }
    answer.update(extra)
    return answer


class RequestShapes(unittest.TestCase):
    def test_step_request(self):
        measurement = {'meter': {'net_w': 100}, 'zon': [], 'accus': []}
        request = step_request(NOW, QUARTER, measurement, '0.1', None)
        self.assertEqual(
            request,
            {
                'v': 1,
                't': '2026-12-09T09:31:05.000Z',
                'kwartier': QUARTER,
                'koppeling': 'bridge 0.1',
                'meting': measurement,
                'historie': None,
            },
        )

    def test_step_request_history(self):
        request = step_request(NOW, QUARTER, {}, '0.1', {'accu_log': []})
        self.assertEqual(request['historie'], {'accu_log': []})

    def test_status_request(self):
        self.assertEqual(
            status_request(NOW, '0.1', None), {'v': 1, 't': '2026-12-09T09:31:05.000Z', 'koppeling': 'bridge 0.1'}
        )
        request = status_request(NOW, '0.1', {'actie': 'LADEN', 'tot': '2026-12-09T12:00:00.000Z'})
        self.assertEqual(request['override'], {'actie': 'LADEN', 'tot': '2026-12-09T12:00:00.000Z', 'bron': 'bridge'})

    def test_naive_time_is_utc(self):
        request = status_request(datetime(2026, 12, 9, 9, 31), '0.1', None)
        self.assertEqual(request['t'], '2026-12-09T09:31:00.000Z')


class ValidAnswer(unittest.TestCase):
    def test_good(self):
        self.assertTrue(valid_answer(good_answer(), NOW))

    def test_missing_plan(self):
        answer = good_answer()
        del answer['plan']
        self.assertFalse(valid_answer(answer, NOW))
        self.assertFalse(valid_answer(good_answer(plan=None), NOW))

    def test_wrong_version(self):
        self.assertFalse(valid_answer(good_answer(v=2), NOW))
        self.assertFalse(valid_answer(good_answer(v=None), NOW))

    def test_expired(self):
        answer = good_answer()
        answer['opdrachten'][0]['geldig_tot'] = '2026-12-09T09:30:00.000Z'
        self.assertFalse(valid_answer(answer, NOW))

    def test_unparsable_expiry_rejected(self):
        answer = good_answer()
        answer['opdrachten'][0]['geldig_tot'] = 'morgen'
        self.assertFalse(valid_answer(answer, NOW))

    def test_no_expiry_ok(self):
        answer = good_answer()
        del answer['opdrachten'][0]['geldig_tot']
        self.assertTrue(valid_answer(answer, NOW))

    def test_bad_commands(self):
        self.assertFalse(valid_answer(good_answer(opdrachten=[{'actie': 'LADEN'}]), NOW))
        self.assertFalse(valid_answer(good_answer(opdrachten=[None]), NOW))
        self.assertFalse(valid_answer(good_answer(opdrachten='x'), NOW))
        self.assertFalse(valid_answer(None, NOW))
        self.assertFalse(valid_answer([], NOW))


class StateFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'state.json')

    def test_round_trip(self):
        state = State(self.path)
        state.previous = {'accu-1': 'LADEN'}
        state.cache = {'t_ms': NOW_MS, 'answer': good_answer()}
        state.config = {'meter': None, 'zon': [], 'accus': []}
        state.save()
        other = State(self.path)
        other.load()
        self.assertEqual(other.previous, state.previous)
        self.assertEqual(other.cache, state.cache)
        self.assertEqual(other.config, state.config)
        self.assertEqual(os.listdir(self.dir.name), ['state.json'])  # no temp file left behind

    def test_missing_file(self):
        state = State(self.path)
        state.previous = {'x': 'AUTO'}
        state.load()
        self.assertEqual((state.previous, state.cache, state.config), ({}, None, None))

    def test_corrupt_files(self):
        for content in (b'{not json', b'', b'[1, 2]', b'\xff\xfe\x00', b'null'):
            with self.subTest(content=content):
                Path(self.path).write_bytes(content)
                state = State(self.path)
                state.load()
                self.assertEqual((state.previous, state.cache, state.config), ({}, None, None))

    def test_wrong_field_types_are_dropped(self):
        Path(self.path).write_text(
            json.dumps(
                {
                    'previous': {'a': 'LADEN', 'b': 'zzz', 'c': 5},
                    'releasing': [],
                    'cache': {'t_ms': 'x', 'answer': {}},
                    'config': [],
                }
            )
        )
        state = State(self.path)
        state.load()
        self.assertEqual(state.previous, {'a': 'LADEN'})
        self.assertIsNone(state.cache)
        self.assertIsNone(state.config)

    def test_file_is_private(self):
        State(self.path).save()
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_failed_save_keeps_old_file(self):
        state = State(self.path)
        state.previous = {'accu-1': 'LADEN'}
        state.save()
        state.config = {'bad': {1, 2}}  # a set cannot be serialised
        with self.assertRaises(TypeError):
            state.save()
        other = State(self.path)
        other.load()
        self.assertEqual(other.previous, {'accu-1': 'LADEN'})
        self.assertEqual(os.listdir(self.dir.name), ['state.json'])


class Fallback(unittest.TestCase):
    def state(self, age_min, row):
        state = State('unused')
        plan = [
            [QUARTER, 'VERKOPEN', 0.2, 0, 0, 0, 0] + ([row] if row is not None else []),
            ['2026-12-09T09:45', 'LADEN'],
        ]
        state.cache = {'t_ms': NOW_MS - age_min * 60000, 'answer': {'plan': plan, 'gemaakt': 'g'}}
        return state

    def test_cached_row_per_battery(self):
        answer, source = fallback_answer(
            self.state(30, {'accu-1': 'LADEN'}), ['accu-1', 'accu-2'], QUARTER, NOW_MS, {'accu-1': 2400, 'accu-2': 800}
        )
        self.assertEqual(
            answer['opdrachten'],
            [
                {'naam': 'accu-1', 'actie': 'LADEN', 'vermogen_w': 2400, 'reden': 'bewaard plan'},
                {'naam': 'accu-2', 'actie': 'ONTLADEN', 'vermogen_w': 800, 'reden': 'bewaard plan'},
            ],
        )
        self.assertEqual(answer['gemaakt'], 'g')
        self.assertTrue(source.startswith('cached plan of 09:01 UTC'), source)

    def test_joint_action_sell_becomes_discharge(self):
        answer, _ = fallback_answer(self.state(5, None), ['accu-1'], QUARTER, NOW_MS)
        self.assertEqual(answer['opdrachten'][0]['actie'], 'ONTLADEN')
        self.assertEqual(answer['opdrachten'][0]['vermogen_w'], 0)

    def test_old_cache_ignored(self):
        answer, source = fallback_answer(self.state(180, {'accu-1': 'LADEN'}), ['accu-1'], QUARTER, NOW_MS)
        self.assertEqual(
            answer['opdrachten'], [{'naam': 'accu-1', 'actie': 'AUTO', 'vermogen_w': 0, 'reden': 'geen plan'}]
        )
        self.assertIsNone(answer['plan'])
        self.assertEqual(source, 'fallback AUTO')

    def test_no_row_for_this_quarter(self):
        answer, _ = fallback_answer(self.state(10, None), ['accu-1'], '2026-12-09T10:00', NOW_MS)
        self.assertEqual(answer['opdrachten'][0]['actie'], 'AUTO')

    def test_no_cache(self):
        answer, source = fallback_answer(State('unused'), ['accu-1'], QUARTER, NOW_MS)
        self.assertEqual(answer['opdrachten'][0]['reden'], 'geen plan')
        self.assertEqual(source, 'fallback AUTO')

    def test_cache_from_the_future_ignored(self):
        answer, _ = fallback_answer(self.state(-10, None), ['accu-1'], QUARTER, NOW_MS)
        self.assertEqual(answer['opdrachten'][0]['actie'], 'AUTO')

    def test_malformed_cached_plan(self):
        state = State('unused')
        state.cache = {'t_ms': NOW_MS, 'answer': {'plan': [None, 'x', [QUARTER]]}}
        answer, _ = fallback_answer(state, ['accu-1'], QUARTER, NOW_MS)
        self.assertEqual(answer['opdrachten'][0]['actie'], 'AUTO')


class ContainerClient(unittest.TestCase):
    def serve(self, routes):
        fake = FakeContainer(routes)
        self.addCleanup(fake.close)
        return fake

    def test_post_and_get(self):
        fake = self.serve({'/api/v1/stap': (200, {'v': 1}, {}), '/api/v1/bridge': (200, {'config': None}, {})})
        client = Container(fake.url + '/', TOKEN)
        self.assertEqual(client.post('/api/v1/stap', {'v': 1}), {'v': 1})
        self.assertEqual(client.get('/api/v1/bridge'), {'config': None})
        (m1, p1, auth1, body1), (m2, p2, auth2, _) = fake.seen
        self.assertEqual((m1, p1, auth1, json.loads(body1)), ('POST', '/api/v1/stap', f'Bearer {TOKEN}', {'v': 1}))
        self.assertEqual((m2, p2, auth2), ('GET', '/api/v1/bridge', f'Bearer {TOKEN}'))

    def test_connection_refused(self):
        fake = FakeContainer({})
        url = fake.url
        fake.close()
        with self.assertRaises(ContainerError) as ctx:
            Container(url, TOKEN).post('/api/v1/stap', {})
        self.assertIsNone(ctx.exception.status)
        self.assertIn('refused', str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_timeout(self):
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)  # accepts the connection in the kernel, never answers
        self.addCleanup(listener.close)
        with self.assertRaises(ContainerError) as ctx:
            Container(f'http://127.0.0.1:{listener.getsockname()[1]}', TOKEN, timeout=0.3).get('/x')
        self.assertIn('did not answer', str(ctx.exception))

    def test_401(self):
        fake = self.serve({'/api/v1/stap': (401, {'fout': 'token klopt niet'}, {})})
        with self.assertRaises(ContainerError) as ctx:
            Container(fake.url, TOKEN).post('/api/v1/stap', {})
        self.assertEqual(ctx.exception.status, 401)
        self.assertIn('token rejected', str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_400_clock(self):
        fake = self.serve({'/api/v1/stap': (400, {'fout': CLOCK_ERROR}, {})})
        with self.assertRaises(ContainerError) as ctx:
            Container(fake.url, TOKEN).post('/api/v1/stap', {})
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(str(ctx.exception), 'the bridge clock differs more than 5 minutes from the container clock')

    def test_400_other_keeps_container_text(self):
        fake = self.serve({'/api/v1/stap': (400, {'fout': 'meting.accus ontbreekt'}, {})})
        with self.assertRaises(ContainerError) as ctx:
            Container(fake.url, TOKEN).post('/api/v1/stap', {})
        self.assertIn('HTTP 400', str(ctx.exception))
        self.assertIn('meting.accus ontbreekt', str(ctx.exception))

    def test_503_without_json(self):
        fake = self.serve({'/api/v1/stap': (503, b'<html>nope</html>', {})})
        with self.assertRaises(ContainerError) as ctx:
            Container(fake.url, TOKEN).post('/api/v1/stap', {})
        self.assertEqual(ctx.exception.status, 503)

    def test_garbage_instead_of_http(self):
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        self.addCleanup(listener.close)

        def serve():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(b'garbage\r\n\r\n')

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with self.assertRaises(ContainerError) as ctx:
            Container(f'http://127.0.0.1:{listener.getsockname()[1]}', TOKEN).post('/api/v1/stap', {})
        thread.join(5)
        self.assertIn('invalid HTTP answer', str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_bad_answers(self):
        fake = self.serve({'/a': (200, b'not json', {}), '/b': (200, b'[1]', {})})
        client = Container(fake.url, TOKEN)
        for path in ('/a', '/b'):
            with self.subTest(path=path), self.assertRaises(ContainerError):
                client.get(path)

    def test_redirect_refused_and_token_not_forwarded(self):
        target = self.serve({'/steal': (200, {'ok': True}, {})})
        fake = self.serve({'/api/v1/stap': (302, {}, {'Location': target.url + '/steal'})})
        with self.assertRaises(ContainerError) as ctx:
            Container(fake.url, TOKEN).post('/api/v1/stap', {})
        self.assertIn('redirect', str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(target.seen, [])

    def test_bad_url_and_path(self):
        for url in ('ftp://x', 'file:///etc/passwd', 'nonsense'):
            with self.subTest(url=url), self.assertRaises(ContainerError):
                Container(url, TOKEN)
        with self.assertRaises(ContainerError):
            Container('http://127.0.0.1:1', TOKEN).get('api')

    def test_repr_hides_token(self):
        self.assertNotIn(TOKEN, repr(Container('http://127.0.0.1:1', TOKEN)))


if __name__ == '__main__':
    unittest.main()
