"""#331 v1.5.0 方案 C 前端契约：xterm 静态引用、默认终端、连接/竞态/接管/只读/降级、剪贴板与图片粘贴、文案。"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
EN = json.loads((ROOT / "lang" / "en.json").read_text(encoding="utf-8"))
HAN = re.compile("[\u4e00-\u9fff]")


class PtyUiContractTest(unittest.TestCase):
    def test_xterm_assets_referenced_and_scripts_ordered(self):
        self.assertIn('<link rel="stylesheet" href="/static/xterm/xterm.css">', HTML)
        scripts = [HTML.find('/static/xterm/xterm.js'), HTML.find('/static/xterm/addon-fit.js')]
        self.assertEqual(len(re.findall(r'<script[^>]+src="/static/xterm/xterm\.js"></script>', HTML)), 1)
        self.assertEqual(len(re.findall(r'<script[^>]+src="/static/xterm/addon-fit\.js"></script>', HTML)), 1)
        self.assertTrue(0 <= scripts[0] < scripts[1], scripts)

    def test_default_view_is_term_and_old_choices_respected(self):
        self.assertIn("let storedViewPref", HTML)
        self.assertIn("localStorage.viewMode", HTML)
        self.assertRegex(HTML, r'let viewMode = \(storedViewPref === "chat" \|\| storedViewPref === "raw"\) \? storedViewPref : "term";')
        # 保留 chat/raw 切换并增加终端按钮（项目页 + 大总管页）
        for call in ("setView('chat')", "setView('raw')", "setView('term')",
                     "setHqView('chat')", "setHqView('raw')", "setHqView('term')"):
            self.assertIn(call, HTML)

    def test_connection_lifecycle_and_race_guard(self):
        self.assertIn("ptyConnSeq", HTML)
        self.assertIn("ptyStop()", HTML)
        self.assertIn("ptyEnsureOpen", HTML)
        self.assertIn('fetchT("/api/pty/ticket"', HTML)
        self.assertIn('JSON.stringify({project, name})', HTML)
        self.assertIn('new WebSocket(url)', HTML)
        self.assertIn('/api/pty?ticket=', HTML)
        self.assertIn('&cols=${cols}&rows=${rows}', HTML)
        self.assertIn('if (takeover) url += "&takeover=1";', HTML)
        # 切视图/切会话先关旧连接和观察器
        self.assertRegex(HTML, r"function setView\(m\) \{[\s\S]*?ptyStop\(\)[\s\S]*?drawScreen\(\);")
        self.assertRegex(HTML, r"function setHqView\(m\) \{[\s\S]*?ptyStop\(\)[\s\S]*?drawHqScreen\(\);")
        self.assertRegex(HTML, r"function ptyCloseTransport\(\) \{[\s\S]*?ws\.close\(1000\)[\s\S]*?ptyRo\.disconnect\(\)")
        self.assertIn("ptyConnSeq++", HTML)
        self.assertRegex(HTML, r"if \(seq !== ptyConnSeq")
        self.assertIn("ResizeObserver", HTML)
        self.assertIn("FitAddon", HTML)
        self.assertRegex(HTML, r"setTimeout\(\(\) => ptyFitNow\(ptyConnSeq\), 100\)")
        self.assertIn('JSON.stringify({type: "resize", cols, rows})', HTML)
        # 返工 #333：JSON 解析后再核对目标/视图
        self.assertIn('if (mySeq !== screenSeq || target !== sel || projectNow !== CUR_PROJECT || ptyEffectiveMode() === "term") return;', HTML)

    def test_conflict_takeover_taken_over_readonly_and_fallback(self):
        for token in ("conflict", "taken_over", "readonly", "4009", "ready", "exit"):
            self.assertIn(token, HTML)
        self.assertIn("该会话已在别处打开，点击「接管」后可在此窗口继续操作", HTML)
        self.assertIn("该会话已在另一窗口接管", HTML)
        self.assertIn("大总管已暂停，当前为只读", HTML)
        self.assertIn("接管", HTML)
        self.assertIn("重新接管", HTML)
        self.assertIn("function ptyTakeoverClick", HTML)
        self.assertIn("takeover", HTML)
        self.assertIn("ptyReadonly", HTML)
        self.assertIn("function ptyFallback", HTML)
        self.assertIn("function ptyLegacyFallback", HTML)
        self.assertIn('ptyEffectiveMode()', HTML)
        self.assertRegex(HTML, r"if \(!PTY_SCRIPTS_OK \|\| ptyInfoCache\.state === \"old\"\)|if \(!PTY_SCRIPTS_OK\)")
        self.assertIn("终端暂不可用，已切回原始屏幕", HTML)
        self.assertIn("终端连接失败，已切回原始屏幕", HTML)
        self.assertIn("当前系统不支持内嵌终端，已切回原始屏幕", HTML)
        self.assertIn('id="termHint"', HTML)
        self.assertIn('id="hqTermHint"', HTML)
        self.assertIn('id="termWrap"', HTML)
        self.assertIn('id="hqTermWrap"', HTML)
        # 返工 #333：readonly false 要恢复可写并清只读条；超时/构造异常走 fallback；单项目空 project 允许接管
        self.assertIn("const ro = m.readonly !== false;", HTML)
        self.assertIn("ptyClearReadonlyNotice(home)", HTML)
        self.assertIn("PTY_CONNECT_TIMEOUT", HTML)
        self.assertIn("ptyArmTimeout", HTML)
        self.assertIn("终端连接超时，已切回原始屏幕", HTML)
        self.assertIn("try { created = ptyCreateTerminal(home, cols, rows); } catch (err)", HTML)
        self.assertNotIn("!ptyTarget.project", HTML)
        self.assertRegex(HTML, r"function applyViewMode\(m, home\) \{[\s\S]*?ptyFailKey = \"\"")
        self.assertRegex(HTML, r"function applyViewMode\(m, home\) \{[\s\S]*?if \(mode === \"term\"\) \{ screenSeq\+\+;")
        self.assertRegex(HTML, r"function applyViewMode\(m, home\) \{[\s\S]*?if \(mode === \"term\"\) \{ hqSeq\+\+;")
        self.assertRegex(HTML, r"function setView\(m\) \{\s*return applyViewMode\(m, false\);")
        self.assertRegex(HTML, r"function setHqView\(m\) \{\s*return applyViewMode\(m, true\);")

    def test_terminal_theme_ime_clipboard_image_paste(self):
        self.assertIn("PTY_THEME_LIGHT", HTML)
        self.assertIn("PTY_THEME_DARK", HTML)
        self.assertIn("term.options.theme = ptyTheme()", HTML)
        self.assertIn("prefers-color-scheme: dark", HTML)
        for color in ("brightBlack", "brightRed", "brightGreen", "brightYellow",
                      "brightBlue", "brightMagenta", "brightCyan", "brightWhite"):
            self.assertGreaterEqual(HTML.count(color + ":"), 2, color)
        self.assertIn("term.onData", HTML)
        self.assertIn("new TextEncoder().encode", HTML)
        self.assertIn('ws.binaryType = "arraybuffer"', HTML)
        self.assertIn("const enc = new TextEncoder().encode(String(text));", HTML)
        self.assertIn("ptyWs.send(enc);", HTML)
        # xterm 自己处理 IME/键盘：全局确认键转发遇到终端焦点直接放行
        self.assertIn('ae.closest(".term-host")', HTML)
        # Cmd+C / Ctrl+Shift+C 有选区时复制并保持终端焦点
        self.assertIn("function ptyHostKeydown", HTML)
        self.assertIn("e.metaKey", HTML)
        self.assertIn("e.ctrlKey && e.shiftKey", HTML)
        self.assertIn("navigator.clipboard.writeText(sel)", HTML)
        self.assertIn("ptyTerm.focus()", HTML)
        # 粘贴图片走 /api/upload，再以文本写入 PTY；只读时不发请求不上传，上传完成核对原 WS 身份
        self.assertIn("function ptyHostPaste", HTML)
        self.assertIn('fetchT("/api/upload"', HTML)
        self.assertIn("ptyWriteText(paths.join(\" \") + \" \")", HTML)
        self.assertIn("if (ptyReadonly) return;  // 只读时不发请求、不上传", HTML)
        self.assertIn("if (ptyReadonly || !ws || ptyWs !== ws) return;", HTML)
        # 输出路径：收到的字节以 Uint8Array 交给 ptyWriteFiltered，过滤后仍按字节写进 term，不能先当文本解码
        self.assertIn("if (u8) { ptyWriteFiltered(ptyTerm, u8); return; }", HTML)
        self.assertIn("ptyWriteFiltered(ptyTerm, new Uint8Array(buf))", HTML)
        self.assertRegex(HTML, r"function ptyWriteFiltered\(term, u8\) \{[\s\S]*?term\.write\(u8\);")
        # 复制被拒要有轻量提示
        self.assertIn("navigator.clipboard.writeText(sel).catch(failCopy)", HTML)
        self.assertIn('toast(tr("复制失败，请手动选择"))', HTML)

    def test_pty_filtered_output_preserves_split_utf8_bytes(self):
        start = HTML.index("function ptyWriteFiltered")
        end = HTML.index("function ptyOnClose", start)
        func = HTML[start:end]
        self.assertIn("term.write(u8)", func)
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="pty-ui-out-", dir=str(util.TMPBASE)))
        try:
            js = tmp / "pty-out.js"
            js.write_text(
                "const funcSrc = " + repr(func) + ";\n"
                "let ptyMouseSgr = false, ptyMouseSuppressed = false;\n"
                "eval(funcSrc);\n"
                "const written = [];\n"
                "const term = { write(x) { written.push(x); } };\n"
                "const bytes = new TextEncoder().encode('中');\n"
                "if (bytes.length !== 3) throw new Error('unexpected utf8 len ' + bytes.length);\n"
                "ptyWriteFiltered(term, bytes.slice(0, 2));\n"
                "ptyWriteFiltered(term, bytes.slice(2));\n"
                "if (written.length !== 2) throw new Error('expected two writes');\n"
                "if (!written.every(x => x instanceof Uint8Array)) throw new Error('written value is not Uint8Array');\n"
                "const got = new Uint8Array(written.reduce((n, x) => n + x.length, 0));\n"
                "let off = 0; for (const x of written) { got.set(x, off); off += x.length; }\n"
                "if (got.length !== bytes.length || !got.every((b, i) => b === bytes[i])) throw new Error('bytes changed: ' + Array.from(got));\n"
                "console.log('OK');\n", encoding="utf-8")
            r = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("OK", r.stdout)
        finally:
            util.safe_rmtree(tmp)

    def test_new_ui_strings_have_english(self):
        keys = [
            "接管", "重新接管",
            "该会话已在别处打开，点击「接管」后可在此窗口继续操作",
            "该会话已在另一窗口接管",
            "大总管已暂停，当前为只读",
            "终端暂不可用，已切回原始屏幕",
            "终端连接失败，已切回原始屏幕",
            "终端连接已关闭，已切回原始屏幕",
            "当前系统不支持内嵌终端，已切回原始屏幕",
            "终端连接超时，已切回原始屏幕",
        ]
        for k in keys:
            self.assertIn(k, HTML, k)
            self.assertTrue(EN.get(k), k)
            self.assertNotRegex(EN[k], HAN, k)

    def test_inline_script_parses(self):
        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertGreaterEqual(len(scripts), 3)
        inline = scripts[-1]
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="pty-ui-js-", dir=str(util.TMPBASE)))
        try:
            p = tmp / "ui-inline.js"
            p.write_text(inline, encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        finally:
            util.safe_rmtree(tmp)

    def test_install_lists_hubpty_and_static_xterm(self):
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("hubpty.py", install)
        self.assertIn("static/xterm", install)


if __name__ == "__main__":
    unittest.main()
