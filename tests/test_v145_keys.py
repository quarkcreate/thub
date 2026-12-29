"""1.4.5：认出选择菜单、不当确认框、按键前重看屏幕、挡住投递、“没送到”标记；前端在真 Chrome 里跑。"""
import contextlib
import io
import os
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

import util

H = util.load_module(util.ROOT / "hubstate.py")
HERE = util.ROOT / "tests"
RULE = "─" * 80


def sample(name):
    return (HERE / f"sample_{name}.txt").read_text()


SAVE, CODEX = sample("menu_claude_save"), sample("menu_codex_model")
# 按用户贴出来的文字拼的设置页（真实带页脚的屏幕还没抓到过）
TEACH = "\n".join([RULE, "  Teach auto mode about your environment?", "",
                   "  Claude Code reads this project and optionally your shell history.", "",
                   "  ❯ How you use Claude here     ‹ Mixed ›", "", "    Also scan shell history     on", "",
                   "    Also scan your other repos  off", "", "  ↑/↓ to navigate · space to toggle · enter to confirm · esc to cancel"])
EMPTY = "回复内容\n" + RULE + "\n❯ \n" + RULE + "\n  ⏵⏵ auto mode on (shift+tab to cycle)"


class KeyMenuTest(unittest.TestCase):
    def test_menus(self):
        for text in (SAVE, CODEX, TEACH, "  Pick one\n\n  ❯ Save it\n    Discard\n\n  Press enter to confirm\n"):
            self.assertTrue(H.key_menu(text), text)

    def test_not_menus(self):
        for text in (sample("menu_claude_closed"), sample("menu_pasted_in_chat"), EMPTY, "",
                     sample("claude_running_after_ask"), sample("pm_busy_real_screen"),
                     "```\n" + CODEX + "\n```",                                   # 代码块里照抄
                     CODEX + "\n  后面又有别的输出\n\n  第二行\n\n  第三行\n",          # 页脚不在最下面
                     CODEX.replace("› 1.", "  1.").replace("› [来自", "  [来自"),       # 没有光标行
                     "  聊天里写着\n  enter to confirm · esc to cancel\n",
                     "› 打了一半的话\n\n  enter to send · esc to edit\n",                # codex 输入框自己的页脚
                     "  ❯ 一段话\n  esc to cancel\n",                                  # 页脚里没有回车/空格/左右
                     "⏺ 引号\n  ⎿  ❯ a\n  enter select · esc back\n",
                     EMPTY.replace("❯ ", "❯ 草稿\n  enter to confirm · esc to cancel"),
                     "Which database should we use?\n❯ \nEnter to select · Arrow keys to navigate\n",
                     sample("menu_false_submit_footer"),
                     sample("menu_false_transcript_above"),
                     "› 草稿\n\n  enter to edit · esc to cancel\n",
                     RULE + "\n❯ 草稿\n\n  enter to confirm · esc to cancel\n",
                     sample("ask_claude_trust"), sample("ask_codex"), sample("ask_claude_question"),   # 确认框、问卷不是菜单
                     "  Do you want to proceed?\n  ❯ 好的，执行\n    算了\n\n  enter to confirm · esc to cancel\n"):
            self.assertEqual(H.key_menu(text), "", text)

    def test_signature_ignores_cursor_but_not_menu(self):
        moved = CODEX.replace("› 1.", "  1.").replace("  3. High", "› 3. High")
        self.assertEqual(H.key_menu(moved), H.key_menu(CODEX))
        moved = SAVE.replace("❯ Looks", "  Looks").replace("    Discard", "  ❯ Discard")
        self.assertEqual(H.key_menu(moved), H.key_menu(SAVE))
        moved = TEACH.replace("❯ How", "  How").replace("    Also scan shell history     on", "  ❯ Also scan shell history     off")
        self.assertEqual(H.key_menu(moved), H.key_menu(TEACH))
        self.assertNotEqual(H.key_menu(CODEX.replace("Reasoning Level", "Model")), H.key_menu(CODEX))
        # 无标题长菜单翻页/可见项变化时指纹保持稳定；页脚变了仍会换指纹
        self.assertEqual(H.key_menu(SAVE.replace("Discard and exit", "Cancel")), H.key_menu(SAVE))
        self.assertNotEqual(H.key_menu(SAVE.replace("esc to cancel", "esc to back")), H.key_menu(SAVE))

    def test_ansi_colors_stripped_in_key_menu(self):
        colored = f"\x1b[36m{CODEX}\x1b[0m".replace("› 1.", "\x1b[1;32m› 1.\x1b[0m")
        self.assertEqual(H.key_menu(colored), H.key_menu(CODEX))

    def test_detect_reports_menu_instead_of_idle(self):
        def detect(kind, screen, hook=None):
            with mock.patch.object(H, "read_state_file", lambda *a: hook):
                return H.detect("w", kind, True, True, lambda h: screen, None, "/nonexistent", now=1000.0)[0]
        self.assertEqual(detect("codex", CODEX), "menu")
        self.assertEqual(detect("claude", SAVE, {"state": "idle", "since": 999}), "idle")   # 钩子刚报过：不多抓屏（投递前另看一眼）
        self.assertEqual(detect("claude", SAVE, {"state": "idle", "since": 500}), "menu")
        self.assertEqual(detect("claude", SAVE, {"state": "busy", "since": 500}), "menu")
        self.assertEqual(detect("claude", SAVE, {"state": "ask", "since": 500}), "menu")    # 菜单不算等确认
        self.assertEqual(detect("agy", SAVE), "menu")                                     # 只看屏幕时原来判成确认框
        self.assertEqual(detect("claude", EMPTY, {"state": "idle", "since": 999}), "idle")
        self.assertEqual(detect("claude", sample("ask_claude_trust")), "ask")              # 确认框照旧是确认框


class Env(unittest.TestCase):
    def setUp(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in self.env.items():
            os.environ[k] = str(v)


class PanelKeyTest(Env):
    def setUp(self):
        super().setUp()
        self.ui = util.load_module(util.ROOT / "ui.py", self.env)
        self.shown, self.sent = CODEX, []
        for name, fn in (("screen", lambda n, h=0, fresh=False: self.shown), ("tmux", self.tmux),
                         ("known_agent", lambda n: True)):
            p = mock.patch.object(self.ui, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def tmux(self, *a, **kw):
        if "send-keys" in a:
            self.sent.append(a[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def press(self, key, **extra):
        return self.ui.action(dict({"act": "key", "name": "w", "key": key}, **extra))

    def test_forwarded_key_needs_same_menu(self):
        sig = H.key_menu(CODEX)
        for key in ("down", "space", "tabkey", "tab", "enter"):
            self.press(key, menu_sig=sig)
        self.assertEqual(self.sent, ["Down", "Space", "Tab", "BTab", "Enter"])
        del self.sent[:]
        for self.shown, given in ((EMPTY, sig), (SAVE, sig), (CODEX, "")):
            r = self.press("enter", menu_sig=given)
            self.assertEqual((r.code, str(r)), ("menu_gone", "菜单已经关了，这次没按"))
        self.assertEqual(self.sent, [])

    def test_manual_buttons_press_directly(self):
        self.shown = EMPTY
        self.press("enter")
        self.assertEqual(self.sent, ["Enter"])

    def test_forwarded_ask_key_rechecks_ask_sig(self):
        ask = sample("ask_claude_trust")
        sig = H.dialog_id(H.dialog_text(ask))
        self.shown = ask
        self.press("enter", ask_sig=sig)
        self.assertEqual(self.sent, ["Enter"])
        del self.sent[:]
        for self.shown, given in ((EMPTY, sig), (CODEX, sig), (ask, "bad-sig")):
            r = self.press("enter", ask_sig=given)
            self.assertEqual((r.code, str(r)), ("ask_gone", "确认框已经变了，这次没按"))
        self.assertEqual(self.sent, [])

    def test_status_reuses_cached_screen_and_pending_menus_when_hook_fresh(self):
        with mock.patch.object(self.ui.hubstate, "read_state_file", lambda *a: {"state": "idle", "since": self.ui.time.time()}):
            with mock.patch.object(self.ui, "screen", side_effect=AssertionError("should not capture")):
                # 1) 线程内已抓过可见屏（state() 复用）
                self.ui._UI_TLS.screens = {(self.ui._project(), "w", 0): SAVE}
                try:
                    st, _ = self.ui.status("w", True, True, "claude")
                finally:
                    self.ui._UI_TLS.screens = {}
                self.assertEqual(st, "menu")
                # 2) 无线程缓存时复用 _PENDING_CACHE["menus"]（侧栏不额外抓屏）
                proj = self.ui._project() if self.ui.MULTI else ""
                with mock.patch.dict(self.ui._PENDING_CACHE,
                                     {"ts": self.ui.time.time(), "menus": [{"project": proj, "name": "w"}]}):
                    st, _ = self.ui.status("w", True, True, "claude")
                self.assertEqual(st, "menu")

    def test_ui_html_menu_guards_and_toasts(self):
        html = (util.ROOT / "ui.html").read_text()
        self.assertIn('if (a.menu || a.st === "menu" || a.st === "ask") return resetHqGray();', html)
        self.assertIn('["ask", "menu", "needs_login", "quota"].includes(a.st)', html)
        self.assertIn('["busy", "idle", "ask", "menu", "quota"].includes(st)', html)
        self.assertIn('["idle", "busy", "ask", "menu", "quota"].includes(a.st)', html)
        self.assertIn('space: tr("已按空格"), tabkey: tr("已按 Tab")', html)

    def test_menu_is_not_pending_confirmation(self):
        (self.tmp / "agents.json").write_text('{"agents": {"w": {"kind": "claude"}}}')
        with mock.patch.object(self.ui, "agent_exited", lambda n: False), mock.patch.object(self.ui, "MULTI", False):
            self.shown = SAVE
            self.assertEqual(self.ui.pending_items(), [])
            self.shown = "  Something needs you\n\n  Press enter to confirm or esc to cancel\n"  # 认不出的照旧列出来
            self.assertEqual([(x["name"], x["risk"]) for x in self.ui.pending_items()], [("w", "high")])

    def test_undelivered(self):
        entries = [{"id": "1", "status": "queued", "last_error": "输入框里有用户的字或未发出的内容，暂不投递"},
                   {"id": "2", "status": "queued"}, {"id": "3", "status": "delivered"}]
        with mock.patch.object(self.ui, "_inbox_read_ui", lambda n: entries):
            self.assertEqual(self.ui.undelivered("w", "idle"), {"count": 2, "why": "input"})
            self.assertEqual(self.ui.undelivered("w", "menu"), {"count": 2, "why": "menu"})
            self.assertEqual(self.ui.undelivered("w", "ask"), {"count": 2, "why": "dialog"})
            self.assertIsNone(self.ui.undelivered("w", "busy"))  # 在忙只是正常排队
            del entries[0]
            self.assertIsNone(self.ui.undelivered("w", "idle"))

    def test_queue_block(self):
        for raw, block, reason in (("会话停在菜单上，消息排着", "menu", "会话停在菜单上，消息排着"),
                                   ("屏幕出现确认框，暂不投递", "dialog", None),
                                   ("输入框里有用户的字或未发出的内容，暂不投递", "input", None),
                                   ("粘贴后输入框里不只有本条消息，未按回车", "input", None),
                                   ("补按回车后消息仍在输入框", "input", None),
                                   ("tmux load-buffer failed", "", None), ("", "", None)):
            self.assertEqual(self.ui._queue_block({"last_error": raw}), block, raw)
            if reason:
                self.assertEqual(self.ui._plain_queue_reason({"last_error": raw}), reason)


class HubTest(Env):
    def setUp(self):
        super().setUp()
        self.h = util.load_hub(self.env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            for name, kind in (("c", "claude"), ("x", "codex"), ("g", "agy")):
                self.h.cmd_add([name, kind, "--model", "m", "--cwd", str(self.tmp)])
        self.h.pane_pids = lambda: {"c": 1, "x": 1, "g": 1}
        self.h.cli_running = lambda n, p=None: True
        self.keys, self.screen = [], EMPTY
        self.h._capture = lambda n, history=0: self.screen
        self.h.tmux = self.tmux
        self.h.time.sleep, self._sleep = (lambda s: None), self.h.time.sleep
        self.addCleanup(lambda: setattr(self.h.time, "sleep", self._sleep))

    def tmux(self, *a, **kw):
        if "send-keys" in a:
            self.keys.append(a[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def test_delivery_waits_at_menu(self):
        for name, state, shown in (("x", "menu", CODEX), ("c", "idle", SAVE), ("g", "idle", CODEX)):
            # 后两个：状态读成空闲，粘贴前那一眼仍要拦住；SAVE 那屏也不能记成“确认框”
            e = self.h.inbox_append(name, "tester", "hello")
            self.h.detect_status = lambda n, a, p=None, _s=state: (_s, "", "")
            self.h._launch_ready_for_input = lambda *a, **k: True
            self.screen = shown
            self.h.deliver_pass()
            got = next(x for x in self.h.inbox_read(name) if x["id"] == e["id"])
            self.assertEqual((got["status"], got.get("last_error")), ("queued", "会话停在菜单上，消息排着"), name)
        self.assertEqual(self.keys, [])

    def test_sent_queued_message_updates_reason_at_menu(self):
        e = self.h.inbox_append("c", "tester", "already-sent")
        items = self.h.inbox_read("c")
        items[-1]["sent_ts"] = self.h.time.time()
        items[-1]["last_error"] = "旧原因"
        self.h.inbox_write("c", items)
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "hook")
        self.screen = SAVE
        self.h.deliver_pass()
        got = next(x for x in self.h.inbox_read("c") if x["id"] == e["id"])
        self.assertEqual((got["status"], got.get("last_error")), ("queued", "会话停在菜单上，消息排着"))
        self.assertEqual(self.keys, [])

    def test_switch_status_treats_fresh_hook_menu_as_menu(self):
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "hook")
        self.screen = SAVE
        self.assertEqual(self.h._switch_status("c", {"kind": "claude"}, {"c": 1}), "menu")
        self.h.detect_status = lambda n, a, p=None: ("busy", "", "hook")
        self.assertEqual(self.h._switch_status("c", {"kind": "claude"}, {"c": 1}), "menu")
        self.screen = EMPTY
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "hook")
        self.assertEqual(self.h._switch_status("c", {"kind": "claude"}, {"c": 1}), "idle")


class BrowserTest(Env):
    def test_front_end_in_real_chrome(self):
        chrome = util.chrome_path()
        if not shutil.which("node"):
            self.skipTest("没有 node")
        if not chrome.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(chrome), SHOT_DIR=os.environ.get("SHOT_DIR") or str(self.tmp / "shots"))
        r = subprocess.run(["node", str(HERE / "browser" / "accept_v145_keys.js")], cwd=str(util.ROOT),
                           env=env, capture_output=True, text=True, timeout=420)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
