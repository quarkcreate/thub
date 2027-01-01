"""v1.6.0 前端：3 个离线 xterm 插件、Cmd+K 命令面板 + Cmd+1..9、ptyTermCache LRU 残影缓存、英文文案。"""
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


class V160UiTest(unittest.TestCase):
    def test_three_offline_addons_loaded_after_fit_before_main(self):
        for name in ("addon-web-links.js", "addon-search.js", "addon-webgl.js"):
            tag = f'<script src="/static/xterm/{name}"></script>'
            self.assertEqual(HTML.count(tag), 1, name)
        order = [HTML.find('/static/xterm/xterm.js'), HTML.find('/static/xterm/addon-fit.js'),
                 HTML.find('/static/xterm/addon-web-links.js'), HTML.find('/static/xterm/addon-search.js'),
                 HTML.find('/static/xterm/addon-webgl.js'), HTML.find("<script>")]
        self.assertTrue(all(0 <= x for x in order) and order == sorted(order), order)
        self.assertNotRegex(HTML, r'<script[^>]+src="https?://')
        # 离线插件存在
        for name in ("addon-web-links.js", "addon-search.js", "addon-webgl.js"):
            self.assertTrue((ROOT / "static" / "xterm" / name).is_file(), name)

    def test_web_links_restrict_http_https_only(self):
        self.assertIn("function ptySafeHttpUrl(uri)", HTML)
        safe = HTML.split("function ptySafeHttpUrl(uri)", 1)[1].split("function ptyOpenExternalLink", 1)[0]
        self.assertIn("new URL(String(uri || \"\"))", safe)
        self.assertIn('u.protocol !== "http:" && u.protocol !== "https:"', safe)
        self.assertIn("return u.href", safe)
        open_fn = HTML.split("function ptyOpenExternalLink(uri)", 1)[1].split("function ptyDisposeWebgl", 1)[0]
        self.assertIn("ptySafeHttpUrl(uri)", open_fn)
        self.assertIn('window.open(safe, "_blank", "noopener,noreferrer")', open_fn)
        self.assertIn("w.opener = null", open_fn)
        self.assertIn("window.WebLinksAddon && window.WebLinksAddon.WebLinksAddon", HTML)
        self.assertIn("new window.WebLinksAddon.WebLinksAddon((ev, uri) => {", HTML)
        self.assertIn("ptyOpenExternalLink(uri);", HTML)
        self.assertNotIn("javascript:", HTML)

    def test_search_addon_and_floating_bar(self):
        self.assertIn("window.SearchAddon && window.SearchAddon.SearchAddon", HTML)
        self.assertIn("new window.SearchAddon.SearchAddon()", HTML)
        self.assertIn("function ptySearchOpenBar(home)", HTML)
        self.assertIn("function ptySearchClose(returnFocus)", HTML)
        self.assertIn("function ptySearchRun(forward)", HTML)
        self.assertIn("ptySearchAddon.findNext(q, {caseSensitive: false, incremental: true})", HTML)
        self.assertIn("ptySearchAddon.findPrevious(q, {caseSensitive: false, incremental: true})", HTML)
        self.assertIn('id="termSearchBar"', HTML)
        for i in ("termSearchInput", "termSearchPrev", "termSearchNext", "termSearchClose"):
            self.assertIn(f'id="{i}"', HTML)
        bar = HTML.split('id="termSearchBar"', 1)[1].split("</div>", 1)[0]
        self.assertIn('placeholder="搜索终端"', bar)
        self.assertIn(">↑</button>", bar)
        self.assertIn(">↓</button>", bar)
        self.assertIn(">✕</button>", bar)
        # Cmd+F 非 Mac Ctrl+F；Esc 关闭并回到终端焦点
        glob = HTML.split('document.addEventListener("keydown", e => {', 1)[-1] if False else HTML
        self.assertIn('const mac = platformIsMac(PLATFORM);', glob)
        self.assertIn('const mod = mac ? (e.metaKey && !e.ctrlKey && !e.altKey) : (e.ctrlKey && !e.metaKey && !e.altKey);', glob)
        self.assertIn('if (lk === "f") {', glob)
        self.assertIn("if (otherDialog || cmdPaletteOpen || !ptyTerm || !ptySearchAddon) return;", glob)
        self.assertIn("ptySearchOpenBar(ptyTarget ? ptyTarget.home : HOME_VIEW);", glob)
        inp = HTML.split('const inp = $("termSearchInput");', 1)[1].split("const prev = $(\"termSearchPrev\")", 1)[0]
        self.assertIn('if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); ptySearchClose(true); return; }', inp)
        self.assertIn("ptySearchClose(true)", HTML)
        # 全局确认键转发必须排除整个搜索条（含空输入框）并计入 overlayOpen，Esc 从搜索条任意位置关闭并回终端焦点
        fwd = HTML.split('document.addEventListener("keydown", e => {\n  if (!e.isTrusted || e.keyCode === 229) return;', 1)[1].split("}, true);", 1)[0]
        self.assertIn('if (ae && ae.closest && (ae.closest("#termSearchBar") || ae.closest(".term-search"))) return;', fwd)
        self.assertIn('"slashPop", "termSearchBar"', fwd)
        self.assertIn('|| !!document.querySelector("#drawer.open")', fwd)
        bar_init = HTML.split("function ptyInitSearchBar()", 1)[1].split("const inp = $(\"termSearchInput\")", 1)[0]
        self.assertIn('bar.addEventListener("keydown", e => {', bar_init)
        self.assertIn('if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); ptySearchClose(true); }', bar_init)
        close_fn = HTML.split("function ptySearchClose(returnFocus)", 1)[1].split("function ptyInitSearchBar", 1)[0]
        self.assertIn("if (returnFocus && ptyTerm) { try { ptyTerm.focus(); } catch (e) {} }", close_fn)

    def test_webgl_addon_dispose_fallback(self):
        self.assertIn("window.WebglAddon.WebglAddon", HTML)
        self.assertIn("new window.WebglAddon.WebglAddon()", HTML)
        self.assertIn("function ptyDisposeWebgl(addon)", HTML)
        self.assertIn("function ptyTryWebgl(term)", HTML)
        wg = HTML.split("function ptyTryWebgl(term)", 1)[1].split("function ptySnapshotTerminal", 1)[0]
        self.assertIn("term.loadAddon(addon)", wg)
        self.assertIn("try {", wg)
        self.assertIn("catch (err) {", wg)
        self.assertIn("typeof addon.onContextLoss === \"function\"", wg)
        # 行为：第一次上下文丢失释放旧 addon 并重试一次；第二次释放后不再重试，退回 DOM
        node = shutil.which("node")
        if node:
            webgl_block = HTML[HTML.index("function ptyDisposeWebgl(addon)"):HTML.index("function ptySnapshotTerminal(term)")]
            js = """
const fs = require("fs"), vm = require("vm");
globalThis.window = globalThis;
globalThis.localStorage = {};
globalThis.document = {getElementById: () => null};
const loaded = [];
class FakeAddon {
  constructor() { this.disposed = false; this.loss = null; loaded.push(this); }
  dispose() { this.disposed = true; }
  onContextLoss(fn) { this.loss = fn; }
  clearTextureAtlas() {}
}
window.WebglAddon = {WebglAddon: FakeAddon};
globalThis.ptyWebglAddon = null;
globalThis.ptyConnSeq = 7;
let refreshes = 0, redraws = 0;
const term = {rows: 3, _webglDisabled: false, _webglLosses: 0,
  loadAddon(a) { this.addon = a; }, refresh() { refreshes++; }};
globalThis.ptyTerm = term;
globalThis.ptyScheduleRedraw = () => { redraws++; };
vm.runInThisContext(fs.readFileSync(0, "utf8"), {filename: "ui-webgl.js"});
ptyTryWebgl(term);
const a1 = loaded[0];
const start = {n: loaded.length, addon: globalThis.ptyWebglAddon === a1, cb: !!(a1 && typeof a1.loss === "function")};
a1.loss();
const after1 = {n: loaded.length, disposed: a1.disposed, disabled: !!term._webglDisabled, losses: term._webglLosses,
  retried: loaded.length === 2 && globalThis.ptyWebglAddon === loaded[1], refresh: refreshes, redraws};
const a2 = loaded[1];
a2.loss();
const after2 = {n: loaded.length, disposed: a2.disposed, disabled: !!term._webglDisabled, losses: term._webglLosses,
  fallbackDom: globalThis.ptyWebglAddon === null, refresh: refreshes, redraws};
const ok = start.addon && start.cb && after1.n === 2 && after1.disposed && !after1.disabled && after1.losses === 1 &&
  after1.retried && after1.refresh >= 1 && after1.redraws === 1 &&
  after2.n === 2 && after2.disposed && after2.disabled && after2.losses === 2 &&
  after2.fallbackDom && after2.refresh >= 2 && after2.redraws === 2;
console.log(JSON.stringify({ok, start, after1, after2}));
process.exit(ok ? 0 : 1);
"""
            r = subprocess.run([node, "-e", js], input=webgl_block, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('"ok":true', r.stdout)
        disp = HTML.split("function ptyDisposeWebgl(addon)", 1)[1].split("function ptyTryWebgl", 1)[0]
        self.assertIn("addon.dispose()", disp)
        self.assertIn("ptyWebglAddon = null", disp)
        self.assertIn("ptyTryWebgl(term);", HTML)
        # 终端连接关闭时也释放 webgl addon
        close = HTML.split("function ptyCloseTransport()", 1)[1].split("function ptyStop()", 1)[0]
        self.assertIn("ptyWebglAddon.dispose()", close)

    def test_command_palette_dom_actions_fuzzy_and_xss_escape(self):
        self.assertIn('<dialog id="cmdPalette" aria-label="命令面板">', HTML)
        self.assertIn('id="cmdPaletteInput"', HTML)
        self.assertIn('id="cmdPaletteList"', HTML)
        self.assertIn('placeholder="输入命令或会话名…"', HTML)
        self.assertIn("function openCmdPalette()", HTML)
        self.assertIn("function closeCmdPalette()", HTML)
        self.assertIn("function cmdPaletteRender()", HTML)
        self.assertIn("function cmdPaletteRun(idx)", HTML)
        self.assertIn("function cmdPaletteFilterItems(query)", HTML)
        # 常用动作 + 所有项目会话
        act = HTML.split("function cmdPaletteActionItems()", 1)[1].split("function cmdPaletteFilterItems", 1)[0]
        for label in ("tr(\"＋ 新任务\")", "tr(\"＋ 新会话\")", "tr(\"切换模型\")", "tr(\"原始屏幕\")",
                      "tr(\"终端\")", "tr(\"排队发送\")", "tr(\"刷新额度\")", "tr(\"在 iTerm 打开\")"):
            self.assertIn(label, act)
        # v1.9.3 A5：旧「对话」视图动作已统一隐藏
        self.assertNotIn('tr("对话")', act)
        self.assertNotIn('"view-chat"', act)
        sess = HTML.split("function cmdPaletteSessionItems()", 1)[1].split("function cmdPaletteActionItems", 1)[0]
        self.assertIn("SIDEBAR.projects", sess)
        self.assertIn("Array.isArray(p.names)", sess)
        self.assertIn("for (const n of names)", sess)
        # 首页大总管显式加入（SIDEBAR.hq）
        self.assertIn("if (SIDEBAR && SIDEBAR.hq)", sess)
        self.assertIn('add("hq", hqTitle, String(hq.boss || hq.name || "hq"), hqLabel, String(hq.boss_status || ""));', sess)
        self.assertIn('const hqTitle = String(hq.title || tr("大总管"));', sess)
        self.assertIn('if (!proj || proj === "hq") { location.hash = "#/"; return; }', HTML)
        self.assertIn("pendingPick = {project: proj, name: it.name}", HTML)
        # 模糊过滤与键盘
        self.assertIn("function cmdFuzzyMatch(query, text)", HTML)
        inp = HTML.split('const dlg = $("cmdPalette"), inp = $("cmdPaletteInput");', 1)[1].split("dlg.addEventListener(\"cancel\"", 1)[0]
        self.assertIn("ArrowDown", inp)
        self.assertIn("ArrowUp", inp)
        self.assertIn('if (e.key === "Enter")', inp)
        self.assertIn('if (e.key === "Escape")', inp)
        self.assertIn('dlg.addEventListener("cancel", e => { e.preventDefault(); closeCmdPalette(); });', HTML)
        # 所有动态文本必须经过 esc 转义
        render = HTML.split("function cmdPaletteRender()", 1)[1].split("function cmdPaletteMove", 1)[0]
        self.assertIn("esc(it.label)", render)
        self.assertIn("esc(sub)", render)
        self.assertIn("esc(tr(\"没有匹配项\"))", render)
        self.assertNotIn("${it.title}", render)
        self.assertIn("title: String(title || pn)", sess)

    def test_cmd_1_to_9_tab_switch(self):
        self.assertIn("/^[1-9]$/.test(k)", HTML)
        sc = HTML.split('if (/^[1-9]$/.test(k)) {', 1)[1].split("}, true);", 1)[0]
        self.assertIn("if (otherDialog || cmdPaletteOpen) return;", sc)
        self.assertIn("const list = sortAgents(S.agents || []);", sc)
        self.assertIn("const a = list[Number(k) - 1];", sc)
        self.assertIn("pick(a.name);", sc)
        self.assertIn('if (!inTerm && ((tag === "INPUT" && !nonText) || tag === "TEXTAREA" || ae.isContentEditable)) return;', sc)
        self.assertIn("if (HOME_VIEW || !S || !Array.isArray(S.agents)) return;", sc)

    def test_pty_term_cache_lru_and_warm_screen_no_double(self):
        self.assertIn("const PTY_CACHE_MAX = 12, PTY_CACHE_BYTES = 40 * 1024;", HTML)
        self.assertIn("const ptyTermCache = new Map();", HTML)
        self.assertIn("ptyWarmShown", HTML)
        self.assertIn("function ptyCachePut(key, text)", HTML)
        self.assertIn("function ptyCacheTake(key)", HTML)
        self.assertIn("function ptySnapshotTerminal(term)", HTML)
        self.assertIn("function ptyWriteCached(key)", HTML)
        self.assertIn("function ptyFirstRealOutput()", HTML)
        self.assertIn("function ptyUtf8Bytes(text)", HTML)
        # 独立纯文本覆盖层：不写 xterm 队列，首帧真实输出直接移除
        self.assertRegex(HTML, r"\.term-warm-overlay\s*\{[^}]*position:\s*absolute;")
        self.assertRegex(HTML, r"\.term-warm-overlay\s*\{[^}]*pointer-events:\s*none;")
        self.assertIn("ptyCacheSave(ptyTarget.key)", HTML)
        self.assertIn("ptyWriteCached(ptyKeyFor(home, project, name));", HTML)
        msg = HTML.split("function ptyOnMessage", 1)[1].split("function ptyOnClose", 1)[0]
        self.assertIn("ptyFirstRealOutput();", msg)
        self.assertIn("ptyWriteFiltered(ptyTerm, u8);", msg)
        self.assertIn("ptyWriteFiltered(ptyTerm, new Uint8Array(buf))", msg)
        self.assertLess(msg.index("ptyFirstRealOutput();"), msg.index("ptyWriteFiltered(ptyTerm, u8);"))
        self.assertLess(msg.index("ptyFirstRealOutput();"), msg.index("ptyWriteFiltered(ptyTerm, new Uint8Array(buf))"))
        wc = HTML.split("function ptyWriteCached(key)", 1)[1].split("function ptyFirstRealOutput", 1)[0]
        self.assertIn('ov.className = "term-warm-overlay"', wc)
        self.assertIn("ov.textContent = cached", wc)
        self.assertIn("host.appendChild(ov)", wc)
        self.assertIn("ptyWarmShown = true", wc)
        self.assertNotIn("ptyTerm.write(cached", wc)
        fr = HTML.split("function ptyFirstRealOutput()", 1)[1].split("function ptySearchPosition", 1)[0]
        self.assertIn('document.querySelectorAll(".term-warm-overlay").forEach(el => el.remove())', fr)
        self.assertNotIn("ptyTerm.reset", fr)
        self.assertIn("ptyCachePut(key, ptySnapshotTerminal(ptyTerm))", HTML)
        snap = HTML.split("function ptySnapshotTerminal(term)", 1)[1].split("function ptyCacheSave", 1)[0]
        self.assertIn("for (let i = buf.length - 1; i >= 0; i--)", snap)
        self.assertIn("ptyUtf8Bytes(s)", snap)
        self.assertIn("PTY_CACHE_BYTES", snap)
        # 用 node 跑真 LRU 断言
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="v160-cache-", dir=str(util.TMPBASE)))
        try:
            js = tmp / "cache.js"
            js.write_text(r'''
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
eval(html.match(/\/\/ I18N-BEGIN[\s\S]*?\/\/ I18N-END/)[0]);
LANG = "zh";
const api = eval(html.match(/\/\/ PURE-BEGIN[\s\S]*?\/\/ PURE-END/)[0] +
  "\n; ({PTY_CACHE_MAX, PTY_CACHE_BYTES, ptyTermCache, ptyCachePut, ptyCacheTake, ptyCacheHas, ptyCacheText, ptyUtf8Bytes, cmdFuzzyMatch})");
for (let i = 1; i <= 13; i++) api.ptyCachePut("k" + i, "line " + i);
const out = {};
out.max = api.PTY_CACHE_MAX; out.bytes = api.PTY_CACHE_BYTES; out.size = api.ptyTermCache.size;
out.evicted = !api.ptyCacheHas("k1") && api.ptyCacheHas("k2");
out.take = api.ptyCacheTake("k2");
out.touch = [...api.ptyTermCache.keys()].pop() === "k2";
const big = "x".repeat(50000);
api.ptyCachePut("big", big);
out.bigLen = api.ptyCacheTake("big").length;
const zh = api.ptyCacheText("中".repeat(20000));
out.zhBytes = new TextEncoder().encode(zh).length;
out.zhTail = zh.slice(-2) === "中中" && zh.length === Math.floor(40960 / 3);
const emoji = api.ptyCacheText("a" + "😀".repeat(12000));
out.emojiBytes = new TextEncoder().encode(emoji).length;
out.emojiValid = !/[\uD800-\uDFFF]/.test(emoji.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, ""));
out.emojiTail = emoji.endsWith("😀");
out.utf8 = [api.ptyUtf8Bytes("中😀a"), api.ptyUtf8Bytes("abc")];
out.fuzzy1 = api.cmdFuzzyMatch("new task", "New task");
out.fuzzy2 = api.cmdFuzzyMatch("xyz", "New task");
out.fuzzy3 = api.cmdFuzzyMatch("切换 对话", "切换视图 · 对话");
out.fuzzyEmpty = api.cmdFuzzyMatch("  ", "anything");
console.log(JSON.stringify(out));
''', encoding="utf-8")
            rj = subprocess.run([node, str(js), str(ROOT / "ui.html")], capture_output=True, text=True, timeout=30)
            self.assertEqual(rj.returncode, 0, rj.stderr[-1200:])
            got = json.loads(rj.stdout.strip().splitlines()[-1])
            self.assertEqual(got["max"], 12)
            self.assertEqual(got["bytes"], 40960)
            self.assertEqual(got["size"], 12)
            self.assertTrue(got["evicted"])
            self.assertEqual(got["take"], "line 2")
            self.assertTrue(got["touch"])
            self.assertEqual(got["bigLen"], 40960)
            self.assertLessEqual(got["zhBytes"], 40960)
            self.assertGreater(got["zhBytes"], 40950)
            self.assertTrue(got["zhTail"])
            self.assertLessEqual(got["emojiBytes"], 40960)
            self.assertGreater(got["emojiBytes"], 40950)
            self.assertTrue(got["emojiValid"])
            self.assertTrue(got["emojiTail"])
            self.assertEqual(got["utf8"], [8, 3])
            self.assertTrue(got["fuzzy1"])
            self.assertFalse(got["fuzzy2"])
            self.assertTrue(got["fuzzy3"])
            self.assertTrue(got["fuzzyEmpty"])
        finally:
            util.safe_rmtree(tmp)

    def test_new_v160_strings_have_english(self):
        for k in ("搜索终端", "上一个", "下一个", "命令面板", "输入命令或会话名…", "没有匹配项", "动作", "切换视图"):
            self.assertIn(k, HTML, k)
            self.assertTrue(EN.get(k), k)
            self.assertNotRegex(EN[k], HAN, k)
        self.assertNotRegex(EN["输入命令或会话名…"], r"[\"<>&]")

    def test_inline_script_parses(self):
        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertGreaterEqual(len(scripts), 3)
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="v160-ui-js-", dir=str(util.TMPBASE)))
        try:
            p = tmp / "ui-inline.js"
            p.write_text(scripts[-1], encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        finally:
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
