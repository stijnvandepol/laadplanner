"""The installable dashboard: manifest, icons, service worker and which static files need no password."""

import base64
import http.client
import json
import os
import re
import struct
import sys
import tempfile
import threading
import unittest
import unittest.mock
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')

import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from planner import __version__  # noqa: E402

STATIC = Path(__file__).resolve().parent.parent / 'app' / 'static'
PUBLIC = (
    '/manifest.webmanifest',
    '/sw.js',
    '/icons/icon.svg',
    '/icons/icon-192.png',
    '/icons/icon-512.png',
    '/icons/apple-touch-icon.png',
)


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n', path
    assert data[12:16] == b'IHDR', path
    return struct.unpack('>II', data[16:24])


class Files(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((STATIC / 'manifest.webmanifest').read_text(encoding='utf-8'))

    def test_manifest_has_the_required_members(self):
        m = self.manifest
        self.assertEqual(m['name'], 'Laadplanner')
        self.assertTrue(m['short_name'])
        self.assertEqual((m['start_url'], m['scope'], m['display']), ('/', '/', 'standalone'))
        for key in ('theme_color', 'background_color'):
            self.assertRegex(m[key], r'^#[0-9a-f]{6}$')

    def test_manifest_icons_exist_with_the_declared_size(self):
        sizes = set()
        for icon in self.manifest['icons']:
            path = STATIC / icon['src']
            self.assertTrue(path.is_file(), icon['src'])
            if icon['type'] == 'image/png':
                w, h = (int(x) for x in icon['sizes'].split('x'))
                self.assertEqual(png_size(path), (w, h), icon['src'])
                sizes.add(w)
        self.assertTrue({192, 512} <= sizes)
        purposes = [i['purpose'] for i in self.manifest['icons']]
        self.assertTrue(set(purposes) <= {'any', 'maskable'}, purposes)
        self.assertIn('maskable', purposes)
        self.assertEqual(png_size(STATIC / 'icons' / 'apple-touch-icon.png'), (180, 180))
        self.assertTrue((STATIC / 'icons' / 'icon.svg').read_text(encoding='utf-8').startswith('<svg'))

    def test_page_links_manifest_icon_and_theme_colours(self):
        html = (STATIC / 'index.html').read_text(encoding='utf-8')
        self.assertIn('<link rel="manifest" href="manifest.webmanifest">', html)
        self.assertIn('rel="apple-touch-icon"', html)
        self.assertIn('name="apple-mobile-web-app-capable"', html)
        self.assertEqual(
            len(re.findall(r'<meta name="theme-color"[^>]*media="\(prefers-color-scheme: (?:light|dark)\)"', html)), 2
        )

    def test_registration_only_on_https_or_localhost(self):
        html = (STATIC / 'index.html').read_text(encoding='utf-8')
        guard = "location.protocol === 'https:' || ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)"
        self.assertIn(guard, html)
        # the registration comes after the guard, and nowhere else
        self.assertLess(html.index(guard), html.index('serviceWorker.register'))
        self.assertEqual(html.count('serviceWorker.register'), 1)

    def test_service_worker_never_touches_the_api(self):
        sw = (STATIC / 'sw.js').read_text(encoding='utf-8')
        shell = re.search(r'const SHELL = \[(.*?)\];', sw, re.S).group(1)
        self.assertNotIn('/api', shell)
        self.assertIn("url.pathname.startsWith('/api/')", sw)
        self.assertIn('__VERSION__', sw)
        self.assertIn('caches.delete', sw)
        for path in re.findall(r"'(/[^']*)'", shell):
            if path != '/':
                self.assertTrue((STATIC / path.lstrip('/')).is_file(), path)

    def test_js_files_are_in_the_ci_syntax_check(self):
        ci = (STATIC.parent.parent / '.github' / 'workflows' / 'image.yml').read_text(encoding='utf-8')
        for js in STATIC.glob('*.js'):
            self.assertIn(f'app/static/{js.name}', ci, js.name)


class Served(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path, headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.request('GET', path, headers=headers or {})
            r = con.getresponse()
            return r.status, r, r.read()
        finally:
            con.close()

    def test_mime_types_and_cache_headers(self):
        for path, mime in (
            ('/manifest.webmanifest', 'application/manifest+json'),
            ('/icons/icon-192.png', 'image/png'),
            ('/icons/icon.svg', 'image/svg+xml'),
            ('/app.js', 'text/javascript; charset=utf-8'),
        ):
            status, r, _ = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(r.getheader('Content-Type'), mime, path)
            self.assertEqual(r.getheader('Cache-Control'), 'no-cache', path)

    def test_service_worker_headers_and_version(self):
        status, r, body = self.get('/sw.js')
        self.assertEqual(status, 200)
        self.assertEqual(r.getheader('Service-Worker-Allowed'), '/')
        self.assertEqual(r.getheader('Cache-Control'), 'no-cache')
        self.assertTrue(r.getheader('Content-Type').startswith('text/javascript'))
        self.assertIn(f"'laadplanner-{__version__}'".encode(), body)
        self.assertNotIn(b'__VERSION__', body)

    def test_api_answers_are_never_cacheable(self):
        _, r, _ = self.get('/api/nu')
        self.assertEqual(r.getheader('Cache-Control'), 'no-store')

    def test_public_files_need_no_password_everything_else_does(self):
        def basic(pw):
            return {'Authorization': 'Basic ' + base64.b64encode(f'ik:{pw}'.encode()).decode()}

        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            for path in PUBLIC:
                self.assertEqual(self.get(path)[0], 200, path)
            for path in ('/', '/index.html', '/app.js', '/api/overzicht', '/api/nu', '/i18n/nl.json'):
                self.assertEqual(self.get(path)[0], 401, path)
                self.assertEqual(self.get(path, basic('geheim'))[0], 200, path)

    def test_path_tricks_do_not_widen_the_public_list(self):
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            for path in (
                '/icons/../app.js',
                '/manifest.webmanifest/../app.js',
                '/manifest.webmanifest/x',
                '/icons/',
                '/icons/icon-192.png/..',
                '/sw.js/../app.js',
                '//app.js',
                '/icons/%2e%2e/app.js',
                '/sw.js%00',
                '/Manifest.webmanifest',
            ):
                status = self.get(path)[0]
                self.assertIn(status, (401, 404), path)
            self.assertEqual(self.get('/icons/icon-192.png?v=1')[0], 200)


if __name__ == '__main__':
    unittest.main()
