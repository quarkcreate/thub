"""v1.8.0 xterm.js clickable file/folder path link provider tests."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_HTML = ROOT / "ui.html"


class TestV180TermLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = UI_HTML.read_text(encoding="utf-8")

    def test_link_provider_registered(self):
        self.assertIn("term.registerLinkProvider(ptyPathLinkProvider(term))", self.html)
        self.assertIn("function ptyPathLinkProvider(term)", self.html)
        self.assertIn("function ptyDirectOpenPath(path, agent)", self.html)
        self.assertIn("pathMenuOpenedAt = Date.now()", self.html)
        self.assertIn("Date.now() - pathMenuOpenedAt < 120", self.html)

    def test_path_candidate_files_and_folders(self):
        m_start = self.html.index("function _pathCandidate(")
        m_end = self.html.index("function ptyCurrentCwd(")
        js = self.html[m_start:m_end] + """
const assert = require("assert");
assert.strictEqual(_pathCandidate("~/Documents/report.pdf", "/tmp"), true);
assert.strictEqual(_pathCandidate("~/Documents", "/tmp"), true);
assert.strictEqual(_pathCandidate("/Users/alice/project/app", "/tmp"), true);
assert.strictEqual(_pathCandidate("/Volumes/data/foo", "/tmp"), true);
assert.strictEqual(_pathCandidate("./src/app", "/Users/alice/proj"), true);
assert.strictEqual(_pathCandidate("../other/dir", "/Users/alice/proj"), true);
assert.strictEqual(_pathCandidate("sub/file.py", "/Users/alice/proj"), true);
assert.strictEqual(_pathCandidate("https://example.com/a/b", "/Users/alice/proj"), false);
assert.strictEqual(_pathCandidate("file:///tmp/a", "/Users/alice/proj"), false);
assert.strictEqual(_pathCandidate("./src/app", ""), false);
console.log("OK");
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_inline_js_syntax(self):
        scripts = []
        pos = 0
        while True:
            s = self.html.find("<script", pos)
            if s == -1:
                break
            gt = self.html.find(">", s)
            e = self.html.find("</script>", gt)
            if e == -1:
                break
            tag = self.html[s:gt]
            if "src=" not in tag:
                scripts.append(self.html[gt + 1:e])
            pos = e + 9
        self.assertTrue(scripts)
        r = subprocess.run(["node", "--check"], input="\n".join(scripts), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
