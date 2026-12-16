"""The reported catalogue of custom drivers: stored and validated as untrusted data in the container, used to
validate and mask the bridge configuration. (The jobs routes are added to this file later.)"""

import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
import unittest.mock

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import bridgeconf  # noqa: E402
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402

NAMES = ['accu-1', 'accu-2']
CONFIG_BUILTIN = {'meter': {'driver': 'homewizard_p1', 'settings': {'host': '192.0.2.10'}}}


def fields(*extra):
    return [
        {'key': 'host', 'label': 'Address', 'kind': 'text', 'default': None, 'required': True},
        {'key': 'port', 'label': 'Port', 'kind': 'number', 'default': 80, 'required': False},
        {'key': 'secret', 'label': 'Secret', 'kind': 'password', 'default': None, 'required': False},
        *extra,
    ]


def report(**drivers):
    drivers = drivers or {'my_bat': {'rol': 'battery', 'velden': fields()}}
    return {'drivers': drivers, 'fouten': [{'bestand': 'x.py', 'fout': 'syntax error'}], 'versie': '1.3.0'}


def stored(rep):
    return {n: {**e, 'verified': False, 'eigen': True} for n, e in rep['drivers'].items()}


class Unit(unittest.TestCase):
    def test_valid_report_is_normalised(self):
        out = bridgeconf.check_report(report())
        self.assertEqual(out['fouten'], [{'bestand': 'x.py', 'fout': 'syntax error'}])
        entry = out['drivers']['my_bat']
        self.assertEqual((entry['rol'], entry['verified'], entry['eigen']), ('battery', False, True))
        self.assertEqual([f['key'] for f in entry['velden']], ['host', 'port', 'secret'])

    def test_claimed_verified_and_builtin_flags_are_ignored(self):
        rep = report(my_bat={'rol': 'battery', 'velden': [], 'verified': True, 'eigen': False})
        entry = bridgeconf.check_report(rep)['drivers']['my_bat']
        self.assertEqual((entry['verified'], entry['eigen']), (False, True))

    def test_malformed_top_level_is_refused(self):
        bad = [[], {'drivers': []}, {'fouten': []}, {**report(), 'fouten': 'x'}, {**report(), 'versie': 5}]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(bridgeconf.Invalid):
                bridgeconf.check_report(body)

    def test_a_bad_driver_is_left_out_and_listed_the_others_stay(self):
        def one(**kw):
            return {'rol': 'battery', 'velden': fields(), **kw}

        def with_field(**kw):
            f = {'key': 'extra', 'label': 'Extra', 'kind': 'text', 'default': None, 'required': False, **kw}
            return one(velden=fields(f))

        many = {f'd{i:02d}': {'rol': 'meter', 'velden': []} for i in range(21)}
        bad = {
            'builtin': {'marstek_udp': {'rol': 'battery', 'velden': []}},
            'bad_name_dash': {'a-b': {'rol': 'battery', 'velden': []}},
            'name_too_long': {'a' * 41: {'rol': 'battery', 'velden': []}},
            'bad_role': {'x': one(rol='toaster')},
            'entry': {'x': 'x'},
            'velden': {'x': one(velden='x')},
            'many_fields': {'x': one(velden=[{'key': f'k{i}', 'label': 'L'} for i in range(41)])},
            'field': {'x': one(velden=['x'])},
            'kind': {'x': with_field(kind='select')},
            'kind_type': {'x': with_field(kind=5)},
            'key_space': {'x': with_field(key='a b')},
            'key_long': {'x': with_field(key='k' * 41)},
            'dup': {'x': one(velden=fields({'key': 'host', 'label': 'H', 'kind': 'text'}))},
            'label_empty': {'x': with_field(label='')},
            'label_long': {'x': with_field(label='x' * 201)},
            'label_control': {'x': with_field(label='a\x1bb')},
            'label_del': {'x': with_field(label='a\x7fb')},
            'default_long': {'x': with_field(default='x' * 201)},
            'default_control': {'x': with_field(default='a\nb')},
            'default_list': {'x': with_field(default=[1])},
            'default_nan': {'x': with_field(default=float('nan'))},
            'required': {'x': with_field(required='yes')},
        }
        for label, drivers in bad.items():
            with self.subTest(label):
                out = bridgeconf.check_report({**report(), 'fouten': [], 'drivers': {'good': one(), **drivers}})
                self.assertEqual(sorted(out['drivers']), ['good'])
                self.assertEqual(len(out['fouten']), 1)
                self.assertIn('niet geaccepteerd', out['fouten'][0]['fout'])
        out = bridgeconf.check_report({**report(), 'fouten': [], 'drivers': many})
        self.assertEqual(len(out['drivers']), bridgeconf.MAX_CUSTOM)
        self.assertEqual(len(out['fouten']), 1)

    def test_control_characters_are_stripped_from_errors(self):
        rep = {**report(), 'fouten': [{'bestand': 'a\x1b[31m.py', 'fout': 'bad\x00\nthing\x7f'}]}
        (error,) = bridgeconf.check_report(rep)['fouten']
        self.assertNotRegex(error['bestand'] + error['fout'], r'[\x00-\x1f\x7f]')
        self.assertIn('thing', error['fout'])

    def test_error_list_is_truncated_not_refused(self):
        rep = {**report(), 'fouten': [{'bestand': f'{i}.py', 'fout': 'x' * 900} for i in range(80)]}
        out = bridgeconf.check_report(rep)
        self.assertEqual(len(out['fouten']), bridgeconf.MAX_ERRORS)
        self.assertTrue(all(len(e['fout']) <= 300 for e in out['fouten']))

    def test_catalogue_merges_and_builtins_win(self):
        custom = stored(report())
        custom['marstek_udp'] = {'rol': 'meter', 'velden': [], 'verified': True, 'eigen': True}
        cat = bridgeconf.catalogue(custom)
        self.assertTrue(cat['my_bat']['eigen'])
        self.assertFalse(cat['marstek_udp']['eigen'])
        self.assertEqual(cat['marstek_udp']['rol'], 'battery')
        self.assertEqual(sorted(bridgeconf.catalogue()), ['generic_http', 'homewizard_p1', 'marstek_udp'])

    def test_custom_driver_is_validated_by_the_reported_fields(self):
        cat = stored(report())

        def accu(settings, **kw):
            return {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': settings, **kw}]}

        out = bridgeconf.clean(accu({'host': 'h', 'port': 8, 'secret': 'pw'}), NAMES, cat)
        self.assertEqual(out['accus'][0]['settings'], {'host': 'h', 'port': 8, 'secret': 'pw'})
        bad = [
            accu({}),  # required missing
            accu({'host': 'h', 'nope': 1}),  # unknown key
            accu({'host': ['h']}),
            accu({'host': 'h', 'port': 'abc'}),  # a number field
            accu({'host': 'h', 'port': True}),
        ]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(bridgeconf.Invalid):
                bridgeconf.clean(payload, NAMES, cat)
        with self.assertRaises(bridgeconf.Invalid):  # not reported at all
            bridgeconf.clean(accu({'host': 'h'}), NAMES, None)

    def test_role_of_a_custom_driver_must_match_the_slot(self):
        cat = stored(report())
        with self.assertRaises(bridgeconf.Invalid) as ctx:
            bridgeconf.clean({'meter': {'driver': 'my_bat', 'settings': {'host': 'h'}}}, NAMES, cat)
        self.assertIn('geen meter-driver', str(ctx.exception))
        meter = stored(report(my_meter={'rol': 'meter', 'velden': fields()}))
        out = bridgeconf.clean({'meter': {'driver': 'my_meter', 'settings': {'host': 'h'}}}, NAMES, meter)
        self.assertEqual(out['meter']['driver'], 'my_meter')
        with self.assertRaises(bridgeconf.Invalid):
            bridgeconf.clean({'zon': [{'driver': 'my_meter', 'settings': {'host': 'h'}}]}, NAMES, meter)

    def test_password_of_a_reported_field_is_masked_and_restored(self):
        cat = stored(report())
        config = bridgeconf.clean(
            {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h', 'secret': 'pw'}}]}, NAMES, cat
        )
        seen = bridgeconf.settings_for_dashboard(config, cat)
        self.assertEqual(seen['accus'][0]['settings'], {'host': 'h', 'secret': '***'})
        back = bridgeconf.restore_masked({'accus': seen['accus']}, config)
        self.assertEqual(back['accus'][0]['settings']['secret'], 'pw')
        self.assertEqual(config['accus'][0]['settings']['secret'], 'pw')

    def test_secret_looking_keys_of_custom_drivers_are_masked(self):
        rep = report(
            my_bat={
                'rol': 'battery',
                'velden': [
                    {'key': 'host', 'label': 'H', 'kind': 'text'},
                    {'key': 'api_token', 'label': 'T', 'kind': 'text', 'required': False},
                    {'key': 'AuthHeader', 'label': 'A', 'kind': 'text', 'required': False},
                ],
            }
        )
        cat = bridgeconf.check_report(rep)['drivers']
        config = bridgeconf.clean(
            {
                'accus': [
                    {
                        'naam': 'accu-1',
                        'driver': 'my_bat',
                        'settings': {'host': 'h', 'api_token': 't', 'AuthHeader': 'a'},
                    }
                ]
            },
            NAMES,
            cat,
        )
        seen = bridgeconf.settings_for_dashboard(config, cat)['accus'][0]['settings']
        self.assertEqual(seen, {'host': 'h', 'api_token': '***', 'AuthHeader': '***'})
        back = bridgeconf.restore_masked({'accus': bridgeconf.settings_for_dashboard(config, cat)['accus']}, config)
        self.assertEqual(back['accus'][0]['settings'], config['accus'][0]['settings'])

    def test_later_report_cannot_expose_a_saved_secret(self):
        cat = stored(report())
        config = bridgeconf.clean(
            {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h', 'secret': 'pw', 'port': 5}}]},
            NAMES,
            cat,
        )
        self.assertEqual(config['accus'][0]['geheim'], ['secret'])
        self.assertNotIn('geheim', bridgeconf.settings_for_dashboard(config, cat)['accus'][0])
        # the field turns into a plain text field, or disappears, or the driver describes fewer fields
        as_text = [{**f, 'kind': 'text'} if f['key'] == 'secret' else f for f in fields()]
        renamed = [f for f in fields() if f['key'] != 'secret']
        for velden in (as_text, renamed, []):
            later = stored(report(my_bat={'rol': 'battery', 'velden': velden}))
            seen = bridgeconf.settings_for_dashboard(config, later)['accus'][0]['settings']
            self.assertEqual(seen['secret'], '***')
            self.assertNotIn('pw', str(seen))
            if velden == []:
                self.assertEqual(set(seen.values()), {'***'})  # keys the description does not list are masked
        # saving again with the field now plain text still remembers that it was secret
        later = stored(report(my_bat={'rol': 'battery', 'velden': as_text}))
        form = bridgeconf.restore_masked({'accus': bridgeconf.settings_for_dashboard(config, later)['accus']}, config)
        saved = bridgeconf.clean(form, NAMES, later, config)
        self.assertEqual(saved['accus'][0]['geheim'], ['secret'])
        self.assertEqual(saved['accus'][0]['settings']['secret'], 'pw')

    def test_builtin_masking_is_unchanged_and_still_fail_closed(self):
        config = bridgeconf.clean(CONFIG_BUILTIN, NAMES)
        self.assertNotIn('geheim', json.dumps(config))
        seen = bridgeconf.settings_for_dashboard(config)
        self.assertEqual(seen['meter']['settings'], {'host': '192.0.2.10'})
        config['meter']['settings']['stray'] = 'x'  # a stored key the description does not list
        self.assertEqual(bridgeconf.settings_for_dashboard(config)['meter']['settings']['stray'], '***')

    def test_driver_no_longer_reported_is_fully_masked(self):
        config = {
            'meter': None,
            'zon': [],
            'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h'}}],
        }
        self.assertEqual(bridgeconf.settings_for_dashboard(config, {})['accus'][0]['settings'], {'host': '***'})
        self.assertEqual(bridgeconf.settings_for_dashboard(config)['accus'][0]['settings'], {'host': '***'})


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        from test_bridgeconf import QuickServer

        cls.httpd = QuickServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k IN ('bridge_config', 'bridge_drivers')")
        patch = unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim')
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, method, path, body=None, token=False, password=None, dashboard=False):
        headers = {}
        if token:
            headers['Authorization'] = f'Bearer {conf.TOKEN}'
        if password:
            headers['Authorization'] = 'Basic ' + base64.b64encode(f'x:{password}'.encode()).decode()
        if dashboard:
            headers['X-Laadplanner'] = '1'
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.request(method, path, json.dumps(body) if body is not None else None, headers)
            r = con.getresponse()
            raw = r.read()
            return r.status, (json.loads(raw) if raw.startswith(b'{') else raw.decode())
        finally:
            con.close()

    def post_report(self, body):
        return self.call('POST', '/api/v1/bridge/drivers', body, token=True)

    def view(self):
        return self.call('GET', '/api/bridge', password='geheim')[1]

    def save(self, config):
        return self.call('POST', '/api/v1/bridge', config, password='geheim', dashboard=True)

    def stored_value(self):
        with storage.db() as con:
            return storage.kv_lees(con, 'bridge_drivers')[0]

    ACCU = {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h', 'secret': 'pw'}}]}

    def test_report_is_stored_and_shown(self):
        view = self.view()
        self.assertIsNone(view['bridge_gezien'])
        self.assertEqual(view['fouten'], [])
        self.assertNotIn('my_bat', view['drivers'])
        self.assertFalse(view['drivers']['marstek_udp']['eigen'])
        status, answer = self.post_report(report())
        self.assertEqual((status, answer), (200, {'ok': True}))
        value = self.stored_value()
        self.assertEqual(sorted(value), ['drivers', 'fouten', 't'])
        self.assertEqual(sorted(value['drivers']), ['my_bat'])
        view = self.view()
        self.assertTrue(view['drivers']['my_bat']['eigen'])
        self.assertFalse(view['drivers']['my_bat']['verified'])
        self.assertEqual(view['drivers']['my_bat']['rol'], 'battery')
        self.assertEqual(view['fouten'], [{'bestand': 'x.py', 'fout': 'syntax error'}])
        self.assertEqual(view['bridge_gezien'], value['t'])
        self.assertNotIn('my_bat', self.call('GET', '/api/v1/bridge', token=True)[1])  # config route unchanged

    def test_report_route_needs_the_token(self):
        self.assertEqual(self.call('POST', '/api/v1/bridge/drivers', report())[0], 401)
        self.assertEqual(
            self.call('POST', '/api/v1/bridge/drivers', report(), password='geheim', dashboard=True)[0], 401
        )
        self.assertIsNone(self.stored_value())

    def test_invalid_report_is_a_400_and_stores_nothing(self):
        for bad in ({'drivers': 'x'}, [], {**report(), 'fouten': 5}):
            status, answer = self.post_report(bad)
            self.assertEqual(status, 400, answer)
            self.assertIn('fout', answer)
        self.assertIsNone(self.stored_value())

    def test_a_bad_driver_does_not_hide_the_others_over_http(self):
        rep = report(
            my_bat={'rol': 'battery', 'velden': fields()},
            marstek_udp={'rol': 'battery', 'velden': []},
        )
        self.assertEqual(self.post_report(rep)[0], 200)
        view = self.view()
        self.assertIn('my_bat', view['drivers'])
        self.assertTrue(any('marstek_udp' in e['bestand'] for e in view['fouten']))

    def test_a_bad_report_keeps_the_previous_one(self):
        self.post_report(report())
        self.assertEqual(self.post_report({'drivers': 5})[0], 400)
        self.assertEqual(sorted(self.stored_value()['drivers']), ['my_bat'])

    def test_custom_driver_can_be_saved_only_when_reported(self):
        status, answer = self.save(self.ACCU)
        self.assertEqual(status, 400, answer)
        self.assertIn('driver', answer['fout'])
        self.post_report(report())
        status, answer = self.save(self.ACCU)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer['config']['accus'][0]['settings']['secret'], '***')
        bad = {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'secret': 'pw'}}]}
        self.assertEqual(self.save(bad)[0], 400)  # required host missing
        _, bridge = self.call('GET', '/api/v1/bridge', token=True)
        self.assertEqual(bridge['config']['accus'][0]['settings']['secret'], 'pw')  # the bridge gets the real value
        self.assertEqual(bridge['config']['accus'][0]['geheim'], ['secret'])

    def test_masked_password_is_restored_when_saving_again(self):
        self.post_report(report())
        self.save(self.ACCU)
        masked = self.view()['config']
        self.assertEqual(masked['accus'][0]['settings']['secret'], '***')
        self.assertEqual(self.save(masked)[0], 200)
        _, bridge = self.call('GET', '/api/v1/bridge', token=True)
        self.assertEqual(bridge['config']['accus'][0]['settings']['secret'], 'pw')

    def test_config_of_a_driver_that_is_no_longer_reported_still_loads_and_can_be_removed(self):
        self.post_report(report())
        self.save(self.ACCU)
        self.post_report({'drivers': {}, 'fouten': [], 'versie': '1.3.0'})
        view = self.view()
        self.assertEqual(view['config']['accus'][0]['driver'], 'my_bat')
        self.assertEqual(view['config']['accus'][0]['settings'], {'host': '***', 'secret': '***'})
        self.assertNotIn('pw', json.dumps(view))
        status, answer = self.save(view['config'])  # saving it unchanged is refused with a clear message
        self.assertEqual(status, 400)
        self.assertIn('my_bat', answer['fout'])
        self.assertEqual(self.save({'accus': []})[0], 200)  # removing it works
        self.assertEqual(self.view()['config']['accus'], [])


if __name__ == '__main__':
    unittest.main()
