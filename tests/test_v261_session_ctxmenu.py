"""v2.6.1 会话栏右键菜单：改名/复制会话 ID/停止/删除（无 ×）；session_delete 严格项目校验与 stop+rm。"""
import json
import os
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class SessionCtxMenuStaticTest(unittest.TestCase):
    def test_menu_items_no_x_and_bindings(self):
        menu = HTML[HTML.index('<div id="agentMenu"'):HTML.index('</div>', HTML.index('<div id="agentMenu"'))]
        for label in ("改名", "复制会话 ID", "停止", "删除"):
            self.assertIn(label, menu, label)
        self.assertNotIn("×", menu)
        # 标签和侧栏会话行仍右键打开同一紧凑菜单；没有新增 × 关闭按钮
        tabs = HTML[HTML.index("function drawTabs()"):HTML.index("let agentMenuTarget", HTML.index("function drawTabs()"))]
        self.assertIn('b.oncontextmenu = e => { e.preventDefault(); openAgentMenu(e.clientX, e.clientY, b.dataset.name); };', tabs)
        self.assertNotIn("×", tabs)
        sidebar = HTML[HTML.index("function renderSidebar()"):HTML.index("function sbMenu", HTML.index("function renderSidebar()"))]
        self.assertIn("openAgentMenu(e.clientX, e.clientY, el.dataset.agent)", sidebar)
        self.assertIn("copyAgentIdFromMenu()", HTML)
        self.assertIn("ptyCopyText(String(n), null)", HTML)
        self.assertIn("stopAgentFromMenu()", HTML)
        self.assertIn("deleteAgentFromMenu()", HTML)
        self.assertIn("session_delete", HTML)
        # 全部既有 DOM ID 与 PURE 标记保留
        for id_ in ("agentMenu", "tabs", "sidebar", "drawer", "wbInspector", "splitInput"):
            self.assertRegex(HTML, r'\bid="' + id_ + r'"')
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_frontend_menu_behavior_copy_stop_delete(self):
        block = HTML[HTML.index("let agentMenuTarget = null"):HTML.index("function openLabel(name)", HTML.index("let agentMenuTarget = null"))]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function toast(m) { toasts.push(String(m)); }
const toasts = [];
const els = {agentMenu: {style: {}, offsetWidth: 140, offsetHeight: 80}};
function $(id) { return els[id] || null; }
function closeProjectMenu() {}
let currentProj = "p1";
function currentProjectName() { return currentProj; }
function stateProject() { return currentProj; }
let S = {project: "p1", agents: [{name: "boss", label: "老板"}, {name: "worker", label: "工人"}]};
let sel = "worker";
const store = {sel: "worker"};
globalThis.localStorage = {removeItem(k) { delete store[k]; }, getItem(k) { return store[k] || null; }};
globalThis.innerWidth = 1280; globalThis.innerHeight = 800;
const confirmCalls = [];
let confirmQueue = [];
function confirm(m) { confirmCalls.push(String(m)); return confirmQueue.length ? confirmQueue.shift() : true; }
const acts = [];
async function actRes(d, opts) { acts.push(Object.assign({}, d)); return {httpOk: true, ok: true, msg: "done"}; }
let refreshCount = 0, pendingCount = 0, sidebarCount = 0;
function refresh() { refreshCount++; }
function loadPending() { pendingCount++; }
function loadSidebar() { sidebarCount++; }
const copied = [];
function ptyCopyText(s, term) { copied.push([s, term]); }
let ptyTarget = {name: "other", home: false}, ptyStopped = 0;
function ptyStop() { ptyStopped++; }
""" + block + r"""
(async () => {
  const out = {};
  openAgentMenu(100, 100, "worker");
  out.open = {display: els.agentMenu.style.display, target: agentMenuTarget, project: agentMenuProject};
  copyAgentIdFromMenu();
  out.copy = {copied: copied.slice(), display: els.agentMenu.style.display, toasts: toasts.slice()};
  // stop: confirm true -> stop action with captured project
  openAgentMenu(120, 120, "worker"); confirmQueue = [true];
  await stopAgentFromMenu();
  out.stop = {confirm: confirmCalls[confirmCalls.length - 1], act: acts[acts.length - 1],
              refresh: refreshCount, pending: pendingCount, sidebar: sidebarCount};
  // delete: first cancel -> only one confirm, no act
  acts.length = 0; confirmCalls.length = 0; confirmQueue = [true, false];
  openAgentMenu(120, 120, "worker");
  await deleteAgentFromMenu();
  out.delCancel = {confirms: confirmCalls.slice(), acts: acts.slice()};
  // delete: first confirm false -> no second confirm and no act
  confirmCalls.length = 0; confirmQueue = [false];
  openAgentMenu(120, 120, "worker");
  await deleteAgentFromMenu();
  out.delFirstFalse = {confirms: confirmCalls.slice(), acts: acts.slice()};
  // delete: both confirm true -> session_delete, clear selection, stop pty, refresh
  confirmCalls.length = 0; confirmQueue = [true, true]; acts.length = 0;
  sel = "worker"; ptyTarget = {name: "worker", home: false}; refreshCount = pendingCount = sidebarCount = 0; ptyStopped = 0;
  openAgentMenu(120, 120, "worker");
  await deleteAgentFromMenu();
  out.delOk = {confirms: confirmCalls.slice(), acts: acts.slice(), sel, store,
    ptyStopped, refresh: refreshCount, pending: pendingCount, sidebar: sidebarCount};
  // deletion in a non-selected session leaves selection alone
  sel = "boss"; acts.length = 0; confirmCalls.length = 0; confirmQueue = [true, true];
  openAgentMenu(120, 120, "worker");
  await deleteAgentFromMenu();
  out.delOther = {acts: acts.slice(), sel};
  // project switched after menu opened -> refuse stale delete
  currentProj = "p1"; acts.length = 0; confirmCalls.length = 0; confirmQueue = [true, true];
  openAgentMenu(120, 120, "worker");
  currentProj = "p2";
  await deleteAgentFromMenu();
  out.delStale = {confirms: confirmCalls.length, acts: acts.slice(), toasts: toasts.slice(-1)};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["open"], {"display": "block", "target": "worker", "project": "p1"})
        self.assertEqual(o["copy"]["copied"], [["worker", None]])
        self.assertEqual(o["copy"]["display"], "none")
        self.assertEqual(o["stop"]["confirm"], "停止 worker？对话已存盘，之后点恢复可接上")
        self.assertEqual(o["stop"]["act"], {"act": "stop", "project": "p1", "name": "worker"})
        self.assertEqual((o["stop"]["refresh"], o["stop"]["pending"], o["stop"]["sidebar"]), (1, 1, 1))
        dc = o["delCancel"]
        self.assertEqual(len(dc["confirms"]), 2)
        self.assertIn("工人", dc["confirms"][0]); self.assertIn("worker", dc["confirms"][0])
        self.assertIn("工人", dc["confirms"][1]); self.assertIn("worker", dc["confirms"][1])
        self.assertEqual(dc["acts"], [])
        self.assertEqual(len(o["delFirstFalse"]["confirms"]), 1)
        self.assertEqual(o["delFirstFalse"]["acts"], [])
        dok = o["delOk"]
        self.assertEqual(len(dok["confirms"]), 2)
        for m in dok["confirms"]:
            self.assertIn("工人", m); self.assertIn("worker", m)
        self.assertEqual(dok["acts"], [{"act": "session_delete", "project": "p1", "name": "worker"}])
        self.assertIsNone(dok["sel"])
        self.assertNotIn("sel", dok["store"])
        self.assertEqual((dok["ptyStopped"], dok["refresh"], dok["pending"], dok["sidebar"]), (1, 1, 1, 1))
        self.assertEqual(o["delOther"]["acts"], [{"act": "session_delete", "project": "p1", "name": "worker"}])
        self.assertEqual(o["delOther"]["sel"], "boss")
        self.assertEqual(o["delStale"]["confirms"], 0)
        self.assertEqual(o["delStale"]["acts"], [])
        self.assertIn("对象已失效", o["delStale"]["toasts"][-1])


class SessionDeleteBackendTest(unittest.TestCase):
    def setUp(self):
        self.saved = dict(os.environ)
        self.tmp, env = util.isolated_env()
        for k, v in env.items():
            os.environ[k] = str(v)
        self.root = self.tmp
        self.projects = {}
        for pname in ("hq", "alpha", "beta"):
            d = self.root / "projects" / pname
            d.mkdir(parents=True, exist_ok=True)
            self.projects[pname] = {"name": pname, "title": pname, "status": "active",
                                    "dir": str(d), "session": f"hub-{pname}"}
        (self.root / "projects.json").write_text(json.dumps({"projects": self.projects}, ensure_ascii=False))
        self.write_agents("hq", {"boss": "chief", "agents": {"chief": {"kind": "claude", "provider": "claude", "cwd": str(self.root)}}})
        self.write_agents("alpha", {"boss": "boss", "agents": {
            "boss": {"kind": "claude", "provider": "claude", "cwd": str(self.root), "label": "老板"},
            "worker": {"kind": "claude", "provider": "claude", "cwd": str(self.root), "label": "工人"},
        }})
        self.write_agents("beta", {"boss": "beta-boss", "agents": {
            "beta-boss": {"kind": "claude", "provider": "claude", "cwd": str(self.root), "label": "乙总管"},
            "worker": {"kind": "claude", "provider": "claude", "cwd": str(self.root), "label": "乙工人"},
        }})
        self.ui = util.load_module(ROOT / "ui.py", env)
        self.ui.MULTI = True
        self.ui.PROJECT = "alpha"
        self.ui.HOME = self.root / "projects" / "alpha"
        self.ui.TOKEN = "test-token"
        self.calls = []
        self.stop_error = False

        def fake_sh(*a, **kw):
            self.calls.append((tuple(a), self.ui._project(), kw))
            if a[:2] == (self.ui.HUB, "stop"):
                return "出错：停止失败" if self.stop_error else "已手动停用"
            if a[:2] == (self.ui.HUB, "rm"):
                return "已移除 worker（已关闭会话窗口）"
            return ""
        self.ui.sh = fake_sh
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close(); self.th.join(timeout=2)
        os.environ.clear(); os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def write_agents(self, project, data):
        p = self.root / "projects" / project / "agents.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def agents(self, project):
        return json.loads((self.root / "projects" / project / "agents.json").read_text(encoding="utf-8"))["agents"]

    def post(self, body):
        h = {"Content-Type": "application/json", "Origin": "http://127.0.0.1", "X-UI-Token": "test-token"}
        req = urllib.request.Request(self.base + "/api/act", data=json.dumps(body).encode(), method="POST", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try: b = json.loads(e.read().decode())
            except ValueError: b = {}
            finally: e.close()
            return e.code, b

    def test_session_delete_stop_then_rm_and_project_ownership(self):
        with self.ui.use_project("alpha"):
            # 删除 alpha/worker：先 stop 再 rm，均绑定 alpha 上下文
            msg = self.ui.action({"act": "session_delete", "project": "alpha", "name": "worker"})
            self.assertIn("已手动停用", msg)
            self.assertIn("已移除 worker", msg)
            self.assertEqual([c[0][1] for c in self.calls], ["stop", "rm"])
            self.assertEqual([c[0][2] for c in self.calls], ["worker", "worker"])
            self.assertEqual([c[1] for c in self.calls], ["alpha", "alpha"])
            self.assertTrue(all(c[0][0] == self.ui.HUB for c in self.calls))
            self.assertTrue(all(c[2].get("panel") is True for c in self.calls))
            # 跨项目：alpha 上下文请求 beta 项目必须拒绝，不触发 stop/rm，不动任何项目
            self.calls.clear()
            msg = self.ui.action({"act": "session_delete", "project": "beta", "name": "beta-boss"})
            self.assertIn("项目归属不一致", msg)
            self.assertEqual(self.calls, [])
            self.assertIn("beta-boss", self.agents("beta"))
            # 项目 alpha 里没有 beta-boss：失败且不动 beta
            msg = self.ui.action({"act": "session_delete", "project": "alpha", "name": "beta-boss"})
            self.assertIn("没有会话 beta-boss", msg)
            self.assertEqual(self.calls, [])
            self.assertIn("beta-boss", self.agents("beta"))
            # 同名 worker 在 beta 也存在：alpha 请求项目 beta 被拒，不能误删 beta 的 worker
            msg = self.ui.action({"act": "session_delete", "project": "beta", "name": "worker"})
            self.assertIn("项目归属不一致", msg)
            self.assertEqual(self.calls, [])
            self.assertIn("worker", self.agents("beta"))
            # 非法名字/缺失名字
            for bad in ("", "../boss", "a/b", "worker\nx"):
                msg = self.ui.action({"act": "session_delete", "project": "alpha", "name": bad})
                self.assertIn("出错：", msg)
            self.assertEqual(self.calls, [])
            # stop 明确报错时不执行 rm
            self.stop_error = True
            msg = self.ui.action({"act": "session_delete", "project": "alpha", "name": "worker"})
            self.assertIn("停止失败", msg)
            self.assertEqual([c[0][1] for c in self.calls], ["stop"])
            self.stop_error = False

    def test_session_delete_http_action_ok_and_false(self):
        code, j = self.post({"act": "session_delete", "project": "alpha", "name": "worker"})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertEqual([c[0][1] for c in self.calls], ["stop", "rm"])
        self.calls.clear()
        code, j = self.post({"act": "session_delete", "project": "alpha", "name": "missing"})
        self.assertEqual(code, 200, j)
        self.assertFalse(j["ok"], j)
        self.assertIn("出错：", str(j["msg"]))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
