"""#416 待处理“投递失败”全部结案：真 Chrome 验收（按钮显示条件/页内确认/取消/连点/固定快照/如实提示）。"""
import os
import shutil
import subprocess
import unittest

from util import ROOT, TMPBASE, chrome_path

CHROME = chrome_path()


class Browser416CloseAllTest(unittest.TestCase):
    def test_close_all_delivery_failures(self):
        if not shutil.which("node"):
            self.skipTest("没有 node")
        if not CHROME.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(CHROME), SHOT_DIR=str(TMPBASE / "qa-416"))
        r = subprocess.run(["node", str(ROOT / "tests/browser/accept_416_close_all.js")],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("5/5 项通过", r.stdout)


if __name__ == "__main__":
    unittest.main()
