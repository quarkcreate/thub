"""#415 S1–S4：轮询不丢刷新、首次加载提示、收件箱解析缓存、Unrecognized command 误判。"""
import contextlib
import io
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class PollingJsTest(unittest.TestCase):
    def _node(self, js, timeout=40):
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")],
                           capture_output=True, text=True, timeout=timeout)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        return r.stdout

    def test_load_sidebar_starve_four_delays_all_render(self):
        js = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const a = src.indexOf("async function loadSidebar()"), b = src.indexOf("function renderProjectFilters", a);
const S = 50;
async function run(delay) {
  let rendered = 0, sent = 0;
  const mk = new Function("fetchJSON", "renderSidebar", "updateEnvMissing", "syncCrumb", "setPlatform", "updateChief", "setUserUnread",
    `let TOKEN="t",META={multi:true},CUR_PROJECT="p",SIDEBAR=null,sidebarSeq=0;${src.slice(a, b)};return loadSidebar;`);
  const f = mk(() => { sent++; return new Promise(r => setTimeout(() => r({ok: true, data: {projects: [{name: "p"}]}}), delay / S)); },
    () => rendered++, () => {}, () => {}, () => {}, () => {}, () => {});
  f();
  const t = setInterval(f, 2500 / S);
  await new Promise(r => setTimeout(r, 60000 / S));
  clearInterval(t);
  console.log(JSON.stringify({delay, sent, rendered}));
}
(async () => { for (const d of [1000, 2000, 4000, 9000]) await run(d); process.exit(0); })();
"""
        rows = [json.loads(x) for x in self._node(js).strip().splitlines()]
        self.assertEqual([r["delay"] for r in rows], [1000, 2000, 4000, 9000])
        for row in rows:
            self.assertGreater(row["rendered"], 0, row)
            self.assertGreater(row["sent"], 0, row)

    def test_poll_utility_single_flight_trailing_timeout_and_project_key(self):
        js = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const src = html.slice(html.indexOf("var POLL_TIMEOUT_MS = 30000"), html.indexOf("function renderProjectFilters"));
globalThis.window = {};
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s); }
const pending = [], calls = [];
function fetchJSON(url, opts) {
  calls.push(String(url));
  return new Promise((resolve, reject) => pending.push({url: String(url), resolve, reject}));
}
eval(src);
const tick = (ms = 0) => new Promise(r => setTimeout(r, ms));
(async () => {
  const p1 = pollJSON("/api/state", "p1", "/api/state?poll_agy_usage=1");
  const p2 = pollJSON("/api/state", "p1", "/api/state?poll_agy_usage=1&refresh_agy_usage=1");
  const p3 = pollJSON("/api/state", "p1", "/api/state?poll_agy_usage=1");
  await tick();
  const started = calls.length;
  pending[0].resolve({ok: true, status: 200, data: {n: 1}});
  const r1 = await p1;
  await tick();
  const trailing = {calls: calls.length, url: calls[calls.length - 1], data: r1.data};
  pending[1].resolve({ok: true, status: 200, data: {n: 2}});
  const r2 = await p2, r3 = await p3;
  // 不同项目不被旧项目慢请求挡住
  const q1 = pollJSON("/api/state", "p1", "/api/state?poll_agy_usage=1");
  const q2 = pollJSON("/api/state", "p2", "/api/state?poll_agy_usage=1");
  await tick();
  const both = calls.length;
  pending[3].resolve({ok: true, status: 200, data: {p: "p2"}});
  const qq2 = await q2;
  pending[2].resolve({ok: true, status: 200, data: {p: "p1"}});
  const qq1 = await q1;
  // 挂起超时释放下一次
  window.__hubPollTimeoutMs = 30;
  const t1 = pollJSON("/api/sidebar", "p", "/api/sidebar");
  const tr1 = await t1;
  const beforeNext = calls.length;
  const t2 = pollJSON("/api/sidebar", "p", "/api/sidebar");
  await tick();
  pending[pending.length - 1].resolve({ok: true, status: 200, data: {ok: 2}});
  const tr2 = await t2;
  console.log(JSON.stringify({started, trailing, r2: r2.data, r3: r3.data,
    both, qq1: qq1.data, qq2: qq2.data, timeout: !!tr1.timeout, beforeNext, nextOk: tr2.ok, calls: calls.length}));
  process.exit(0);
})();
"""
        o = json.loads(self._node(js).strip().splitlines()[-1])
        self.assertEqual(o["started"], 1)
        self.assertEqual(o["trailing"]["calls"], 2)
        self.assertIn("refresh_agy_usage=1", o["trailing"]["url"])
        self.assertEqual((o["r2"], o["r3"]), ({"n": 2}, {"n": 2}))
        self.assertGreaterEqual(o["both"], 4)
        self.assertEqual((o["qq1"], o["qq2"]), ({"p": "p1"}, {"p": "p2"}))
        self.assertTrue(o["timeout"])
        self.assertEqual(o["nextOk"], True)
        self.assertGreaterEqual(o["calls"], 6)

    def test_loading_hints_text_slow_failure_and_retry(self):
        js = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const src = html.slice(html.indexOf("var POLL_TIMEOUT_MS = 30000"), html.indexOf("function renderProjectFilters"));
const els = {};
function el(id) { return els[id] || (els[id] = {id, innerHTML: "", textContent: "", style: {}, classList: {add() {}, remove() {}, toggle() {}}}); }
globalThis.document = {};
globalThis.$ = id => el(id);
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function fetchJSON() { return new Promise(() => {}); }
let SIDEBAR = null, pcOpen = false, CUR_PROJECT = "p1", TOKEN = "";
function renderSidebar() {}
function refresh() {}
function loadSidebar() {}
function loadPending() {}
function refreshHome() {}
function drawHqScreen() {}
eval(src);
pollLoadingStart("sidebar");
const loading = els.sbProjects.innerHTML;
UI_LOADING.sidebar.started = Date.now() - 9000;
UI_LOADING.sidebar.timer = 0;
UI_LOADING.sidebar.slow = true;
pollLoadingRender("sidebar");
const slow = els.sbProjects.innerHTML;
pollLoadingFail("sidebar", {status: 500, ok: false, data: null});
const failed = els.sbProjects.innerHTML;
pollRetry("sidebar");
const retry = els.sbProjects.innerHTML;
// 有过数据后不再显示加载提示
UI_LOADING.sidebar.loaded = true;
UI_LOADING.sidebar.error = "";
pollLoadingStart("sidebar");
const afterLoaded = els.sbProjects.innerHTML;
pollLoadingFail("sidebar", {status: 500});
const afterFailLoad = els.sbProjects.innerHTML;
// 其他三处提示
pollLoadingStart("tabs"); const tabsLoading = els.tabs.innerHTML;
pollLoadingStart("hq"); const hqLoading = els.hqScreen.innerHTML;
pollLoadingFail("hq", {status: 503, ok: false});
const hqFail = els.hqScreen.innerHTML;
pollLoadingStart("pending"); const pendingLoading = els.pendingBox.innerHTML;
console.log(JSON.stringify({loading, slow, failed, retry, afterLoaded, afterFailLoad, tabsLoading, hqLoading, hqFail, pendingLoading}));
process.exit(0);
"""
        o = json.loads(self._node(js).strip().splitlines()[-1])
        self.assertIn("正在加载…", o["loading"])
        self.assertIn("电脑比较忙，还在加载…", o["slow"])
        self.assertIn("加载失败：HTTP 500", o["failed"])
        self.assertIn("重试", o["failed"])
        self.assertIn("正在加载…", o["retry"])
        self.assertEqual(o["afterLoaded"], o["loading"])
        self.assertEqual(o["afterFailLoad"], o["loading"])
        for key in ("tabsLoading", "hqLoading", "pendingLoading"):
            self.assertIn("正在加载…", o[key], key)
        self.assertIn("加载失败：HTTP 503", o["hqFail"])
        self.assertIn("重试", o["hqFail"])


class LoadingLangKeysTest(unittest.TestCase):
    def test_loading_keys_in_all_six_languages(self):
        keys = ("正在加载…", "电脑比较忙，还在加载…", "加载失败：{}", "请求超时", "重试")
        for lang in ("de", "en", "es", "fr", "ja", "ko"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertTrue(d.get(k), (lang, k))
                self.assertEqual(d[k].count("{}"), k.count("{}"), (lang, k))


class InboxParseCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(ROOT / "ui.py", env)
        self.p = self.tmp / "inbox" / "a.jsonl"
        self.p.parent.mkdir(parents=True, exist_ok=True)

    def test_parse_cached_by_file_signature_and_copies_do_not_pollute(self):
        rows = [{"id": "1", "status": "queued", "extra": {"k": "v"}},
                {"id": "2", "status": "delivered"}]
        self.p.write_text("\n".join(json.dumps(x) for x in rows) + "\n", encoding="utf-8")
        orig = self.ui.json.loads
        calls = [0]
        def counting(s, *a, **k):
            calls[0] += 1
            return orig(s, *a, **k)
        self.ui.json.loads = counting
        try:
            a1 = self.ui._inbox_read_ui("a")
            n1 = calls[0]
            a2 = self.ui._inbox_read_ui("a")
            n2 = calls[0]
            self.assertEqual(n1, 2)
            self.assertEqual(n2, n1)  # 没变不重读
            a1[0]["status"] = "polluted"
            a1[0]["extra"]["k"] = "polluted"
            a3 = self.ui._inbox_read_ui("a")
            self.assertEqual(a3[0]["status"], "queued")
            self.assertEqual(a3[0]["extra"]["k"], "v")
            self.assertEqual(a2[0]["status"], "queued")
            # 换文件（新 inode）/大小或 mtime 变了要重新解析
            tmp = self.p.with_suffix(".tmp")
            tmp.write_text(json.dumps({"id": "3", "status": "queued"}) + "\n", encoding="utf-8")
            os.replace(tmp, self.p)
            a4 = self.ui._inbox_read_ui("a")
            self.assertEqual([x["id"] for x in a4], ["3"])
            self.assertGreater(calls[0], n2)
            # mtime 变了也重读
            n3 = calls[0]
            st = self.p.stat()
            os.utime(self.p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            self.ui._inbox_read_ui("a")
            self.assertEqual(calls[0], n3 + 1)
            # queued_count 走同一缓存
            n4 = calls[0]
            self.assertEqual(self.ui.queued_count("a"), 1)
            self.assertEqual(calls[0], n4)
        finally:
            self.ui.json.loads = orig


class UnrecognizedMisjudgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.saved = dict(os.environ)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["a", "claude", "--model", "x", "--cwd", str(self.tmp)])
        self.h.pane_pids = lambda: {"a": 1}
        self.h.cli_running = lambda n, p=None: True
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "")
        self.state = {"screen": self.box("")}
        self.h._capture = lambda n, history=0: self.state["screen"]
        self.h.tmux = self.fake_tmux
        self._orig_sleep = time.sleep
        self.addCleanup(setattr, time, "sleep", self._orig_sleep)
        self.h.time.sleep = lambda s: None

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def box(self, text, above=""):
        return (above + "\n" if above else "") + f"────\n❯ {text}\n────"

    def fake_tmux(self, *a, **k):
        if a and a[0] == "load-buffer":
            self.state["loaded"] = k.get("inp", "")
        if a and a[0] == "paste-buffer" and "on_paste" in self.state:
            self.state["on_paste"](self.state.get("loaded", ""))
        if a and a[0] == "send-keys" and a[-1] == "Enter" and "on_enter" in self.state:
            self.state["on_enter"]()
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    def test_source_code_on_screen_does_not_mark_failed(self):
        above = "\n".join([
            "⏺ Bash(grep -n 'Unrecognized command' hubapprove.py)",
            '  ⎿  _UNRECOGNIZED_CMD_RE = re.compile(r"Unrecognized command", re.I)',
            '     Unrecognized command", re.I)',
        ])
        self.state.update(screen=self.box("", above),
                          on_paste=lambda t: self.state.__setitem__("screen", self.box(t, above)),
                          on_enter=lambda: self.state.__setitem__("screen", self.box("", above)))
        self.h.inbox_append("a", "tester", "看看这行代码")
        self.h.deliver_pass(confirm_sec=0)
        e = self.h.inbox_read("a")[0]
        self.assertNotEqual(e["status"], "failed")
        self.assertNotIn("终端报错", e.get("last_error", ""))

    def test_error_line_far_or_in_tool_output_is_not_cli_error(self):
        for above in ("Unrecognized command '/fake'\n" + "x\n" * 8,
                      "  ⎿  Unrecognized command '/fake'"):
            with self.subTest(above=above[:20]):
                self.h.inbox_write("a", [])
                self.state.update(screen=self.box("", above),
                                  on_paste=lambda t, a=above: self.state.__setitem__("screen", self.box(t, a)),
                                  on_enter=lambda a=above: self.state.__setitem__("screen", self.box("", a)))
                self.h.inbox_append("a", "tester", "普通消息")
                self.h.deliver_pass(confirm_sec=0)
                e = self.h.inbox_read("a")[0]
                self.assertNotEqual(e["status"], "failed")

    def test_quote_code_tool_output_and_inbox_do_not_mark_failed(self):
        cases = {
            "源码": '⏺ 看源码\n  _UNRECOGNIZED_CMD_RE = re.compile(r"Unrecognized command", re.I)',
            "引用": "⏺ 引用：\n  Unrecognized command '/foo'",
            "引用顶格": "⏺ 引用：\nUnrecognized command '/foo'",
            "工具输出": "⏺ Bash(grep -n)\n  ⎿  Unrecognized command '/foo'",
            "收件箱内容": '⏺ Bash(cat inbox/a.jsonl)\n  {"id":"1","status":"queued","text":"Unrecognized command /foo"}',
        }
        for name, above in cases.items():
            with self.subTest(name=name):
                self.h.inbox_write("a", [])
                self.state.update(
                    screen=self.box(""),
                    on_paste=lambda t: self.state.__setitem__("screen", self.box(t)),
                    on_enter=lambda a=above: self.state.__setitem__("screen", self.box("", a)))
                self.h.inbox_append("a", "tester", "普通消息")
                self.h.deliver_pass(confirm_sec=0)
                e = self.h.inbox_read("a")[0]
                self.assertNotEqual(e["status"], "failed", (name, e.get("last_error")))

    def test_real_new_error_after_send_still_marks_failed(self):
        self.state.update(screen=self.box(""),
                          on_paste=lambda t: self.state.__setitem__("screen", self.box(t)),
                          on_enter=lambda: self.state.__setitem__(
                              "screen", self.box("", "Unrecognized command '/effort'")))
        self.h.inbox_append("a", "tester", "/effort high")
        self.h.deliver_pass(confirm_sec=0)
        e = self.h.inbox_read("a")[0]
        self.assertEqual(e["status"], "failed")
        self.assertIn("Unrecognized command", e.get("last_error", ""))


if __name__ == "__main__":
    unittest.main()
