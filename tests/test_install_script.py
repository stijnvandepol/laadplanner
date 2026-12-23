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
        names = sorted(p.name for p in (self.home / 'site').iterdir())
        self.assertEqual(names, ['.compose-sum', '.env', '.setup-pending', 'docker-compose.yml'])  # not started yet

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
        (self.home / 'site' / '.setup-pending').unlink()  # as after a run that finished
        before = self.env()
        self.assertEqual(self.run_it('--link', 'homey', '--password', 'anders').returncode, 0)
        self.assertEqual(self.env(), before)
        self.run_it('--version', '1.4.1')
        self.run_it('--version', '1.4.2')
        self.assertEqual(self.env(), {**before, 'LAADPLANNER_VERSION': '1.4.2'})
        self.assertEqual(stat.S_IMODE((self.home / 'site' / '.env').stat().st_mode), 0o600)

    def test_changing_the_version_never_leaves_the_secrets_readable(self):
        self.run_it()
        (self.home / 'site' / '.setup-pending').unlink()
        left = self.home / 'site' / '.env.new'  # from a run that was cut off
        left.write_text('old=1\n', encoding='utf-8')
        left.chmod(0o644)
        tools = self.home / 'tools'
        tools.mkdir()
        (tools / 'chmod').write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')  # the mode must be right from the start
        (tools / 'chmod').chmod(0o755)
        out = self.run_it('--version', '1.4.1', PATH=f'{tools}{os.pathsep}{os.environ["PATH"]}')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(stat.S_IMODE((self.home / 'site' / '.env').stat().st_mode), 0o600)
        self.assertNotIn('old', self.env())
        self.assertFalse(left.exists())

    def test_a_compose_file_changed_by_hand_is_only_replaced_when_asked(self):
        self.run_it()
        compose = self.home / 'site' / 'docker-compose.yml'
        compose.write_text('mine: 1\n', encoding='utf-8')
        out = self.run_it()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('--replace-compose', out.stderr)
        self.assertEqual(compose.read_text(encoding='utf-8'), 'mine: 1\n')
        out = self.run_it('--replace-compose')
        self.assertEqual(out.returncode, 0)
        self.assertIn('Not started yet', out.stdout)
        self.assertEqual([p.read_text() for p in compose.parent.glob('*.bak')], ['mine: 1\n'])
        self.assertIn('services:', compose.read_text(encoding='utf-8'))

    def test_a_replaced_compose_file_is_not_started_by_the_next_run_either(self):
        self.run_it()
        (self.home / 'site' / 'docker-compose.yml').write_text('mine: 1\n', encoding='utf-8')
        self.run_it('--replace-compose')
        log = self.fake_docker(pull_works=True)
        env = {**os.environ, 'LAADPLANNER_COMPOSE': str(ROOT / 'docker-compose.yml')}
        env['PATH'] = f'{self.home / "bin"}:{env["PATH"]}'
        command = [BASH, str(ROOT / 'install.sh'), '--yes', '--dir', str(self.home / 'site')]
        run = lambda: subprocess.run(command, capture_output=True, text=True, env=env, timeout=60)  # noqa: E731
        for created in ('', '2020-01-01T00:00:00Z'):  # no container, or still the one from before
            (self.home / 'created').write_text(created)
            out = run()
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('Not started yet', out.stdout)
            self.assertIn('--force-recreate', out.stdout)  # a plain `up -d` may keep the old container
            self.assertIn('.bak', out.stdout)
            self.assertNotIn('up -d', log.read_text())
        out = subprocess.run([*command, '--no-start'], capture_output=True, text=True, env=env, timeout=60)
        self.assertIn('Not started yet', out.stdout)  # the warning is not lost either
        for old in (self.home / 'site').glob('*.bak'):
            old.unlink()
        self.assertIn('Not started yet', run().stdout)  # also without the old file
        (self.home / 'created').write_text('2099-01-01T00:00:00.5Z')  # started by hand since
        self.assertEqual(run().returncode, 0)
        self.assertIn('up -d', log.read_text())
        self.assertFalse((self.home / 'site' / '.compose-check').exists())

    def test_a_replacement_that_is_cut_off_is_not_forgotten(self):
        self.run_it()
        site = self.home / 'site'
        (site / 'docker-compose.yml').write_text('mine: 1\n', encoding='utf-8')
        tools = self.home / 'tools'
        tools.mkdir()
        (tools / 'mv').write_text(f'#!/bin/sh\n{shutil.which("mv")} "$@"\nkill -9 $PPID\n', encoding='utf-8')
        (tools / 'mv').chmod(0o755)
        out = self.run_it('--replace-compose', PATH=f'{tools}{os.pathsep}{os.environ["PATH"]}')
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('services:', (site / 'docker-compose.yml').read_text(encoding='utf-8'))
        self.assertTrue((site / '.compose-check').exists())

    def test_its_own_compose_file_is_renewed_without_asking(self):
        older = self.home / 'older.yml'
        older.write_text('services: {}\n', encoding='utf-8')
        self.run_it(LAADPLANNER_COMPOSE=str(older))
        self.assertEqual(self.run_it().returncode, 0)
        self.assertIn('laadplanner', (self.home / 'site' / 'docker-compose.yml').read_text(encoding='utf-8'))

    def test_an_installation_without_env_keeps_its_token(self):
        # up to 1.3.0 .env was optional: the token is in the database, and a new one would lock out the link
        (self.home / 'site' / 'data').mkdir(parents=True)
        (self.home / 'site' / 'data' / 'accu.db').write_bytes(b'x')
        out = self.run_it('--link', 'bridge')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.env(), {})
        self.assertFalse((self.home / 'site' / '.setup-pending').exists())

    def fake_docker(self, pull_works):
        """A docker and curl that only write down what they are asked."""
        folder = self.home / 'bin'
        folder.mkdir(exist_ok=True)
        log = self.home / 'calls'
        docker = f'#!/bin/sh\necho "docker $*" >> {log}\ncase "$*" in *pull*) exit {0 if pull_works else 1};; '
        docker += f'inspect*) cat {self.home}/created 2>/dev/null;; esac\n'
        (folder / 'docker').write_text(docker)
        curl = f'#!/bin/sh\necho "curl $*" >> {log}\ncase "$*" in '
        curl += f'*/api/v1/bridge) [ ! -f {self.home}/refuse ] || exit 22;; *@*) ;; '
        curl += f'*/api/wizard) cat {self.home}/wizard || exit 28;; */api/bridge) cat {self.home}/bridge;; esac\n'
        (folder / 'curl').write_text(curl)
        (self.home / 'wizard').write_text('{"bevestigd":false}')
        (self.home / 'bridge').write_text('{"config":null}')
        for name in ('docker', 'curl'):
            (folder / name).chmod(0o755)
        return log

    def test_a_first_run_that_failed_is_finished_by_the_next_one(self):
        profile = self.home / 'home.json'
        profile.write_text('{}', encoding='utf-8')
        env = {**os.environ, 'LAADPLANNER_COMPOSE': str(ROOT / 'docker-compose.yml')}
        env = {k: v for k, v in env.items() if k not in ('LAADPLANNER_PASSWORD', 'LAADPLANNER_NO_PULL')}
        env['PATH'] = f'{self.home / "bin"}:{env["PATH"]}'
        command = [BASH, str(ROOT / 'install.sh'), '--yes', '--dir', str(self.home / 'site'), '--link', 'bridge']
        devices = self.home / 'devices.json'
        devices.write_text('{}', encoding='utf-8')
        command += ['--profile', str(profile), '--devices', str(devices)]
        run = lambda: subprocess.run(command, capture_output=True, text=True, env=env, timeout=60)  # noqa: E731
        self.fake_docker(pull_works=False)
        self.assertNotEqual(run().returncode, 0)
        first = self.env()
        log = self.fake_docker(pull_works=True)
        out = run()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.env(), first)
        calls = log.read_text()
        self.assertIn('/api/wizard', calls)
        self.assertIn('/api/instellingen', calls)
        self.assertLess(calls.index('/api/instellingen'), calls.index('/api/v1/bridge'))  # the names come first
        self.assertNotIn(first['DASHBOARD_WACHTWOORD'], calls)  # not visible in the list of processes
        self.assertIn(first['DASHBOARD_WACHTWOORD'], out.stdout)
        self.assertFalse((self.home / 'site' / '.setup-pending').exists())
        # started by hand and set up in the dashboard while the marker was still there: nothing is overwritten
        log.unlink()
        (self.home / 'site' / '.setup-pending').touch()
        (self.home / 'wizard').write_text('{"tonen":false,"bevestigd":true}')
        out = run()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn('/api/instellingen', log.read_text())
        self.assertNotIn(first['DASHBOARD_WACHTWOORD'], out.stdout)
        self.assertFalse((self.home / 'site' / '.setup-pending').exists())
        # no answer to that question: stop, never guess that it is new
        log.unlink()
        (self.home / 'site' / '.setup-pending').touch()
        (self.home / 'wizard').unlink()
        self.assertNotEqual(run().returncode, 0)
        self.assertNotIn('/api/instellingen', log.read_text())
        (self.home / 'site' / '.setup-pending').unlink()
        log.unlink()
        self.assertEqual(run().returncode, 0)  # a third run is an update: settings stay
        self.assertNotIn('/api/instellingen', log.read_text())

    def test_refused_devices_can_be_corrected_and_loaded_again(self):
        for name in ('home.json', 'devices.json'):
            (self.home / name).write_text('{}', encoding='utf-8')
        log = self.fake_docker(pull_works=True)
        env = {k: v for k, v in os.environ.items() if k != 'LAADPLANNER_PASSWORD'}
        env |= {'LAADPLANNER_COMPOSE': str(ROOT / 'docker-compose.yml'), 'PATH': f'{self.home / "bin"}:{env["PATH"]}'}
        command = [BASH, str(ROOT / 'install.sh'), '--yes', '--dir', str(self.home / 'site'), '--link', 'bridge']
        command += ['--profile', str(self.home / 'home.json'), '--devices', str(self.home / 'devices.json')]
        run = lambda: subprocess.run(command, capture_output=True, text=True, env=env, timeout=60)  # noqa: E731
        (self.home / 'refuse').touch()
        self.assertIn('were refused', run().stderr)
        (self.home / 'refuse').unlink()
        (self.home / 'wizard').write_text('{"bevestigd":true}')  # by the profile that was loaded
        log.unlink()
        out = run()
        self.assertIn('Devices loaded', out.stdout)
        self.assertIn(self.env()['DASHBOARD_WACHTWOORD'], out.stdout)
        self.assertNotIn('/api/instellingen', log.read_text())
        # the same, but the owner filled in the devices meanwhile: those stay
        (self.home / 'site' / '.setup-pending').write_text('profile\n')
        (self.home / 'bridge').write_text('{"config":{"meter":null}}')
        log.unlink()
        self.assertIn('its settings stay', run().stdout)
        self.assertNotIn('/api/v1/bridge', log.read_text())

    def test_refuses_what_it_cannot_use_and_writes_nothing(self):
        for bad in (
            ('--link', 'zigbee'),
            ('--port', '99999'),
            ('--port', 'x'),
            ('--port', '0'),
            ('--lat', 'noord'),
            ('--version', 'latest'),
            ('--version', '1.3.0'),
            ('--profile', '/does/not/exist'),
            ('--profile', os.devnull, '--devices', '/does/not/exist'),
            ('--devices', os.devnull),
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
