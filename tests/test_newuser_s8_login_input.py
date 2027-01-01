"""#393 S8 + #395：真实 tmux（隔离 socket）和真实 hub login 启动假 claude，验证登录窗口授权码流程。"""
import os
import shlex
import subprocess
import time
import unittest

import util

ROOT = util.ROOT


class S8LoginInputRealTmuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.addCleanup(self._kill_tmux)
        self.session = str(self.env["HUB_SESSION"])
        self.sock = str(self.env["HUB_TMUX_SOCKET"])
        self.tmpbin = self.tmp / "bin"
        self.tmpbin.mkdir()
        self.got = self.tmp / "fake-claude-got.txt"
        self.node_got = self.tmp / "fake-node-got.txt"
        node = self.tmpbin / "node"
        node.write_text(
            "#!/bin/sh\necho WAITING_NODE\nIFS= read -r line\nprintf '%s' \"$line\" > "
            + shlex.quote(str(self.node_got)) + "\necho GOT_NODE_CODE\nexit 0\n", encoding="utf-8")
        node.chmod(0o755)
        fake = self.tmpbin / "claude"
        fake.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"auth\" ] && [ \"$2\" = \"login\" ] && [ \"$3\" = \"--help\" ]; then\n"
            "  echo 'Usage: claude auth login [options]'; exit 0\n"
            "fi\n"
            "echo WAITING_AUTH_CODE\n"
            "IFS= read -r line\n"
            "printf '%s' \"$line\" > " + shlex.quote(str(self.got)) + "\n"
            "echo GOT_CODE\n"
            "exit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.run_env = dict(os.environ)
        self.run_env.update({k: str(v) for k, v in self.env.items() if v is not None})
        self.run_env.update({
            "HOME": str(self.home),
            "PATH": f"{self.tmpbin}:{os.environ.get('PATH', '')}",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"),
            "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NOTIFY": "0",
            "HUB_WATCHDOG": "0",
            "HUB_QUOTA_RESUME": "0",
        })
        self.ui = util.load_module(ROOT / "ui.py", self.run_env)

    def _kill_tmux(self):
        try:
            subprocess.run(["tmux", "-L", self.sock, "kill-server"],
                           capture_output=True, text=True, timeout=10)
        except Exception:
            pass

    def tmux_cli(self, *args):
        return subprocess.run(["tmux", "-L", self.sock, *args],
                              capture_output=True, text=True, timeout=10)

    def wait_for(self, pred, timeout=12.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if pred():
                    return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def start_hub_login(self):
        r = subprocess.run([str(ROOT / "hub"), "login", "claude"], env=self.run_env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.wait_for(lambda: "_login-claude" in self.tmux_cli(
            "list-windows", "-t", self.session, "-F", "#{window_name}").stdout.splitlines()),
            "hub login 应创建 _login-claude 窗口")
        self.assertTrue(self.wait_for(lambda: "WAITING_AUTH_CODE" in self.tmux_cli(
            "capture-pane", "-p", "-t", f"{self.session}:_login-claude").stdout),
            "假 claude 应进入等待输入状态")

    def test_waiting_login_receives_code_then_finished_window_rejects_second_code(self):
        self.start_hub_login()
        code = "AUTH-CODE-123456"
        orig = self.ui.tmux
        calls = []

        def spy(*a, inp=None):
            calls.append((a, inp))
            return orig(*a, inp=inp)

        self.ui.tmux = spy
        try:
            out = str(self.ui.login_input({"id": "claude", "text": code}))
        finally:
            self.ui.tmux = orig
        self.assertIn("已提交", out)
        self.assertNotIn(code, out)
        # 先取 pane ID，之后 paste/send 都用同一个 pane ID，不按窗口名重查
        kinds = [c[0][0] for c in calls]
        self.assertNotIn("list-windows", kinds)
        disp = next(c[0] for c in calls if c[0][0] == "display-message")
        self.assertIn("#{pane_id}", disp[-1])
        paste = next(c[0] for c in calls if c[0][0] == "paste-buffer")
        send = next(c[0] for c in calls if c[0][0] == "send-keys")
        pane_id = paste[paste.index("-t") + 1]
        self.assertRegex(pane_id, r"^%\d+$")
        self.assertEqual(send[send.index("-t") + 1], pane_id)
        self.assertTrue(self.wait_for(lambda: self.got.is_file() and self.got.read_text(encoding="utf-8") == code),
                        "假 claude 应收到授权码")
        # 结束后：命令退出但窗口因 remain-on-exit 保留画面，不再有交互 shell
        target = f"{self.session}:_login-claude"
        self.assertTrue(self.wait_for(lambda: self.tmux_cli(
            "display-message", "-p", "-t", target, "#{pane_dead}").stdout.strip() == "1"),
            "登录结束后窗口应保留且 pane_dead=1")
        self.assertIn("_login-claude", self.tmux_cli(
            "list-windows", "-t", self.session, "-F", "#{window_name}").stdout.splitlines())
        pane = self.tmux_cli("capture-pane", "-p", "-t", target).stdout
        self.assertIn("登录流程结束", pane)
        out2 = str(self.ui.login_input({"id": "claude", "text": "SECOND-CODE"}))
        self.assertIn("重新点“登录”", out2)
        self.assertNotIn("SECOND-CODE", out2)
        self.assertEqual(self.got.read_text(encoding="utf-8"), code)

    def test_old_interactive_shell_window_is_rejected_without_receiving_code(self):
        # 模拟旧版登录结束后 exec 出来的交互 shell：窗口名相同但没有登录程序
        r = self.tmux_cli("new-session", "-d", "-s", self.session, "-x", "120", "-y", "40",
                          "/bin/sh -i")
        self.assertEqual(r.returncode, 0, r.stderr)
        r2 = self.tmux_cli("new-window", "-d", "-t", self.session, "-n", "_login-claude",
                           "-c", str(self.home), "/bin/sh -i")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        target = f"{self.session}:_login-claude"
        self.wait_for(lambda: "sh-" in self.tmux_cli("capture-pane", "-p", "-t", target).stdout
                      or "#" in self.tmux_cli("capture-pane", "-p", "-t", target).stdout)
        before = self.tmux_cli("capture-pane", "-p", "-t", target).stdout
        secret = "SHELL-SECRET-789"
        out = str(self.ui.login_input({"id": "claude", "text": secret}))
        self.assertIn("重新点“登录”", out)
        self.assertNotIn(secret, out)
        time.sleep(0.2)
        after = self.tmux_cli("capture-pane", "-p", "-t", target).stdout
        self.assertNotIn(secret, after)
        self.assertEqual(before, after, "旧交互 shell 不应收到授权码输入")

    def test_node_process_only_allowed_when_running_claude_cli(self):
        cli = self.tmp / "claude-code" / "cli.js"
        cli.parent.mkdir(parents=True)
        cli.write_text("// claude cli marker\n", encoding="utf-8")
        r = self.tmux_cli("new-session", "-d", "-s", self.session, "-x", "120", "-y", "40", "/bin/sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        r2 = self.tmux_cli("new-window", "-d", "-t", self.session, "-n", "_login-claude",
                           "-c", str(self.home), f"{self.tmpbin / 'node'} {cli}")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        target = f"{self.session}:_login-claude"
        self.assertTrue(self.wait_for(lambda: "WAITING_NODE" in self.tmux_cli(
            "capture-pane", "-p", "-t", target).stdout))
        out = str(self.ui.login_input({"id": "claude", "text": "NODE-CODE-1"}))
        self.assertIn("已提交", out)
        self.assertTrue(self.wait_for(lambda: self.node_got.is_file()
                                      and self.node_got.read_text(encoding="utf-8") == "NODE-CODE-1"))

    def test_plain_node_process_is_rejected(self):
        other = self.tmp / "other.js"
        other.write_text("// not claude\n", encoding="utf-8")
        r = self.tmux_cli("new-session", "-d", "-s", self.session, "-x", "120", "-y", "40", "/bin/sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        r2 = self.tmux_cli("new-window", "-d", "-t", self.session, "-n", "_login-claude",
                           "-c", str(self.home), f"{self.tmpbin / 'node'} {other}")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        target = f"{self.session}:_login-claude"
        self.assertTrue(self.wait_for(lambda: "WAITING_NODE" in self.tmux_cli(
            "capture-pane", "-p", "-t", target).stdout))
        before = self.tmux_cli("capture-pane", "-p", "-t", target).stdout
        secret = "PLAIN-NODE-SECRET"
        out = str(self.ui.login_input({"id": "claude", "text": secret}))
        self.assertIn("重新点“登录”", out)
        self.assertNotIn(secret, out)
        time.sleep(0.2)
        after = self.tmux_cli("capture-pane", "-p", "-t", target).stdout
        self.assertNotIn(secret, after)
        self.assertEqual(before, after)
        self.assertFalse(self.node_got.exists())

    def test_bad_inputs_rejected_before_tmux(self):
        for bad in (
            {"id": "boss", "text": "secret-x"},
            {"id": "_login-claude", "text": "secret-x"},
            {"id": "claude", "text": ""},
            {"id": "claude", "text": "line1\nline2-secret"},
            {"id": "claude", "text": "tab\tsecret"},
            {"id": "claude", "text": "x" * 2049},
        ):
            out = str(self.ui.login_input(bad))
            self.assertIn("出错", out)
            self.assertNotIn("secret-x", out)
            self.assertNotIn("line2-secret", out)
            self.assertNotIn("tab\tsecret", out)


if __name__ == "__main__":
    unittest.main()
