"""#148 首次登录卡点真 Chrome 验收：向导登录文案与首次使用引导面板。"""
import os
import shutil
import subprocess
import unittest

from util import ROOT, TMPBASE, chrome_path

CHROME = chrome_path()


class Browser148FirstLoginTest(unittest.TestCase):
    def test_first_login(self):
        if not shutil.which("node"):
            self.skipTest("没有 node")
        if not CHROME.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(CHROME), SHOT_DIR=str(TMPBASE / "qa-414"))
        r = subprocess.run(["node", str(ROOT / "tests/browser/accept_148_firstlogin.js")],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("15/15 项通过", r.stdout)


if __name__ == "__main__":
    unittest.main()
