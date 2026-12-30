"""v2.5 C5-step5a：纯消息投递决策模块 hubdeliver.py 测试。"""
import ast
import contextlib
import io
import os
import unittest

import util

HD = util.load_module(util.ROOT / "hubdeliver.py")


class PurityTest(unittest.TestCase):
    def test_hubdeliver_is_pure_no_io_lock_subprocess_or_hub_import(self):
        src = (util.ROOT / "hubdeliver.py").read_text(encoding="utf-8")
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
            self.assertFalse(hasattr(HD, attr), attr)


class DecideTest(unittest.TestCase):
    def test_non_queued_and_unsent_semantics(self):
        for st in ("delivered", "failed", "sending", "waiting", "", None):
            e = {"status": st, "sent_ts": 100, "input_pending": True}
            self.assertEqual(HD.decide(e, "idle", 999, True), "skip")
        e = {"status": "queued"}
        self.assertEqual(HD.decide(e, "idle", 0, False), "send")
        self.assertEqual(HD.decide(e, "idle", 0, True), "send")  # 从未发送过，found 也不算送达
        for st in ("menu", "quota", "ask", "busy", None):
            self.assertEqual(HD.decide(e, st, 0, False), "wait")
        # sent_ts 为假值（0/空）仍按未发送处理
        for fake in (0, 0.0, "", None):
            self.assertEqual(HD.decide({"status": "queued", "sent_ts": fake}, "idle", 99, True),
                             "send")
        # 缺 status 等同非 queued -> skip（保持字典 get 语义）
        self.assertEqual(HD.decide({}, "idle", 0, False), "skip")

    def test_found_and_input_stuck_boundaries(self):
        base = {"status": "queued", "sent_ts": 100}
        # found 优先于 input_pending/enter_stuck 与确认窗口
        self.assertEqual(HD.decide(dict(base, input_pending=True, enter_stuck=True),
                                   "menu", 101, True, confirm_sec=30, max_tries=3), "delivered")
        for flags in ({"input_pending": True}, {"enter_stuck": True},
                      {"input_pending": True, "enter_stuck": True}):
            e = dict(base, **flags)
            self.assertEqual(HD.decide(e, "idle", 999, False, 0, 99), "wait")
            self.assertEqual(HD.decide(e, "menu", 999, False, 0, 99), "wait")
        # 无标记时正常判定
        self.assertEqual(HD.decide(dict(base, input_pending=False, enter_stuck=False),
                                   "idle", 130, False, 30, 3), "send")

    def test_confirm_window_sending_recovered_and_tries(self):
        e = {"status": "queued", "sent_ts": 100}
        # now - since < confirm_sec 等待；边界相等进入后续判断
        self.assertEqual(HD.decide(e, "idle", 129, False, 30, 3), "wait")
        self.assertEqual(HD.decide(e, "idle", 130, False, 30, 3), "send")
        # sending_recovered_at 取两者最大值
        e2 = dict(e, sending_recovered_at=200)
        self.assertEqual(HD.decide(e2, "idle", 229, False, 30, 3), "wait")
        self.assertEqual(HD.decide(e2, "idle", 230, False, 30, 3), "send")
        # sending_recovered_at 非法时回退 sent_ts
        e3 = dict(e, sending_recovered_at="bad")
        self.assertEqual(HD.decide(e3, "idle", 129, False, 30, 3), "wait")
        self.assertEqual(HD.decide(e3, "idle", 130, False, 30, 3), "send")
        # sent_ts 为数字字符串可用；非法 sent_ts 保持原异常
        self.assertEqual(HD.decide(dict(e, sent_ts="100"), "idle", 130, False, 30, 3), "send")
        with self.assertRaises(ValueError):
            HD.decide(dict(e, sent_ts="bad"), "idle", 130, False, 30, 3)
        # tries 达上限 -> failed；未达上限按 status
        for tries in (3, 4):
            self.assertEqual(HD.decide(dict(e, tries=tries), "idle", 130, False, 30, 3),
                             "failed")
            self.assertEqual(HD.decide(dict(e, tries=tries), "menu", 130, False, 30, 3),
                             "failed")
        for tries in (0, 1, 2):
            self.assertEqual(HD.decide(dict(e, tries=tries), "idle", 130, False, 30, 3),
                             "send")
            self.assertEqual(HD.decide(dict(e, tries=tries), "menu", 130, False, 30, 3),
                             "wait")
        # 自定义 max_tries / confirm_sec=0
        self.assertEqual(HD.decide(dict(e, tries=1), "idle", 130, False, 0, 1), "failed")
        self.assertEqual(HD.decide(dict(e, tries=0), "idle", 130, False, 0, 1), "send")
        # 不修改 entry
        orig = dict(e, tries=1)
        snapshot = dict(orig)
        HD.decide(orig, "idle", 130, False, 30, 3)
        self.assertEqual(orig, snapshot)

    def test_decide_signature_defaults(self):
        # 默认 confirm_sec=30.0, max_tries=3
        e = {"status": "queued", "sent_ts": 100, "tries": 3}
        self.assertEqual(HD.decide(e, "idle", 129, False), "wait")
        self.assertEqual(HD.decide(e, "idle", 130, False), "failed")


class MarkerAndSlashTest(unittest.TestCase):
    def test_marker_short_code_exact(self):
        self.assertEqual(HD.marker({"id": "abcdefghi"}), "#abcdef")
        self.assertEqual(HD.marker({"id": "abc"}), "#abc")
        self.assertEqual(HD.marker({"id": ""}), "#")
        self.assertEqual(HD.marker({"id": "中文编号xyz"}), "#中文编号xy")
        with self.assertRaises(KeyError):
            HD.marker({})

    def test_direct_slash_message_predicate_and_regex(self):
        calls = []

        def yes(entry):
            calls.append(entry)
            return True

        e = {"text": "/help"}
        self.assertTrue(HD.direct_slash_message(e, yes))
        self.assertEqual(calls, [e])
        self.assertFalse(HD.direct_slash_message({"text": "/help"}, False))
        self.assertTrue(HD.direct_slash_message({"text": "/help"}, True))
        self.assertTrue(HD.direct_slash_message({"text": "/help"}, lambda e: "yes"))

        for text in ("/help", "/model gpt", "/a:b_c.d-e arg", "/A", "/x y z",
                     "/a \u4e2d\u6587", "/a\tb"):
            self.assertTrue(HD.direct_slash_message({"text": text}, True), repr(text))
        for text in ("/", "/1", "/1abc", " /help", "help", "/a/b", "/a?b",
                     "/a\u4e2d", "/a\nb", "/a\rb", "/a b\nc", "", None, 123):
            self.assertFalse(HD.direct_slash_message({"text": text}, True), repr(text))
        self.assertFalse(HD.direct_slash_message({"text": "/a\nb"}, True))
        # 谓词为假时不应因非法 text 访问而报错（短路语义）
        self.assertFalse(HD.direct_slash_message({"text": 123}, lambda e: False))

    def test_marker_outside_input_pure_injection(self):
        seen = {}
        entry = {"id": "abcdefXYZ"}

        def strip(s):
            seen["strip"] = s
            return s

        def finder(lines):
            seen["lines"] = list(lines)
            return tuple(seen["area"]) if seen.get("area") is not None else None

        seen["area"] = None
        self.assertIsNone(HD.marker_outside_input("x", {}, strip, finder))  # 认不出输入框不调 marker
        seen["area"] = (1, 2)
        screen = "top #abcdef\ninput area\nbottom"
        self.assertTrue(HD.marker_outside_input(screen, entry, strip, finder))
        self.assertEqual(seen["strip"], screen)
        self.assertEqual(seen["lines"], screen.splitlines())
        # 只留在输入框里 -> False
        screen2 = "top\n#abcdef inside input\nbottom"
        self.assertFalse(HD.marker_outside_input(screen2, entry, strip, finder))
        # 输入框在开头/末尾
        seen["area"] = (0, 1)
        self.assertTrue(HD.marker_outside_input("input\n#abcdef", entry, strip, finder))
        seen["area"] = (2, 3)
        self.assertTrue(HD.marker_outside_input("#abcdef\na\ninput", entry, strip, finder))
        with self.assertRaises(KeyError):
            HD.marker_outside_input("x", {}, strip, lambda lines: (0, 1))


class HubIntegrationTest(unittest.TestCase):
    def test_hub_loads_via_load_module_and_wrappers_match(self):
        src = (util.ROOT / "hub").read_text(encoding="utf-8")
        self.assertIn('hubdeliver = _load_module("hubdeliver.py", "hubdeliver")', src)
        self.assertNotIn("import hubdeliver", src)
        self.assertIn("hubdeliver.py", (util.ROOT / "install.sh").read_text(encoding="utf-8"))
        old = dict(os.environ)
        tmp, env = util.isolated_env()
        os.environ.update({k: str(v) for k, v in env.items()})
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                h = util.load_hub(env)
                e = {"status": "queued", "sent_ts": 100, "tries": 2, "input_pending": False,
                     "enter_stuck": False, "id": "abcdef123", "text": "/help"}
                for status in ("idle", "menu", "quota"):
                    for now in (129, 130, 200):
                        for found in (True, False):
                            self.assertEqual(
                                h.decide(e, status, now, found, 30, 3),
                                HD.decide(e, status, now, found, 30, 3))
                self.assertEqual(h._marker(e), HD.marker(e))
                self.assertIsNone(h._marker_outside_input("plain", e))
                self.assertEqual(
                    h._marker_outside_input("plain", e),
                    HD.marker_outside_input("plain", e, h._strip_ansi, h._find_input_region))
                # 非核实消息不是直接斜杠命令；注入谓词后与 hubdeliver 一致
                self.assertFalse(h._direct_slash_message(e))
                old_pred = h._is_user_message
                try:
                    h._is_user_message = lambda entry: entry.get("source") == "panel"
                    entry = {"source": "panel", "text": "/help"}
                    self.assertTrue(h._direct_slash_message(entry))
                    self.assertEqual(h._direct_slash_message(entry),
                                     HD.direct_slash_message(entry, lambda x: x.get("source") == "panel"))
                    entry2 = {"source": "panel", "text": "/a\nb"}
                    self.assertFalse(h._direct_slash_message(entry2))
                    self.assertEqual(h._direct_slash_message(entry2),
                                     HD.direct_slash_message(entry2, lambda x: x.get("source") == "panel"))
                finally:
                    h._is_user_message = old_pred
        finally:
            os.environ.clear()
            os.environ.update(old)
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
