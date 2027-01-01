"""#426 桌面 WKWebView 输入框：所有 textarea/文字类 input（含对话框和动态生成）关闭自动大写、纠错、拼写。"""
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
TEXT_TYPES = {"", "text", "search", "email", "url", "tel", "password"}


def _type_of(tag):
    m = re.search(r'\btype=["\']?([^"\'\s>]+)', tag)
    return m.group(1).strip().lower() if m else ""


class InputAttrs426Test(unittest.TestCase):
    def test_static_and_template_text_inputs_have_safe_attrs(self):
        bad = []
        count = 0
        for m in re.finditer(r"<(input|textarea)\b[^>]*>", HTML):
            tag = m.group(0)
            if m.group(1) == "input" and _type_of(tag) not in TEXT_TYPES:
                continue
            count += 1
            for attr in ('autocorrect="off"', 'autocapitalize="off"', 'spellcheck="false"'):
                if attr not in tag:
                    bad.append((HTML[:m.start()].count("\n") + 1, attr, tag[:120]))
        self.assertGreaterEqual(count, 30)
        self.assertEqual(bad, [])

    def test_unified_dynamic_input_guard(self):
        for token in ("function markSafeInput(el)", "function markSafeInputs(root)", "function initSafeInputs()",
                      "MutationObserver", 'attributeFilter: ["type"]', 'addEventListener("focusin"',
                      'addEventListener("pointerdown"', "initSafeInputs();"):
            self.assertIn(token, HTML, token)
        # 复制回退临时创建的 textarea 也要补
        copy_fn = HTML.split("async function ptyCopyText(sel, term)", 1)[1].split("function ptyCopySelectionEvent", 1)[0]
        self.assertIn('document.createElement("textarea")', copy_fn)
        for attr in ('ta.setAttribute("autocorrect", "off")', 'ta.setAttribute("autocapitalize", "off")',
                     'ta.setAttribute("spellcheck", "false")'):
            self.assertIn(attr, copy_fn)

    def test_dynamic_and_ime_enter_in_real_chrome(self):
        if not shutil.which("node"):
            self.skipTest("没有 node")
        chrome = util.chrome_path()
        if not chrome.exists():
            self.skipTest("没有 Google Chrome")
        env = dict(os.environ, CHROME_BIN=str(chrome))
        r = subprocess.run(["node", str(ROOT / "tests" / "browser" / "accept_426_inputs.js")],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("5/5 项通过", r.stdout)


if __name__ == "__main__":
    unittest.main()
