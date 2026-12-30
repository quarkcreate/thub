"""1.4.8：识别 agy 的 Run this command? 确认框，支持键盘 ↑↓ / 回车 / Esc 转发。"""
import unittest

import util

H = util.load_module(util.ROOT / "hubstate.py")
SAMPLE = (util.ROOT / "tests" / "sample_ask_agy_run_command.txt").read_text()
AGY_SCREEN = "\n".join([
    "Requesting permission for: git status",
    "",
    "Do you want to proceed?",
    "> 1. Yes, run command",
    "  2. Yes, and always allow 'git status' in this conversation",
    "  3. No, deny permission",
    "",
    "  enter confirm  esc dismiss",
])


class AgyRunCommandAskTest(unittest.TestCase):
    def test_detects_agy_run_command_dialog(self):
        self.assertTrue(H.has_active_dialog(SAMPLE))
        st, label, src = H.detect("g", "agy", True, True, lambda h: SAMPLE, None, "/nonexistent")
        self.assertEqual((st, src), ("ask", "screen"))
        self.assertEqual(H.key_menu(SAMPLE), "")

    def test_menu_parses_options_and_dialog_choice_is_safe(self):
        items = H.menu(SAMPLE.splitlines())
        self.assertGreaterEqual(len(items), 2)
        self.assertTrue(items[0]["cur"])
        self.assertIn("Yes, run command", items[0]["text"])
        # v2.0.1：精确识别 agy 的“Yes, run command”为只批这一次
        self.assertTrue(H.pure_yes(items[0]["text"]))
        # 旧样张没有 Requesting permission 标题，仍按 partial 处理（不直接给允许）
        self.assertEqual(H.dialog_choice(SAMPLE), "partial")
        # 实际 agy 确认框（有 Requesting permission 标题）现在能给出允许
        self.assertEqual(H.dialog_choice(AGY_SCREEN), "ok")
        keys = []
        self.assertEqual(H.press_pure_yes(lambda: AGY_SCREEN, keys.append, wait=0.2), "ok")
        self.assertEqual(keys, ["Enter"])
        # 不得把 always allow 选项当成“允许一次”
        self.assertNotIn("always allow", items[0]["text"].lower())
        self.assertFalse(any(H.pure_yes(x["text"]) for x in items[1:]))
        self.assertFalse(any(H.pure_yes(x["text"]) for x in H.menu(AGY_SCREEN.splitlines())[1:]))

    def test_pure_yes_run_command_exact_only(self):
        for s in ("Yes, run command", "❯ 1. Yes, run command", "Yes, run command (y)", "yes,  run command"):
            self.assertTrue(H.pure_yes(s), s)
        for s in ("Yes, run command and always allow", "Yes, always run command",
                  "Yes, run command always", "Yes, run commands", "Yes, run this command",
                  "Always allow Yes, run command", "No, cancel"):
            self.assertFalse(H.pure_yes(s), s)

    def test_does_not_false_trigger_on_quoted_prose(self):
        quoted = "> Run this command?\n> 1. Yes\n> 2. No\n"
        self.assertFalse(H.has_active_dialog(quoted))


if __name__ == "__main__":
    unittest.main()
