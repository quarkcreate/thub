"""v1.9.4：auto_accept_workdir 的 codex / agy 原生映射，严格限定工作目录内。"""
import json
import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import util


class AutoAcceptNativeTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.old = dict(os.environ)
        os.environ.update({k: str(v) for k, v in env.items()})
        self.h = util.load_hub(env)
        self.wd = Path(tempfile.mkdtemp(prefix="agenthub-v194-wd-"))
        self.other = Path(tempfile.mkdtemp(prefix="agenthub-v194-other-"))
        self.addCleanup(util.safe_rmtree, self.wd)
        self.addCleanup(util.safe_rmtree, self.other)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)

    def with_auto_accept(self, enabled):
        orig = self.h.hubconfig.load
        return mock.patch.object(self.h.hubconfig, "load",
                                 lambda: {**orig(), "auto_accept_workdir": enabled})

    def agy_agent(self, cwd=None, session_id=None):
        return {"kind": "agy", "provider": "agy", "model": "Gemini Helium (Medium)",
                "cwd": str(cwd or self.wd), "session_id": session_id or ""}

    def codex_agent(self, cwd=None, session_id=None):
        return {"kind": "codex", "provider": "codex", "model": "gpt-6.3-astra",
                "cwd": str(cwd or self.wd), "session_id": session_id or ""}

    def test_codex_uses_native_approval_policy_without_bypassing_sandbox(self):
        with self.with_auto_accept(True):
            cmd = self.h.start_cmd("c", self.codex_agent())
            resume = self.h.start_cmd("c", self.codex_agent(session_id="0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee"))
        for c in (cmd, resume):
            self.assertIn("-a never", c)
            self.assertIn("-s workspace-write", c)  # 仍由沙箱限制在工作目录内
            for bad in ("danger-full-access", "--dangerously-bypass-approvals-and-sandbox",
                        "--dangerously-bypass-hook-trust", "--approve-for-me"):
                self.assertNotIn(bad, c)
        with self.with_auto_accept(False):
            off = self.h.start_cmd("c", self.codex_agent())
        self.assertNotIn("-a never", off)
        self.assertIn("-s workspace-write", off)

    def test_agy_auto_accept_settings_limited_to_workdir(self):
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        with self.with_auto_accept(True):
            cmd = self.h.start_cmd("g", self.agy_agent(cwd=self.wd))
            resume = self.h.start_cmd("g", self.agy_agent(cwd=self.wd, session_id="sid-123"))
        abs_wd = str(self.wd.resolve())
        for c in (cmd, resume):
            tokens = shlex.split(c)
            self.assertIn("--mode", tokens)
            self.assertEqual(tokens[tokens.index("--mode") + 1], "accept-edits")
            self.assertEqual(tokens[tokens.index("--add-dir") + 1], abs_wd)
            self.assertIn("--settings", tokens)
            sp = Path(tokens[tokens.index("--settings") + 1])
            self.assertTrue(sp.is_file(), c)
            self.assertEqual(sp.stat().st_mode & 0o777, 0o600)
            d = json.loads(sp.read_text(encoding="utf-8"))
            self.assertIs(d["allowNonWorkspaceAccess"], False)
            self.assertEqual(d["trustedWorkspaces"], [abs_wd])
            allow = d["permissions"]["allow"]
            deny = d["permissions"]["deny"]
            self.assertIn(f"read_file({abs_wd})", allow)
            self.assertIn(f"write_file({abs_wd})", allow)
            self.assertIn("command(hub ls)", allow)
            self.assertIn("command(hub status)", allow)
            self.assertIn("command(hub inbox)", allow)
            self.assertIn("command(hub task ls)", allow)
            self.assertIn("command(hub task show)", allow)
            self.assertNotIn("command(hub task)", allow)
            self.assertIn("command(hub send)", allow)
            self.assertIn("command(hub ask-info)", allow)
            for rule in allow:
                self.assertNotIn("*", rule)
                self.assertNotIn("..", rule)
                if rule.startswith(("read_file(", "write_file(")):
                    inner = rule.split("(", 1)[1][:-1]
                    self.assertEqual(inner, abs_wd)
                    self.assertNotIn(".env", inner)
                    self.assertNotIn(".ui_token", inner)
            for pat in (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "credentials*", ".ui_token", ".ssh/"):
                self.assertTrue(any(pat in rule for rule in deny), (pat, deny))
            self.assertIn("command(hub approve)", deny)
            self.assertIn("command(hub config)", deny)
            for bad in ("command(hub approve)", "command(hub deny)", "command(hub rm)",
                        "command(hub config)", "command(hub provider)", "command(hub project archive)",
                        "command(*)", "write_file(/)", "read_file(/)", "write_file(*)",
                        "read_file(*)", "unsandboxed(*)"):
                self.assertNotIn(bad, allow)

    def test_agy_configured_invalid_dir_disables_in_both_directions(self):
        home = str(Path.home().resolve())
        # 项目 workdir 显式配置为家目录（不安全），即使会话 cwd 有效也必须关闭
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": home}
        with self.with_auto_accept(True):
            cmd = self.h.start_cmd("g", self.agy_agent(cwd=self.wd))
        tokens = shlex.split(cmd)
        for bad in ("--mode", "--add-dir", "--settings"):
            self.assertNotIn(bad, tokens)
        # 会话 cwd 显式配置为家目录，即使项目 workdir 有效也必须关闭
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        with self.with_auto_accept(True):
            cmd2 = self.h.start_cmd("g", self.agy_agent(cwd=home))
        tokens2 = shlex.split(cmd2)
        for bad in ("--mode", "--add-dir", "--settings"):
            self.assertNotIn(bad, tokens2)

    def test_agy_settings_operations_use_state_dir_fd(self):
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        calls = []
        orig_open, orig_replace, orig_unlink = os.open, os.replace, os.unlink

        def fake_open(path, flags, mode=0o777, *, dir_fd=None):
            if dir_fd is not None and (flags & os.O_CREAT) and (flags & os.O_EXCL):
                calls.append(("open", dir_fd, mode, flags))
            return orig_open(path, flags, mode, dir_fd=dir_fd)

        def fake_replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
            calls.append(("replace", src_dir_fd, dst_dir_fd))
            return orig_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        def fake_unlink(path, *, dir_fd=None):
            calls.append(("unlink", dir_fd))
            return orig_unlink(path, dir_fd=dir_fd)

        with mock.patch.object(os, "open", side_effect=fake_open), \
                mock.patch.object(os, "replace", side_effect=fake_replace), \
                mock.patch.object(os, "unlink", side_effect=fake_unlink):
            with self.with_auto_accept(True):
                self.h.start_cmd("g", self.agy_agent(cwd=self.wd))
        self.assertEqual([c[0] for c in calls], ["open", "replace"])
        self.assertEqual(calls[0][2], 0o600)
        self.assertTrue(calls[0][3] & getattr(os, "O_NOFOLLOW", 0))
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(calls[1][1], calls[1][2])  # src_dir_fd == dst_dir_fd
        # replace 失败时清理也要带同一个 dir_fd，且不留下临时文件
        calls.clear()

        def fake_replace_fail(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
            calls.append(("replace", src_dir_fd, dst_dir_fd))
            raise OSError("disk full")

        with mock.patch.object(os, "open", side_effect=fake_open), \
                mock.patch.object(os, "replace", side_effect=fake_replace_fail), \
                mock.patch.object(os, "unlink", side_effect=fake_unlink):
            with self.with_auto_accept(True):
                bad = self.h.start_cmd("g2", self.agy_agent(cwd=self.wd))
        self.assertNotIn("--settings", shlex.split(bad))
        self.assertEqual([c[0] for c in calls], ["open", "replace", "unlink"])
        self.assertEqual(calls[0][1], calls[2][1])
        leftovers = list((self.tmp / "state").glob(".agy-settings-*.tmp"))
        self.assertEqual(leftovers, [])

    def test_codex_reads_auto_accept_once_and_pairs_flags(self):
        calls = []

        def flip():
            calls.append(True)
            return len(calls) == 1

        orig_roots = self.h._codex_writable_roots
        self.h._codex_writable_roots = lambda: []
        try:
            with mock.patch.object(self.h, "_auto_accept_workdir_enabled", side_effect=flip):
                cmd = self.h.start_cmd("c", self.codex_agent())
        finally:
            self.h._codex_writable_roots = orig_roots
        self.assertEqual(len(calls), 1)
        self.assertIn("-a never", cmd)
        self.assertIn("-s workspace-write", cmd)

    def test_agy_different_cwd_does_not_blindly_add_dir(self):
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        with self.with_auto_accept(True):
            cmd = self.h.start_cmd("g", self.agy_agent(cwd=self.other))
        tokens = shlex.split(cmd)
        self.assertNotIn("--add-dir", tokens)
        self.assertNotIn("--mode", tokens)

    def test_codex_empty_roots_still_keeps_workspace_write_when_enabled(self):
        orig = self.h._codex_writable_roots
        self.h._codex_writable_roots = lambda: []
        try:
            with self.with_auto_accept(True):
                on = self.h.start_cmd("c", self.codex_agent())
            with self.with_auto_accept(False):
                off = self.h.start_cmd("c", self.codex_agent())
        finally:
            self.h._codex_writable_roots = orig
        self.assertIn("-s workspace-write", on)
        self.assertIn("-a never", on)
        self.assertNotIn("writable_roots", on)
        self.assertNotIn("-s workspace-write", off)

    def test_auto_accept_requires_strict_true(self):
        for val in ("false", "true", 1, 0, None):
            with self.with_auto_accept(val):
                self.assertFalse(self.h._auto_accept_workdir_enabled(), val)
                self.assertNotIn("-a never", self.h.start_cmd("c", self.codex_agent()))
                self.assertNotIn("--mode", shlex.split(self.h.start_cmd("g", self.agy_agent())))
        with self.with_auto_accept(True):
            self.assertTrue(self.h._auto_accept_workdir_enabled())

    def test_agy_settings_chinese_names_hashed_and_state_symlink_refused(self):
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        with self.with_auto_accept(True):
            c1 = self.h.start_cmd("甲", self.agy_agent(cwd=self.wd))
            c2 = self.h.start_cmd("乙", self.agy_agent(cwd=self.wd))
        p1 = Path(shlex.split(c1)[shlex.split(c1).index("--settings") + 1])
        p2 = Path(shlex.split(c2)[shlex.split(c2).index("--settings") + 1])
        self.assertNotEqual(p1, p2)
        self.assertTrue(p1.is_file() and p2.is_file())
        self.assertEqual(p1.parent, self.tmp / "state")
        self.assertNotIn("甲", p1.name)
        self.assertNotIn("乙", p2.name)
    def test_agy_settings_state_symlink_refused(self):
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        os.symlink(str(self.other), str(self.tmp / "state"))
        with self.with_auto_accept(True):
            bad = self.h.start_cmd("g", self.agy_agent(cwd=self.wd))
        tokens = shlex.split(bad)
        self.assertNotIn("--settings", tokens)
        self.assertNotIn("--mode", tokens)
        self.assertEqual(list(self.other.iterdir()), [])

    def test_agy_auto_accept_disabled_and_agent_cwd_fallback(self):
        self.h.MULTI = True
        self.h.PROJECT = "p1"
        self.h.projects.get = lambda n: {"workdir": str(self.wd)}
        with self.with_auto_accept(False):
            off = self.h.start_cmd("g", self.agy_agent())
        off_tokens = shlex.split(off)
        for bad in ("--mode", "accept-edits", "--settings", "--add-dir"):
            self.assertNotIn(bad, off_tokens)
        # 没有项目 workdir 时回退到会话 cwd，仍只放行该目录
        self.h.MULTI = False
        self.h.PROJECT = None
        with self.with_auto_accept(True):
            cmd = self.h.start_cmd("g", self.agy_agent(cwd=self.other))
        tokens = shlex.split(cmd)
        self.assertEqual(tokens[tokens.index("--add-dir") + 1], str(self.other.resolve()))
        sp = Path(tokens[tokens.index("--settings") + 1])
        d = json.loads(sp.read_text(encoding="utf-8"))
        self.assertEqual(d["trustedWorkspaces"], [str(self.other.resolve())])
        self.assertIn(f"write_file({self.other.resolve()})", d["permissions"]["allow"])


if __name__ == "__main__":
    unittest.main()
