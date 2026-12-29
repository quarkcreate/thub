"""1.4.8：识别 agy 的 Run this command? 确认框，支持键盘 ↑↓ / 回车 / Esc 转发。"""
import unittest

import util

H = util.load_module(util.ROOT / "hubstate.py")
SAMPLE = (util.ROOT / "tests" / "sample_ask_agy_run_command.txt").read_text()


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
        self.assertEqual(H.dialog_choice(SAMPLE), "no_yes")  # 不自动点允许，交由键盘 ↑↓ + 回车安全确认
        # 不得把 always allow 选项当成“允许一次”
        self.assertNotIn("always allow", items[0]["text"].lower())

    def test_does_not_false_trigger_on_quoted_prose(self):
        quoted = "> Run this command?\n> 1. Yes\n> 2. No\n"
        self.assertFalse(H.has_active_dialog(quoted))


if __name__ == "__main__":
    unittest.main()
