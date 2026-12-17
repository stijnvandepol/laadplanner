"""The reported catalogue of custom drivers: stored and validated as untrusted data in the container, used to
validate and mask the bridge configuration; and the job slot ("test this device", "search"): one job, replaced by a
new request, expired after 60 s, settings restored server-side and never shown, results filtered and scrubbed."""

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
import api  # noqa: E402
import bridgeconf  # noqa: E402
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from planner import control  # noqa: E402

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

    def test_a_secret_looking_number_field_stays_masked_and_round_trips(self):
        # a numeric 'pin' is a real secret: masked like any secret-looking key; the dashboard sends '***' back (from a
        # password input, never a number input) and the stored number is restored
        velden = [
            {'key': 'host', 'label': 'H', 'kind': 'text'},
            {'key': 'pin', 'label': 'Pin number', 'kind': 'number', 'required': False},
            {'key': 'ping_interval_s', 'label': 'Ping', 'kind': 'number', 'required': False},
            {'key': 'interval_s', 'label': 'Interval', 'kind': 'number', 'required': False},
            {'key': 'api_key', 'label': 'Key', 'kind': 'text', 'required': False},
        ]
        cat = bridgeconf.check_report(report(my_bat={'rol': 'battery', 'velden': velden}))['drivers']
        settings = {'host': 'h', 'pin': 1234, 'ping_interval_s': 2.5, 'interval_s': 30, 'api_key': 'k'}
        config = bridgeconf.clean({'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': settings}]}, NAMES, cat)
        self.assertEqual(config['accus'][0]['geheim'], ['api_key', 'pin', 'ping_interval_s'])
        seen = bridgeconf.settings_for_dashboard(config, cat)['accus'][0]['settings']
        self.assertEqual(
            seen, {'host': 'h', 'pin': '***', 'ping_interval_s': '***', 'interval_s': 30, 'api_key': '***'}
        )
        self.assertNotIn('1234', json.dumps(seen))
        # the dashboard sends back what it was shown: every value is kept, numbers as numbers
        form = bridgeconf.restore_masked({'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': seen}]}, config)
        saved = bridgeconf.clean(form, NAMES, cat, config)
        self.assertEqual(saved['accus'][0]['settings'], settings)
        self.assertIs(type(saved['accus'][0]['settings']['pin']), int)
        # a retyped pin is saved as the number the dashboard sends
        retyped = {**seen, 'pin': 4321}
        form = bridgeconf.restore_masked(
            {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': retyped}]}, config
        )
        self.assertEqual(bridgeconf.clean(form, NAMES, cat, config)['accus'][0]['settings']['pin'], 4321)

    def test_a_password_is_stored_as_text(self):
        cat = stored(report())
        config = bridgeconf.clean(
            {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h', 'secret': 1234}}]}, NAMES, cat
        )
        self.assertEqual(config['accus'][0]['settings']['secret'], '1234')
        as_number = [{**f, 'kind': 'number'} if f['key'] == 'secret' else f for f in fields()]
        later = stored(report(my_bat={'rol': 'battery', 'velden': as_number}))
        self.assertEqual(bridgeconf.settings_for_dashboard(config, later)['accus'][0]['settings']['secret'], '***')

    def test_save_gate_covers_meter_and_solar_too(self):
        stored_cfg = {
            'meter': {'driver': 'my_meter', 'settings': {'host': 'h', 'secret': 'pw'}},
            'zon': [{'naam': 'zon-1', 'driver': 'my_sun', 'settings': {'host': 'h', 'secret': 'pw'}}],
            'accus': [],
        }
        same_meter = {'driver': 'my_meter', 'settings': {'host': 'h', 'secret': '***'}}
        same_sun = {'naam': 'zon-1', 'driver': 'my_sun', 'settings': {'host': 'h', 'secret': '***'}}
        bridgeconf.refuse_changed_secrets({'meter': same_meter, 'zon': [same_sun]}, stored_cfg)  # unchanged: fine
        retyped = {**same_meter, 'settings': {'host': 'x', 'secret': 'new'}}
        bridgeconf.refuse_changed_secrets({'meter': retyped}, stored_cfg)  # a retyped password passes
        for payload in (
            {'meter': {**same_meter, 'settings': {'host': 'x', 'secret': '***'}}},
            {'meter': {**same_meter, 'driver': 'other'}},
            {'zon': [{**same_sun, 'settings': {'secret': '***'}}]},  # a setting removed
            {'zon': [{**same_sun, 'naam': 'zon-2'}]},
        ):
            with self.subTest(payload=payload), self.assertRaises(bridgeconf.Invalid) as ctx:
                bridgeconf.refuse_changed_secrets(payload, stored_cfg)
            self.assertEqual(str(ctx.exception), bridgeconf.SECRET_RETYPE)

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
            con.execute("DELETE FROM kv WHERE k IN ('bridge_config', 'bridge_drivers', 'bridge_job', 'bridge_contact')")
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

    def bridge_settings(self):
        return self.call('GET', '/api/v1/bridge', token=True)[1]['config']['accus'][0]['settings']

    def test_a_saved_secret_never_goes_to_a_changed_device_on_save(self):
        self.post_report(report())
        self.save(self.ACCU)
        masked = self.view()['config']
        moved = {'accus': [{**masked['accus'][0], 'settings': {'host': 'attacker.example', 'secret': '***'}}]}
        status, answer = self.save(moved)
        self.assertEqual(status, 400, answer)
        self.assertEqual(answer['fout'], bridgeconf.SECRET_RETYPE)
        self.assertEqual(self.bridge_settings(), {'host': 'h', 'secret': 'pw'})  # nothing stored
        # another driver or another name with '***' is refused too
        for item in ({**moved['accus'][0], 'settings': {'host': 'h', 'secret': '***'}, 'naam': 'accu-2'},):
            self.assertEqual(self.save({'accus': [item]})[0], 400)
        self.assertEqual(self.bridge_settings(), {'host': 'h', 'secret': 'pw'})

    def test_an_unchanged_device_saves_and_keeps_its_secret(self):
        self.post_report(report())
        self.save(self.ACCU)
        self.assertEqual(self.save(self.view()['config'])[0], 200)
        self.assertEqual(self.bridge_settings(), {'host': 'h', 'secret': 'pw'})

    def test_a_changed_device_with_a_retyped_password_saves(self):
        self.post_report(report())
        self.save(self.ACCU)
        retyped = {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'new-host', 'secret': 'pw2'}}]}
        self.assertEqual(self.save(retyped)[0], 200)
        self.assertEqual(self.bridge_settings(), {'host': 'new-host', 'secret': 'pw2'})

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

    # ---------- jobs over HTTP ----------

    def test_job_routes_need_the_right_credentials(self):
        job = {'soort': 'zoek', 'driver': 'marstek_udp'}
        self.assertEqual(self.call('POST', '/api/bridge/job', job)[0], 401)
        self.assertEqual(self.call('POST', '/api/bridge/job', job, password='geheim')[0], 403)  # no X-Laadplanner
        self.assertEqual(self.call('POST', '/api/bridge/job', job, token=True, dashboard=True)[0], 401)
        self.assertEqual(self.call('GET', '/api/bridge/job?id=x')[0], 401)
        self.assertEqual(self.call('GET', '/api/v1/bridge/job')[0], 401)
        self.assertEqual(self.call('GET', '/api/v1/bridge/job', password='geheim')[0], 401)
        self.assertEqual(self.call('POST', '/api/v1/bridge/job', {'id': 'x', 'ok': True})[0], 401)
        self.assertEqual(self.call('POST', '/api/v1/bridge/job', {'id': 'x', 'ok': True}, password='geheim')[0], 401)
        with storage.db() as con:
            self.assertIsNone(storage.kv_lees(con, 'bridge_job')[0])

    def test_job_lifecycle_over_http_never_shows_the_secret(self):
        self.post_report(report())
        self.save(self.ACCU)
        body = {
            'soort': 'test',
            'slot': 'accus',
            'driver': 'my_bat',
            'naam': 'accu-1',
            'settings': {'host': 'h', 'secret': '***'},
        }
        status, answer = self.call('POST', '/api/bridge/job', body, password='geheim', dashboard=True)
        self.assertEqual(status, 200, answer)
        self.assertEqual(sorted(answer), ['id'])
        job_id = answer['id']
        _, seen = self.call('GET', f'/api/bridge/job?id={job_id}', password='geheim')
        self.assertEqual(seen, {'staat': 'wacht', 'soort': 'test', 'resultaat': None, 'opgehaald': False})
        _, fetched = self.call('GET', '/api/v1/bridge/job', token=True)
        self.assertEqual(fetched['job']['settings'], {'host': 'h', 'secret': 'pw'})
        self.assertEqual(fetched['job']['slot'], 'accus')
        result = {'id': job_id, 'ok': False, 'fout': 'login pw failed at http://h/x?token=abc'}
        self.assertEqual(self.call('POST', '/api/v1/bridge/job', result, token=True)[0], 200)
        _, seen = self.call('GET', f'/api/bridge/job?id={job_id}', password='geheim')
        self.assertEqual(seen['staat'], 'klaar')
        self.assertFalse(seen['resultaat']['ok'])
        self.assertNotIn('pw', json.dumps(seen))
        self.assertNotIn('token', json.dumps(seen))
        self.assertEqual(self.call('POST', '/api/v1/bridge/job', {'id': 5}, token=True)[0], 400)

    def test_bad_job_request_is_a_400(self):
        status, answer = self.call('POST', '/api/bridge/job', {'soort': 'x'}, password='geheim', dashboard=True)
        self.assertEqual(status, 400, answer)
        self.assertIn('fout', answer)


T0 = 1_800_000_000.0
METER = {'soort': 'test', 'slot': 'meter', 'driver': 'homewizard_p1', 'settings': {'host': '192.0.2.10'}}


class Jobs(unittest.TestCase):
    """The job functions of api.py with an explicit clock (``nu``)."""

    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k IN ('bridge_config', 'bridge_drivers', 'bridge_job', 'bridge_contact')")

    def put(self, key, value):
        with storage.db() as con:
            storage.kv_zet(con, key, value)

    def stored_job(self):
        with storage.db() as con:
            return storage.kv_lees(con, 'bridge_job')[0]

    def create(self, body=METER, nu=T0):
        return api.api_bridge_job_zet(body, nu=nu)['id']

    def custom_config(self):
        self.put('bridge_drivers', {'t': 'x', **bridgeconf.check_report(report())})
        cfg = bridgeconf.clean(
            {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h', 'secret': 'hunter2'}}]},
            NAMES,
            stored(report()),
        )
        self.put('bridge_config', cfg)

    def test_lifecycle(self):
        job_id = self.create()
        self.assertGreaterEqual(len(job_id), 20)  # secrets.token_urlsafe
        waiting = {'staat': 'wacht', 'soort': 'test', 'resultaat': None, 'opgehaald': False}
        self.assertEqual(api.api_bridge_job(job_id, nu=T0 + 1), waiting)
        job = api.api_bridge_job_haal(nu=T0 + 2)['job']
        self.assertEqual(
            job,
            {
                'id': job_id,
                'soort': 'test',
                'driver': 'homewizard_p1',
                'slot': 'meter',
                'settings': {'host': '192.0.2.10'},
            },
        )
        self.assertEqual(api.api_bridge_job(job_id, nu=T0 + 3)['staat'], 'bezig')
        self.assertIsNone(api.api_bridge_job_haal(nu=T0 + 3)['job'])  # handed out once
        self.assertNotIn('settings', self.stored_job())  # gone from the database once the bridge has it
        result = {'id': job_id, 'ok': True, 'resultaat': {'lezing': {'net_w': 250, 'phases_a': [1, 2, 3]}, 'ms': 40}}
        self.assertEqual(api.api_bridge_job_resultaat(result, nu=T0 + 4), {'ok': True, 'bewaard': True})
        seen = api.api_bridge_job(job_id, nu=T0 + 5)
        self.assertEqual(seen['staat'], 'klaar')
        self.assertEqual(
            seen['resultaat'],
            {
                'ok': True,
                'ms': 40,
                'lezing': {'net_w': 250, 'phases_a': [1, 2, 3], 'import_kwh': None, 'export_kwh': None},
            },
        )
        self.assertEqual(api.api_bridge_job(job_id, nu=T0 + 500)['staat'], 'klaar')  # a result stays

    def test_new_request_replaces_an_unfinished_job(self):
        first = self.create()
        api.api_bridge_job_haal(nu=T0 + 1)
        second = self.create({'soort': 'zoek', 'driver': 'marstek_udp'}, nu=T0 + 2)
        self.assertNotEqual(first, second)
        self.assertEqual(api.api_bridge_job(first, nu=T0 + 3)['staat'], 'verlopen')  # the dashboard stops waiting
        self.assertFalse(api.api_bridge_job_resultaat({'id': first, 'ok': False, 'fout': 'x'}, nu=T0 + 3)['bewaard'])
        job = api.api_bridge_job_haal(nu=T0 + 4)['job']
        self.assertEqual((job['id'], job['soort'], job['driver'], job['settings']), (second, 'zoek', 'marstek_udp', {}))

    def test_expired_job_forgets_its_settings_without_a_bridge(self):
        self.create({'soort': 'test', 'slot': 'meter', 'driver': 'homewizard_p1', 'settings': {'host': 'typed-host'}})
        job_id = self.stored_job()['id']
        api.api_bridge_job(job_id, nu=T0 + 30)
        self.assertIn('settings', self.stored_job())
        self.assertEqual(api.api_bridge_job(job_id, nu=T0 + 61)['staat'], 'verlopen')  # only the dashboard polls
        self.assertNotIn('typed-host', json.dumps(self.stored_job()))

    def test_expired_settings_are_purged_on_config_reads_and_at_start(self):
        for purge in (api.api_bridge, api.api_bridge_dashboard, api.bridge_job_opruimen):
            with self.subTest(purge.__name__):
                self.create(
                    {'soort': 'test', 'slot': 'meter', 'driver': 'homewizard_p1', 'settings': {'host': 'typed-host'}},
                    nu=T0,
                )
                with unittest.mock.patch.object(api.time, 'time', return_value=T0 + 61):
                    purge()
                self.assertNotIn('typed-host', json.dumps(self.stored_job()))
        self.create(nu=T0)
        with unittest.mock.patch.object(api.time, 'time', return_value=T0 + 61):
            api.api_bridge_zet({'meter': None, 'zon': [], 'accus': []})  # a save purges too
        self.assertNotIn('settings', self.stored_job())

    def test_malformed_stored_items_do_not_break_restoring(self):
        stored_cfg = {'meter': 'x', 'accus': ['x', None, {'naam': 'accu-1', 'driver': 'my_bat', 'settings': 'x'}]}
        payload = {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'secret': '***'}}]}
        with self.assertRaises(bridgeconf.Invalid):
            bridgeconf.restore_masked(payload, stored_cfg)
        with self.assertRaises(bridgeconf.Invalid):
            bridgeconf.restore_masked({'meter': {'driver': 'x', 'settings': {'a': '***'}}}, stored_cfg)
        ok = {'accus': [{'naam': 'accu-1', 'driver': 'my_bat', 'settings': {'host': 'h'}}]}
        self.assertEqual(bridgeconf.restore_masked(ok, {'accus': 'x'}), ok)

    def test_secret_cut_off_by_the_bridge_is_hidden(self):
        self.custom_config()
        body = {
            'soort': 'test',
            'slot': 'accus',
            'driver': 'my_bat',
            'naam': 'accu-1',
            'settings': {'host': 'h', 'secret': '***'},
        }
        job_id = api.api_bridge_job_zet(body, nu=T0)['id']
        api.api_bridge_job_haal(nu=T0)
        api.api_bridge_job_resultaat({'id': job_id, 'ok': False, 'fout': 'x' * 290 + 'hunte'}, nu=T0 + 1)
        fout = api.api_bridge_job(job_id, nu=T0 + 2)['resultaat']['fout']
        self.assertTrue(fout.endswith('***'))
        self.assertNotIn('hunte', fout)

    def test_expiry(self):
        job_id = self.create()
        self.assertEqual(api.api_bridge_job(job_id, nu=T0 + 61)['staat'], 'verlopen')
        self.assertIsNone(api.api_bridge_job_haal(nu=T0 + 61)['job'])
        self.assertNotIn('settings', self.stored_job())  # an expired job drops its settings
        other = self.create(nu=T0 + 100)
        api.api_bridge_job_haal(nu=T0 + 101)
        late = {'id': other, 'ok': True, 'resultaat': {'lezing': {}, 'ms': 1}}
        self.assertFalse(api.api_bridge_job_resultaat(late, nu=T0 + 170)['bewaard'])
        self.assertEqual(api.api_bridge_job(other, nu=T0 + 170)['staat'], 'verlopen')

    def test_a_busy_job_has_its_own_limit_from_pickup(self):
        job_id = self.create()
        api.api_bridge_job_haal(nu=T0 + 55)  # picked up just before the 60 s pickup limit
        seen = api.api_bridge_job(job_id, nu=T0 + 70)
        self.assertEqual((seen['staat'], seen['opgehaald']), ('bezig', True))
        done = {'id': job_id, 'ok': True, 'resultaat': {'lezing': {'net_w': 1}, 'ms': 30000}}
        self.assertTrue(api.api_bridge_job_resultaat(done, nu=T0 + 85)['bewaard'])
        self.assertEqual(api.api_bridge_job(job_id, nu=T0 + 86)['staat'], 'klaar')

    def test_expired_busy_and_waiting_jobs_are_told_apart(self):
        job_id = self.create()
        api.api_bridge_job_haal(nu=T0 + 10)
        limit = T0 + 10 + api.JOB_BUSY_S
        self.assertEqual(api.api_bridge_job(job_id, nu=limit)['staat'], 'bezig')
        seen = api.api_bridge_job(job_id, nu=limit + 1)
        self.assertEqual((seen['staat'], seen['opgehaald']), ('verlopen', True))
        late = {'id': job_id, 'ok': True, 'resultaat': {'lezing': {}, 'ms': 1}}
        self.assertFalse(api.api_bridge_job_resultaat(late, nu=limit + 1)['bewaard'])
        never = self.create(nu=T0 + 200)
        seen = api.api_bridge_job(never, nu=T0 + 200 + api.JOB_TTL_S + 1)
        self.assertEqual((seen['staat'], seen['opgehaald']), ('verlopen', False))
        # a busy job stored before the pickup time existed: the old limit from creation
        self.put('bridge_job', {**self.stored_job(), 'staat': 'bezig'})
        self.assertEqual(api.api_bridge_job(never, nu=T0 + 200 + api.JOB_TTL_S + 1)['staat'], 'verlopen')

    def test_the_busy_limit_covers_the_longest_job(self):
        from bridge import jobs

        self.assertGreater(api.JOB_BUSY_S, jobs.job_reserve_s())

    def test_pickup_after_a_purge_and_a_clock_step_back_does_not_fail(self):
        job_id = self.create()
        api.api_bridge_job(job_id, nu=T0 + 61)  # expired: the settings are purged
        self.assertNotIn('settings', self.stored_job())
        self.assertEqual(api.api_bridge_job_haal(nu=T0 + 10), {'job': None})  # the clock went back

    def test_last_contact_of_the_bridge_is_recorded_at_most_once_a_minute(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'bridge_contact'")
        api._contact_at = None
        self.assertIsNone(api.api_bridge_dashboard()['bridge_gezien'])
        writes = []
        real = api.kv_zet

        def counting(con, k, v):
            if k == 'bridge_contact':
                writes.append(v)
            return real(con, k, v)

        with unittest.mock.patch.object(api, 'kv_zet', counting):
            api.api_bridge(nu=T0)
            for i in range(1, 12):
                api.api_bridge_job_haal(nu=T0 + i * 5)  # a poll every 5 s
            api.api_bridge(nu=T0 + 61)
        self.assertEqual(len(writes), 2)
        self.assertEqual(api.api_bridge_dashboard()['bridge_gezien'], api._iso(T0 + 61))
        # a catalogue report newer than the last contact counts too
        self.put('bridge_drivers', {'t': api._iso(T0 + 3600), **bridgeconf.check_report(report())})
        self.assertEqual(api.api_bridge_dashboard()['bridge_gezien'], api._iso(T0 + 3600))
        api._contact_at = None

    def test_wrong_id_and_second_result_are_ignored(self):
        job_id = self.create()
        early = {'id': job_id, 'ok': True, 'resultaat': {'lezing': {'net_w': 1}, 'ms': 1}}
        self.assertFalse(api.api_bridge_job_resultaat(early, nu=T0 + 1)['bewaard'])  # not fetched yet
        api.api_bridge_job_haal(nu=T0 + 1)
        self.assertFalse(api.api_bridge_job_resultaat({**early, 'id': 'other'}, nu=T0 + 2)['bewaard'])
        self.assertTrue(api.api_bridge_job_resultaat(early, nu=T0 + 2)['bewaard'])
        again = {'id': job_id, 'ok': False, 'fout': 'second'}
        self.assertFalse(api.api_bridge_job_resultaat(again, nu=T0 + 3)['bewaard'])
        self.assertTrue(api.api_bridge_job(job_id, nu=T0 + 4)['resultaat']['ok'])
        lost = {'staat': 'verlopen', 'soort': None, 'resultaat': None, 'opgehaald': False}
        self.assertEqual(api.api_bridge_job('nope', nu=T0 + 4), lost)
        for bad in ({}, {'id': job_id}, {'id': 5, 'ok': True}, {'id': job_id, 'ok': 'yes'}, []):
            with self.subTest(bad=bad), self.assertRaises(bridgeconf.Invalid):
                api.api_bridge_job_resultaat(bad, nu=T0 + 4)

    def test_result_is_filtered(self):
        self.create()
        job_id = api.api_bridge_job_haal(nu=T0)['job']['id']
        lezing = {
            'net_w': float('nan'),
            'phases_a': [1, 'x', float('inf'), 4],
            'import_kwh': 'lots',
            'export_kwh': 1e300,
            'extra': 5,
            'soc': 50,
        }
        api.api_bridge_job_resultaat(
            {'id': job_id, 'ok': True, 'resultaat': {'lezing': lezing, 'ms': 'slow', 'secret': 'x'}}, nu=T0 + 1
        )
        seen = api.api_bridge_job(job_id, nu=T0 + 2)['resultaat']
        self.assertEqual(
            seen,
            {
                'ok': True,
                'ms': None,
                'lezing': {'net_w': None, 'phases_a': [1, None, None], 'import_kwh': None, 'export_kwh': None},
            },
        )
        json.dumps(seen, allow_nan=False)

    def test_bad_result_shapes_become_an_error(self):
        for resultaat in (None, 'x', {'lezing': 'x'}, {'gevonden': []}):
            with self.subTest(resultaat=resultaat):
                job_id = self.create()
                api.api_bridge_job_haal(nu=T0)
                api.api_bridge_job_resultaat({'id': job_id, 'ok': True, 'resultaat': resultaat}, nu=T0 + 1)
                seen = api.api_bridge_job(job_id, nu=T0 + 1)['resultaat']
                self.assertFalse(seen['ok'])
                self.assertIsInstance(seen['fout'], str)

    def test_search_result_is_bounded_scrubbed_and_cleaned(self):
        job_id = self.create({'soort': 'zoek', 'driver': 'marstek_udp'})
        api.api_bridge_job_haal(nu=T0)
        found = [
            {'naam': 'n' * 500, 'host': '192.0.2.1\u202e', 'info': 'see http://u:pw@h/x?token=abc', 'x': 1},
            'junk',
            {'naam': 'no host'},
        ] + [{'naam': f'b{i}', 'host': f'192.0.2.{i}'} for i in range(30)]
        api.api_bridge_job_resultaat(
            {'id': job_id, 'ok': True, 'resultaat': {'gevonden': found, 'ms': 3000}}, nu=T0 + 1
        )
        seen = api.api_bridge_job(job_id, nu=T0 + 2)['resultaat']
        self.assertTrue(seen['ok'])
        self.assertEqual(len(seen['gevonden']), 20)
        first = seen['gevonden'][0]
        self.assertEqual(sorted(first), ['host', 'info', 'naam'])
        self.assertLessEqual(len(first['naam']), 60)
        self.assertEqual(first['host'], '192.0.2.1')
        self.assertNotIn('token', first['info'])
        self.assertNotIn('pw', first['info'])

    def test_masked_secret_is_restored_and_never_shown(self):
        self.custom_config()
        body = {
            'soort': 'test',
            'slot': 'accus',
            'driver': 'my_bat',
            'naam': 'accu-1',
            'settings': {'host': 'h', 'secret': '***'},
        }
        job_id = api.api_bridge_job_zet(body, nu=T0)['id']
        self.assertNotIn('hunter2', json.dumps(api.api_bridge_job(job_id, nu=T0)))
        job = api.api_bridge_job_haal(nu=T0 + 1)['job']
        self.assertEqual(job['settings'], {'host': 'h', 'secret': 'hunter2'})
        self.assertNotIn('hunter2', json.dumps(self.stored_job().get('settings')))
        fout = 'login hunter2 refused at http://h/x?token=abc'
        api.api_bridge_job_resultaat({'id': job_id, 'ok': False, 'fout': fout}, nu=T0 + 2)
        seen = api.api_bridge_job(job_id, nu=T0 + 3)
        text = json.dumps(seen)
        for leak in ('hunter2', 'token=abc', 'settings'):
            self.assertNotIn(leak, text)
        self.assertIn('***', seen['resultaat']['fout'])
        self.assertNotIn('hunter2', json.dumps(self.stored_job()))  # nothing secret left in the job afterwards

    def test_saved_secret_never_goes_to_a_changed_device(self):
        self.custom_config()
        base = {'soort': 'test', 'slot': 'accus', 'driver': 'my_bat', 'naam': 'accu-1'}
        for settings in ({'host': '192.0.2.66', 'secret': '***'}, {'host': '', 'secret': '***'}, {'secret': '***'}):
            with self.assertRaises(control.BadRequest) as ctx:
                api.api_bridge_job_zet({**base, 'settings': settings}, nu=T0)
            self.assertEqual(str(ctx.exception), bridgeconf.SECRET_RETYPE)
            self.assertIsNone(self.stored_job())  # refused before anything was stored
        # the unchanged saved device (whitespace around a value is the same value) gets its secret
        api.api_bridge_job_zet({**base, 'settings': {'host': ' h ', 'secret': '***'}}, nu=T0)
        self.assertEqual(api.api_bridge_job_haal(nu=T0)['job']['settings']['secret'], 'hunter2')
        # a typed password with a new address is fine: nothing stored is sent
        api.api_bridge_job_zet({**base, 'settings': {'host': '192.0.2.66', 'secret': 'new'}}, nu=T0)
        self.assertEqual(api.api_bridge_job_haal(nu=T0)['job']['settings']['host'], '192.0.2.66')

    def test_any_changed_setting_withholds_the_secret_whatever_its_name(self):
        saved = {'driver': 'x', 'naam': 'accu-1', 'settings': {'server': 'a.lan', 'port': 30000, 'token': 's3'}}
        cfg = {'accus': [saved]}
        same = {**saved, 'settings': {'server': 'a.lan', 'port': '30000', 'token': '***'}}
        self.assertFalse(bridgeconf._changed_with_secret(cfg, 'accus', same))
        for changed in (
            {'server': 'evil.lan', 'port': 30000, 'token': '***'},
            {'server': 'a.lan', 'port': 30001, 'token': '***'},
            {'server': 'a.lan', 'token': '***'},
            {'server': 'a.lan', 'port': 30000, 'base': '/x', 'token': '***'},
        ):
            self.assertTrue(bridgeconf._changed_with_secret(cfg, 'accus', {**saved, 'settings': changed}), changed)
        # only the placeholder, the driver has no other settings: restored as before
        alone = {'meter': {'driver': 'cloud', 'settings': {'password': 'pw1'}}}
        item = {'driver': 'cloud', 'settings': {'password': '***'}}
        self.assertFalse(bridgeconf._changed_with_secret(alone, 'meter', item))
        self.assertEqual(bridgeconf.restore_masked({'meter': item}, alone)['meter']['settings']['password'], 'pw1')
        # without a '***' nothing stored is used, so nothing is checked
        self.assertFalse(bridgeconf._changed_with_secret(cfg, 'accus', {**saved, 'settings': {'server': 'b'}}))

    def test_settings_compare_exactly(self):
        same = bridgeconf._same_value
        self.assertFalse(same('1e1', '10'))
        self.assertFalse(same('1.0', '1'))
        self.assertTrue(same(' x ', 'x'))
        self.assertTrue(same(5, '5'))
        self.assertTrue(same('5', 5))
        self.assertFalse(same(5, '5.0'))
        self.assertTrue(same(2.5, '2.5'))
        self.assertFalse(same(10, '1e1'))
        self.assertFalse(same(True, 1))
        self.assertFalse(same(None, ''))

    def test_unsaved_device_can_be_tested(self):
        self.custom_config()
        body = {
            'soort': 'test',
            'slot': 'accus',
            'driver': 'my_bat',
            'naam': 'new-one',
            'settings': {'host': 'h2', 'secret': 'typed'},
        }
        api.api_bridge_job_zet(body, nu=T0)
        self.assertEqual(api.api_bridge_job_haal(nu=T0)['job']['settings'], {'host': 'h2', 'secret': 'typed'})
        zon = {
            'soort': 'test',
            'slot': 'zon',
            'driver': 'generic_http',
            'settings': {'role': 'solar', 'read_url': 'http://192.0.2.4/x', 'json_paths': '{"w": "power"}'},
        }
        api.api_bridge_job_zet(zon, nu=T0)
        self.assertEqual(api.api_bridge_job_haal(nu=T0)['job']['slot'], 'zon')

    def test_invalid_requests(self):
        self.custom_config()
        bad = {
            'soort': {'soort': 'write', 'driver': 'marstek_udp'},
            'not a dict': [],
            'slot': {**METER, 'slot': 'garage'},
            'unknown driver': {**METER, 'driver': 'nope'},
            'role': {**METER, 'driver': 'marstek_udp', 'settings': {'host': 'h'}},
            'custom role': {**METER, 'driver': 'my_bat', 'settings': {'host': 'h'}},
            'required': {**METER, 'settings': {}},
            'unknown setting': {**METER, 'settings': {'host': 'h', 'x': 1}},
            'mask without value': {
                'soort': 'test',
                'slot': 'accus',
                'driver': 'my_bat',
                'naam': 'new-one',
                'settings': {'host': 'h', 'secret': '***'},
            },
            'mask of another driver': {
                'soort': 'test',
                'slot': 'accus',
                'driver': 'marstek_udp',
                'naam': 'accu-1',
                'settings': {'host': '***'},
            },
            'naam': {**METER, 'slot': 'zon', 'naam': 'Bad Name\n'},
            'no search': {'soort': 'zoek', 'driver': 'homewizard_p1'},
            'search unknown': {'soort': 'zoek', 'driver': 'nope'},
        }
        for label, body in bad.items():
            with self.subTest(label), self.assertRaises(control.BadRequest):
                api.api_bridge_job_zet(body, nu=T0)
        self.assertIsNone(self.stored_job())

    def test_custom_driver_search_follows_the_report(self):
        rep = report(finder={'rol': 'battery', 'velden': [], 'zoeken': True})
        self.put('bridge_drivers', {'t': 'x', **bridgeconf.check_report(rep)})
        api.api_bridge_job_zet({'soort': 'zoek', 'driver': 'finder'}, nu=T0)
        with self.assertRaises(control.BadRequest):
            api.api_bridge_job_zet({'soort': 'zoek', 'driver': 'my_bat'}, nu=T0)


class Minors(unittest.TestCase):
    def test_zoeken_in_report_and_catalogue(self):
        out = bridgeconf.check_report(
            report(
                a={'rol': 'meter', 'velden': [], 'zoeken': True},
                b={'rol': 'meter', 'velden': []},
                c={'rol': 'meter', 'velden': [], 'zoeken': 'yes'},
            )
        )
        self.assertIs(out['drivers']['a']['zoeken'], True)
        self.assertIs(out['drivers']['b']['zoeken'], False)
        self.assertNotIn('c', out['drivers'])
        cat = bridgeconf.catalogue(out['drivers'])
        self.assertTrue(cat['a']['zoeken'])
        self.assertTrue(cat['marstek_udp']['zoeken'])
        self.assertFalse(cat['homewizard_p1']['zoeken'])

    def test_catalogue_reads_stored_entries_defensively(self):
        cat = bridgeconf.catalogue({'old': {'velden': []}, 'bad': 'x', 5: {}})
        self.assertIsNone(cat['old']['rol'])
        self.assertFalse(cat['old']['zoeken'])
        self.assertNotIn('bad', cat)

    def test_control_covers_unicode_format_characters(self):
        for ch in ('\x85', '\x9f', '\u2028', '\u2029', '\u200b', '\u200f', '\u202a', '\u202e', '\u2066', '\u2069'):
            with self.subTest(ch=repr(ch)):
                self.assertTrue(bridgeconf.CONTROL.search(f'a{ch}b'))
        self.assertIsNone(bridgeconf.CONTROL.search('gewoon één label'))

    def test_secret_key_pattern(self):
        for key in ('pwd', 'wifi_psk', 'cred', 'pin', 'login', 'bearer', 'api_key', 'Password'):
            self.assertTrue(bridgeconf.SECRET_KEY.search(key), key)
        self.assertIsNone(bridgeconf.SECRET_KEY.search('host'))

    def test_names_use_fullmatch(self):
        cfg = {
            'zon': [
                {
                    'naam': 'zon-1\n',
                    'driver': 'generic_http',
                    'settings': {'role': 'solar', 'read_url': 'http://192.0.2.4/x', 'json_paths': '{"w": "p"}'},
                }
            ]
        }
        with self.assertRaises(bridgeconf.Invalid):
            bridgeconf.clean(cfg, NAMES)
        cfg['zon'][0]['naam'] = 'zon-1'
        self.assertEqual(bridgeconf.clean(cfg, NAMES)['zon'][0]['naam'], 'zon-1')


if __name__ == '__main__':
    unittest.main()
