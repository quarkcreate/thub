"""#396 登录框真浏览器验收：长网址换行、链接按钮在 460px 框内完整可见并能点到。"""
import os
import shutil
import subprocess
import unittest

from util import ROOT, chrome_path

CHROME = chrome_path()


class BrowserLoginBoxTest(unittest.TestCase):
    def test_login_box_link_visible_and_clickable(self):
        if not shutil.which("node"):
            self.skipTest("没有 node")
        if not CHROME.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(CHROME))
        r = subprocess.run(["node", str(ROOT / "tests" / "browser" / "accept_login_box.js")],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("8/8 项通过", r.stdout)


if __name__ == "__main__":
    unittest.main()
