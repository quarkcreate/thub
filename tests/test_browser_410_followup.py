"""#410 补改真 Chrome 验收：已退出空态/恢复按钮、矮容器按钮可见、待确认卡片横排、失败草稿。"""
import os
import shutil
import subprocess
import unittest

from util import ROOT, TMPBASE, chrome_path

CHROME = chrome_path()


class Browser410FollowupTest(unittest.TestCase):
    def test_followup(self):
        if not shutil.which("node"):
            self.skipTest("没有 node")
        if not CHROME.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(CHROME), SHOT_DIR=str(TMPBASE / "qa-410-p1"))
        r = subprocess.run(["node", str(ROOT / "tests/browser/accept_410_followup.js")],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("7/7 项通过", r.stdout)


if __name__ == "__main__":
    unittest.main()
