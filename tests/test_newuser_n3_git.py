"""#387 N3：macOS 的 /usr/bin/git 占位程序当作没有 git，不调用；diff/备份/worktree 给人话提示。"""
import contextlib
import io
import json
import unittest
from unittest import mock

import util

ROOT = util.ROOT


class N3PlaceholderGitTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.fake_git = self.tmp / "fake-git"
        self.fake_git.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        self.fake_git.chmod(0o755)

    def test_hub_never_invokes_placeholder_git_and_diff_backup_have_human_message(self):
        h = util.load_hub(self.env)
        h.hubplat.is_mac = lambda: True
        h._xcode_clt_ready = lambda: False
        called = []

        def spy(*a, **kw):
            called.append(a[0] if a else kw.get("args"))
            raise AssertionError("placeholder git must not be invoked")

        with mock.patch.object(h.shutil, "which", lambda c: "/usr/bin/git" if c == "git" else None), \
                mock.patch.object(h.subprocess, "run", spy):
            self.assertIsNone(h._git_bin())
            r = h._git_safe(self.tmp, "status")
            self.assertEqual(r.returncode, 127)
            self.assertIn("xcode-select --install", r.stderr)
            self.assertIn("brew install git", r.stderr)
            info, _ = h._live_task_diff({"start_cwd": str(self.tmp), "start_head": "abc"})
            self.assertIn("xcode-select --install", info["error"])
            with self.assertRaises(RuntimeError) as cm:
                h._git_bounded(self.tmp, 1000, "diff")
            self.assertIn("brew install git", str(cm.exception))
            with self.assertRaises(SystemExit) as cm2:
                h.cmd_backup_to([str(self.tmp)])
            self.assertIn("xcode-select --install", str(cm2.exception))

            h.MULTI = True
            h.PROJECT = "hq"
            h.HOME = self.tmp / "home"
            h.HOME.mkdir()
            (h.HOME / "state").mkdir()
            (h.HOME / "state" / "backup.json").write_text(
                json.dumps({"since": 1, "count": 1, "reason": "old", "kind": "no_git"}), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                h._backup_if_due()
            out = buf.getvalue()
            # S3：没有 git 视为备份未开启，不报“备份失败”，并清掉旧的失败标记
            self.assertNotIn("备份失败", out)
            self.assertFalse((h.HOME / "state" / "backup.json").exists())
        self.assertEqual(called, [])

    def test_script_git_wrapper_is_accepted_not_skipped(self):
        # asdf/mise/Nix 等脚本包装的 git 是正常安装，不能当占位程序跳过
        h = util.load_hub(self.env)
        with mock.patch.object(h.hubplat, "is_mac", lambda: True), \
                mock.patch.object(h.shutil, "which", lambda c: str(self.fake_git) if c == "git" else None):
            self.assertEqual(h._git_bin(), str(self.fake_git))
        wt = util.load_module(ROOT / "hubworktree.py", self.env)
        with mock.patch.object(wt.sys, "platform", "darwin"), \
                mock.patch.object(wt.shutil, "which", lambda c: str(self.fake_git) if c == "git" else None):
            self.assertEqual(wt._git_bin(), str(self.fake_git))

    def test_worktree_treats_placeholder_as_missing_and_blocks_with_human_message(self):
        wt = util.load_module(ROOT / "hubworktree.py", self.env)
        seen = []

        class R:
            returncode = 1

        def spy(*a, **kw):
            cmd = a[0] if a else kw.get("args")
            seen.append(cmd)
            if cmd and cmd[0] == "/usr/bin/xcode-select":
                return R()
            raise AssertionError(f"placeholder git must not be invoked: {cmd!r}")

        with mock.patch.object(wt.sys, "platform", "darwin"), \
                mock.patch.object(wt.shutil, "which", lambda c: "/usr/bin/git" if c == "git" else None), \
                mock.patch.object(wt.subprocess, "run", spy):
            with self.assertRaises(wt.WorkspaceError) as cm:
                wt._git_bin()
            self.assertIn("xcode-select --install", str(cm.exception))
            self.assertIn("brew install git", str(cm.exception))
            self.assertTrue(all(c[0] == "/usr/bin/xcode-select" for c in seen), seen)
            ws = wt.create_worktree({"id": 1}, workspace_root=self.tmp / "ws", project_id="hq",
                                    task_id="t1", repo_root=self.tmp)
            self.assertEqual(ws["state"], "blocked")
            self.assertIn("xcode-select --install", ws["last_error"])
            self.assertIn("brew install git", ws["last_error"])
            self.assertTrue(all(c[0] == "/usr/bin/xcode-select" for c in seen), seen)

    def test_ui_mac_git_check_does_not_execute_git(self):
        ui = util.load_module(ROOT / "ui.py", self.env)
        ui.hubplat.is_mac = lambda: True
        calls = []

        def spy(*a, **k):
            calls.append(a[0])
            raise AssertionError("no git call")

        with mock.patch.object(ui.subprocess, "run", spy):
            with mock.patch.object(ui.shutil, "which", lambda c: str(self.fake_git) if c == "git" else None):
                info = ui._version("git")
                self.assertTrue(info["found"])
                self.assertEqual(info["version"], "")
            with mock.patch.object(ui.shutil, "which", lambda c: "/usr/bin/git" if c == "git" else None):
                ui._mac_clt_ready = lambda: False
                info2 = ui._version("git")
                self.assertFalse(info2["found"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
