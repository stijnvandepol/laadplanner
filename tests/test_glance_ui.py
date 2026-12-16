"""The Overzicht tab: wiring in the page, texts for every state it can show, and the data keys it reads."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import overview  # noqa: E402
import stats  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / 'app' / 'static'
SCRIPT = (STATIC / 'overzicht.js').read_text(encoding='utf-8')


def catalogue(code: str) -> dict[str, str]:
    return json.loads((STATIC / 'i18n' / f'{code}.json').read_text(encoding='utf-8'))


class Wiring(unittest.TestCase):
    def test_overview_tab_comes_before_now_and_is_the_default(self):
        html = (STATIC / 'index.html').read_text(encoding='utf-8')
        tabs = re.findall(r'data-tab="(\w+)"', html)
        self.assertLess(tabs.index('overzicht'), tabs.index('nu'))
        self.assertIn('data-tab="overzicht" aria-selected="true"', html)
        self.assertIn('id="tab-overzicht"', html)
        app = (STATIC / 'app.js').read_text(encoding='utf-8')
        self.assertIn('overzicht: () => window.Overzicht.laad()', app)
        # an empty or unknown address opens the overview: the fallback of uitAdres()
        body = app.split('const uitAdres = ')[1].split('};')[0]
        self.assertRegex(body, r":\s*'overzicht'\s*;\s*$")

    def test_script_loads_before_app(self):
        loader = (STATIC / 'i18n.js').read_text(encoding='utf-8')
        self.assertLess(loader.index("laad('overzicht.js')"), loader.index("laad('app.js')"))

    def test_ci_syntax_check_covers_every_page_script(self):
        workflow = (ROOT / '.github' / 'workflows' / 'image.yml').read_text(encoding='utf-8')
        for script in STATIC.glob('*.js'):
            self.assertIn(f"'app/static/{script.name}'", workflow, script.name)

    def test_server_texts_are_never_parsed_as_html(self):
        self.assertNotIn('innerHTML', SCRIPT)
        self.assertNotIn('insertAdjacentHTML', SCRIPT)


class Texts(unittest.TestCase):
    def test_every_check_has_a_plain_words_line(self):
        source = (ROOT / 'app' / 'api.py').read_text(encoding='utf-8')
        body = source.split('def controles(')[1].split('\ndef ')[0]
        ids = set(re.findall(r"'id': '(\w+)'", body))
        self.assertIn('script', ids)
        for code in ('nl', 'en'):
            known = catalogue(code)
            self.assertEqual(sorted(i for i in ids if f'overzicht.open.{i}' not in known), [], code)

    def test_every_action_and_health_state_has_a_text(self):
        actions = set(re.findall(r'^\s+(\w+): \{ kleur:', SCRIPT, re.M))
        self.assertGreaterEqual(actions, {'LADEN', 'AUTO', 'VASTHOUDEN', 'VERKOPEN'})
        for code in ('nl', 'en'):
            known = catalogue(code)
            for a in actions:
                for key in (f'overzicht.actie.{a}', f'overzicht.betekent.{a}', f'overzicht.betekent.{a}_1'):
                    self.assertIn(key, known, (code, key))
            for state in overview.SEVERITY:
                self.assertIn(f'overzicht.staat.{state}', known, code)
            for key in ('overzicht.kostte', 'overzicht.kostte_1'):
                self.assertIn(key, known, code)
            for term in ('t_bespaard', 't_eigen', 't_cycli'):
                self.assertIn(f'overzicht.{term}_uitleg', known, code)


class DataKeys(unittest.TestCase):
    """The keys the Overzicht tab reads must exist, also on a fresh install with nothing stored."""

    def test_overview_keys_on_a_fresh_install(self):
        d = overview.build(
            now=datetime(2026, 12, 14, 10, 7, tzinfo=UTC),
            plan=None,
            status=None,
            score_today=None,
            batteries=[('accu-1', 5.0)],
            checks=[],
            last_receipt=None,
            override=None,
            strategy='maximale_besparing',
        )
        self.assertEqual(set(d['toestand']), {'actie', 'reden', 'tot', 'handmatig', 'plan'})
        self.assertEqual(set(d['accus'][0]), {'naam', 'soc', 'w', 'richting'})
        self.assertEqual(set(d['vandaag']), {'besparing', 'kosten', 'zonder_accu', 'kwartieren'})
        self.assertEqual(set(d['gezondheid']), {'staat', 'aantal_open', 'eerste'})
        self.assertEqual(d['actueel'], {'minuten': None, 'oud': True})
        for key in ('totaal_soc', 'accus_gemeten', 'accus_totaal'):
            self.assertIn(key, d)

    def test_statistics_keys_on_a_fresh_install(self):
        d = stats.build(score={}, today='2026-12-14', capacities_kwh=10)
        self.assertEqual(d['dagen'], [])
        self.assertIsNone(d['zon_gemiddelde_fout_pct'])
        for window in ('week', 'maand'):
            self.assertGreaterEqual(
                set(d['totalen'][window]), {'dagen', 'venster_dagen', 'tot', 'besparing', 'cycli', 'eigen_verbruik_pct'}
            )
        day = stats.build(score={'2026-12-13': {'n': 96}}, today='2026-12-14', capacities_kwh=10)['dagen'][0]
        self.assertGreaterEqual(
            set(day), {'dag', 'besparing', 'afname_kwh', 'teruglevering_kwh', 'volledig', 'verbruik_fout_pct'}
        )


NODE = shutil.which('node')
HARNESS = """
const fs = require('fs');
const window = { I18N: { locale: 'nl-NL', t: (k, v) => (v ? k + ' ' + JSON.stringify(v) : k) } };
const document = { addEventListener() {}, getElementById() { return null; }, visibilityState: 'visible' };
new Function('window', 'document', fs.readFileSync(process.argv[1], 'utf8'))(window, document);
const cases = JSON.parse(process.argv[2]);
const O = window.Overzicht;
console.log(JSON.stringify(cases.map(([fn, ...args]) => O[fn](...args))));
"""


@unittest.skipUnless(NODE, 'node is not installed')
class Decisions(unittest.TestCase):
    """The pure decisions of overzicht.js, run under node: which state, which battery line, which health word."""

    def run_js(self, *cases):
        out = subprocess.run(
            [NODE, '-e', HARNESS, str(STATIC / 'overzicht.js'), json.dumps(cases)],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(out.stdout)

    def test_state_kind(self):
        never = {'actueel': {'minuten': None, 'oud': True}, 'toestand': {'actie': 'LADEN'}}
        stale = {'actueel': {'minuten': 190, 'oud': True}, 'toestand': {'actie': 'LADEN'}}
        fresh = {'actueel': {'minuten': 2, 'oud': False}, 'toestand': {'actie': 'LADEN'}}
        unknown = {'actueel': {'minuten': 2, 'oud': False}, 'toestand': {'actie': 'IETS'}}
        none = {'actueel': {'minuten': 2, 'oud': False}, 'toestand': {'actie': None}}
        got = self.run_js(*[['soort', d] for d in (never, stale, fresh, unknown, none, {})])
        self.assertEqual(got, ['nooit', 'oud', 'actie', 'geen_plan', 'geen_plan', 'nooit'])

    def test_stale_battery_shows_no_live_power(self):
        a = {'naam': 'accu-1', 'soc': 64, 'w': 1850, 'richting': 'laden'}
        live, stale, missing = self.run_js(
            ['accuRegel', a, False], ['accuRegel', a, True], ['accuRegel', {'naam': 'x', 'soc': None}, True]
        )
        self.assertTrue(live.startswith('nu.laadt'), live)
        self.assertEqual(stale, 'overzicht.laatst_gemeten')
        self.assertEqual(missing, 'overzicht.geen_meting')

    def test_fresh_install_is_waiting_not_a_fault(self):
        fresh = {
            'gezondheid': {'staat': 'fout', 'eerste': {'id': 'script', 'staat': 'fout'}},
            'actueel': {'minuten': None},
        }
        silent = {
            'gezondheid': {'staat': 'fout', 'eerste': {'id': 'script', 'staat': 'fout'}},
            'actueel': {'minuten': 300},
        }
        token = {
            'gezondheid': {'staat': 'fout', 'eerste': {'id': 'token', 'staat': 'fout'}},
            'actueel': {'minuten': None},
        }
        got = self.run_js(['gezondStaat', fresh], ['gezondStaat', silent], ['gezondStaat', token], ['gezondStaat', {}])
        self.assertEqual(
            got,
            [
                {'staat': 'wacht', 'opzetten': True},
                {'staat': 'fout', 'opzetten': False},
                {'staat': 'fout', 'opzetten': False},
                {'staat': 'wacht', 'opzetten': False},
            ],
        )


if __name__ == '__main__':
    unittest.main()
