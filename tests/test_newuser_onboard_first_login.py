"""#413 N1/N2 + R1–R4：首次使用三屏识别（只认真正占屏的尾部）、onboard 字段、onboard_continue 用 pane ID 重核后回车，确认框/代批不碰这两屏。"""
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

import util

ROOT = util.ROOT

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

# 60 列 x 15 行真机抓屏（Claude Code 2.1.358，2027-01-01 隔离 HOME）
THEME_60 = """ Choose the text style that looks best with your terminal
 To change this later, run /theme

 ❯ ✔ Auto (match terminal)
     Dark mode
   ↓ 5 more

 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
  1  function greet() {
  2 -  console.log("Hello, World!");
  2 +  console.log("Hello, Claude!");
  3  }
 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 enter to continue · ctrl+t to disable highlighting
"""

LOGIN_60 = """Welcome to Claude Code v2.1.358

 Claude Code can be used with your Claude subscription or
 billed based on API usage through your Console account.

 Select login method:

 ❯ 1. Claude account with subscription · Individual, Team,
      or Enterprise
   2. Anthropic Console account · API usage billing
   3. 3rd-party platform · Bedrock, Microsoft Foundry,
      Google Vertex AI
"""

# 60 列折行 / 15 行截掉上半屏的样本
SECURITY_60 = """Welcome to Claude Code v2.1.358

 Security notes:

 1. Claude can make mistakes.
    You're responsible for Claude's actions and
    should always review them, especially when
    running code.

 2. Due to prompt injection risks, only use it
    with code you trust
    Learn more:
    https://code.claude.com/docs/en/security

 Press Enter to continue
"""

THEME_15_TRUNC = """ ❯ ✔ Auto (match terminal)
     Dark mode
     Light mode
     Dark mode (colorblind-friendly)
     Light mode (colorblind-friendly)
     Dark mode (ANSI colors only)
     Light mode (ANSI colors only)

 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
  1  function greet() {
  2 -  console.log("Hello, World!");
  2 +  console.log("Hello, Claude!");
  3  }
 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 enter to continue · ctrl+t to disable highlighting
"""

SECURITY_15_TRUNC = """ 1. Claude can make mistakes.
    You're responsible for Claude's actions and
    should always review them, especially when
    running code.

 2. Due to prompt injection risks, only use it
    with code you trust
    Learn more: https://code.claude.com/docs/en/security

 Press Enter to continue
"""

LOGIN_15_TRUNC = """ ❯ 1. Claude account with subscription · Individual, Team,
      or Enterprise
   2. Anthropic Console account · API usage billing
   3. 3rd-party platform · Bedrock, Microsoft Foundry,
      Google Vertex AI
"""

# R1 复现（c1-audit/onb.py）：会话里引用/讨论首屏文字或正在干活时 cat 到这些文字
_BOX = "\n" + "─" * 60 + "\n❯ \n" + "─" * 60 + "\n  ⏵⏵ auto mode on (shift+tab to cycle)\n"
QUOTES = {
    "会话里引用主题屏": ("⏺ 首屏文字是：\n  Choose the text style that looks best with your terminal\n\n"
                        "✻ Cooked for 3s" + _BOX, "idle"),
    "会话里引用安全屏": ("⏺ 第二屏：\n  Security notes:\n  Press Enter to continue\n" + _BOX, "idle"),
    "会话里引用登录屏": ("⏺ 登录屏：\n  Select login method:\n" + _BOX, "idle"),
    "正在干活时引用": ("⏺ Bash(cat t.py)\n  Choose the text style that looks best with your terminal\n\n"
                        "✶ Baking… (12s · esc to interrupt)" + _BOX, "busy"),
}


class OnboardDetectTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.hs = util.load_module(ROOT / "hubstate.py", self.env)

    def detect(self, screen, kind="claude"):
        return self.hs.detect("w", kind, True, True, lambda h: screen, None, self.tmp / "state")

    def test_real_first_login_screens_are_recognized(self):
        for sample in (THEME, THEME_60, THEME_15_TRUNC):
            self.assertEqual(self.hs.onboard_screen(sample, "claude"), "theme", sample[:40])
        for sample in (SECURITY, SECURITY_60, SECURITY_15_TRUNC):
            self.assertEqual(self.hs.onboard_screen(sample, "claude"), "security_notes", sample[:40])
        for sample in (LOGIN_METHOD, LOGIN_60, LOGIN_15_TRUNC):
            self.assertEqual(self.hs.onboard_screen(sample, "claude"), "login_method", sample[:40])
        self.assertEqual(self.hs.onboard_screen(TRUST, "claude"), "")
        self.assertEqual(self.hs.onboard_screen("你好\n\n❯ \n────\n❯ \n────", "claude"), "")
        self.assertEqual(self.hs.onboard_screen(THEME, "codex"), "")
        self.assertEqual(self.hs.key_menu(THEME), "")
        self.assertEqual(self.hs.key_menu(LOGIN_METHOD), "")

    def test_quoted_or_busy_text_is_not_misclassified_as_first_login(self):
        for name, (text, want_st) in QUOTES.items():
            with self.subTest(name=name):
                self.assertEqual(self.hs.onboard_screen(text, "claude"), "")
                self.assertEqual(self.hs.onboard_state(text, "claude"), "")
                self.assertNotEqual(self.hs.screen_status(text, "claude", lambda *a: False), "ask")
                self.assertEqual(self.detect(text)[0], want_st)

    def test_theme_and_security_are_ask_not_idle_and_login_method_needs_login(self):
        for sample in (THEME, THEME_60, THEME_15_TRUNC):
            self.assertEqual(self.hs.screen_status(sample, "claude", lambda *a: False), "ask")
            self.assertEqual(self.detect(sample)[0], "ask")
        for sample in (SECURITY, SECURITY_60, SECURITY_15_TRUNC):
            self.assertEqual(self.hs.screen_status(sample, "claude", lambda *a: False), "ask")
            self.assertEqual(self.detect(sample)[0], "ask")
        for sample in (LOGIN_METHOD, LOGIN_60, LOGIN_15_TRUNC):
            self.assertEqual(self.hs.onboard_state(sample, "claude"), "needs_login")
            self.assertEqual(self.detect(sample)[0], "needs_login")
        self.assertEqual(self.hs.screen_status(TRUST, "claude", lambda *a: False), "ask")
        self.assertEqual(self.hs.onboard_state(THEME, "claude"), "ask")
        self.assertEqual(self.hs.onboard_state(SECURITY, "claude"), "ask")
        self.assertEqual(self.hs.onboard_state(TRUST, "claude"), "")

    def test_quoted_text_in_fresh_idle_hook_does_not_change_hook_state(self):
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "w.json").write_text(json.dumps(
            {"state": "idle", "since": time.time(), "detail": ""}), encoding="utf-8")
        captures = []
        st, _, _ = self.hs.detect("w", "claude", True, True,
                                  lambda h: captures.append(h) or QUOTES["正在干活时引用"][0],
                                  None, self.tmp / "state")
        self.assertEqual(st, "idle")
        self.assertEqual(captures, [])


class OnboardUiTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in env.items():
            os.environ[k] = v
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.ui = util.load_module(ROOT / "ui.py", {**env, "HOME": str(self.home)})
        self.ui.MULTI = False
        self.ui.PROJECT = None
        self.ui.HOME = self.tmp
        self.ui.SESSION = "test-sess"
        (self.tmp / "agents.json").write_text(json.dumps({
            "boss": "w", "agents": {"w": {"kind": "claude", "provider": "claude", "cwd": str(self.tmp)}}},
            ensure_ascii=False), encoding="utf-8")
        self.ui.pane_pids = lambda: {"w": 1}
        self.ui.cli_running = lambda n, p=None: True
        self.ui.agent_exited = lambda n: False
        self.screen_text = ""
        self.ui.screen = lambda n, h=0, fresh=False: self.screen_text

    def state_row(self):
        st = self.ui.state()
        return next(a for a in st["agents"] if a["name"] == "w")

    def test_state_exposes_onboard_field_for_each_screen(self):
        for text, want_st, want_onb in (
            (THEME, "ask", "theme"),
            (SECURITY, "ask", "security_notes"),
            (LOGIN_METHOD, "needs_login", "login_method"),
            (TRUST, "ask", ""),
            ("普通屏幕\n\n❯ \n", "idle", ""),
            (QUOTES["会话里引用主题屏"][0], "idle", ""),
            (QUOTES["正在干活时引用"][0], "busy", ""),
        ):
            self.screen_text = text
            row = self.state_row()
            self.assertEqual(row["st"], want_st, text[:30])
            self.assertEqual(row["onboard"], want_onb, text[:30])

    def _action_env(self, screens, panes=None):
        seq = list(screens)
        pane_seq = list(panes) if panes is not None else [("%5", "0", "123"), ("%5", "0", "123")]
        calls = []

        def fake_tmux(*a, **k):
            calls.append(a)
            if a and a[0] == "display-message":
                if a[-1] == "#{pane_id}\t#{pane_in_mode}\t#{pane_dead}":
                    return subprocess.CompletedProcess(a, 0, "%5\t0\t0\n", "")
                if not pane_seq:
                    return subprocess.CompletedProcess(a, 1, "", "no such pane")
                p = pane_seq.pop(0)
                if p is None:
                    return subprocess.CompletedProcess(a, 1, "", "no such pane")
                pane_id, dead, pid = p
                if dead == "gone":
                    return subprocess.CompletedProcess(a, 1, "", "no such pane")
                return subprocess.CompletedProcess(a, 0, f"{pane_id}\t{dead}\t{pid}\n", "")
            if a and a[0] == "capture-pane":
                text = seq.pop(0) if len(seq) > 1 else seq[0]
                return subprocess.CompletedProcess(a, 0, text + "\n", "")
            return subprocess.CompletedProcess(a, 0, "", "")

        self.ui.tmux = fake_tmux
        return calls

    def test_continue_theme_and_security_sends_one_enter_to_verified_pane_id(self):
        for kind, sample in (("theme", THEME), ("security_notes", SECURITY)):
            calls = self._action_env([sample])
            msg = self.ui.action({"act": "onboard_continue", "name": "w", "kind": kind})
            self.assertEqual(getattr(msg, "code", ""), "onboard_continued", msg)
            dm = [c for c in calls if c[0] == "display-message" and c[-1].endswith("#{pane_pid}")]
            self.assertEqual(len(dm), 2, calls)
            self.assertIn("#{pane_id}", dm[0][-1])
            self.assertEqual(dm[0][dm[0].index("-t") + 1], f"{self.ui._session()}:w")
            self.assertEqual(dm[1][dm[1].index("-t") + 1], "%5")
            copy_dm = [c for c in calls if c[0] == "display-message" and "#{pane_in_mode}" in c[-1]]
            self.assertEqual(len(copy_dm), 1, calls)
            self.assertEqual(copy_dm[0][copy_dm[0].index("-t") + 1], "%5")
            caps = [c for c in calls if c[0] == "capture-pane"]
            self.assertEqual(len(caps), 2, calls)
            for c in caps:
                self.assertEqual(c[c.index("-t") + 1], "%5")
            sends = [c for c in calls if c[0] == "send-keys"]
            self.assertEqual(len(sends), 1, calls)
            self.assertEqual(sends[0][:2], ("send-keys", "-t"))
            target = sends[0][sends[0].index("-t") + 1]
            self.assertRegex(target, r"^%\d+$")
            self.assertEqual(target, "%5")
            self.assertEqual(sends[0][-1], "Enter")
            self.assertFalse(any(c[0] == "list-windows" for c in calls))

    def test_screen_changed_before_send_does_not_press_enter(self):
        for sequence in ([THEME, SECURITY], [THEME, TRUST], [THEME, "普通屏幕\n\n❯ \n"]):
            with self.subTest(seq=sequence[1][:10]):
                calls = self._action_env(sequence)
                msg = self.ui.action({"act": "onboard_continue", "name": "w", "kind": "theme"})
                self.assertEqual(getattr(msg, "code", ""), "onboard_gone", msg)
                self.assertFalse(any(c[0] == "send-keys" for c in calls), calls)

    def test_wrong_kind_window_changed_or_login_method_does_not_press_enter(self):
        calls = self._action_env([SECURITY])
        msg = self.ui.action({"act": "onboard_continue", "name": "w", "kind": "theme"})
        self.assertEqual(getattr(msg, "code", ""), "onboard_gone")
        self.assertFalse(any(c[0] == "send-keys" for c in calls))
        for panes in ([("%5", "0", "123"), ("%5", "0", "999")],
                      [("%5", "0", "123"), ("%6", "0", "123")],
                      [("%5", "0", "123"), ("%5", "1", "123")],
                      [None]):
            with self.subTest(panes=panes):
                calls = self._action_env([THEME], panes=panes)
                msg = self.ui.action({"act": "onboard_continue", "name": "w", "kind": "theme"})
                self.assertEqual(getattr(msg, "code", ""), "onboard_gone", msg)
                self.assertFalse(any(c[0] == "send-keys" for c in calls), calls)
        calls = self._action_env([LOGIN_METHOD])
        msg = self.ui.action({"act": "onboard_continue", "name": "w", "kind": "login_method"})
        self.assertEqual(getattr(msg, "code", ""), "onboard_bad_kind")
        self.assertEqual(calls, [])
        calls = self._action_env([TRUST])
        msg = self.ui.action({"act": "onboard_continue", "name": "w", "kind": "trust"})
        self.assertEqual(getattr(msg, "code", ""), "onboard_bad_kind")
        self.assertEqual(calls, [])

    def test_does_not_touch_claude_json_or_auto_trust(self):
        sentinel = self.home / ".claude.json"
        sentinel.write_text('{"untouched": true}\n', encoding="utf-8")
        before = sentinel.read_bytes()
        calls = self._action_env([THEME])
        self.ui.action({"act": "onboard_continue", "name": "w", "kind": "theme"})
        self.assertEqual(sentinel.read_bytes(), before)
        sends = [c for c in calls if c[0] == "send-keys"]
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][-1], "Enter")
        self.assertNotIn("Down", [x for c in calls for x in c])

    def test_pending_list_home_and_auto_approve_do_not_offer_allow_or_deny(self):
        cfg = self.ui.hubconfig.load()
        cfg["auto_approve_low_risk"] = True
        self.ui.hubconfig.save(cfg)
        real_approve = self.ui._panel_approve
        self.ui._panel_approve = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("首屏不该自动代批"))
        try:
            for text in (THEME, SECURITY):
                self.screen_text = text
                self.ui.invalidate_pending_cache()
                self.assertEqual(self.ui.pending_items(), [])
                self.assertEqual(self.ui.pending_cached(ttl=0), [])
                center = self.ui.pending_center_items()
                ask_items = [it for it in (center.get("items") or [])
                             if it.get("category") == "ask"]
                self.assertEqual(ask_items, [])
        finally:
            self.ui._panel_approve = real_approve

    def test_panel_approve_and_deny_do_not_press_keys_on_onboarding(self):
        for text in (THEME, SECURITY):
            with self.subTest(text=text[:20]):
                self.screen_text = text
                calls = self._action_env([text])
                msg = self.ui._panel_approve("w", seen=text)
                self.assertIn("不代为确认", str(msg))
                self.assertFalse(any(c[0] == "send-keys" for c in calls), calls)
                sig = self.ui.hubstate.dialog_id(text)
                msg = self.ui.action({"act": "deny", "name": "w", "ask_sig": sig})
                self.assertEqual(getattr(msg, "code", ""), "onboard_bad_kind", msg)
                self.assertFalse(any(c[0] == "send-keys" for c in calls), calls)


class OnboardHubGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in env.items():
            os.environ[k] = str(v)
        (self.tmp / "backup").mkdir(exist_ok=True)
        (self.tmp / "tmp").mkdir(exist_ok=True)
        self.h = util.load_hub(dict(os.environ))
        self.h.save(self.h.AGENTS, {"boss": "w", "agents": {
            "w": {"kind": "claude", "provider": "claude", "cwd": str(self.tmp)}}})
        self.screen_text = THEME
        self.keys = []

        def fake_tmux(*a, **k):
            if a and a[0] == "send-keys":
                self.keys.append(a[-1])
            return subprocess.CompletedProcess(a, 0, "", "")

        self.h.tmux = fake_tmux
        self.h._cli_exited = lambda n: False
        self.h._capture = lambda n, history=0: self.screen_text

    def test_approve_deny_and_suggestion_do_not_press_or_allow_on_onboarding(self):
        for text in (THEME, SECURITY, LOGIN_METHOD):
            with self.subTest(text=text[:20]):
                self.screen_text = text
                sug = self.h.approve_suggestion("w", screen=text)
                self.assertEqual(sug["action"], "none", sug)
                self.assertIn("不代为确认", sug["reason"])
                with self.assertRaises(SystemExit) as cm:
                    self.h.CMDS["approve"](["w", "--force"])
                self.assertIn("不代为确认", str(cm.exception))
                self.assertEqual(self.keys, [])
                with self.assertRaises(SystemExit) as cm:
                    self.h.CMDS["deny"](["w", "测试"])
                self.assertIn("不代为确认", str(cm.exception))
                self.assertEqual(self.keys, [])


if __name__ == "__main__":
    unittest.main()
