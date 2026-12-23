"""The dashboard's string catalogues: Dutch and English hold the same keys, with the same placeholders."""

import json
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / 'app' / 'static'
DYNAMIC_PREFIXES = ('ai.deel.', 'ai.wat.', 'actielabel.', 'actienaam.', 'bron.', 'opdracht.', 'uitleg.')


def catalogue(code: str) -> dict[str, str]:
    return json.loads((STATIC / 'i18n' / f'{code}.json').read_text(encoding='utf-8'))


class Catalogues(unittest.TestCase):
    def test_same_keys_in_both_languages(self):
        self.assertEqual(set(catalogue('nl')), set(catalogue('en')))

    def test_same_placeholders_in_both_languages(self):
        nl, en = catalogue('nl'), catalogue('en')
        for key, text in nl.items():
            self.assertEqual(set(re.findall(r'\{(\w+)\}', text)), set(re.findall(r'\{(\w+)\}', en[key])), key)

    def test_no_empty_texts(self):
        for code in ('nl', 'en'):
            self.assertTrue(all(catalogue(code).values()), code)

    def test_every_key_used_by_the_pages_exists(self):
        js = (
            (STATIC / 'app.js').read_text(encoding='utf-8')
            + (STATIC / 'grafiek.js').read_text(encoding='utf-8')
            + (STATIC / 'start.js').read_text(encoding='utf-8')
            + (STATIC / 'wizard.js').read_text(encoding='utf-8')
            + (STATIC / 'ai.js').read_text(encoding='utf-8')
            + (STATIC / 'bridge-tools.js').read_text(encoding='utf-8')
            + (STATIC / 'overzicht.js').read_text(encoding='utf-8')
        )
        used = set(re.findall(r"\bt\('([\w.\-]+)'", js.replace('I18N.t(', 't(')))
        used |= set(
            re.findall(r'data-i18n(?:-aria|-title)?="([\w.]+)"', (STATIC / 'index.html').read_text(encoding='utf-8'))
        )
        used |= {k for k in ('app.titel',)}
        known = set(catalogue('nl'))
        self.assertEqual(sorted(k for k in used if k not in known and not k.endswith('.')), [])
        for prefix in DYNAMIC_PREFIXES:
            self.assertTrue(any(k.startswith(prefix) for k in known), prefix)

    def test_bridge_lines_go_in_the_env_file_in_both_languages(self):
        # docs/bridge.md and docker-compose.yml read BRIDGE_* from .env; the Start tab must say the same
        for code in ('nl', 'en'):
            text = catalogue(code)['start.bridge_regels']
            self.assertIn('.env', text, code)
            self.assertNotIn('docker-compose.yml (', text, code)
        compose = (STATIC.parent.parent / 'docker-compose.yml').read_text(encoding='utf-8')
        self.assertIn('BRIDGE_TOKEN: ${BRIDGE_TOKEN:-${DASHBOARD_TOKEN:-}}', compose)
        self.assertIn('profiles: [bridge]', compose)

    def test_the_static_page_has_no_untranslated_text_left(self):
        html = (STATIC / 'index.html').read_text(encoding='utf-8')
        body = html.split('<body>')[1].split('<script')[0]
        # text between tags must belong to an element that has a data-i18n attribute
        for match in re.finditer(r'<(\w+)([^>]*)>([^<>]*[A-Za-z]{3,}[^<>]*)</\1>', body):
            self.assertIn('data-i18n', match.group(2), match.group(0))


if __name__ == '__main__':
    unittest.main()
