"""The HomeWizard Plug-In Battery against a device that answers as HomeWizard's API v2 documentation says.
No real device; plain HTTP stands in for its HTTPS."""

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from bridge import homewizard as pairing
from bridge.drivers import DriverError, homewizard_battery, make
from test_bridge_brands import Fake

import bridgeconf

ZERO, BOTH = 'zero', ['charge_allowed', 'discharge_allowed']


class Battery(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(homewizard_battery.HomeWizardBattery, 'SCHEME', 'http')
        patch.start()
        self.addCleanup(patch.stop)
        self.group = {'mode': ZERO, 'permissions': BOTH, 'battery_count': 2, 'power_w': -404, 'max_consumption_w': 1600}
        self.p1 = Fake(self, lambda method, path, body: (200, self.group))
        self.one, self.two = self.plugin(64, 10, 8), self.plugin(41, 5, 4)

    def plugin(self, soc, charged, delivered):
        data = {'state_of_charge_pct': soc, 'energy_import_kwh': charged, 'energy_export_kwh': delivered, 'power_w': 1}
        return Fake(self, lambda method, path, body: (200, data))

    def driver(self, **more):
        settings = {'host': self.p1.host, 'token': 'P' * 32, 'battery_host_1': self.one.host, 'battery_token_1': 'A'}
        settings |= {'battery_host_2': self.two.host, 'battery_token_2': 'B'}
        return make('homewizard_battery', settings | more)

    def test_read_takes_the_lowest_level_and_adds_the_counters(self):
        reading = self.driver().read()
        self.assertEqual((reading['soc'], reading['w']), (41, -404))
        self.assertEqual((reading['geladen_kwh'], reading['ontladen_kwh']), (15, 12))
        self.assertEqual(self.p1.headers, ['Bearer ' + 'P' * 32])
        self.assertEqual(self.two.headers, ['Bearer B'])

    def test_another_number_of_batteries_than_filled_in_counts_as_unreadable(self):
        self.group['battery_count'] = 3
        with self.assertRaisesRegex(DriverError, '3'):
            self.driver().read()

    def test_the_modes(self):
        driver = self.driver()
        for watt, sent in (
            (1600, {'mode': 'to_full'}),
            (1550, {'mode': ZERO, 'permissions': ['charge_allowed']}),
            (0, {'mode': ZERO, 'permissions': []}),
            (-800, {'mode': ZERO, 'permissions': ['discharge_allowed']}),
        ):
            with self.subTest(watt):
                driver.set_power(watt)
                self.assertEqual(self.p1.writes()[-1], ('/api/batteries', sent))
        driver.release()
        self.assertEqual(self.p1.writes()[-1][1], {'mode': ZERO, 'permissions': BOTH})
        self.assertEqual((driver.own_auto, driver.HOLDS_LAST_POWER, driver.TESTED), (True, True, False))

    def test_an_unknown_full_power_never_charges_from_the_grid(self):
        del self.group['max_consumption_w']
        self.driver().set_power(3000)
        self.assertEqual(self.p1.writes()[-1][1], {'mode': ZERO, 'permissions': ['charge_allowed']})

    def test_it_says_when_it_only_takes_surplus_and_that_it_spans_phases(self):
        driver = self.driver()
        self.assertTrue(driver.spans_phases)
        driver.set_power(1000)
        self.assertTrue(driver.surplus_only)
        driver.set_power(1600)
        self.assertFalse(driver.surplus_only)

    def test_the_container_takes_one_group_only(self):
        one = {'host': '10.0.0.2', 'token': 'A', 'battery_host_1': '10.0.0.3', 'battery_token_1': 'B'}
        item = {'driver': 'homewizard_battery', 'settings': one}
        form = {'accus': [{'naam': 'accu-1', **item}, {'naam': 'accu-2', **item}]}
        with self.assertRaisesRegex(bridgeconf.Invalid, 'één'):
            bridgeconf.clean(form, ['accu-1', 'accu-2'])

    def test_a_battery_without_its_token_is_refused(self):
        with self.assertRaises(DriverError):
            self.driver(battery_token_2='')


class Pairing(unittest.TestCase):
    def test_waits_for_the_button_and_prints_the_token(self):
        answers = iter([(403, {'error': 'user:creation-not-enabled'}), (200, {'token': 'F' * 32})])
        device = Fake(self, lambda method, path, body: next(answers))
        out = io.StringIO()
        with mock.patch.object(pairing, 'SCHEME', 'http'), redirect_stdout(out):
            self.assertEqual(pairing.main([device.host], pause=0), 0)
        self.assertIn('F' * 32, out.getvalue())
        self.assertEqual(device.requests[0][:2], ('POST', '/api/user'))
        self.assertEqual(device.requests[0][2], {'name': 'local/laadplanner'})


if __name__ == '__main__':
    unittest.main()
