"""The Start tab tools for custom drivers (bridge-tools.js): wiring, texts, safe rendering and the pure decisions
(units, the sign line per role, relative time) run under node."""

import json
import re
import shutil
import subprocess
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / 'app' / 'static'
TOOLS = (STATIC / 'bridge-tools.js').read_text(encoding='utf-8')
START = (STATIC / 'start.js').read_text(encoding='utf-8')
READ_KEYS = {
    'meter': ('net_w', 'phases_a', 'import_kwh', 'export_kwh'),
    'solar': ('w',),
    'battery': ('soc', 'w', 'temp', 'silent_s', 'noodstroom_w', 'geladen_kwh', 'ontladen_kwh'),
}


def catalogue(code: str) -> dict[str, str]:
    return json.loads((STATIC / 'i18n' / f'{code}.json').read_text(encoding='utf-8'))


class Wiring(unittest.TestCase):
    def test_loaded_before_start_and_in_the_offline_shell(self):
        loader = (STATIC / 'i18n.js').read_text(encoding='utf-8')
        self.assertLess(loader.index("laad('bridge-tools.js')"), loader.index("laad('start.js')"))
        self.assertIn("'/bridge-tools.js'", (STATIC / 'sw.js').read_text(encoding='utf-8'))
        workflow = (ROOT / '.github' / 'workflows' / 'image.yml').read_text(encoding='utf-8')
        self.assertIn("'app/static/bridge-tools.js'", workflow)

    def test_start_uses_the_tools(self):
        self.assertIn('BT.optieTekst(n, d)', START)
        self.assertIn('BT.gereedschap(', START)
        self.assertIn('window.BridgeTools.paneel(d)', START)
        # the config name goes with a test of a solar inverter or battery, so a saved '***' can be restored
        self.assertIn("'br-accu-' + i, naam, ", START)
        self.assertIn("'br-zon-' + zonTeller, naam)", START)
        self.assertIn('if (o.naam) body.naam = o.naam', TOOLS)

    def test_job_routes_and_polling(self):
        self.assertIn("post('/api/bridge/job', body)", TOOLS)
        self.assertIn("haal('/api/bridge/job?id=' + encodeURIComponent(id))", TOOLS)
        self.assertIn("'X-Laadplanner': '1'", TOOLS)
        self.assertRegex(TOOLS, r'POLL_MS = 1000\b')
        self.assertRegex(TOOLS, r'MAX_MS = 60000\b')
        # a picked-up job has its own limit on the server; the page waits a little longer than that
        import api

        busy_ms = int(re.search(r'BEZIG_MS = (\d+)', TOOLS).group(1))
        self.assertGreater(busy_ms, api.JOB_BUSY_S * 1000)
        self.assertEqual(api.JOB_TTL_S * 1000, int(re.search(r'MAX_MS = (\d+)', TOOLS).group(1)))
        # one job slot on the server: a new job stops the poller of the previous one
        body = TOOLS.split('async function voerUit(')[1].split('\n  }\n')[0]
        self.assertIn("stop(t('bt.vervangen'))", body)
        self.assertIn('zichtbaar(status)', body)
        self.assertIn("addEventListener('hashchange'", TOOLS)

    def test_a_test_never_asks_to_write(self):
        self.assertNotIn('set_power', TOOLS)
        self.assertEqual(set(re.findall(r"soort: '(\w+)'", TOOLS)), {'test', 'zoek'})

    def test_auto_refresh_asks_start(self):
        # the decision itself (skip Start only while its form is touched) runs in tests/static/test_bridge_tools.js
        app = (STATIC / 'app.js').read_text(encoding='utf-8')
        line = next(x for x in app.splitlines() if 'setInterval(' in x and 'toon(actief)' in x)
        self.assertIn('magVerversen(actief)', line)
        guard = next(x for x in app.splitlines() if 'const magVerversen = ' in x)
        # a missing start.js does not break the refresh, and the settings form is never redrawn under the user
        self.assertIn("window.Start && typeof window.Start.magVerversen === 'function'", guard)
        self.assertIn("tab !== 'instellingen'", guard)

    def test_retype_password_refusal_is_recognised(self):
        # the dashboard turns the server's refusal into its own words; the prefix must stay the server's
        import bridgeconf

        prefix = re.search(r"const WACHTWOORD_OPNIEUW = '([^']+)'", TOOLS).group(1)
        self.assertTrue(bridgeconf.SECRET_RETYPE.startswith(prefix))
        for code in ('nl', 'en'):
            self.assertIn('bt.wachtwoord_opnieuw', catalogue(code))

    def test_bridge_data_is_never_parsed_as_html(self):
        for source in (TOOLS, START):
            for bad in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
                self.assertNotIn(bad, source)

    def test_targets_are_large_enough(self):
        css = (STATIC / 'style.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'\.bt-knop \{[^}]*min-height: 44px')
        self.assertRegex(css, r'\.bridge-rij select \{ min-height: 44px')
        self.assertIn("className: 'knop bt-knop", TOOLS)


class Texts(unittest.TestCase):
    def test_every_key_exists_in_both_languages(self):
        used = set(re.findall(r"\bt\('([\w.]+)'", TOOLS))
        used |= {f'bt.veld.{k}' for keys in READ_KEYS.values() for k in keys}
        used |= {f'bt.afspraak.{r}' for r in READ_KEYS} | {f'bt.rol.{r}' for r in READ_KEYS}
        used |= {'bt.niet_beschikbaar_uitleg', 'bt.past_niet_uitleg'} | set(
            re.findall(r"'(bt\.[\w.]+)'", TOOLS + START)
        )
        used = {k for k in used if not k.endswith('.')}
        self.assertGreater(len(used), 40)
        for code in ('nl', 'en'):
            known = catalogue(code)
            self.assertEqual(sorted(used - set(known)), [], code)

    def test_the_wording_the_user_relies_on(self):
        nl = catalogue('nl')
        self.assertEqual(nl['bt.test'], 'Test dit apparaat')
        self.assertEqual(nl['bt.zoek'], 'Zoek apparaten')
        self.assertIn('nooit', nl['bt.test_noot'])
        self.assertIn('reageert niet', nl['bt.reageert_niet'])
        self.assertIn('kreeg de taak', nl['bt.apparaat_stil'])
        self.assertIn('got the job', catalogue('en')['bt.apparaat_stil'])
        self.assertIn('geen afscherming', nl['bt.geen_afscherming'])
        self.assertIn('eigen driver', nl['bt.eigen_badge'])
        for key in [k for k in nl if k.startswith('bt.teken.') and k != 'bt.teken.controleer' and k != 'bt.teken.geen']:
            self.assertIn('volgens deze driver', nl[key], key)
        self.assertIn('docs/drivers.md', TOOLS)


NODE = shutil.which('node')
HARNESS = """
const fs = require('fs');
const window = { I18N: { locale: 'nl-NL', t: (k, v) => (v ? k + ' ' + JSON.stringify(v) : k) } };
new Function('window', fs.readFileSync(process.argv[1], 'utf8'))(window);
const cases = JSON.parse(process.argv[2]);
const B = window.BridgeTools;
console.log(JSON.stringify(cases.map(([fn, ...args]) => B[fn](...args))));
"""


@unittest.skipUnless(NODE, 'node is not installed')
class Decisions(unittest.TestCase):
    def run_js(self, *cases):
        out = subprocess.run(
            [NODE, '-e', HARNESS, str(STATIC / 'bridge-tools.js'), json.dumps(cases)],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(out.stdout)

    def test_units_per_read_key(self):
        keys = [k for ks in READ_KEYS.values() for k in ks]
        got = dict(zip(keys, self.run_js(*[['eenheid', k] for k in keys]), strict=True))
        self.assertEqual(got['soc'], '%')
        self.assertEqual(got['temp'], '°C')
        self.assertEqual(got['phases_a'], 'A')
        for k in ('net_w', 'w', 'noodstroom_w'):
            self.assertEqual(got[k], 'W', k)
        for k in ('import_kwh', 'export_kwh', 'geladen_kwh', 'ontladen_kwh'):
            self.assertEqual(got[k], 'kWh', k)
        self.assertEqual(got['silent_s'], 's')

    def test_values_with_sign_and_missing_values_in_words(self):
        got = self.run_js(
            ['waarde', 'w', 350],
            ['waarde', 'w', -350.4],
            ['waarde', 'w', 0],
            ['waarde', 'soc', 64],
            ['waarde', 'temp', 21.5],
            ['waarde', 'import_kwh', 10234.5],
            ['waarde', 'phases_a', [2.1, None, 5.4]],
            ['waarde', 'soc', None],
        )
        self.assertEqual(got[0], '+350 W')
        self.assertEqual(got[1], '-350 W')
        self.assertEqual(got[2], '0 W')
        self.assertEqual(got[3], '64 %')
        self.assertEqual(got[4], '21,5 °C')
        self.assertEqual(got[5], '10.234,50 kWh')
        self.assertEqual(got[6], 'L1 2,1 A · L2 bt.geen_waarde · L3 5,4 A')
        self.assertEqual(got[7], 'bt.geen_waarde')

    def test_sign_line_per_role(self):
        got = self.run_js(
            ['tekenRegels', 'battery', {'w': 350}],
            ['tekenRegels', 'battery', {'w': -900}],
            ['tekenRegels', 'battery', {'w': 12}],
            ['tekenRegels', 'meter', {'net_w': 800}],
            ['tekenRegels', 'meter', {'net_w': -1250}],
            ['tekenRegels', 'meter', {'net_w': 0}],
            ['tekenRegels', 'solar', {'w': 2100}],
            ['tekenRegels', 'solar', {'w': -300}],
            ['tekenRegels', 'solar', {'w': 0}],
            ['tekenRegels', 'battery', {'w': None}],
        )
        first = [lines[0].split(' ')[0] for lines in got]
        self.assertEqual(
            first,
            [
                'bt.teken.accu_laadt',
                'bt.teken.accu_ontlaadt',
                'bt.teken.accu_stil',
                'bt.teken.meter_afname',
                'bt.teken.meter_terug',
                'bt.teken.meter_nul',
                'bt.teken.zon_levert',
                'bt.teken.zon_negatief',
                'bt.teken.zon_niets',
                'bt.teken.geen',
            ],
        )
        self.assertIn('+350 W', got[0][0])
        self.assertEqual(got[0][1:], ['bt.afspraak.battery', 'bt.teken.controleer'])
        self.assertEqual(got[4][1], 'bt.afspraak.meter')
        self.assertEqual(got[9], ['bt.teken.geen'])

    def test_relative_time(self):
        now = 1_800_000_000_000

        def iso(seconds_ago):
            return datetime.fromtimestamp((now - seconds_ago * 1000) / 1000, UTC).isoformat()

        got = self.run_js(
            ['relTijd', iso(20), now],
            ['relTijd', iso(-30), now],
            ['relTijd', iso(5 * 60), now],
            ['relTijd', iso(3 * 3600), now],
            ['relTijd', iso(3 * 86400), now],
            ['relTijd', None, now],
            ['relTijd', 'gisteren', now],
        )
        self.assertEqual(
            got,
            [
                'bt.tijd.zojuist',
                'bt.tijd.zojuist',
                'bt.tijd.min {"n":5}',
                'bt.tijd.uur {"n":3}',
                'bt.tijd.dag {"n":3}',
                'bt.tijd.onbekend',
                'bt.tijd.onbekend',
            ],
        )

    def test_option_text_and_when_the_panel_shows(self):
        got = self.run_js(
            ['optieTekst', 'mijn_accu', {'eigen': True, 'verified': False}],
            ['optieTekst', 'marstek_udp', {'eigen': False, 'verified': False}],
            ['optieTekst', 'p1', {'eigen': False, 'verified': True}],
            ['toonPaneel', {'drivers': {'a': {'eigen': False}}, 'fouten': [], 'bridge_gezien': None}],
            ['toonPaneel', {'drivers': {'a': {'eigen': True}}, 'fouten': [], 'bridge_gezien': None}],
            ['toonPaneel', {'drivers': {}, 'fouten': [{'bestand': 'x.py', 'fout': 'y'}], 'bridge_gezien': None}],
            ['toonPaneel', {'drivers': {}, 'fouten': [], 'bridge_gezien': '2026-12-16T08:00:00+00:00'}],
        )
        self.assertEqual(got[:3], ['mijn_accu (bt.eigen_badge)', 'marstek_udp (start.bridge_ongetest)', 'p1'])
        self.assertEqual(got[3:], [False, True, True, True])

    def test_missing_driver(self):
        drivers = {'marstek_udp': {}, 'mijn_accu': {}}
        got = self.run_js(
            ['ontbrekend', {'driver': 'weg_driver', 'settings': {}}, drivers],
            ['ontbrekend', {'driver': 'mijn_accu', 'settings': {}}, drivers],
            ['ontbrekend', None, drivers],
            ['ontbrekend', {'driver': ''}, drivers],
            ['ontbrekend', {'driver': 'toString'}, drivers],
        )
        self.assertEqual(got, ['weg_driver', None, None, None, 'toString'])


@unittest.skipUnless(NODE, 'node is not installed')
class Behaviour(unittest.TestCase):
    """The poller, its stops and failure states, the payload and the form-touched flag, run in a fake browser."""

    def test_bridge_tools_in_a_fake_browser(self):
        out = subprocess.run(
            [NODE, str(ROOT / 'tests' / 'static' / 'test_bridge_tools.js')], capture_output=True, text=True
        )
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertRegex(out.stdout, r'(\d+)/\1 passed')


if __name__ == '__main__':
    unittest.main()
