"""#417 会话翻看历史时投递/补按回车：真 tmux 隔离 socket 测试。"""
import contextlib
import io
import json
import os
import pty
import shlex
import subprocess
import time
import unittest
from types import SimpleNamespace

import util

ROOT = util.ROOT


class CopyModeBase(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.saved = dict(os.environ)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(self.env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["a", "claude", "--model", "x", "--cwd", str(self.tmp)])
        self.sock = str(self.env["HUB_TMUX_SOCKET"])
        self.sess = str(self.env["HUB_SESSION"])
        self.out = self.tmp / "got.txt"
        self.script = self.tmp / "fake_cli.sh"
        hist = "\n".join(f'printf "HIST-%02d\\n" {i}' for i in range(1, 61))
        self.script.write_text(
            "#!/bin/sh\n"
            + hist + "\n"
            + "while true; do\n"
            + "  printf '\\342\\224\\200\\342\\224\\200\\342\\224\\200\\342\\224\\200\\n'\n"
            + "  printf '\\342\\235\\257 \\n'\n"
            + "  printf '\\342\\224\\200\\342\\224\\200\\342\\224\\200\\342\\224\\200\\n'\n"
            + "  printf '\\033[2A\\r\\342\\235\\257 '\n"
            + "  IFS= read -r line || exit 0\n"
            + f"  printf '%s\\n' \"$line\" >> {shlex.quote(str(self.out))}\n"
            + "  printf 'GOT:[%s]\\n' \"$line\"\n"
            + "done\n", encoding="utf-8")
        self.script.chmod(0o755)
        self.tmux_cli("new-session", "-d", "-s", self.sess, "-x", "80", "-y", "14",
                      "-n", "a", "sh " + shlex.quote(str(self.script)))
        self.h.pane_pids = lambda: {"a": 1}
        self.h.cli_running = lambda n, p=None: True
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "")
        self._orig_time = self.h.time
        base_time = self._orig_time

        class Clock:
            def __init__(self):
                self.delta = 0.0

            def time(self):
                return base_time.time() + self.delta

            def sleep(self, s):
                pass

            def __getattr__(self, k):
                return getattr(base_time, k)

        self.clock = Clock()
        self.h.time = self.clock
        self.calls = []
        self.orig_tmux = self.h.tmux
        self.tmux_hook = None

        def spy(*a, **k):
            self.calls.append(a)
            r = self.orig_tmux(*a, **k)
            if self.tmux_hook:
                hook, self.tmux_hook = self.tmux_hook, None
                hook(a, r)
            return r

        self.h.tmux = spy
        self.assertTrue(self.wait_for(lambda: "HIST-60" in self.capture()), "fake cli screen")

    def tearDown(self):
        self.h.time = self._orig_time
        try:
            self.tmux_cli("kill-server")
        except Exception:
            pass
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def tmux_cli(self, *args):
        return subprocess.run(["tmux", "-L", self.sock, "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=10)

    def capture(self):
        r = self.tmux_cli("capture-pane", "-p", "-J", "-t", f"{self.sess}:a", "-S", "-80")
        return r.stdout if r.returncode == 0 else ""

    def wait_for(self, pred, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if pred():
                    return True
            except Exception:
                pass
            time.sleep(0.05)
        return False

    def enter_copy_mode(self, keys="emacs", scroll=5):
        self.tmux_cli("set-option", "-g", "mode-keys", keys)
        self.tmux_cli("set-option", "-w", "-t", f"{self.sess}:a", "mode-keys", keys)
        self.tmux_cli("copy-mode", "-t", f"{self.sess}:a")
        if scroll:
            self.tmux_cli("send-keys", "-t", f"{self.sess}:a", "-X", "-N", str(scroll), "scroll-up")

    def exit_copy_mode(self):
        self.tmux_cli("send-keys", "-t", f"{self.sess}:a", "-X", "cancel")

    def pane_mode(self):
        r = self.tmux_cli("display-message", "-p", "-t", f"{self.sess}:a",
                          "#{pane_in_mode}\t#{scroll_position}")
        return r.stdout.strip()

    def got_lines(self):
        return self.out.read_text(encoding="utf-8").splitlines() if self.out.exists() else []


class CopyModeDeliveryTest(CopyModeBase):
    def test_delivery_blocked_in_copy_mode_then_delivered_once_after_exit(self):
        self.enter_copy_mode("emacs")
        self.assertIn("1\t", self.pane_mode())
        e = self.h.inbox_append("a", "tester", "copy-mode-msg")
        self.calls.clear()
        res = self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(ent["status"], "queued")
        self.assertEqual(ent.get("tries", 0), 0)
        self.assertNotIn("sent_ts", ent)
        self.assertIn("翻看历史", ent.get("last_error", ""))
        self.assertFalse(any(c[0] in ("paste-buffer", "send-keys") for c in self.calls), self.calls)
        self.assertEqual(self.got_lines(), [])
        self.assertTrue(any(r[1] == "copy_mode" for r in res), res)
        self.exit_copy_mode()
        self.assertTrue(self.wait_for(lambda: self.pane_mode().startswith("0")))
        for _ in range(4):
            self.h.deliver_pass(confirm_sec=0)
            if self.got_lines():
                break
            time.sleep(0.05)
        ent = self.h.inbox_read("a")[0]
        lines = self.got_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("copy-mode-msg", lines[0])
        self.assertIn(ent["status"], ("queued", "delivered"))
        # 再投一轮确认送达且不重复发送
        self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(len(self.got_lines()), 1)

    def test_vi_mode_keys_also_blocked_and_deliver_once(self):
        self.enter_copy_mode("vi")
        self.assertIn("1\t", self.pane_mode())
        self.h.inbox_append("a", "tester", "vi-mode-msg")
        self.calls.clear()
        res = self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(self.h.inbox_read("a")[0]["status"], "queued")
        self.assertIn("翻看历史", self.h.inbox_read("a")[0].get("last_error", ""))
        self.assertFalse(any(c[0] in ("paste-buffer", "send-keys") for c in self.calls), self.calls)
        self.exit_copy_mode()
        self.assertTrue(self.wait_for(lambda: self.pane_mode().startswith("0")))
        for _ in range(4):
            self.h.deliver_pass(confirm_sec=0)
            if self.got_lines():
                break
            time.sleep(0.05)
        lines = self.got_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("vi-mode-msg", lines[0])

    def test_auto_exit_after_idle_scroll_change_resets_and_program_gets_no_cancel_key(self):
        self.enter_copy_mode("emacs")
        self.h.inbox_append("a", "tester", "auto-exit-msg")
        self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(self.h.inbox_read("a")[0]["status"], "queued")
        self.clock.delta += 599
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        self.assertFalse(any(c[0] == "send-keys" and "-X" in c for c in self.calls), self.calls)
        # 翻看位置变了：重新计时
        self.tmux_cli("send-keys", "-t", f"{self.sess}:a", "-X", "-N", "1", "scroll-up")
        self.clock.delta += 2
        self.h.deliver_pass(confirm_sec=0)
        self.clock.delta += 599
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        self.assertFalse(any(c[0] == "send-keys" and "-X" in c for c in self.calls), self.calls)
        self.clock.delta += 2
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        cancels = [c for c in self.calls if c[0] == "send-keys" and "-X" in c and "cancel" in c]
        self.assertEqual(len(cancels), 1, self.calls)
        self.assertEqual(cancels[0][cancels[0].index("-t") + 1], "%0")
        for _ in range(4):
            self.h.deliver_pass(confirm_sec=0)
            if self.got_lines():
                break
            time.sleep(0.05)
        lines = self.got_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("auto-exit-msg", lines[0])
        self.assertNotIn("cancel", lines[0])

    def test_auto_exit_cancel_does_not_send_program_key(self):
        self.enter_copy_mode("emacs")
        self.h.inbox_append("a", "tester", "busy-auto-exit")
        self.h.detect_status = lambda n, a, p=None: ("busy", "", "")
        self.h.deliver_pass(confirm_sec=0)
        self.clock.delta += 610
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        cancels = [c for c in self.calls if c[0] == "send-keys" and "-X" in c and "cancel" in c]
        self.assertEqual(len(cancels), 1, self.calls)
        self.assertEqual(self.got_lines(), [], "auto exit 的 cancel 不能作为按键传给程序")
        self.exit_copy_mode()

    def test_recent_client_activity_resets_auto_exit_timer(self):
        self.enter_copy_mode("emacs")
        self.h.inbox_append("a", "tester", "activity-msg")
        self.h.deliver_pass(confirm_sec=0)
        orig = self.h.tmux
        seen_clients = [0]

        def with_client(*a, **k):
            if a and a[0] == "list-clients":
                seen_clients[0] += 1
                if seen_clients[0] == 1:
                    return type("R", (), {"returncode": 0,
                                          "stdout": str(int(self.clock.time())) + "\n",
                                          "stderr": ""})()
                return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            return orig(*a, **k)

        self.h.tmux = with_client
        self.clock.delta += 610
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        self.assertFalse(any(c[0] == "send-keys" and "-X" in c for c in self.calls), self.calls)
        self.clock.delta += 590
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        self.assertFalse(any(c[0] == "send-keys" and "-X" in c for c in self.calls), self.calls)
        self.clock.delta += 12
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        cancels = [c for c in self.calls if c[0] == "send-keys" and "-X" in c and "cancel" in c]
        self.assertEqual(len(cancels), 1, self.calls)
        self.assertEqual(len(cancels), 1, self.calls)
        self.exit_copy_mode()

    def test_auto_exit_when_already_out_of_copy_mode_treats_cancel_error_as_normal(self):
        self.enter_copy_mode("emacs")
        self.h.inbox_append("a", "tester", "already-exited-msg")
        self.h.deliver_pass(confirm_sec=0)
        orig = self.h.tmux

        def fake(*a, **k):
            r = orig(*a, **k)
            if a and a[0] == "list-clients":
                self.exit_copy_mode()
            return r

        self.h.tmux = fake
        self.clock.delta += 610
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        for _ in range(4):
            self.h.deliver_pass(confirm_sec=0)
            if self.got_lines():
                break
            time.sleep(0.05)
        lines = self.got_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("already-exited-msg", lines[0])
        # cancel 失败（已经不在翻看）当正常，不补发 Escape/q 之类的按键
        self.assertFalse(any(c[0] == "send-keys" and c[-1] in ("Escape", "q") for c in self.calls),
                         self.calls)

    def test_paste_then_copy_mode_before_enter_records_pasted_wait_no_repaste(self):
        orig = self.h.tmux
        entered = [False]

        def fake(*a, **k):
            r = orig(*a, **k)
            if a and a[0] == "paste-buffer" and not entered[0]:
                entered[0] = True
                self.enter_copy_mode("emacs")
            return r

        self.h.tmux = fake
        self.h.inbox_append("a", "tester", "pasted-wait-msg")
        self.calls.clear()
        self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(self.pane_mode().split("\t")[0], "1")
        self.assertEqual(ent["status"], "queued")
        self.assertTrue(ent.get("input_pending"))
        self.assertTrue(ent.get("pasted_wait_enter"))
        self.assertIn("已粘贴", ent.get("last_error", ""))
        self.assertEqual(self.got_lines(), [])
        self.assertEqual(sum(1 for c in self.calls if c[0] == "paste-buffer"), 1)
        self.exit_copy_mode()
        self.assertTrue(self.wait_for(lambda: self.pane_mode().startswith("0")))
        self.h.tmux = orig
        for _ in range(5):
            self.h.deliver_pass(confirm_sec=0)
            if self.got_lines():
                break
            time.sleep(0.05)
        lines = self.got_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("pasted-wait-msg", lines[0])


THEME = """Welcome to Claude Code v2.1.358
 Let's get started.

 Choose the text style that looks best with your terminal
 To change this later, run /theme

 ❯ ✔ Auto (match terminal)
     Dark mode
     Light mode

 ↑/↓ to navigate · enter to continue · ctrl+t to disable highlighting
"""

SECURITY = """Welcome to Claude Code v2.1.358

 Security notes:

 1. Claude can make mistakes.
    You're responsible for Claude's actions and should always
    review them, especially when running code.

 2. Due to prompt injection risks, only use it with code you trust
    Learn more: https://code.claude.com/docs/en/security

 Press Enter to continue
"""

LOGIN_METHOD = """Select login method:

❯ 1. Claude account with subscription
  2. Anthropic Console account
  3. Third-party platform
"""

TRUST = """ Trust this folder?

 /Users/demo/work

 Files here can run code without asking. Learn more

 ❯ No, exit
   Yes, I trust this folder

 enter to confirm · esc to cancel
"""

MENU = "  Pick one\n\n  ❯ Save it\n    Discard\n\n  Press enter to confirm\n"


class FakeTmux:
    def __init__(self, state):
        self.state = state

    def __call__(self, *a, **k):
        self.state.setdefault("calls", []).append(a)
        if a and a[0] == "display-message":
            if self.state.get("pane_in_mode"):
                return SimpleNamespace(returncode=0, stdout="%0\t1\t5\t0\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if a and a[0] == "list-clients":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if a and a[0] == "load-buffer":
            self.state["loaded"] = k.get("inp", "")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if a and a[0] == "paste-buffer":
            self.state["paste"] = self.state.get("paste", 0) + 1
            if "on_paste" in self.state:
                self.state["on_paste"](self.state.get("loaded", ""))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if a and a[0] == "send-keys":
            if "-X" in a:
                self.state.setdefault("cancel", []).append(a[-1])
                return SimpleNamespace(returncode=0 if self.state.get("cancel_ok", True) else 1,
                                       stdout="", stderr="" if self.state.get("cancel_ok", True) else "not in a mode")
            key = a[-1]
            self.state.setdefault("keys", []).append(key)
            if key == "Enter":
                self.state["enter"] = self.state.get("enter", 0) + 1
                if "on_enter" in self.state:
                    self.state["on_enter"](self.state["enter"], self.state.get("loaded", ""))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


class FakeBase(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.saved = dict(os.environ)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(self.env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["a", "claude", "--model", "x", "--cwd", str(self.tmp)])
        self.sess = str(self.env["HUB_SESSION"])
        self.h.pane_pids = lambda: {"a": 1}
        self.h.cli_running = lambda n, p=None: True
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "")
        base_time = time
        self.clock = SimpleNamespace(delta=0.0, base=base_time,
                                     time=lambda: base_time.time() + self.clock.delta,
                                     sleep=lambda s: None)
        self.clock.__getattr__ = lambda k: getattr(base_time, k)
        self.clock.__class__ if False else None
        class Clock:
            def __init__(self, outer):
                self.outer = outer
            def time(self):
                return base_time.time() + self.outer.delta
            def sleep(self, s):
                pass
            def __getattr__(self, k):
                return getattr(base_time, k)
        self.clock = Clock(self.clock)
        self.h.time = self.clock
        self.state = {"screen": self.prompt_with("")}
        self.h._capture = lambda n, history=0: self.state["screen"]
        self.h.tmux = FakeTmux(self.state)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def advance(self, sec):
        self.clock.outer.delta += sec

    def prompt_with(self, text):
        return f"────\n❯ {text}\n────"

    def output_clear(self, text=""):
        return f"{text}\n────\n❯ \n────"


class RetryStateTest(FakeBase):
    def test_retry_interval_max_three_failed_leftover_blocks_next_then_clear_continues(self):
        self.h.inbox_append("a", "tester", "first-msg")
        self.h.inbox_append("a", "tester", "second-msg")
        st = self.state

        def on_paste(t):
            st["loaded"] = t
            st["screen"] = self.prompt_with(t)

        def on_enter(n, loaded):
            if "second-msg" in loaded and st.get("second_ok"):
                st["screen"] = self.output_clear("GOT:" + loaded)
            elif loaded:
                st["screen"] = self.prompt_with(loaded)

        st.update(on_paste=on_paste, on_enter=on_enter, paste=0, enter=0)
        self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(st["paste"], 1)
        self.assertEqual(st["enter"], 1)
        self.assertEqual(ent["status"], "queued")
        self.assertTrue(ent.get("pasted_wait_enter"))
        self.assertEqual(int(ent.get("enter_retries") or 0), 0)
        self.advance(4.0)
        self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(st["enter"], 1, "不足 5 秒不能补按")
        self.advance(2.0)
        self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(st["enter"], 2)
        self.assertEqual(ent.get("enter_retries"), 1)
        self.assertEqual(st["paste"], 1)
        self.advance(5.0)
        self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(st["enter"], 3)
        self.assertEqual(ent["status"], "failed")
        self.assertTrue(ent.get("input_left"))
        self.assertIn("留在输入框", ent.get("last_error", ""))
        self.assertEqual(st["paste"], 1, "满 3 次后放行前不得把下一条贴进同一输入框")
        second = self.h.inbox_read("a")[1]
        self.assertEqual(second["status"], "queued")
        self.assertEqual(second.get("tries", 0), 0)
        # 下一轮：失败消息还在输入框里，挡住后面的消息并给出面板提示
        self.h.deliver_pass(confirm_sec=0)
        second = self.h.inbox_read("a")[1]
        hint = "有一条消息留在输入框里没发出，请看一下是发送还是删掉"
        self.assertEqual(second.get("last_error"), hint)
        self.assertEqual(st["paste"], 1)
        self.assertEqual(st["enter"], 3)
        ui = util.load_module(ROOT / "ui.py", self.env)
        ui.MULTI = False
        ui.PROJECT = None
        ui.HOME = self.tmp
        ui.SESSION = self.sess
        self.assertEqual(ui.undelivered("a", "idle"), {"count": 1, "why": "leftover"})
        self.assertEqual(ui._plain_queue_reason({"last_error": hint}), hint)
        # 用户清空输入框：自动清标记，继续投后面的消息
        st["screen"] = self.prompt_with("")
        st["second_ok"] = True
        self.h.deliver_pass(confirm_sec=0)
        for _ in range(3):
            self.h.deliver_pass(confirm_sec=0)
        second = self.h.inbox_read("a")[1]
        self.assertEqual(st["paste"], 2)
        self.assertEqual(second["status"], "delivered")
        self.assertNotIn("input_left", self.h.inbox_read("a")[0])

    def test_retry_fresh_screen_each_time_blocks_dialog_menu_login_onboard_and_mixed_text(self):
        cases = {
            "dialog": TRUST,
            "menu": MENU,
            "login": LOGIN_METHOD,
            "onboard": THEME,
        }
        for name, obstacle in cases.items():
            with self.subTest(name=name):
                # 每次全新条目：已发出、回车被吞，输入框里仍是本条消息
                self.h.inbox_write("a", [])
                e = self.h.inbox_append("a", "tester", "retry-msg-" + name)
                es = self.h.inbox_read("a")
                es[0].update(sent_ts=self.clock.time() - 10, tries=1, input_pending=True,
                             enter_stuck=True, pasted_wait_enter=True, last_error="已粘贴、等回车")
                self.h.inbox_write("a", es)
                self.state.update(screen=self.prompt_with(self.h._paste_text(e)),
                                  paste=0, enter=0, keys=[])
                calls = [0]

                def cap(n, history=0, obs=obstacle):
                    calls[0] += 1
                    if calls[0] <= 2:
                        return self.prompt_with(self.h._paste_text(e))
                    return obs

                self.h._capture = cap
                self.h.deliver_pass(confirm_sec=0)
                ent = self.h.inbox_read("a")[0]
                self.assertEqual(self.state["enter"], 0, name)
                self.assertEqual(ent["status"], "queued")
                self.assertEqual(int(ent.get("enter_retries") or 0), 0)
                self.assertEqual(self.state["paste"], 0)
        # 输入框里多了用户的字：不按也不计次数，提示输入框里有别的内容
        self.h.inbox_write("a", [])
        e = self.h.inbox_append("a", "tester", "mixed-msg")
        es = self.h.inbox_read("a")
        es[0].update(sent_ts=self.clock.time() - 10, tries=1, input_pending=True,
                     enter_stuck=True, pasted_wait_enter=True)
        self.h.inbox_write("a", es)
        msg = self.h._paste_text(e)
        self.h._capture = lambda n, history=0: self.prompt_with("用户的字 " + msg)
        self.state.update(paste=0, enter=0, keys=[])
        self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(self.state["enter"], 0)
        self.assertEqual(int(ent.get("enter_retries") or 0), 0)
        self.assertEqual(ent.get("last_error"), "输入框里有别的内容")

    def test_restart_does_not_repaste_pasted_wait_entry(self):
        e = self.h.inbox_append("a", "tester", "restart-msg")
        msg = self.h._paste_text(e)
        es = self.h.inbox_read("a")
        es[0].update(status="queued", input_pending=True, enter_stuck=True,
                     pasted_wait_enter=True, placeholder_ok=True, last_error="已粘贴、等回车")
        self.h.inbox_write("a", es)
        self.state.update(screen=self.prompt_with(msg), paste=0, enter=0, keys=[])
        self.state["on_enter"] = lambda n, loaded, _m=msg: self.state.__setitem__("screen", self.output_clear("GOT:" + _m))
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "")
        self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(self.state["paste"], 0, "重启后已粘贴的消息绝不能重贴")
        self.assertEqual(self.state["enter"], 1)
        self.assertIn(ent["status"], ("queued", "delivered"))
        self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(self.h.inbox_read("a")[0]["status"], "delivered")

    def test_onboard_screen_with_fresh_idle_hook_blocks_paste_and_enter_then_delivers_once(self):
        (self.h.HOME / "state").mkdir(parents=True, exist_ok=True)
        (self.h.HOME / "state" / "a.json").write_text(json.dumps(
            {"state": "idle", "since": time.time(), "detail": ""}), encoding="utf-8")
        for name, screen in (("theme", THEME), ("security", SECURITY), ("login", LOGIN_METHOD)):
            with self.subTest(name=name):
                self.h.inbox_write("a", [])
                self.state.update(screen=screen, paste=0, enter=0, keys=[])
                self.h.inbox_append("a", "tester", "onboard-" + name)
                self.h.deliver_pass(confirm_sec=0)
                ent = self.h.inbox_read("a")[0]
                self.assertEqual(self.state.get("paste", 0), 0, name)
                self.assertEqual(self.state.get("enter", 0), 0, name)
                self.assertEqual(ent.get("tries", 0), 0)
                self.assertEqual(ent["status"], "queued")
                # 离开首屏后自动送达一次
                self.state["screen"] = self.prompt_with("")
                self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self.prompt_with(t))
                self.state["on_enter"] = lambda n, loaded: self.state.__setitem__("screen", self.output_clear("GOT:" + loaded))
                self.h.deliver_pass(confirm_sec=0)
                ent = self.h.inbox_read("a")[0]
                self.assertEqual(self.state["paste"], 1, name)
                self.assertEqual(self.state["enter"], 1, name)
                self.h.deliver_pass(confirm_sec=0)
                self.assertEqual(self.h.inbox_read("a")[0]["status"], "delivered", name)


class CopyModePanelTest(FakeBase):
    def test_panel_and_hub_actions_refuse_copy_mode_without_pressing_keys(self):
        self.state.update(pane_in_mode=True, screen=TRUST)
        self.h._capture = lambda n, history=0: TRUST
        self.state["keys"] = []
        self.h.tmux = FakeTmux(self.state)
        for argv in (["a", "--force"],):
            with self.assertRaises(SystemExit) as cm:
                self.h.CMDS["approve"](argv)
            self.assertIn("会话正在翻看历史，请先回到底部", str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            self.h.CMDS["deny"](["a", "no"])
        self.assertIn("会话正在翻看历史，请先回到底部", str(cm.exception))
        self.assertEqual(self.state["keys"], [])
        ui = util.load_module(ROOT / "ui.py", self.env)
        ui.MULTI = False
        ui.PROJECT = None
        ui.HOME = self.tmp
        ui.SESSION = self.sess
        ui.agent_exited = lambda n: False
        keys = []
        calls = []

        def fake_tmux(*a, **k):
            calls.append(a)
            if a and a[0] == "display-message":
                fmt = a[-1]
                if "#{pane_in_mode}" in fmt:
                    return SimpleNamespace(returncode=0, stdout="%0\t1\t5\t0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="%0\t0\t123\n", stderr="")
            if a and a[0] == "capture-pane":
                return SimpleNamespace(returncode=0, stdout=self.state["screen"], stderr="")
            if a and a[0] == "send-keys":
                keys.append(a[-1])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        ui.tmux = fake_tmux
        ui.screen = lambda n, h=0, fresh=False: self.state["screen"]
        msg = ui._panel_approve("a", seen=TRUST)
        self.assertIn("会话正在翻看历史，请先回到底部", str(msg))
        self.assertNotEqual(getattr(msg, "code", ""), "approved")
        self.assertEqual(keys, [])
        self.state["screen"] = THEME
        ui.pending_items = lambda: []
        for action_d in ({"act": "key", "name": "a", "key": "enter"},
                         {"act": "deny", "name": "a", "ask_sig": "x"},
                         {"act": "send", "name": "a", "text": "hello"}):
            out = ui.action(action_d)
            self.assertIn("会话正在翻看历史，请先回到底部", str(out))
        self.state["screen"] = THEME
        out = ui.action({"act": "onboard_continue", "name": "a", "kind": "theme"})
        self.assertIn("会话正在翻看历史，请先回到底部", str(out))
        self.assertEqual(keys, [])


class DualClientActivityTest(CopyModeBase):
    def setUp(self):
        super().setUp()
        self.clients = []
        self.group = f"hub-panel-{os.getpid()}-{int(time.time() * 1000)}"
        r = self.tmux_cli("new-session", "-d", "-s", self.group, "-t", self.sess)
        self.assertEqual(r.returncode, 0, r.stderr)

    def tearDown(self):
        for p, fd in self.clients:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        self.clients = []
        super().tearDown()

    def attach(self, target):
        master, slave = pty.openpty()
        env = dict(os.environ)
        env.pop("TMUX", None)
        env["TERM"] = "xterm-256color"
        p = subprocess.Popen(
            ["tmux", "-L", self.sock, "-f", "/dev/null", "attach-session", "-t", target],
            stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env=env)
        os.close(slave)
        self.clients.append((p, master))
        return p, master

    def list_clients(self):
        r = self.tmux_cli("list-clients", "-F",
                          "#{client_name}\t#{session_name}\t#{session_group}\t#{client_activity}")
        out = []
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 4 and parts[3].strip().isdigit():
                out.append((parts[0], parts[1], parts[2], int(parts[3])))
        return out

    def test_dual_client_activity_takes_max_in_same_session_group(self):
        _p_main, main_fd = self.attach(self.sess)
        _p_panel, _panel_fd = self.attach(self.group)
        self.assertTrue(self.wait_for(lambda: len(self.list_clients()) == 2))
        before = self.list_clients()
        by_session = {s: act for _name, s, _g, act in before}
        self.assertIn(self.sess, by_session)
        self.assertIn(self.group, by_session)
        # 等过秒边界后只在主会话客户端敲一下，确保它比面板客户端更新
        time.sleep(1.5)
        os.write(main_fd, b"x")
        self.assertTrue(self.wait_for(lambda: {
            s: act for _n, s, _g, act in self.list_clients()}.get(self.sess, 0) > by_session[self.sess]))
        after = {s: act for _n, s, _g, act in self.list_clients()}
        self.assertGreater(after[self.sess], after[self.group])
        pane_id = self.tmux_cli("display-message", "-p", "-t", f"{self.sess}:a",
                                "#{pane_id}").stdout.strip()
        act = self.h._client_last_activity(pane_id, "a")
        self.assertEqual(act, max(after[self.sess], after[self.group]))
        self.assertEqual(act, after[self.sess])
        # 其他会话/会话组的客户端再新也不能算进来
        other = f"other-{os.getpid()}-{int(time.time() * 1000)}"
        r = self.tmux_cli("new-session", "-d", "-s", other, "-x", "80", "-y", "14")
        self.assertEqual(r.returncode, 0, r.stderr)
        _p_other, other_fd = self.attach(other)
        self.assertTrue(self.wait_for(lambda: len(self.list_clients()) == 3))
        time.sleep(1.5)
        os.write(other_fd, b"y")
        self.assertTrue(self.wait_for(lambda: any(
            s == other and act > after[self.sess] for _n, s, _g, act in self.list_clients())))
        self.assertEqual(self.h._client_last_activity(pane_id, "a"), after[self.sess])


class ReadOnlyClientTest(CopyModeBase):
    def setUp(self):
        super().setUp()
        self.ro_client = None
        master, slave = pty.openpty()
        env = dict(os.environ)
        env.pop("TMUX", None)
        env["TERM"] = "xterm-256color"
        self.ro_client = subprocess.Popen(
            ["tmux", "-L", self.sock, "-f", "/dev/null", "attach-session",
             "-f", "read-only", "-t", self.sess],
            stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env=env)
        os.close(slave)
        self.ro_fd = master
        self.assertTrue(self.wait_for(lambda: self._readonly_clients() == 1))

    def tearDown(self):
        if self.ro_client is not None:
            try:
                self.ro_client.terminate()
                self.ro_client.wait(timeout=2)
            except Exception:
                try:
                    self.ro_client.kill()
                except Exception:
                    pass
        try:
            os.close(self.ro_fd)
        except OSError:
            pass
        super().tearDown()

    def _readonly_clients(self):
        r = self.tmux_cli("list-clients", "-F", "#{client_readonly}")
        return sum(1 for x in r.stdout.splitlines() if x.strip() == "1")

    def test_delivery_enter_works_with_other_readonly_client_attached(self):
        self.h.inbox_append("a", "tester", "readonly-delivery")
        for _ in range(8):
            self.h.deliver_pass(confirm_sec=0)
            if self.got_lines():
                break
            time.sleep(0.05)
        lines = self.got_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("readonly-delivery", lines[0])
        ent = self.h.inbox_read("a")[0]
        self.assertIn(ent["status"], ("queued", "delivered"))
        self.assertNotEqual(ent.get("last_error"), "send-keys 失败: client is read-only")

    def test_hub_and_panel_send_keys_work_with_readonly_client(self):
        r = self.h.tmux("send-keys", "-t", f"{self.sess}:a", "h", "i", "Enter")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.wait_for(lambda: "hi" in self.got_lines()))
        ui = util.load_module(ROOT / "ui.py", self.env)
        r2 = ui.tmux("send-keys", "-t", f"{self.sess}:a", "o", "k", "Enter")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertTrue(self.wait_for(lambda: "ok" in self.got_lines()))
        # 翻看历史自动退出用的 -X cancel 也不能被只读客户端挡住
        self.enter_copy_mode("emacs")
        self.assertIn("1\t", self.pane_mode())
        pane_id = self.tmux_cli("display-message", "-p", "-t", f"{self.sess}:a",
                                "#{pane_id}").stdout.strip()
        r3 = self.h.tmux("send-keys", "-t", pane_id, "-X", "cancel")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertTrue(self.wait_for(lambda: self.pane_mode().startswith("0")))

    def test_panel_attach_never_uses_tmux_readonly_mode_even_when_paused(self):
        ptymod = util.load_module(ROOT / "hubpty.py")
        for argv in (ptymod.build_attach_argv(["tmux"], "hub-main"),
                     ptymod.build_attach_argv(["tmux"], "hub-main", "w")):
            self.assertNotIn("read-only", argv)
            self.assertNotIn("-f", argv)
        # 暂停大总管是面板应用层拒写（hubpty readonly_fn），不是给 tmux 客户端加只读
        self.assertIn("readonly_fn", (ROOT / "hubpty.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
