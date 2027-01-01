"""v1.8.3 working directory browse button, Finder drag-and-drop, and hidden chat button tests."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_HTML = ROOT / "ui.html"


class TestV183Workdir(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = UI_HTML.read_text(encoding="utf-8")

    def test_all_workdir_inputs_have_browse_and_drop(self):
        self.assertIn("openBrowse($('aCwd').value.trim(), 'aCwd')", self.html)
        self.assertIn("openBrowse($('pWorkdir').value.trim(), 'pWorkdir')", self.html)
        self.assertIn("openBrowse($('wizWorkdir').value.trim(), 'wizWorkdir')", self.html)
        self.assertIn('function bindWorkdirDrop(id)', self.html)
        self.assertIn('["aCwd", "pWorkdir", "wizWorkdir"].forEach(bindWorkdirDrop);', self.html)
        self.assertIn("dropFilePaths(dt.getData(\"text/uri-list\"), dt.getData(\"text/plain\"))", self.html)

    def test_current_project_workdir_fallback_to_session_cwd(self):
        self.assertIn("if (!HOME_VIEW && S && Array.isArray(S.agents))", self.html)
        self.assertIn("const firstCwd = S.agents.find(a => a && a.cwd);", self.html)

    def test_legacy_chat_view_button_hidden(self):
        self.assertIn('<button data-view="chat" aria-pressed="false" onclick="setView(\'chat\')" style="display:none">对话</button>', self.html)
        self.assertIn('<button data-view="chat" aria-pressed="false" onclick="setHqView(\'chat\')" style="display:none">对话</button>', self.html)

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
            if "src=" not in self.html[s:gt]:
                scripts.append(self.html[gt + 1:e])
            pos = e + 9
        r = subprocess.run(["node", "--check"], input="\n".join(scripts), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
