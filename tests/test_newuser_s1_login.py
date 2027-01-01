"""#393 S1：登录不再直接跑 claude 卡在配色页，改用 claude auth login；老版本给出终端操作说明。"""
import contextlib
import io
import os
import unittest
from unittest import mock

import util

ROOT = util.ROOT


class S1ClaudeLoginTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.h = util.load_hub(self.env)

    def fake_claude(self, help_ok=True):
        p = self.tmp / "claude"
        rc = "0" if help_ok else "1"
        p.write_text("#!/bin/sh\nif [ \"$1\" = \"auth\" ] && [ \"$2\" = \"login\" ] && [ \"$3\" = \"--help\" ]; then\n"
                     "  [ \"" + rc + "\" = 0 ] && echo 'Usage: claude auth login [options]'\n"
                     "  exit " + rc + "\nfi\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
        return p

    def test_new_claude_uses_auth_login_not_bare_claude(self):
        fake = self.fake_claude(True)
        calls = []

        def fake_tmux(*args):
            calls.append(args)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        self.h.tmux = fake_tmux
        self.h.ensure_session = lambda: None
        with mock.patch.object(self.h.shutil, "which", lambda c: str(fake) if c == "claude" else None):
            with contextlib.redirect_stdout(io.StringIO()):
                self.h.cmd_login(["claude"])
        joined = " ".join(" ".join(str(x) for x in c) for c in calls)
        self.assertIn("claude auth login", joined)
        self.assertEqual(joined.count("claude auth login"), 1)
        self.assertNotIn("; claude;", joined)
        # 登录结束停在结束提示画面（remain-on-exit），不再 exec 成交互 shell
        self.assertIn("remain-on-exit", joined)
        self.assertNotIn("exec ${SHELL:-/bin/sh}", joined)

    def test_old_claude_gives_terminal_instructions_and_does_not_open_tmux(self):
        fake = self.fake_claude(False)
        called = []
        self.h.tmux = lambda *a: called.append(a) or type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        self.h.ensure_session = lambda: called.append("ensure")
        with mock.patch.object(self.h.shutil, "which", lambda c: str(fake) if c == "claude" else None):
            with self.assertRaises(SystemExit) as cm:
                self.h.cmd_login(["claude"])
        msg = str(cm.exception)
        self.assertIn("终端", msg)
        self.assertIn("claude update", msg)
        self.assertIn("/login", msg)
        self.assertEqual(called, [])

    def test_uncertain_probe_does_not_falsely_report_old_version(self):
        calls = []

        def fake_tmux(*args):
            calls.append(args)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        self.h.tmux = fake_tmux
        self.h.ensure_session = lambda: None
        # 探测命令执行失败（路径不存在）时视为不确定：仍然启动 claude auth login
        with mock.patch.object(self.h.shutil, "which", lambda c: str(self.tmp / "no-such-claude") if c == "claude" else None):
            with contextlib.redirect_stdout(io.StringIO()):
                self.h.cmd_login(["claude"])
        joined = " ".join(" ".join(str(x) for x in c) for c in calls)
        self.assertIn("claude auth login", joined)


if __name__ == "__main__":
    unittest.main()
