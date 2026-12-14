"""What the dashboard shows: battery names and capacity, stale errors, the day view and the night filter."""

import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import ingest  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from planner import settings  # noqa: E402

DAY = '2026-12-08'


def legacy_packet(now: datetime) -> dict:
    """What the old Homey script (Laadplanner.js) sent before it used the logical names."""
    return {
        'status': {
            't': now.isoformat(),
            'accus': [{'naam': 'Venus2', 'soc': 60}, {'naam': 'Venus1', 'soc': 40}],
            'pv_w': 0,
        },
        'model': {'cap_kwh': 5.12},
    }


def link_packet(now: datetime) -> dict:
    """What the container stores after a step of Accu-Uitvoerder (logical names)."""
    return {
        'status': {'t': now.isoformat(), 'accus': [{'naam': 'accu-1', 'soc': 41}, {'naam': 'accu-2', 'soc': 62}]},
        'model': {'cap_kwh': 10.24},
    }


class DashboardData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k IN ('planner_config', 'status', 'model', 'fout', 'laatste_ontvangst')")
            con.execute('DELETE FROM kwartier')
            con.execute('DELETE FROM battery_reading')
            con.execute('DELETE FROM voorspelling')

    def get(self, path):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.request('GET', path)
            answer = con.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            con.close()

    # --- 1. battery names and capacity -------------------------------------------------------------
    def test_both_sources_one_after_the_other_give_two_batteries(self):
        now = datetime.now(UTC)
        for packet in (legacy_packet(now), link_packet(now), legacy_packet(now)):
            ingest.verwerk(packet)
            nu = api.api_nu()
            self.assertEqual(sorted(a['naam'] for a in nu['status']['accus']), ['accu-1', 'accu-2'])
            self.assertEqual(sum(nu['capaciteiten'].values()), 10.24)
            self.assertEqual(nu['model']['cap_kwh'], 10.24)

    def test_legacy_names_are_mapped_and_unknown_ones_ignored(self):
        packet = legacy_packet(datetime.now(UTC))
        packet['status']['accus'] += [{'naam': 'Venus3', 'soc': 10}, {'naam': 'Venus1', 'soc': 99}]
        ingest.verwerk(packet)
        accus = {a['naam']: a['soc'] for a in api.api_nu()['status']['accus']}
        self.assertEqual(accus, {'accu-2': 60, 'accu-1': 99})  # one entry per battery, the last one counts

    def test_capacity_comes_from_the_profile_not_from_the_packet(self):
        packet = link_packet(datetime.now(UTC))
        packet['model']['cap_kwh'] = 99
        ingest.verwerk(packet)
        with storage.db() as con:
            profile = settings.read_profile(con, storage.kv_lees)
            settings.write_profile(
                con,
                storage.kv_lees,
                storage.kv_zet,
                {'batteries': [{'name': 'accu-1', 'min_pct': 20, 'capacity_kwh': 8, 'max_w': 3000}]},
                'handmatig',
                None,
                0,
            )
        self.assertEqual(len(profile.batteries), 2)
        nu = api.api_nu()
        self.assertEqual(nu['model']['cap_kwh'], 8)
        self.assertEqual([a['naam'] for a in nu['status']['accus']], ['accu-1'])

    def test_aliases_are_configurable_and_checked(self):
        with storage.db() as con:
            current = settings.read_profile(con, storage.kv_lees)
            profile = settings.checked_profile(current, {'battery_aliases': {' Sessy-A ': 'accu-1'}})
            self.assertEqual(profile.battery_aliases, {'sessy-a': 'accu-1'})
            with self.assertRaises(settings.Invalid):
                settings.checked_profile(current, {'battery_aliases': {'sessy-a': 'accu-9'}})
            with self.assertRaises(settings.Invalid):
                settings.checked_profile(current, {'battery_aliases': ['venus1']})

    # --- 2. stale errors ---------------------------------------------------------------------------
    def test_an_error_older_than_the_last_success_is_not_shown(self):
        received = datetime(2026, 12, 9, 14, 35, tzinfo=UTC)
        old = '2026-12-09T14:30:00.000Z dashboard niet bereikbaar'
        self.assertIsNone(api.actuele_fout(old, received.isoformat()))

    def test_an_error_of_the_same_run_is_shown(self):
        received = datetime(2026, 12, 9, 14, 45, 12, tzinfo=UTC)
        same_run = '2026-12-09T14:45:10.000Z Venus1 laadt niet terwijl dat wel de opdracht was'
        self.assertEqual(api.actuele_fout(same_run, received.isoformat()), same_run)
        newer = '2026-12-09T14:50:00.000Z iets nieuws'
        self.assertEqual(api.actuele_fout(newer, received.isoformat()), newer)

    def test_warnings_without_a_time_stay_and_empty_ones_go(self):
        received = datetime(2026, 12, 9, 14, 35, tzinfo=UTC).isoformat()
        self.assertEqual(api.actuele_fout('accu-1 laadt niet', received), 'accu-1 laadt niet')
        self.assertIsNone(api.actuele_fout('', received))
        self.assertIsNone(api.actuele_fout(None, received))

    def test_api_nu_hides_the_stale_error(self):
        now = datetime.now(UTC)
        packet = legacy_packet(now) | {'fout': (now - timedelta(minutes=5)).isoformat() + ' oude fout'}
        ingest.verwerk(packet)
        self.assertIsNone(api.api_nu()['fout'])
        ingest.verwerk(legacy_packet(now) | {'fout': (now + timedelta(minutes=5)).isoformat() + ' nieuwe fout'})
        self.assertIn('nieuwe fout', api.api_nu()['fout'])

    # --- 3. the day compared like for like -----------------------------------------------------------
    def _day_with_partial_measurements(self):
        van, _tot = storage.dag_grenzen(DAY)
        start = datetime.fromisoformat(van).replace(tzinfo=UTC)
        with storage.db() as con:
            # 9 measured quarters; the consumption of the last one is not known yet. Per quarter 0.1 kWh from the
            # grid plus 1000 W of solar in the previous one: 1400 W consumption
            for i in range(9):
                t = (start + timedelta(minutes=15 * i)).strftime('%Y-%m-%dT%H:%M')
                con.execute('INSERT INTO kwartier (t, pv_w, afn, ter) VALUES (?,?,?,?)', (t, 1000, 0.1 * i, 0))
                for name in ('accu-1', 'accu-2'):
                    con.execute(
                        'INSERT INTO battery_reading (t, name, soc, w, kwh_in, kwh_out) VALUES (?,?,?,?,?,?)',
                        (t, name, 50, 0, 0, 0),
                    )
            for i in range(96):
                t = (start + timedelta(minutes=15 * i)).strftime('%Y-%m-%dT%H:%M')
                con.execute(
                    'INSERT INTO voorspelling VALUES (?,?,?,?,?,?,?,?,?)', (DAY, t, 'AUTO', 0, 50, 0.2, 800, 500, 0)
                )

    def test_forecast_is_compared_over_the_measured_quarters_only(self):
        self._day_with_partial_measurements()
        vergelijking = api.api_dag(DAY)['vergelijking']
        self.assertEqual(
            vergelijking['verbruik'],
            {'kwartieren': 8, 'werkelijk': 2.8, 'voorspeld': 1.6, 'afwijking_pct': -43, 'voorspeld_dag': 19.2},
        )
        self.assertEqual(
            vergelijking['opwek'],
            {'kwartieren': 9, 'werkelijk': 2.25, 'voorspeld': 1.12, 'afwijking_pct': -50, 'voorspeld_dag': 12.0},
        )

    def test_comparison_without_data_is_empty(self):
        vergelijking = api.api_dag(DAY)['vergelijking']
        self.assertEqual(vergelijking['verbruik']['werkelijk'], None)
        self.assertEqual(vergelijking['opwek']['afwijking_pct'], None)

    # --- 5. the day parameter ----------------------------------------------------------------------
    def test_dag_parameter_selects_the_day(self):
        self._day_with_partial_measurements()
        for query in (f'dag={DAY}', f'd={DAY}'):
            status, day = self.get(f'/api/dag?{query}')
            self.assertEqual((status, day['dag'], day['leeg']), (200, DAY, False), query)
            self.assertEqual(len(day['voorspelling']), 96)

    def test_unknown_day_is_an_empty_day_not_another_one(self):
        self._day_with_partial_measurements()
        status, day = self.get('/api/dag?dag=2026-11-02')
        self.assertEqual((status, day['dag'], day['leeg']), (200, '2026-11-02', True))
        self.assertEqual((day['metingen'], day['voorspelling'], day['voorspelling_van']), ([], [], None))

    def test_no_parameter_is_today_and_nonsense_is_an_error(self):
        today = storage.lokale_dag(datetime.now(UTC))
        self.assertEqual(self.get('/api/dag')[1]['dag'], today)
        for bad in ('morgen', '2026-13-45'):
            status, answer = self.get(f'/api/dag?dag={bad}')
            self.assertEqual(status, 400, bad)
            self.assertIn('datum', answer['fout'])

    # --- 4. solar readings at night ----------------------------------------------------------------
    def test_night_readings_of_the_inverter_count_as_zero(self):
        ingest.verwerk({'meting': {'t': '2026-12-08T01:00', 'pv_w': 2900}})
        ingest.verwerk({'meting': {'t': '2026-12-08T11:00', 'pv_w': 1800}})
        with storage.db() as con:
            rows = dict(con.execute('SELECT t, pv_w FROM kwartier').fetchall())
        self.assertEqual(rows, {'2026-12-08T01:00': 0, '2026-12-08T11:00': 1800})


if __name__ == '__main__':
    unittest.main()


class StatusChecklist(unittest.TestCase):
    def facts(self, **over):
        base = {
            'versie': '1', 'wachtwoord': True, 'token': True, 'ontvangst_min': 3, 'oud_min': 40, 'stuurt': True,
            'bevestigd': True, 'status': {'net_w': 100, 'accus': [{'naam': 'accu-1', 'soc': 50}]},
            'accus': ['accu-1'], 'bronnen': {'frank': {'failures': 0, 'ok_at': 'x'}}, 'fout': None,
        }  # fmt: skip
        return base | over

    def states(self, **over):
        return {(c['id'], c.get('naam')): c['staat'] for c in api.controles(self.facts(**over))}

    def test_everything_fine(self):
        self.assertEqual(set(self.states().values()), {'ok'})

    def test_script_silent_or_never_seen_is_an_error(self):
        self.assertEqual(self.states(ontvangst_min=90)[('script', None)], 'fout')
        silent = self.states(ontvangst_min=None, status=None, stuurt=False)
        self.assertEqual(
            (silent[('script', None)], silent[('meter', None)], silent[('sturing', None)]), ('fout', 'wacht', 'wacht')
        )
        self.assertEqual(silent[('accu', 'accu-1')], 'wacht')

    def test_a_bridge_counts_as_a_connected_link(self):
        script = [c for c in api.controles(self.facts(koppeling='bridge 0.1')) if c['id'] == 'script'][0]
        self.assertEqual((script['staat'], script['link']), ('ok', 'bridge'))
        stale = [c for c in api.controles(self.facts(koppeling='bridge 0.1', ontvangst_min=90)) if c['id'] == 'script']
        self.assertEqual((stale[0]['staat'], stale[0]['link']), ('fout', 'bridge'))
        for other in (None, 'Accu-Uitvoerder 0.9'):
            plain = [c for c in api.controles(self.facts(koppeling=other)) if c['id'] == 'script'][0]
            self.assertNotIn('link', plain)

    def test_battery_missing_from_the_status_warns_by_name(self):
        states = self.states(accus=['accu-1', 'accu-2'])
        self.assertEqual((states[('accu', 'accu-1')], states[('accu', 'accu-2')]), ('ok', 'waarschuwing'))

    def test_source_failure_and_missing_token(self):
        states = self.states(token=False, bronnen={'frank': {'failures': 2, 'error': 'timeout'}})
        self.assertEqual((states[('token', None)], states[('bron', 'frank')]), ('fout', 'fout'))

    def test_warnings_for_open_points(self):
        states = self.states(wachtwoord=False, bevestigd=False, stuurt=False, fout='boom')
        for key in (('wachtwoord', None), ('profiel', None), ('fout', None)):
            self.assertEqual(states[key], 'waarschuwing', key)

    def test_the_old_laadplanner_counts_as_steering_while_data_comes_in(self):
        steering = [c for c in api.controles(self.facts(stuurt=False)) if c['id'] == 'sturing'][0]
        self.assertEqual((steering['staat'], steering['bron']), ('ok', 'laadplanner'))
        self.assertEqual(self.states(stuurt=False, ontvangst_min=90)[('sturing', None)], 'waarschuwing')
        mine = [c for c in api.controles(self.facts()) if c['id'] == 'sturing'][0]
        self.assertNotIn('bron', mine)

    def test_battery_from_the_old_scripts_history_is_ok(self):
        states = self.states(status={'net_w': 1, 'accus': []}, accu_meting={'accu-1': 64})
        self.assertEqual(states[('accu', 'accu-1')], 'ok')

    def test_endpoint_answers_with_a_list(self):
        antwoord = api.api_status_lijst()
        self.assertEqual(antwoord['controles'][0]['id'], 'container')


class BridgeLinkAndForm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def bridge_link(self):
        return [c for c in api.api_status_lijst()['controles'] if c['id'] == 'script'][0].get('link')

    def now(self):
        return datetime.now(UTC).isoformat()

    def step_from(self, link):
        from unittest import mock

        def deliver(_packet):  # what verwerk does to the delivery time
            with storage.db() as con:
                storage.kv_zet(con, 'laatste_ontvangst', self.now())

        with (
            mock.patch.object(ingest.control, 'step', return_value=({'gemaakt': 'x'}, {})),
            mock.patch.object(ingest, 'verwerk', side_effect=deliver),
        ):
            ingest.api_stap({'koppeling': link})

    def test_a_bridge_step_shows_the_bridge_until_the_old_script_delivers_again(self):
        self.step_from('bridge 0.1')
        self.assertEqual(self.bridge_link(), 'bridge')
        ingest.verwerk({'status': {'t': self.now(), 'accus': []}})
        self.assertIsNone(self.bridge_link())
        self.step_from('Accu-Uitvoerder 0.9')
        self.assertIsNone(self.bridge_link())

    def test_the_dashboard_view_marks_untested_drivers(self):
        drivers = api.api_bridge_dashboard()['drivers']
        self.assertTrue(drivers)
        self.assertTrue(all(d['verified'] is False for d in drivers.values()))
