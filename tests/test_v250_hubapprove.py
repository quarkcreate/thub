"""v2.5 C5-step3+4：纯审批/页脚/抓屏辅助模块 hubapprove.py 测试。"""
import ast
import contextlib
import io
import os
import unittest
from pathlib import Path

import util

HA = util.load_module(util.ROOT / "hubapprove.py")


class PurityTest(unittest.TestCase):
    def test_hubapprove_is_pure_no_io_lock_subprocess_or_hub_import(self):
        src = (util.ROOT / "hubapprove.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
        self.assertTrue(imports <= {"__future__", "re"}, imports)
        for forbidden in ("hub", "ui", "subprocess", "fcntl", "threading", "os", "pathlib"):
            self.assertNotIn(forbidden, imports)
        for token in ("open(", "subprocess.", "fcntl.", "Path(", "__file__", "os."):
            self.assertNotIn(token, src)
        for attr in ("open", "os", "subprocess", "fcntl", "Path"):
            self.assertFalse(hasattr(HA, attr), attr)


class FooterTest(unittest.TestCase):
    def test_strip_ask_footer_strict_tail_and_existing_rules(self):
        # 单行页脚与多段页脚从末尾连续剥离
        self.assertEqual(HA.strip_ask_footer("Run this command?\ncat /tmp/ok\n"
                                              "  esc to cancel"), "Run this command?\ncat /tmp/ok")
        foot = ("  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n"
                "esc to cancel       auto · Gemini Helium · medium · ⚑ 1 needs you · alt+[ agents")
        self.assertEqual(HA.strip_ask_footer("body\nline2\n" + foot), "body\nline2")
        self.assertEqual(HA.strip_ask_footer("body\nesc to cancel\n\nesc to cancel"), "body\nesc to cancel\n")
        # 严格尾剥离：中间页脚/夹带正文的行/空行后的正文都不剥
        self.assertEqual(HA.strip_ask_footer("esc to cancel\nbody"), "esc to cancel\nbody")
        self.assertEqual(HA.strip_ask_footer("body\nesc to cancel   extra"), "body\nesc to cancel   extra")
        # 空行不是页脚，剥离到空行即停止
        self.assertEqual(HA.strip_ask_footer("body\n\nesc to cancel"), "body\n")
        self.assertEqual(HA.strip_ask_footer("body\nctrl+g edit/expand command"), "body")
        # 正文里提到 expand/ctrl+g 但不是页脚行的不能被剥
        self.assertEqual(HA.strip_ask_footer("body\nplease ctrl+g edit/expand now"),
                         "body\nplease ctrl+g edit/expand now")
        # ctrl+g/expand 与其它既有页脚变体都被认
        for line in (
            "ctrl+g edit/expand command", "ctrl+g edit/expand",
            "ctrl+g to edit in Vim", "tab to amend", "←/→ switch",
            "ctrl+x r to report unwanted prompt", "press enter to confirm or esc to cancel",
            "enter to select", "enter to submit", "space to toggle", "ctrl+r review",
            "  esc to cancel", "low", "high", "medium", "auto", "needs you",
        ):
            self.assertEqual(HA.strip_ask_footer("body\n" + line), "body", line)
        # 大小写不敏感；None/空输入
        self.assertEqual(HA.strip_ask_footer("body\nESC TO CANCEL"), "body")
        self.assertEqual(HA.strip_ask_footer(None), "")
        self.assertEqual(HA.strip_ask_footer(""), "")
        self.assertEqual(HA.strip_ask_footer("only footer\nctrl+r review"), "only footer")


class AnsiAndScreenTextTest(unittest.TestCase):
    def test_strip_ansi_parse_ansi_and_gray_hint(self):
        self.assertEqual(HA.strip_ansi("\x1b[31mred\x1b[0m plain"), "red plain")
        self.assertEqual(HA.strip_ansi(None), "")
        parsed = HA.parse_ansi_lines("\x1b[2;32mab\x1b[0m\ncd")
        self.assertEqual("".join(ch for ch, _st in parsed[0]), "ab")
        self.assertEqual(parsed[0][0][1], (True, ("std", 32)))
        self.assertEqual(parsed[1][0][1], (False, None))  # 跨行状态延续并在 reset 后恢复？
        # 独立验证：颜色跨行延续
        parsed2 = HA.parse_ansi_lines("\x1b[31ma\nb\x1b[0m")
        self.assertEqual(parsed2[0][0][1], (False, ("std", 31)))
        self.assertEqual(parsed2[1][0][1], (False, ("std", 31)))
        # apply_sgr 各种分支
        st = {"dim": False, "fg": None}
        HA.apply_sgr(st, "1;38;5;240")
        self.assertEqual(st, {"dim": False, "fg": ("256", 240)})
        HA.apply_sgr(st, "2;38;2;10;20;30")
        self.assertEqual(st, {"dim": True, "fg": ("rgb", 10, 20, 30)})
        HA.apply_sgr(st, "22;39")
        self.assertEqual(st, {"dim": False, "fg": None})
        HA.apply_sgr(st, "48;5;1;90")
        self.assertEqual(st, {"dim": False, "fg": ("std", 90)})
        # 灰色/暗色提示判定
        self.assertTrue(HA.style_is_gray_hint((True, None)))
        self.assertFalse(HA.style_is_gray_hint((False, None)))
        self.assertTrue(HA.style_is_gray_hint((False, ("std", 90))))
        self.assertFalse(HA.style_is_gray_hint((False, ("std", 31))))
        self.assertTrue(HA.style_is_gray_hint((False, ("256", 232))))
        self.assertTrue(HA.style_is_gray_hint((False, ("256", 250))))
        self.assertFalse(HA.style_is_gray_hint((False, ("256", 251))))
        self.assertTrue(HA.style_is_gray_hint((False, ("rgb", 100, 110, 105))))
        self.assertFalse(HA.style_is_gray_hint((False, ("rgb", 100, 130, 105))))
        self.assertFalse(HA.style_is_gray_hint((False, ("rgb", 200, 201, 202))))
        self.assertFalse(HA.style_is_gray_hint((False, ("other", 1))))
        self.assertEqual(HA.norm_box_text("\x1b[31m a b\tc \x1b[0m"), "abc")
        self.assertEqual(HA.norm_box_text(None), "")

    def test_placeholder_count_and_unrecognized_line(self):
        self.assertEqual(HA.placeholder_line_count("[Pasted text #1 +12 lines]"), 12)
        self.assertEqual(HA.placeholder_line_count("[Pasted text #1 +1 line]"), 1)
        self.assertEqual(HA.placeholder_line_count("[已粘贴 +3 行]"), 3)
        self.assertIsNone(HA.placeholder_line_count("no placeholder"))
        self.assertEqual(HA.unrecognized_line("error: Unrecognized command /foo"), "Unrecognized command /foo")
        self.assertEqual(HA.unrecognized_line("\x1b[31mUnrecognized command\x1b[0m x"),
                         "Unrecognized command x")
        self.assertEqual(HA.unrecognized_line("normal text"), "")
        long_line = "Unrecognized command " + "x" * 300
        self.assertEqual(len(HA.unrecognized_line(long_line)), 200)
        self.assertEqual(HA.unrecognized_line("Unrecognized command   "), "Unrecognized command")

    def test_box_rule_bottom_status_and_find_input_region(self):
        self.assertFalse(HA.is_box_rule_line(""))
        self.assertTrue(HA.is_box_rule_line("───"))
        self.assertTrue(HA.is_box_rule_line("  ──────────  "))
        self.assertTrue(HA.is_box_rule_line("------- end --------"))
        self.assertFalse(HA.is_box_rule_line("-- x --"))
        self.assertFalse(HA.is_box_rule_line("plain"))
        self.assertTrue(HA.is_bottom_status_line(""))
        self.assertTrue(HA.is_bottom_status_line("   "))
        self.assertTrue(HA.is_bottom_status_line("──────"))
        self.assertTrue(HA.is_bottom_status_line("status", lambda s: True))
        self.assertFalse(HA.is_bottom_status_line("status", lambda s: False))
        self.assertFalse(HA.is_bottom_status_line("status", None))
        def attr_err(_s):
            raise AttributeError("x")
        self.assertFalse(HA.is_bottom_status_line("status", attr_err))

        # composer_span 优先
        self.assertEqual(HA.find_input_region(["x"], composer_span=lambda lines: (0, 1)), (0, 1))
        # 带框线输入框
        boxed = ["───", "❯ hello", "───", "footer"]
        self.assertEqual(HA.find_input_region(boxed, composer_span=lambda l: None), (1, 2))
        # 编号选项不算输入框
        self.assertIsNone(HA.find_input_region(["───", "❯ 1. Yes", "───"], composer_span=lambda l: None))
        # 无框线兜底：❯ + 底部状态行（after_prompt_ok 在底部行返回 True）
        plain = ["output", "❯ prompt", "footer status"]
        self.assertEqual(HA.find_input_region(
            plain, composer_span=lambda l: None,
            after_prompt_ok=lambda line: line.strip().startswith("footer")), (1, 2))
        # > 历史引用不算
        self.assertIsNone(HA.find_input_region(
            ["output", "> quoted", "footer"], composer_span=lambda l: None,
            after_prompt_ok=lambda line: line.strip().startswith("footer")))
        # after_prompt_ok 缺失/抛 AttributeError 时回退到空行判断
        self.assertEqual(HA.find_input_region(
            ["output", "❯ prompt", "", " "], composer_span=lambda l: None), (1, 2))
        # AttributeError 时回退为“非空行不算停止”，直到行尾 -> (1, 3)
        self.assertEqual(HA.find_input_region(
            ["output", "❯ prompt", "status"], composer_span=lambda l: None,
            after_prompt_ok=attr_err), (1, 3))
        # 底部状态之后超过 12 个非空行不认
        many = ["output", "❯ prompt"] + [f"line{i}" for i in range(14)]
        self.assertIsNone(HA.find_input_region(
            many, composer_span=lambda l: None,
            after_prompt_ok=lambda line: line.startswith("line")))
        # 带框线但底部之后超过 12 个非空行不认
        self.assertIsNone(HA.find_input_region(
            ["───", "❯ hi", "───"] + [f"x{i}" for i in range(13)],
            composer_span=lambda l: None))

    def test_screen_input_details_text_and_emptiness(self):
        finder = lambda lines: (0, len(lines))
        self.assertEqual(HA.screen_input_details("plain", lambda l: None), None)
        self.assertIsNone(HA.screen_input_text("plain", lambda l: None))
        self.assertIsNone(HA.screen_input_visible_chars("plain", lambda l: None))
        self.assertFalse(HA.screen_input_is_empty("plain", lambda l: None))
        self.assertFalse(HA.screen_input_has_content("plain", lambda l: None))
        # 多行输入框
        screen = "❯ line1\nline2\nline3"
        d = HA.screen_input_details(screen, finder)
        self.assertEqual(d["text"], "line1 line2 line3")
        self.assertEqual("".join(ch for ch, _ in d["chars"]), "line1line2line3")
        self.assertEqual(HA.screen_input_text(screen, finder), "line1 line2 line3")
        # 只有空白/灰色提示 -> empty 且无内容
        gray = "❯ \x1b[2mhint\x1b[0m"
        self.assertTrue(HA.screen_input_is_empty(gray, finder))
        self.assertFalse(HA.screen_input_has_content(gray, finder))
        self.assertEqual([ch for ch, _ in HA.screen_input_visible_chars(gray, finder)], list("hint"))
        # 正常文字 -> 非空有内容
        normal = "❯ \x1b[2mh\x1b[0m real"
        self.assertFalse(HA.screen_input_is_empty(normal, finder))
        self.assertTrue(HA.screen_input_has_content(normal, finder))
        self.assertEqual([ch for ch, _ in HA.screen_input_visible_chars(normal, finder)],
                         list("hreal"))
        # 行首不是提示符 -> details 返回 None
        self.assertIsNone(HA.screen_input_details("no prompt", finder))

    def test_blocking_dialog_and_ready_prompt_callback_semantics(self):
        calls = []

        def cb(name, result):
            def f(x):
                calls.append((name, x))
                return result
            return f

        self.assertFalse(HA.screen_has_blocking_dialog("", cb("a", True), cb("q", True),
                                                       cb("u", True), cb("s", True),
                                                       cb("h", True)))
        self.assertEqual(calls, [])
        screen = "\x1b[31mplain\x1b[0m"
        calls.clear()
        self.assertTrue(HA.screen_has_blocking_dialog(
            screen, cb("active", True), cb("q", True), cb("u", True),
            cb("s", True), cb("h", True)))
        self.assertEqual(calls, [("active", "plain")])  # 短路且先 strip ANSI
        calls.clear()
        self.assertTrue(HA.screen_has_blocking_dialog(
            screen, cb("active", False), cb("q", True), cb("u", True),
            cb("s", True), cb("h", True)))
        self.assertEqual([c[0] for c in calls], ["active", "q"])
        calls.clear()
        self.assertFalse(HA.screen_has_blocking_dialog(
            screen, cb("active", False), cb("q", False), cb("u", False),
            cb("s", True), cb("h", True)))
        self.assertEqual([c[0] for c in calls], ["active", "q", "u", "s"])
        calls.clear()
        self.assertTrue(HA.screen_has_blocking_dialog(
            screen, cb("active", False), cb("q", False), cb("u", False),
            cb("s", False), cb("h", "yes")))
        self.assertEqual([c[0] for c in calls], ["active", "q", "u", "s", "h"])

        # screen_ready_prompt 短路顺序
        seq = []
        def mk(name, val):
            def f(*a):
                seq.append(name)
                return val
            return f
        self.assertFalse(HA.screen_ready_prompt("", mk("blk", True), mk("busy", True),
                                                mk("empty", True)))
        self.assertEqual(seq, [])
        self.assertFalse(HA.screen_ready_prompt("\x1b[31mx\x1b[0m", mk("blk", True),
                                                mk("busy", True), mk("empty", True)))
        self.assertEqual(seq, ["blk"])
        seq.clear()
        self.assertFalse(HA.screen_ready_prompt("\x1b[31mx\x1b[0m", mk("blk", False),
                                                mk("busy", True), mk("empty", True)))
        self.assertEqual(seq[0], "blk")
        self.assertTrue(HA.screen_ready_prompt("\x1b[31mx\x1b[0m", mk("blk", False),
                                               mk("busy", False), mk("empty", "yes")))


class PathTest(unittest.TestCase):
    def test_mask_local_urls_and_paths_in_with_injected_exists(self):
        def mask(s):
            return HA.mask_local_urls(s)

        self.assertNotIn("127.0.0.1", mask("x http://127.0.0.1:8765/api/sessions?x=1 y"))
        self.assertNotIn("localhost", mask("http://localhost:9000/x"))
        self.assertIn("https://example.com/a", mask("https://example.com/a"))
        self.assertEqual(mask(None), "")

        seen = []
        def exists(p):
            seen.append(p)
            return False
        text = 'see "/allowed/a b.txt" and cat "/x/y"; open /proj/foo.py 一下'
        out = HA.paths_in(text, ["/proj"], exists=exists)
        self.assertIn("/allowed/a b.txt", out)
        self.assertIn("/x/y", out)
        self.assertIn("/proj/foo.py", out)
        # 含中文且只有单斜杠的候选：exists False 跳过，True 保留
        self.assertEqual(HA.paths_in("打开 /命令替换一下", exists=lambda p: False), [])
        out2 = HA.paths_in("打开 /中文路径", exists=lambda p: True)
        self.assertEqual(out2, ["/中文路径"])
        # 无 exists 回调时默认保守跳过含中文单斜杠候选（不触文件系统）
        self.assertEqual(HA.paths_in("打开 /中文路径"), [])
        # 兜底抓取 ~/ 与绝对路径、去重、去尾部标点
        out3 = HA.paths_in("run ~/foo/bar and /abs/file.txt. and /abs/file.txt")
        self.assertIn("~/foo/bar", out3)
        self.assertIn("/abs/file.txt", out3)
        self.assertEqual(out3.count("/abs/file.txt"), 1)
        # 本机 URL 不会被当路径
        self.assertEqual(HA.paths_in("curl http://127.0.0.1:8765/api/x"), [])
        # 带空格前缀按前缀截取
        cwd = "/Users/me/My Project"
        out4 = HA.paths_in(f"open {cwd}/src/a.py 看一下 next {cwd}/b.txt", [cwd])
        self.assertIn(f"{cwd}/src/a.py", out4)
        self.assertIn(f"{cwd}/b.txt", out4)

    def test_under_with_injected_resolver(self):
        mapping = {"/a/b/c": Path("/a/b/c"), "/a/b": Path("/a/b"), "/a/bc": Path("/a/bc")}
        res = lambda p: mapping[p]
        self.assertTrue(HA.under("/a/b/c", "/a/b", res))
        self.assertTrue(HA.under("/a/b", "/a/b", res))
        self.assertFalse(HA.under("/a/bc", "/a/b", res))
        self.assertFalse(HA.under("/a/b", "/a/b/c", res))
        def raise_os(p):
            raise OSError("boom")
        self.assertFalse(HA.under("/a/b/c", "/a/b", raise_os))

    def test_cred_cmd_constant_matches_existing_rules(self):
        for s in ("security find-generic-password -w", "ANTHROPIC_AUTH_TOKEN=x",
                  ".credentials.json", "cat ~/.ssh/id_rsa", "env-foo.sh"):
            self.assertRegex(s, HA.CRED_CMD)
        self.assertIsNone(HA.CRED_CMD.search("ls /tmp/ok.txt"))


class HubIntegrationTest(unittest.TestCase):
    def test_hub_loads_hubapprove_via_load_module_and_wrappers_match(self):
        src = (util.ROOT / "hub").read_text(encoding="utf-8")
        self.assertIn('hubapprove = _load_module("hubapprove.py", "hubapprove")', src)
        self.assertNotIn("import hubapprove", src)
        install = (util.ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertGreaterEqual(install.count("hubapprove.py"), 2)
        old = dict(os.environ)
        tmp, env = util.isolated_env()
        os.environ.update({k: str(v) for k, v in env.items()})
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                h = util.load_hub(env)
                sample = ("Run this command?\n$ echo hi\n> 1. Yes, run command\n"
                          "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n"
                          "esc to cancel       auto · Gemini Helium · medium · ⚑ 1 needs you · alt+[ agents")
                self.assertEqual(h._strip_ask_footer(sample), HA.strip_ask_footer(sample))
                self.assertEqual(h._strip_ansi("\x1b[31mx\x1b[0m"), "x")
                self.assertEqual(h._mask_local_urls("http://127.0.0.1:1/api/x"),
                                 HA.mask_local_urls("http://127.0.0.1:1/api/x"))
                text = 'cat "/tmp/a b" /proj/file.py'
                self.assertEqual(h._paths_in(text, ["/proj"]),
                                 HA.paths_in(text, ["/proj"],
                                             exists=lambda p: Path(os.path.expanduser(p)).exists()))
                self.assertEqual(h._under("/a/b", "/a"),
                                 HA.under("/a/b", "/a",
                                          resolve=lambda x: Path(os.path.expanduser(x)).resolve()))
                self.assertEqual(h._norm_box_text("a b\n"), "ab")
                self.assertEqual(h._placeholder_line_count("[Pasted text #1 +5 lines]"), 5)
                self.assertEqual(h._unrecognized_line("x Unrecognized command y"), "Unrecognized command y")
                self.assertEqual(h._is_box_rule_line("────"), True)
                self.assertEqual(h._is_box_rule_line("plain"), False)
                screen = "out\n❯ hello\nfooter"
                self.assertEqual(h._find_input_region(screen.splitlines()),
                                 HA.find_input_region(
                                     screen.splitlines(),
                                     composer_span=lambda l: h.hubstate.composer_span(l),
                                     after_prompt_ok=lambda l: h.hubstate._after_prompt_ok(l)))
                self.assertEqual(h._screen_input_text(screen),
                                 HA.screen_input_text(screen, h._find_input_region))
                self.assertEqual(h._screen_input_details(screen),
                                 HA.screen_input_details(screen, h._find_input_region))
                self.assertEqual(h._screen_input_is_empty(screen),
                                 HA.screen_input_is_empty(screen, h._find_input_region))
                self.assertEqual(h._screen_input_has_content(screen),
                                 HA.screen_input_has_content(screen, h._find_input_region))
                self.assertEqual(h._screen_has_blocking_dialog(screen),
                                 HA.screen_has_blocking_dialog(
                                     screen,
                                     h.hubstate.has_active_dialog,
                                     h.hubstate.question_dialog,
                                     h.hubstate.unread_dialog,
                                     h.hubstate.has_session_input,
                                     h.hubstate.has_active_prompt_hint))
                self.assertEqual(h._screen_ready_prompt(screen),
                                 HA.screen_ready_prompt(
                                     screen, h._screen_has_blocking_dialog,
                                     lambda s: h.hubstate.has_busy_status(s),
                                     h._screen_input_is_empty))
        finally:
            os.environ.clear()
            os.environ.update(old)
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
