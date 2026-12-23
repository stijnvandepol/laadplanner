"""The documentation: links between files and to headings resolve, and the issue templates it points to exist."""

import re
import unittest
from pathlib import Path

from bridge.drivers import REGISTRY

ROOT = Path(__file__).resolve().parent.parent
PAGES = [*ROOT.glob('*.md'), *(ROOT / 'docs').glob('*.md'), *(ROOT / 'docs' / 'publish').glob('*.md')]


def anchors(path: Path) -> set[str]:
    """The heading links GitHub makes."""
    heads = re.findall(r'^#{1,6} (.+)$', path.read_text(encoding='utf-8'), re.M)
    return {re.sub(r'[^\w\- ]', '', h.lower()).strip().replace(' ', '-') for h in heads}


class Links(unittest.TestCase):
    def test_relative_links_and_headings(self):
        for page in PAGES:
            text = re.sub(r'```.*?```', '', page.read_text(encoding='utf-8'), flags=re.S)
            for target in re.findall(r'\]\(([^)\s]+)\)', text):
                if re.match(r'[a-z]+:', target):
                    continue
                name, _, anchor = target.partition('#')
                path = (page.parent / name).resolve() if name else page
                with self.subTest(page=page.name, link=target):
                    self.assertTrue(path.exists())
                    if anchor and path.suffix == '.md':
                        self.assertIn(anchor, anchors(path))

    def test_the_readme_names_every_driver(self):
        text = (ROOT / 'README.md').read_text(encoding='utf-8')
        guide = (ROOT / 'docs' / 'bridge.md').read_text(encoding='utf-8')
        for name in REGISTRY:
            if name != 'homey_solar':
                self.assertIn(f'`{name}`', text, name)
            self.assertIn(f'`{name}`', guide, name)

    def test_issue_templates(self):
        used = re.findall(r'template=([\w.]+)', (ROOT / 'README.md').read_text(encoding='utf-8'))
        self.assertTrue(used)
        for name in used:
            self.assertTrue((ROOT / '.github' / 'ISSUE_TEMPLATE' / name).exists(), name)


if __name__ == '__main__':
    unittest.main()
