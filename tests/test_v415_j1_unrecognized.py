"""#415 J1：只认斜杠命令在输入框上方新出现、含本条命令名的命令行报错行（真实 codex/Claude 样本）。"""
import json
import os
import tempfile
import unittest
from pathlib import Path

import util

ROOT = util.ROOT

CODEX = """  >_ OpenAI Codex (v0.180.0)
     ~/demo-app

• Unrecognized command '/zzqq'. Type "/" for a list of supported commands.























  Local  ⌃x b cycle

──────────────────────────────────────────────────────────────────────────────────────────────────────────────
› /zzqq
──────────────────────────────────────────────────────────────────────────────────────────────────────────────
  GPT-6.3 Astra low · ~/demo-app
                                                                                     ⚠ 1 warning · f2 to view
"""

CLAUDE = """ ▐▛███▛█   Claude Code v2.1.358
▝▜██████▀  Opus 5.5 · Claude Pro
 ▝▝   ▝▝   ~/demo-app


∷ Unknown command: /zzqq

──────────────────────────────────────────────────────────────────────────────────────────────────────────────
❯
──────────────────────────────────────────────────────────────────────────────────────────────────────────────
  5h: 10% (resets 12:00) | 7d: 10% (resets 12:00) | Opus 5.5 | demo-app
  ⏵⏵ auto mode on (shift+tab to cycle)
"""


class J1UnrecognizedTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.h = util.load_hub(self.env)

    def test_real_codex_and_claude_command_errors_are_recognized(self):
        line = self.h._screen_unrecognized(CODEX, command="/zzqq")
        self.assertIn("Unrecognized command", line)
        self.assertIn("/zzqq", line)
        line2 = self.h._screen_unrecognized(CLAUDE, command="/zzqq")
        self.assertIn("Unknown command", line2)
        self.assertIn("/zzqq", line2)
        # 旧的纯文本样本继续认得
        old = "Unrecognized command '/effort'\n────\n❯ \n────"
        self.assertIn("/effort", self.h._screen_unrecognized(old, command="/effort"))

    def test_plain_messages_and_source_quote_tool_inbox_or_other_command_are_not_errors(self):
        # 普通消息完全不做这项检查
        self.assertEqual(self.h._screen_unrecognized(CODEX, command=""), "")
        self.assertEqual(self.h._screen_unrecognized(CLAUDE, command="hello"), "")
        # 别的命令的旧报错
        self.assertEqual(self.h._screen_unrecognized(CODEX, command="/other"), "")
        self.assertEqual(self.h._screen_unrecognized(CLAUDE, command="/other"), "")
        # 源码 / 引用 / 工具输出 / 收件箱内容
        screens = {
            "源码": "────\n❯ /zzqq\n────\n  UNRECOGNIZED = re.compile(r\"Unrecognized command /zzqq\", re.I)\n",
            "引用": "⏺ 引用：\nUnrecognized command '/zzqq'\n────\n❯ \n────",
            "缩进引用": "⏺ 引用：\n  Unknown command: /zzqq\n────\n❯ \n────",
            "工具输出": "⏺ Bash(cat x)\n  ⎿  Unrecognized command '/zzqq'\n────\n❯ \n────",
            "收件箱": "⏺ Bash(cat inbox.jsonl)\n  {\"text\":\"Unknown command: /zzqq\"}\n────\n❯ \n────",
        }
        for name, text in screens.items():
            with self.subTest(name=name):
                self.assertEqual(self.h._screen_unrecognized(text, command="/zzqq"), "")
        # 发送前就已经在屏幕上的同一报错不算新出现
        self.assertEqual(self.h._screen_unrecognized(CODEX, before=CODEX, command="/zzqq"), "")
        self.assertEqual(self.h._screen_unrecognized(CLAUDE, before=CLAUDE, command="/zzqq"), "")

    def test_entry_unrecognized_only_for_slash_and_matching_command(self):
        now = __import__("time").time()
        slash = {"id": "abcdef123456", "text": "/zzqq", "status": "queued", "sent_ts": now, "tries": 1}
        other = dict(slash, text="/other")
        plain = dict(slash, text="hello")
        self.assertIn("Unrecognized command", self.h._entry_unrecognized(slash, CODEX))
        self.assertIn("Unknown command", self.h._entry_unrecognized(slash, CLAUDE))
        self.assertEqual(self.h._entry_unrecognized(other, CODEX), "")
        self.assertEqual(self.h._entry_unrecognized(other, CLAUDE), "")
        self.assertEqual(self.h._entry_unrecognized(plain, CODEX), "")
        self.assertEqual(self.h._entry_unrecognized(plain, CLAUDE), "")
        # 回车后看到真实 codex 报错（命令还在输入框里）也认出
        old_cap = self.h._capture
        old_tmux = self.h.tmux
        self.h._capture = lambda n, history=0: CODEX
        self.h.tmux = lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        try:
            entry = dict(slash)
            self.assertEqual(self.h._post_enter_check("a", entry, allow_placeholder=False), "unrecognized")
            self.assertIn("Unrecognized command", entry.get("last_error", ""))
        finally:
            self.h._capture = old_cap
            self.h.tmux = old_tmux


if __name__ == "__main__":
    unittest.main()
