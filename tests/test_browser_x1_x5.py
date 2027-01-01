"""#405 X1/X5 真浏览器验收：登录项目绑定 + 中文/英文新手文字与截图。"""
import os
import shutil
import subprocess
import unittest

from util import ROOT, chrome_path

CHROME = chrome_path()


class BrowserX1X5Test(unittest.TestCase):
    def test_x1_project_binding_and_x5_texts_zh_en(self):
        if not shutil.which("node"):
            self.skipTest("没有 node")
        if not CHROME.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(CHROME))
        r = subprocess.run(["node", str(ROOT / "tests" / "browser" / "accept_x1_x5.js")],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("6/6 项通过", r.stdout)


if __name__ == "__main__":
    unittest.main()
