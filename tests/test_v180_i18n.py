"""v1.8.0 multi-language dynamic discovery, fallback, and catalog parity tests."""
import json
import re
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\{(\d*)\}")


def placeholders(s):
    return [m.group(0) for m in PLACEHOLDER_RE.finditer(s) if m.group(0) not in ("{{", "}}")]


class TestV180I18n(unittest.TestCase):
    def setUp(self):
        self.i18n = util.load_module(ROOT / "hubi18n.py")

    def test_dynamic_discovery(self):
        avail = self.i18n.available_langs()
        self.assertIn("zh", avail)
        self.assertIn("en", avail)
        choices = {c["code"]: c["label"] for c in self.i18n.lang_choices()}
        self.assertEqual(choices["zh"], "中文 (Chinese)")
        self.assertEqual(choices["en"], "English")

    def test_fallback_to_english_for_missing_key(self):
        # Unknown language code falls back to English catalog
        zh = "没有设置项 nope"
        self.assertEqual(self.i18n.show(self.i18n.t(zh), "en"), self.i18n.catalog("en").get(zh, zh))
        self.assertEqual(self.i18n.show(self.i18n.t(zh), "zz"), self.i18n.catalog("en").get(zh, zh))

    def test_all_catalogs_valid_and_placeholders_match(self):
        en = json.loads((ROOT / "lang" / "en.json").read_text(encoding="utf-8"))
        en_keys = set(en.keys())
        for p in sorted((ROOT / "lang").glob("*.json")):
            code = p.stem
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict, code)
            if code != "en":
                self.assertEqual(set(data.keys()), en_keys, f"{code} key mismatch")
            mismatches = []
            for k, v in data.items():
                self.assertIsInstance(v, str, f"{code}:{k}")
                if sorted(placeholders(en[k])) != sorted(placeholders(v)):
                    mismatches.append((k, placeholders(en[k]), placeholders(v)))
            self.assertEqual(mismatches, [], f"{code} placeholder mismatch: {mismatches[:5]}")

    def test_ui_html_has_multilang_markers(self):
        html = (ROOT / "ui.html").read_text(encoding="utf-8")
        for marker in ("/*EN*/{}/*EN*/", "/*CAT*/{}/*CAT*/", '/*LANG*/""/*LANG*/', "/*LANGS*/[]/*LANGS*/"):
            self.assertIn(marker, html)
        self.assertIn("function activeDict(k)", html)


if __name__ == "__main__":
    unittest.main()
