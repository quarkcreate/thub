"""v2.8.0：后台运行状态识别（bg）+ 纯终端会话（shell）后端。

覆盖：
1. background_task_count 只认终端底部状态行，不误判普通对话/引用/输入框；
2. detect() 在本来 idle 且底部有后台任务状态行时返回 bg，busy/ask 不受影响；
3. hub KINDS 支持 shell：直接启动 /bin/zsh，不注入 hook/API Key/模型、不代批、不报额度；
4. 看门狗判定空闲时排除 bg_count>0 与 kind=='shell' 的会话；
5. 显式投递（hub send / deliver_pass）仍允许向 bg 会话发送消息。
"""
import contextlib
import io
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

import util
from test_v1118_delivery import Delivery180Base, run

LINE = "─" * 60
BG_FOOTER = "  ⏵⏵ auto mode on (shift+tab to cycle) · 2 background tasks · ctrl+b to manage"
BG_SCREEN = f"{LINE}\n❯ \n{LINE}\n{BG_FOOTER}"
PLAIN_SCREEN = f"{LINE}\n❯ \n{LINE}\n  ⏵⏵ auto mode on (shift+tab to cycle)"
DIALOG = (
    "Do you want to proceed?\n"
    "❯ 1. Yes\n"
    "  2. No\n"
    "Esc to cancel"
)


def load_hubstate():
    return util.load_module(util.ROOT / "hubstate.py")


class BackgroundTaskCountTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hs = load_hubstate()

    def count(self, text):
        return self.hs.background_task_count(text)

    def test_positive_status_line_patterns(self):
        cases = {
            "2 background tasks (ctrl+b to manage)": 2,
            "1 background shell": 1,
            "3 background shells running": 3,
            "Running in background": 1,
            "● Running in background (↓ to manage)": 1,
            "1 shell running in background": 1,
            "⏵⏵ auto mode on (shift+tab to cycle) · 1 background task · ctrl+b to manage": 1,
            "⏸ manual mode on · 4 background tasks": 4,
            "\x1b[36m● Running in background\x1b[0m": 1,
            "⏺ 上一条回复\n" + BG_SCREEN: 2,
        }
        for text, want in cases.items():
            self.assertEqual(self.count(text), want, repr(text))

    def test_prose_quotes_and_input_are_not_counted(self):
        cases = [
            "I have 2 background tasks running right now.",
            "There are 1 background shells in the script.",
            "2 background tasks are still running.",
            "⏺ 2 background tasks",
            "⏺ Running in background",
            "> 2 background tasks",
            "│ 1 background shell",
            "⎿ Running in background",
            "```\n2 background tasks\n```",
            f"{LINE}\n❯ 2 background tasks\n{LINE}",
            f"{LINE}\n❯ Running in background\n{LINE}\n  ⏵⏵ auto mode on",
            "2 background tasks\n" + "\n".join(f"普通输出行 {i}" for i in range(20)),
        ]
        for text in cases:
            self.assertEqual(self.count(text), 0, repr(text))

    def test_detect_returns_bg_only_when_idle(self):
        sd = Path(self._tmpdir()) / "state"
        sd.mkdir(parents=True, exist_ok=True)
        now = time.time()

        def detect(text, kind="claude"):
            return self.hs.detect("a", kind, True, True, lambda h: text,
                                  lambda k, t: False, sd, now=now)

        st, label, source = detect(BG_SCREEN)
        self.assertEqual(st, "bg")
        self.assertEqual(label, self.hs.LABELS["bg"])
        self.assertEqual(str(label), "后台运行")
        self.assertEqual(source, "screen")
        self.assertEqual(detect(PLAIN_SCREEN)[0], "idle")

        busy = "⏺ 好的\n· Perusing… (3s · esc to interrupt)\n" + BG_SCREEN
        self.assertEqual(detect(busy)[0], "busy")
        ask = "⏺ Bash(ls)\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n" + BG_FOOTER
        self.assertEqual(detect(ask)[0], "ask")
        quota = "❯ 继续\n  ⎿  You've hit your session limit · resets 3pm\n" + BG_SCREEN
        self.assertEqual(self.hs.detect("a", "claude", True, True, lambda h: quota,
                                        lambda k, t: True, sd, now=now)[0], "quota")

    def test_stale_hook_recheck_with_background_footer_becomes_bg(self):
        tmp, env = util.isolated_env()
        try:
            sd = tmp / "state"
            sd.mkdir(parents=True, exist_ok=True)
            now = time.time()
            (sd / "a.json").write_text(json.dumps(
                {"state": "busy", "since": now - 60, "detail": ""}), encoding="utf-8")
            st, label, src = self.hs.detect("a", "claude", True, True, lambda h: BG_SCREEN,
                                            lambda k, t: False, sd, now=now)
            self.assertEqual((st, src), ("bg", "hook+screen"))
            self.assertEqual(label, self.hs.LABELS["bg"])
            # 新鲜钩子状态保持原有行为：不再多抓屏，也不改认菜单
            captured = []
            (sd / "a.json").write_text(json.dumps(
                {"state": "idle", "since": now, "detail": ""}), encoding="utf-8")

            def cap(h):
                captured.append(h)
                return BG_SCREEN

            self.assertEqual(self.hs.detect("a", "claude", True, True, cap,
                                            lambda k, t: False, sd, now=now)[0], "idle")
            self.assertEqual(captured, [])
        finally:
            util.safe_rmtree(tmp)

    def test_shell_never_reports_bg_ask_or_quota(self):
        tmp, env = util.isolated_env()
        try:
            sd = tmp / "state"
            sd.mkdir(parents=True, exist_ok=True)
            for text in (BG_SCREEN, DIALOG, "You've hit your session limit · resets 3pm"):
                st, _, src = self.hs.detect("sh", "shell", True, True, lambda h: text,
                                            lambda k, t: True, sd, now=time.time())
                self.assertEqual(st, "idle", repr(text))
                self.assertEqual(src, "screen")
            self.assertEqual(self.hs.screen_status(DIALOG, "shell", lambda k, t: True), "idle")
        finally:
            util.safe_rmtree(tmp)

    def _tmpdir(self):
        d = util.tempfile.mkdtemp(prefix="bgdetect-")
        self.addCleanup(util.safe_rmtree, d)
        return d


class ShellKindTest(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.tmp, env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        for k, v in env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        self.h._capture = lambda n, history=0: ""
        self._orig_sleep = self.h.time.sleep
        self.h.time.sleep = lambda s: None
        self.keys = []

        def fake_tmux(*a, **k):
            self.keys.append(a)
            return subprocess.CompletedProcess(a, 0, "1\n", "")

        self.h.tmux = fake_tmux

    def tearDown(self):
        self.h.time.sleep = self._orig_sleep
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)

    def add_shell(self, name="sh"):
        run(self.h, "add", name, "shell", "--cwd", str(self.tmp))
        return self.h.reg()["agents"][name]

    def test_kinds_accepts_shell_and_starts_plain_zsh(self):
        self.assertIn("shell", self.h.KINDS)
        a = self.add_shell()
        self.assertEqual(a["kind"], "shell")
        self.assertIsNone(a.get("provider"))
        self.assertIsNone(a.get("session_id"))
        cmd = self.h.start_cmd("sh", a)
        self.assertEqual(cmd, "/bin/zsh")
        launch = self.h.launch_shell("sh", a)
        self.assertIn("/bin/zsh", launch)
        self.assertNotIn("--settings", cmd + launch)
        self.assertNotIn("--model", cmd + launch)
        self.assertNotIn("claude", cmd + launch.lower())
        self.assertNotIn("ANTHROPIC", launch)
        self.assertFalse(self.h.hook_settings_path("sh").exists())

    def test_build_launch_never_injects_provider_key_or_env(self):
        a = dict(self.add_shell(), provider="deepseek", model="deepseek-chat")
        self.h.keychain_get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("shell 不应读 key"))
        self.h.write_env_file = lambda *a, **k: (_ for _ in ()).throw(AssertionError("shell 不应写 env"))
        self.assertEqual(self.h.build_launch("sh", a), "/bin/zsh")
        self.assertIsNone(self.h.provider_for_agent(a))
        self.assertFalse(list((self.h.HOME / "state").glob("env-*.sh")))

    def test_approval_paths_refuse_shell(self):
        self.add_shell()
        self.h._cli_exited = lambda n: False
        self.h._capture = lambda n, history=0: DIALOG
        self.h.pane_pids = lambda: {"sh": 1}
        self.h.cli_running = lambda n, p=None: True
        with self.assertRaises(SystemExit) as cm:
            self.h.cmd_approve(["sh"])
        self.assertIn("shell", str(cm.exception))
        with self.assertRaises(SystemExit):
            self.h.cmd_approve(["sh", "--force"])
        with self.assertRaises(SystemExit):
            self.h.cmd_deny(["sh", "no"])
        self.assertEqual(self.h.approve_suggestion("sh", screen=DIALOG)["action"], "none")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.h.cmd_ask_info(["sh"])
        self.assertEqual(json.loads(out.getvalue())["action"], "none")
        self.assertFalse(any(a and a[0] == "send-keys" for a in self.keys))

    def test_shell_quota_guard_skips_stale_quota(self):
        self.add_shell()
        sd = self.h.HOME / "state"
        sd.mkdir(parents=True, exist_ok=True)
        self.h.hubquota._quota_path(sd, "sh").write_text(json.dumps(
            {"fingerprint": "x", "first_seen": time.time() - 3600,
             "reset_at": time.time() + 3600}), encoding="utf-8")
        a = self.h.reg()["agents"]["sh"]
        self.assertEqual(self.h._quota_info_for_agent("sh", a), {})
        self.assertFalse(self.h.agent_quota("sh", "shell", text="quota"))
        self.assertEqual(self.h.resume_tick(), [])
        self.assertEqual(self.h.inbox_read("sh"), [])


class WatchdogBgShellTest(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.tmp, env = util.isolated_env(HUB_WATCHDOG="1")
        for k, v in env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(env)
        cfg = self.h.hubconfig.load()
        cfg["watchdog_recover_boss"] = False
        self.h.hubconfig.save(cfg)
        run(self.h, "add", "boss", "claude", "--model", "opus", "--boss")
        run(self.h, "add", "worker", "claude", "--model", "sonnet")
        run(self.h, "add", "sh", "shell", "--cwd", str(self.tmp))
        run(self.h, "add", "bgw", "claude", "--model", "sonnet")
        self.h.pane_pids = lambda: {"boss": 1, "worker": 2, "sh": 3, "bgw": 4}
        self.h.cli_running = lambda n, p=None: True
        self.roles = {"boss": "idle", "worker": "idle", "sh": "idle", "bgw": "bg"}
        self.screens = {"boss": "", "worker": "", "sh": "", "bgw": BG_SCREEN}
        self.h.detect_status = lambda n, a, p=None: (self.roles.get(n, "idle"), "", "")
        self.h._capture = lambda n, history=0: self.screens.get(n, "")
        self.sent = []
        self.h.deliver = lambda to, msg, sender=None: self.sent.append((to, msg))
        self.h.save(self.h.TASKS, {"next": 2, "items": [
            {"id": 1, "title": "待办任务", "owner": "", "status": "待办", "notes": []}]})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)

    def test_idle_workers_exclude_bg_and_shell(self):
        self.h._watchdog_tick(now=time.time())
        texts = "\n".join(m for to, m in self.sent if to == "boss")
        self.assertIn("空闲无活", texts)
        self.assertIn("worker", texts)
        self.assertNotIn("sh", texts)
        self.assertNotIn("bgw", texts)

    def test_idle_status_with_screen_bg_count_is_excluded(self):
        # detect_status 被替换/异常时，看门狗仍按屏幕底部后台状态行排除
        self.roles["bgw"] = "idle"
        self.h._watchdog_tick(now=time.time())
        texts = "\n".join(m for to, m in self.sent if to == "boss")
        self.assertIn("worker", texts)
        self.assertNotIn("bgw", texts)

    def test_boss_with_bg_tasks_or_shell_kind_is_not_treated_as_idle(self):
        self.roles["boss"] = "idle"
        self.screens["boss"] = BG_SCREEN
        self.h._watchdog_tick(now=time.time())
        self.assertFalse(any("空闲无活" in m for to, m in self.sent), self.sent)
        # shell 作为总管也不算空闲
        self.screens["boss"] = ""
        run(self.h, "add", "shboss", "shell", "--boss", "--cwd", str(self.tmp))
        self.roles["shboss"] = "idle"
        self.h.pane_pids = lambda: {"boss": 1, "worker": 2, "sh": 3, "bgw": 4, "shboss": 5}
        self.h.cli_running = lambda n, p=None: True
        self.sent.clear()
        self.h._watchdog_tick(now=time.time())
        self.assertFalse(any("空闲无活" in m for to, m in self.sent), self.sent)


class DeliveryBgCompatTest(Delivery180Base):
    def test_explicit_send_delivers_to_bg_session(self):
        self.h.detect_status = lambda n, a, p=None, **k: ("bg", "后台运行", "screen")
        self.queue("hello-bg")
        seen = {}

        def on_paste(t):
            seen["text"] = t
            self.state["screen"] = self.prompt_with(t)

        def on_enter(n):
            self.state["screen"] = self.output_clear(seen.get("text", ""))

        self.state["on_paste"] = on_paste
        self.state["on_enter"] = on_enter
        res = self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(self.state.get("paste"), 1, "bg 会话应允许显式消息投递")
        self.assertTrue(any(r[1] in ("sent", "delivered", "enter_stuck") for r in res), res)
        res2 = self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(ent["status"], "delivered")
        self.assertEqual(self.state.get("paste"), 1)
        self.assertTrue(any(r[1] == "delivered" for r in res2), res2)


if __name__ == "__main__":
    unittest.main()
