"""1.4.9（方案 B）：防止重复打开 iTerm2 tmux -CC 窗口，提示单窗口标签模式。"""
import contextlib
import io
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import util


class AttachDedupTest(unittest.TestCase):
    def setUp(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(self.env)
        self.h.tmux = lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr="")
        self.h.hubplat.is_mac = lambda: True

    def test_skips_duplicate_attach_when_already_attached(self):
        calls = []
        self.h._iterm_attached = lambda s: True
        with mock.patch.object(self.h.subprocess, "run", lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0, stdout="", stderr="")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.h.cmd_attach(["--tabs"])
        self.assertIn("已经连着", buf.getvalue())
        self.assertEqual(calls, [])

    def test_force_opens_even_when_attached(self):
        calls = []
        self.h._iterm_attached = lambda s: True
        self.env["TERM_PROGRAM"] = "Apple_Terminal"
        os.environ["TERM_PROGRAM"] = "Apple_Terminal"
        os.environ.pop("TMUX", None)
        with mock.patch.object(self.h.subprocess, "run", lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0, stdout="", stderr="")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.h.cmd_attach(["--tabs", "--force"])
        self.assertEqual(len(calls), 1)
        self.assertIn("Tabs in existing window", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
