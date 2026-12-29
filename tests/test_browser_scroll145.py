"""#326 在独立假面板中验证三种宽度的滚动与折叠。"""
import os
import shutil
import subprocess
import unittest

from util import ROOT, SESSION, chrome_path


class BrowserScroll145Test(unittest.TestCase):
    def test_scroll_and_drawers(self):
        chrome = chrome_path()
        if not shutil.which("node") or not chrome.exists():
            self.skipTest("需要 node 和 Chrome")
        result = subprocess.run(
            ["node", str(ROOT / "tests/browser/accept_scroll145.js")],
            cwd=ROOT, capture_output=True, text=True, timeout=180,
            env=dict(os.environ, CHROME_BIN=str(chrome), SCROLL145_TMP=str(SESSION)),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("41/41 项通过", result.stdout)
