"""The bridge reports its custom drivers to the container: on the first tick, again only when the catalogue
changed, hourly as a refresh, and a failing report never stops the cycle."""

import logging
import unittest
import unittest.mock
from datetime import timedelta
from pathlib import Path

from bridge import __main__ as entry
from bridge.protocol import ContainerError
from bridge.state import State
from test_bridge_custom import BATTERY, GOOD, NOW, Fixture, write
from test_bridge_custom_loop import FakeContainer

REPORT = '/api/v1/bridge/drivers'
CONFIG = {
    'config': {'meter': None, 'zon': [], 'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {}}]},
    'min': {'accu-1': 10},
    'max_w': {'accu-1': 800},
}


class Report(Fixture):
    def setUp(self):
        super().setUp()
        handler = logging.NullHandler()
        logging.getLogger('bridge').addHandler(handler)
        self.addCleanup(logging.getLogger('bridge').removeHandler, handler)
        write(self.dir, 'my_bat.py', BATTERY)
        self.container = FakeContainer(
            {'/api/v1/bridge': CONFIG, '/api/v1/status': {'opdrachten': None}, REPORT: {'ok': True}}
        )
        state = State(str(Path(self.tmp.name) / 'state.json'))
        self.bridge = entry.Bridge(self.container, state, live=False, version='9.9', drivers_dir=self.dir)

    def reports(self):
        return [b for p, b in self.container.posts if p == REPORT]

    def tick(self, minutes):
        self.bridge.tick(NOW + timedelta(minutes=minutes))

    def test_first_tick_reports_only_custom_drivers_errors_and_version(self):
        write(self.dir, 'broken.py', 'def x(:\n')
        self.tick(0)
        (body,) = self.reports()
        self.assertEqual(sorted(body), ['drivers', 'fouten', 'versie'])
        self.assertEqual(body['versie'], '9.9')
        self.assertEqual(sorted(body['drivers']), ['my_bat'])
        self.assertEqual(sorted(body['drivers']['my_bat']), ['rol', 'velden', 'zoeken'])
        self.assertIs(body['drivers']['my_bat']['zoeken'], False)
        self.assertEqual(body['fouten'][0]['bestand'], 'broken.py')

    def test_only_again_when_changed(self):
        self.tick(0)
        self.tick(1)
        self.tick(2)
        self.assertEqual(len(self.reports()), 1)
        write(self.dir, 'demo.py', GOOD)
        self.tick(3)
        self.assertEqual(len(self.reports()), 2)
        self.assertIn('demo_meter', self.reports()[1]['drivers'])
        self.tick(4)
        self.assertEqual(len(self.reports()), 2)
        (self.dir / 'demo.py').unlink()
        self.tick(5)
        self.assertEqual(len(self.reports()), 3)
        self.assertNotIn('demo_meter', self.reports()[2]['drivers'])

    def test_hourly_refresh(self):
        self.tick(0)
        self.tick(59)
        self.assertEqual(len(self.reports()), 1)
        self.tick(60)
        self.assertEqual(len(self.reports()), 2)
        self.tick(61)
        self.assertEqual(len(self.reports()), 2)

    def test_failure_never_stops_the_cycle_and_is_retried_and_logged_once(self):
        calls = []

        def post(path, body):
            self.container.posts.append((path, body))
            if path == REPORT:
                calls.append(1)
                raise ContainerError('container down')
            return None

        self.container.post = post
        with self.assertLogs('bridge', 'WARNING') as logs:
            self.tick(0)
            self.tick(1)
        self.assertEqual(len(calls), 2)  # retried the next minute
        self.assertEqual(len([line for line in logs.output if 'not reported' in line]), 1)
        paths = [p for p, _ in self.container.posts]
        self.assertIn('/api/v1/stap', paths)  # the cycle itself still ran
        self.assertIn('/api/v1/status', paths)
        self.container.post = lambda path, body: self.container.posts.append((path, body)) or {'ok': True}
        self.tick(2)
        self.assertEqual(len(self.reports()), 3)  # healed: reported
        self.tick(3)
        self.assertEqual(len(self.reports()), 3)

    def test_unexpected_error_in_reporting_does_not_stop_the_cycle(self):
        with unittest.mock.patch('bridge.drivers.catalogue', side_effect=RuntimeError('boom')):
            self.tick(0)
        self.assertIn('/api/v1/stap', [p for p, _ in self.container.posts])

    def test_empty_catalogue_is_still_reported_once_and_hourly(self):
        # no folder configured: an empty catalogue lets the container forget drivers that no longer exist
        state = State(str(Path(self.tmp.name) / 'state2.json'))
        bridge = entry.Bridge(self.container, state, live=False, version='9.9')
        bridge.tick(NOW)
        bridge.tick(NOW + timedelta(minutes=1))
        self.assertEqual([r['drivers'] for r in self.reports()], [{}])
        bridge.tick(NOW + timedelta(minutes=60))
        self.assertEqual(len(self.reports()), 2)

    def test_removing_the_last_driver_reports_an_empty_catalogue(self):
        self.tick(0)
        (self.dir / 'my_bat.py').unlink()
        self.tick(1)
        self.assertEqual(self.reports()[-1]['drivers'], {})
        self.assertEqual(len(self.reports()), 2)


if __name__ == '__main__':
    unittest.main()
