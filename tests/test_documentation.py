"""Keep source and shipped documentation links usable without network access."""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


class HTMLLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend(value for name, value in attrs if name in ('src', 'href') and value)


def missing_local_links(root):
    """Check inline Markdown links/images and HTML src/href used by our docs."""
    files = list(root.glob('*.md'))
    for directory in ('docs', 'images'):
        files.extend((root / directory).rglob('*.md'))
    missing = []
    for source in files:
        content = source.read_text(encoding='utf-8')
        parser = HTMLLinks()
        parser.feed(content)
        links = parser.links + re.findall(r'\]\(([^\s)]+)\)', content)
        for link in links:
            target = urlsplit(link)
            if target.scheme or target.netloc or not target.path:
                continue
            if not (source.parent / unquote(target.path)).exists():
                missing.append(f'{source.relative_to(root)} -> {link}')
    return missing


class DocumentationTests(unittest.TestCase):
    def test_source_links_resolve(self):
        self.assertEqual(missing_local_links(ROOT), [])


if __name__ == '__main__':
    unittest.main()
