"""install.sh: the files it writes, what it refuses, and that a second run keeps the settings. Nothing is started and
nothing is fetched here (--no-start and the compose file of this checkout)."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which('bash')


@unittest.skipUnless(BASH and shutil.which('curl') and os.name == 'posix', 'needs bash and curl')
class InstallScript(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)

    def run_it(self, *args, folder='site', **env):
        full = {**os.environ, 'LAADPLANNER_COMPOSE': str(ROOT / 'docker-compose.yml'), **env}
        full = full if 'LAADPLANNER_PASSWORD' in env else {k: v for k, v in full.items() if k != 'LAADPLANNER_PASSWORD'}
        command = [BASH, str(ROOT / 'install.sh'), '--yes', '--no-start', '--dir', str(self.home / folder), *args]
        return subprocess.run(command, capture_output=True, text=True, env=full, cwd=self.home, timeout=60)

    def env(self, folder='site'):
        lines = (self.home / folder / '.env').read_text(encoding='utf-8').splitlines()
        return dict(x.split('=', 1) for x in lines if not x.startswith('#'))

    def test_a_new_installation(self):
        out = self.run_it()
        self.assertEqual(out.returncode, 0, out.stderr)
        env = self.env()
        self.assertEqual(env['LAADPLANNER_PORT'], '8095')
        self.assertRegex(env['DASHBOARD_WACHTWOORD'], r'^[A-Za-z0-9]{16}$')
        self.assertRegex(env['DASHBOARD_TOKEN'], r'^[A-Za-z0-9]{40}$')
        self.assertNotIn('COMPOSE_PROFILES', env)  # Homey: no bridge
        self.assertEqual(stat.S_IMODE((self.home / 'site' / '.env').stat().st_mode), 0o600)
        self.assertNotIn(env['DASHBOARD_TOKEN'], out.stdout + out.stderr)
        # Docker makes the data folders itself: made here they would belong to a user the container cannot write as
        self.assertEqual(sorted(p.name for p in (self.home / 'site').iterdir()), ['.env', 'docker-compose.yml'])

    def test_every_site_gets_its_own_secrets(self):
        self.run_it(folder='a')
        self.run_it(folder='b')
        a, b = self.env('a'), self.env('b')
        for key in ('DASHBOARD_WACHTWOORD', 'DASHBOARD_TOKEN'):
            self.assertNotEqual(a[key], b[key])

    def test_options_for_a_roll_out(self):
        options = ('--link', 'bridge', '--port', '9000', '--lat', '51.5', '--lon', '5.1', '--version', '1.4.0')
        out = self.run_it(*options, LAADPLANNER_PASSWORD='Zon-dak')
        self.assertEqual(out.returncode, 0, out.stderr)
        env = self.env()
        self.assertEqual(env['COMPOSE_PROFILES'], 'bridge')
        self.assertEqual(env['BRIDGE_LIVE'], '0')  # never live by itself
        self.assertEqual(env['DASHBOARD_WACHTWOORD'], 'Zon-dak')
        self.assertEqual((env['LAADPLANNER_PORT'], env['LAADPLANNER_VERSION']), ('9000', '1.4.0'))
        self.assertEqual((env['DASHBOARD_LAT'], env['DASHBOARD_LON']), ('51.5', '5.1'))

    def test_a_second_run_keeps_the_settings_and_can_change_the_version(self):
        self.run_it('--link', 'bridge')
        before = self.env()
        self.assertEqual(self.run_it('--link', 'homey', '--password', 'anders').returncode, 0)
        self.assertEqual(self.env(), before)
        self.run_it('--version', '1.4.1')
        self.run_it('--version', '1.4.2')
        self.assertEqual(self.env(), {**before, 'LAADPLANNER_VERSION': '1.4.2'})
        self.assertEqual(stat.S_IMODE((self.home / 'site' / '.env').stat().st_mode), 0o600)

    def test_a_changed_compose_file_is_kept_as_a_backup(self):
        self.run_it()
        compose = self.home / 'site' / 'docker-compose.yml'
        compose.write_text('mine: 1\n', encoding='utf-8')
        self.run_it()
        self.assertEqual([p.read_text() for p in compose.parent.glob('*.bak')], ['mine: 1\n'])
        self.assertIn('services:', compose.read_text(encoding='utf-8'))

    def test_refuses_what_it_cannot_use_and_writes_nothing(self):
        for bad in (
            ('--link', 'zigbee'),
            ('--port', '99999'),
            ('--port', 'x'),
            ('--port', '0'),
            ('--lat', 'noord'),
            ('--version', 'latest'),
            ('--profile', '/does/not/exist'),
            ('--password', 'a b$c'),
            ('--password', 'a\nBRIDGE_LIVE=1'),
            ('--what',),
            ('--link',),
        ):
            with self.subTest(bad):
                out = self.run_it(*bad)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('Stopped:', out.stderr)
                self.assertFalse((self.home / 'site').exists())

    def test_help(self):
        out = subprocess.run([BASH, str(ROOT / 'install.sh'), '--help'], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        self.assertIn('--link', out.stdout)
        self.assertNotIn('set -euo', out.stdout)


if __name__ == '__main__':
    unittest.main()
