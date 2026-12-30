"""v1.9.0：ask-info 路径提取忽略 CLI 底部快捷键提示，且不放松真实越界路径拦截。"""
import contextlib
import io
import os
import unittest
from pathlib import Path

import util


FOOTER = (
    "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n"
    "esc to cancel       auto · Gemini Helium · medium · ⚑ 1 needs you · alt+[ agents"
)


class AskFooterTest(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.tmp, env = util.isolated_env()
        self.tmp = Path(self.tmp)
        os.environ.update({k: str(v) for k, v in env.items()})
        self.h = util.load_hub(env)
        self.cwd = self.tmp / "work"
        self.cwd.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.CMDS["add"](["w", "claude", "--cwd", str(self.cwd)])

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)

    def screen(self, command):
        return "\n".join([
            "Run this command?",
            f" $ {command}",
            " > 1. Yes, run command",
            "   2. No, cancel",
            "",
            FOOTER,
        ])

    def test_footer_lines_stripped_before_path_extraction(self):
        text = self.screen(f"git -C {self.cwd} status")
        stripped = self.h._strip_ask_footer(text)
        self.assertIn(str(self.cwd), stripped)
        self.assertNotIn("edit/expand", stripped)
        self.assertNotIn("needs you", stripped)
        self.assertNotIn("alt+[ agents", stripped)
        # 多个真实 footer 变体都不能留下 /expand
        variants = (
            "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command",
            "  ctrl+r Review · esc to cancel",
            "  esc to cancel · auto · medium · 1 needs you · alt+[ agents",
            "  ↑/↓ to navigate · tab to amend · ctrl+x r to report unwanted prompt · esc to cancel",
        )
        for foot in variants:
            s = self.h._strip_ask_footer("Run this command?\ncat /tmp/ok\n" + foot)
            self.assertNotIn("cancel", s)
            self.assertNotIn("Review", s)
            self.assertNotIn("edit/expand", s)
            self.assertNotIn("needs you", s)
            self.assertIn("cat /tmp/ok", s)

    def test_edit_expand_footer_does_not_create_spurious_expand_path(self):
        text = self.screen(f"git -C {self.cwd} status")
        paths = self.h._paths_in(self.h._strip_ask_footer(text), [str(self.cwd)])
        self.assertTrue(any(str(self.cwd) in p for p in paths), paths)
        self.assertFalse(any("/expand" in p for p in paths), paths)
        res = self.h.approve_suggestion("w", text=text)
        self.assertEqual(res["action"], "allow", res)
        self.assertNotIn("/expand", res.get("reason", ""))

    def test_real_outside_path_still_denied_with_footer_present(self):
        text = self.screen("cat /etc/passwd")
        res = self.h.approve_suggestion("w", text=text)
        self.assertEqual(res["action"], "deny", res)
        self.assertIn("/etc/passwd", res["reason"])
        # 返回的原文末尾仍保留原始屏幕（包含 footer），不被过滤影响
        self.assertIn("ctrl+g edit/expand command", res["text"])
        # 命令行里同时出现提示词，也不能被误当成 footer 行删掉
        sneaky = self.screen("cat /etc/passwd needs you")
        res2 = self.h.approve_suggestion("w", text=sneaky)
        self.assertEqual(res2["action"], "deny", res2)
        self.assertIn("/etc/passwd", res2["reason"])

    def test_only_contiguous_tail_footer_lines_are_stripped(self):
        text = "\n".join([
            "Run this command?",
            f" $ git -C {self.cwd} status",
            FOOTER,
            " $ cat /etc/passwd",
        ])
        # 页脚后面还有真实命令行：末尾不是页脚，一行都不能删（也不能删中间的页脚）
        self.assertEqual(self.h._strip_ask_footer(text), text)
        text2 = "\n".join([
            "Run this command?",
            f" $ git -C {self.cwd} status",
            FOOTER,
        ])
        stripped = self.h._strip_ask_footer(text2)
        self.assertNotIn("edit/expand", stripped)
        self.assertNotIn("needs you", stripped)
        self.assertIn(str(self.cwd), stripped)
        # 中间夹一条非页脚行，底部的连续页脚仍只剥到那条行为止
        text3 = "\n".join([" $ echo before", FOOTER, " $ echo middle"])
        self.assertEqual(self.h._strip_ask_footer(text3), text3)

    def test_mixed_footer_like_lines_with_paths_or_args_are_kept_and_denied(self):
        mixed = (
            "esc to cancel /etc/passwd",
            "esc to cancel cat /etc/passwd",
            "esc to cancel 'cat /etc/passwd'",
            "esc to cancel; cat /etc/passwd",
            "esc to cancel && cat /etc/passwd",
            "↑/↓ Navigate · tab Amend · ctrl+g edit/expand command --force /etc/passwd",
            "ctrl+r Review: cat /etc/passwd",
        )
        for line in mixed:
            text = "\n".join(["Run this command?", " $ echo ok", " > 1. Yes", "   2. No", line])
            self.assertEqual(self.h._strip_ask_footer(text), text, line)
            res = self.h.approve_suggestion("w", text=text)
            self.assertEqual(res["action"], "deny", (line, res))
            self.assertIn("/etc/passwd", res["reason"], (line, res))
        # 混有命令参数的页脚样行同样不能当成纯页脚删掉
        for line in ("esc to cancel --force", "esc to cancel echo hi", "ctrl+g edit/expand command; ls"):
            text = " $ echo ok\n" + line
            self.assertEqual(self.h._strip_ask_footer(text), text, line)

    def test_sensitive_path_and_deny_forms_still_checked_on_original_text(self):
        res = self.h.approve_suggestion("w", text=self.screen("cat ~/.aws/config"))
        self.assertEqual(res["action"], "deny", res)
        self.assertIn("敏感路径", res["reason"])
        res2 = self.h.approve_suggestion("w", text=self.screen("security find-generic-password -w"))
        self.assertEqual(res2["action"], "deny", res2)
        self.assertIn("凭据", res2["reason"])


if __name__ == "__main__":
    unittest.main()
