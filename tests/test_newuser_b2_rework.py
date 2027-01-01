"""#392 新用户上手 B 第二次返工（R4–R11）回归测试。"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


def _between(start, end, text=HTML):
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


class R4HomeEmptyVisibleTest(unittest.TestCase):
    def test_home_empty_visible_when_no_projects(self):
        """真实 Chrome computedStyle：空首页引导必须真的显示，不能被内联 display:none 压住。"""
        chrome = util.chrome_path()
        if not chrome.exists():
            self.skipTest("没有 Google Chrome")
        style = re.search(r"<style\b[^>]*>(.*?)</style>", HTML, flags=re.S | re.I).group(1)
        markup = _between('<div id="homeEmpty"', '<div id="homeScroll">')
        markup = markup[:markup.rindex("</div>")]
        page = ("<!doctype html><html><head><meta charset='utf-8'><style>" + style + "</style></head>"
                "<body class='no-projects'><section id='home'><div id='homeLeft'>" + markup +
                "</div></section><script>"
                "const el=document.getElementById('homeEmpty');"
                "const p=document.createElement('pre');p.id='result';"
                "p.textContent=getComputedStyle(el).display;document.body.appendChild(p);"
                "</script></body></html>")
        d = Path(tempfile.mkdtemp(prefix="r4-home-empty-", dir=str(util.TMPBASE)))
        self.addCleanup(util.safe_rmtree, d)
        f = d / "home.html"
        f.write_text(page, encoding="utf-8")
        r = subprocess.run([str(chrome), "--headless=new", "--disable-gpu", "--no-first-run",
                            "--disable-extensions", "--user-data-dir=" + str(d / "chrome"),
                            "--dump-dom", f.as_uri()], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        m = re.search(r'<pre id="result">(.*?)</pre>', r.stdout, re.S)
        self.assertIsNotNone(m, r.stdout[:500])
        self.assertEqual(m.group(1), "flex")


class R5ProviderCliRequiredTest(unittest.TestCase):
    def test_provider_ready_rejects_explicit_missing_cli_compat_old_backend(self):
        block = _between("function providerReady(p, q)", "function defaultProvider") + "\n" + _between("function usableProviders()", "function setWizardFieldError")
        js = r"""
const P = [
  {id: "deepseek", name: "DeepSeek", needs_key: true, has_key: true},
  {id: "claude", name: "Claude", needs_key: false},
  {id: "kimi", name: "Kimi", needs_key: true, has_key: true}
];
let QMAP = {
  deepseek: {needs_cli: "claude", cli_installed: false, has_key: true, available: false},
  claude: {needs_cli: "claude", cli_installed: false, logged_in: true, available: false},
  kimi: {needs_cli: "claude", cli_installed: true, has_key: true, available: true}
};
""" + block + r"""
const out = {};
out.explicitMissing = usableProviders().map(p => p.id);
QMAP = {deepseek: {has_key: true, available: true}, claude: {logged_in: true, available: true}, kimi: {has_key: true, available: true}};
out.oldBackend = usableProviders().map(p => p.id);
QMAP = {deepseek: {needs_cli: "claude", cli_installed: true, available: true}, claude: {needs_cli: "claude", cli_installed: true, logged_in: true}, kimi: {needs_cli: "claude", cli_installed: true, available: true}};
out.cliInstalled = usableProviders().map(p => p.id);
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["explicitMissing"], ["kimi"])
        self.assertEqual(o["oldBackend"], ["deepseek", "claude", "kimi"])
        self.assertEqual(o["cliInstalled"], ["deepseek", "claude", "kimi"])


class R6WizardDefaultDirTest(unittest.TestCase):
    def test_default_dir_keeps_valid_id_rejects_dots_symbols_and_detects_occupied(self):
        helpers = _between("function wizardWorkdir", "function nonHqProjects")
        auto = _between("function autoProjectId", "let splitOn = false")
        js = r"""
""" + helpers + "\n" + auto + r"""
const out = {};
out.dirs = [wizardWorkdir("alpha", false, ""), wizardWorkdir("foo", false, ""), wizardWorkdir("foo-", false, ""),
  wizardWorkdir("---", false, ""), wizardWorkdir(".", false, ""), wizardWorkdir("..", false, ""), wizardWorkdir("-.-", false, "")];
out.auto = [autoProjectId("foo-", ""), autoProjectId("---", ""), autoProjectId(".", ""), autoProjectId("..", ""), autoProjectId("-.-", "")];
out.problems = ["---", ".", "..", "-.-", "foo", "foo-", "我的 项目"].map(s => projectNameProblem(s));
out.owners = [
  workdirOwner("~/hub-projects/foo/", [{name: "p1", title: "旧项目", workdir: "~/hub-projects/foo"}], "new"),
  workdirOwner("~/hub-projects/foo", [{name: "new", title: "自己", workdir: "~/hub-projects/foo"}], "new"),
  workdirOwner("~/hub-projects/bar", [{name: "p1", workdir: "~/hub-projects/foo"}], "new")
];
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["dirs"][:3], ["~/hub-projects/alpha", "~/hub-projects/foo", "~/hub-projects/foo-"])
        for d in o["dirs"][3:]:
            self.assertNotIn(d, ("~/hub-projects/", "~/hub-projects/---", "~/hub-projects/.", "~/hub-projects/..", "~/hub-projects/-.-"))
            self.assertRegex(d, r"^~/hub-projects/[A-Za-z0-9_.-]+$")
        self.assertEqual(o["auto"][0]["name"], "foo-")
        for a in o["auto"][1:]:
            self.assertNotIn(a["name"], ("---", ".", "..", "-.-"))
            self.assertTrue(any(c.isalnum() for c in a["name"]), a)
        self.assertNotEqual(o["problems"][0], "")
        self.assertNotEqual(o["problems"][1], "")
        self.assertNotEqual(o["problems"][2], "")
        self.assertEqual(o["problems"][4:], ["", "", ""])
        self.assertEqual(o["owners"], ["旧项目", "", ""])
        start = _between("async function startWizard()", "function autoProjectId")
        self.assertIn("projectNameProblem(rawName)", start)
        self.assertIn("wizWorkdirConflict(workdir)", start)


class R7WizardJumpRaceTest(unittest.TestCase):
    def test_nav_race_guard_and_focus_waits_for_boss_until_manual_pick_cancels(self):
        block = _between("function wizardNavSnapshot", "function route()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
let projectEpoch = 2, location = {hash: "#/p/p1"};
const input = {placeholder: "", focused: 0, focus() { this.focused++; }};
function $(id) { return id === "input" ? input : null; }
let WIZ_LEAD = {project: "p1", boss: "boss"};
let S = {agents: []};
let sel = null;
const picked = [];
function pick(n) { picked.push(n); sel = n; }
""" + block + r"""
const snap = wizardNavSnapshot();
const out = {};
out.same = wizardNavAway(snap);
location.hash = "#/p/other";
out.hashChanged = wizardNavAway(snap);
location.hash = "#/p/p1";
projectEpoch++;
out.epochChanged = wizardNavAway(snap);
projectEpoch = 2;
WIZ_LEAD = {project: "p1", boss: "boss"};
S = {agents: []}; sel = null; picked.length = 0;
out.notYet = focusLeadForWizard("p1");
out.afterNotYet = {pending: WIZ_LEAD.project, picked: picked.slice(), focused: input.focused};
S = {agents: [{name: "boss"}, {name: "helper"}]};
out.ready = focusLeadForWizard("p1");
out.afterReady = {pending: WIZ_LEAD.project, picked: picked.slice(), focused: input.focused, ph: input.placeholder};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["same"])
        self.assertTrue(o["hashChanged"])
        self.assertTrue(o["epochChanged"])
        self.assertFalse(o["notYet"])
        self.assertEqual(o["afterNotYet"], {"pending": "p1", "picked": [], "focused": 0})
        self.assertTrue(o["ready"])
        self.assertEqual(o["afterReady"]["pending"], "")
        self.assertEqual(o["afterReady"]["picked"], ["boss"])
        self.assertEqual(o["afterReady"]["focused"], 1)
        self.assertIn("帮我做一个记账网页", o["afterReady"]["ph"])
        pick = _between("function pick(n)", "async function key(k)")
        self.assertIn('if (WIZ_LEAD.project) WIZ_LEAD.project = "";', pick)
        up = _between("async function startWizardProjectUp", "function wizardBackgroundDone")
        self.assertIn("const nav0 = wizardNavSnapshot();", up)
        enter = _between("async function wizardEnterProject", "async function startWizardProjectUp")
        self.assertIn("if (wizardNavAway(nav0))", enter)
        self.assertIn("if (mine && WIZ !== mine) return false;", enter)
        self.assertLess(enter.index("if (mine && WIZ !== mine) return false;"), enter.index("if (wizardNavAway(nav0))"))
        self.assertLess(enter.index("wizardNavAway(nav0)"), enter.index("WIZ_LEAD.project = name"))
        self.assertIn("focusLeadForWizard(CUR_PROJECT)", HTML)


class R8EnvBannerTest(unittest.TestCase):
    BLOCK = _between("let ENV_MISSING", "let SIDEBAR = null")

    def _run(self, reply):
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
async function ptyCopyText() { return true; }
const REPLY = """ + __import__("json").dumps(reply) + r""";
""" + self.BLOCK + r"""
const el = {style: {}, _html: "", sets: 0, get innerHTML() { return this._html; }, set innerHTML(v) { this.sets++; this._html = String(v); }, get firstChild() { return this._html; }};
function $(id) { return id === "envBanner" ? el : null; }
const fetches = [];
let resolveFetch = null;
function fetchJSON(url) { fetches.push(url); return new Promise(r => { resolveFetch = r; }); }
(async () => {
  const out = {};
  const p1 = updateEnvMissing(["tmux"]);
  out.before = {html: el.innerHTML, display: el.style.display, fetches: fetches.length};
  const p2 = updateEnvMissing(["tmux"]);
  out.overlap = fetches.length;
  if (resolveFetch) resolveFetch(REPLY);
  await Promise.all([p1, p2]);
  out.after = {html: el.innerHTML, display: el.style.display, sets: el.sets};
  const beforeSets = el.sets;
  await updateEnvMissing(["tmux"]);
  out.poll = {html: el.innerHTML, sets: el.sets - beforeSets, display: el.style.display};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        return __import__("json").loads(r.stdout.strip().splitlines()[-1])

    def test_banner_shows_warning_first_dedupes_and_no_rebuild_on_poll(self):
        o = self._run({"ok": True, "data": {"ok": True, "items": [{"id": "tmux", "found": False, "install": "brew install tmux"}]}})
        self.assertIn("缺少 tmux：会话无法启动。", o["before"]["html"])
        self.assertIn("正在读取安装命令…", o["before"]["html"])
        self.assertEqual(o["before"]["display"], "flex")
        self.assertEqual(o["overlap"], 1)
        self.assertIn("brew install tmux", o["after"]["html"])
        self.assertNotIn("正在读取安装命令…", o["after"]["html"])
        self.assertEqual(o["after"]["display"], "flex")
        self.assertEqual(o["poll"]["sets"], 0)
        self.assertEqual(o["poll"]["html"], o["after"]["html"])

    def test_missing_command_and_fetch_failure_give_clear_messages(self):
        o = self._run({"ok": True, "data": {"ok": True, "items": [{"id": "claude", "found": True}]}})
        self.assertIn("缺少 tmux：会话无法启动。", o["after"]["html"])
        self.assertIn("没有找到 tmux 的安装命令，请手动安装 tmux 后再刷新页面", o["after"]["html"])
        self.assertNotIn("正在读取安装命令…", o["after"]["html"])
        o2 = self._run({"ok": False, "data": None})
        self.assertIn("读取安装命令失败，请手动安装 tmux 后再刷新页面", o2["after"]["html"])
        self.assertNotIn("正在读取安装命令…", o2["after"]["html"])


class R9WizardReturnTest(unittest.TestCase):
    def test_fill_wizard_providers_secondary_entry_prefer_and_manual_model_scope(self):
        fill = _between("function fillWizardProviders(", "function wizProvChanged()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function mk(id) {
  const cl = new Set();
  return els[id] = {id, value: "", textContent: "", innerHTML: "", dataset: {}, style: {}, disabled: false,
    classList: {toggle(c, on) { if (on) cl.add(c); else cl.delete(c); }, add(c) { cl.add(c); }, remove(c) { cl.delete(c); }, contains(c) { return cl.has(c); }}};
}
const els = {};
["wizProv", "wizProvWrap", "wizNoProv", "wizQuickRow", "wizModelWrap", "wizCreateBtn", "wizQuickBtn"].forEach(mk);
function $(id) { return els[id] || null; }
let WIZ = {busy: false};
let list = [];
function usableProviders() { return list; }
function snapshotModel() { return {cur: "old-manual", selVal: "__manual__", manual: "old-manual"}; }
const modelCalls = [];
function fillWizardModel(p, cur, keep) { modelCalls.push({id: p.id || "", cur, keep: keep ? "yes" : "no"}); }
""" + fill + r"""
const out = {};
fillWizardProviders(false);
out.none = {text: els.wizQuickBtn.textContent, primary: els.wizQuickBtn.classList.contains("primary"), quick: els.wizQuickRow.style.display};
list = [{id: "claude", name: "Claude", has_key: true}, {id: "deepseek", name: "DeepSeek", has_key: true}];
els.wizProv.value = "claude"; modelCalls.length = 0;
fillWizardProviders(true, "deepseek");
out.prefer = {value: els.wizProv.value, text: els.wizQuickBtn.textContent, primary: els.wizQuickBtn.classList.contains("primary"),
  quick: els.wizQuickRow.style.display, modelCall: modelCalls.slice(-1)[0]};
list = [{id: "deepseek", name: "DeepSeek", has_key: true}];
els.wizProv.value = "deepseek"; modelCalls.length = 0;
fillWizardProviders(true);
out.same = modelCalls.slice(-1)[0];
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["none"], {"text": "接入模型", "primary": True, "quick": "block"})
        self.assertEqual(o["prefer"]["value"], "deepseek")
        self.assertEqual(o["prefer"]["text"], "接入其他模型")
        self.assertFalse(o["prefer"]["primary"])
        self.assertEqual(o["prefer"]["quick"], "block")
        self.assertEqual(o["prefer"]["modelCall"], {"id": "deepseek", "cur": "", "keep": "no"})
        self.assertEqual(o["same"], {"id": "deepseek", "cur": "old-manual", "keep": "yes"})

    def test_quick_render_agy_from_wizard_returns_with_id_and_save_autoreturns(self):
        helper_block = _between("function helperBlockReason(id)", "function quickSafeText")
        quick_helpers = _between("function quickSafeText", "function askLabels")
        render = _between("function quickCtx()", "function showKeyChange")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function L(s) { return String(s == null ? "" : s); }
function platformText(p, a, b) { return a; }
function safeSignupUrl(u) { return u || ""; }
const els = {};
function mk(id) { return els[id] = {id, textContent: "", innerHTML: "", open: false, style: {}}; }
["qRec", "qList", "dWizard", "dQuick"].forEach(mk);
function $(id) { return els[id] || null; }
let P = [{id: "agy", name: "agy"}], PLATFORM = "mac";
""" + helper_block + "\n" + quick_helpers + "\n" + render + r"""
const out = {};
const items = [{id: "agy", name: "agy", kind: "account", needs_cli: "agy", cli_installed: true, installed: true, logged_in: true, available: true, note: "已登录"},
  {id: "deepseek", name: "DeepSeek", kind: "api", needs_cli: "claude", cli_installed: true, has_key: false, available: false}];
els.dWizard.open = true;
renderQuick({recommend: "agy", items});
out.wiz = els.qList.innerHTML;
els.dWizard.open = false;
renderQuick({recommend: "agy", items});
out.plain = els.qList.innerHTML;
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("quickContinueWizard(this.dataset.id)", o["wiz"])
        self.assertIn("回到向导继续", o["wiz"])
        self.assertIn('data-keyid="deepseek"', o["wiz"])
        self.assertNotIn("quickContinueWizard", o["plain"])
        self.assertIn("agy 暂不支持配置助手", o["plain"])
        save = _between("async function saveKeyInline(id)", "async function useHelper(id)")
        self.assertIn('if ($("dWizard") && $("dWizard").open) { WIZ.pickProv = id;', save)
        self.assertIn('if ($("dQuick") && $("dQuick").open) $("dQuick").close();', save)
        closed = _between("async function afterQuickClosed()", "function refreshAgentProviders()")
        self.assertIn("const prefer = WIZ.pickProv || \"\";", closed)
        self.assertIn("fillWizardProviders(true, prefer);", closed)
        self.assertIn("function recheckLogin()", HTML)
        self.assertIn('onclick="recheckLogin()"', HTML)
        qcw = _between("function quickContinueWizard(", "function askLabels")
        self.assertIn("WIZ.pickProv = String(id)", qcw)

    def test_readme_describes_auto_return_secondary_button_and_cli_requirement(self):
        zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        en = (ROOT / "README.md").read_text(encoding="utf-8")
        for token in ("接入模型", "接入其他模型", "自动回到向导", "Claude Code 命令行工具"):
            self.assertIn(token, zh, token)
        for token in ("Connect a model", "Connect another model", "returns automatically", "Claude Code command-line tool"):
            self.assertIn(token, en, token)


class R10WizardRetryTest(unittest.TestCase):
    def test_lock_fields_and_action_labels(self):
        block = _between("function wizardActionLabel", "let WIZ =")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
const els = {};
function mk(id) { return els[id] = {id, disabled: false, textContent: "", attrs: {}, className: "", classList: {set: new Set(), toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); }} , setAttribute(k, v) { this.attrs[k] = v; }}; }
["wizName", "wizTitle", "wizWorkdir", "wizProv", "wizModelSel", "wizModel", "wizQuickBtn", "wizCreateBtn"].forEach(mk);
function $(id) { return els[id] || null; }
function usableProviders() { return [{id: "claude", name: "Claude"}]; }
let WIZ = {busy: false, created: null};
""" + block + r"""
const out = {};
out.labels = [wizardActionLabel()];
WIZ.created = {name: "p", boss: "boss", mode: "boss"};
out.labels.push(wizardActionLabel());
lockWizardFields("boss");
out.boss = {proj: ["wizName", "wizTitle", "wizWorkdir"].map(id => els[id].disabled), prov: ["wizProv", "wizModelSel", "wizModel", "wizQuickBtn"].map(id => els[id].disabled)};
setWizardBusy(false);
out.bossBtn = {text: els.wizCreateBtn.textContent, disabled: els.wizCreateBtn.disabled};
WIZ.created = {name: "p", boss: "boss", mode: "up"};
out.labels.push(wizardActionLabel());
lockWizardFields("up");
out.up = {all: ["wizName", "wizTitle", "wizWorkdir", "wizProv", "wizModelSel", "wizModel", "wizQuickBtn"].map(id => els[id].disabled)};
setWizardBusy(false);
out.upBtn = {text: els.wizCreateBtn.textContent};
lockWizardFields("");
out.unlocked = ["wizName", "wizTitle", "wizWorkdir", "wizProv", "wizModelSel", "wizModel", "wizQuickBtn"].map(id => els[id].disabled);
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["labels"], ["创建并启动", "重试创建总管", "重试启动"])
        self.assertEqual(o["boss"], {"proj": [True, True, True], "prov": [False, False, False, False]})
        self.assertEqual(o["bossBtn"], {"text": "重试创建总管", "disabled": False})
        self.assertEqual(o["up"], {"all": [True, True, True, True, True, True, True]})
        self.assertEqual(o["upBtn"]["text"], "重试启动")
        self.assertEqual(o["unlocked"], [False, False, False, False, False, False, False])

    def test_retry_wizard_boss_repairs_without_recreating_project(self):
        fn = _between("async function wizardBossAgent", "async function startWizard()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function cleanCliText(s) { return String(s || ""); }
const els = {wizProv: {value: "deepseek"}, wizModelSel: {value: ""}, wizModel: {value: "m"}, wizWorkdir: {value: "~/proj"}, wizErr: {textContent: ""}, dWizard: {open: true}};
function $(id) { return els[id] || null; }
let WIZ = {created: {name: "p1", boss: "boss", mode: "boss", workdir: "~/proj"}};
let location = {hash: "#/"}, WIZ_LEAD = {};
function wizardNavSnapshot() { return {epoch: 1, hash: location.hash}; }
function usableProviders() { return [{id: "deepseek", name: "DeepSeek"}]; }
function modelSelectValue() { return "deepseek-chat"; }
function setWizardFieldError(input, errId, msg) { els.wizErr.textContent = msg; }
function lockWizardFields(m) { events.push("lock:" + m); }
function wizardLooksStarted(a) { return !!(a && (a.running === true || ["idle", "busy", "ask", "menu", "quota"].includes(a.st))); }
function wizardAgentOf(st, boss) { return ((st && st.data && st.data.agents) || []).find(a => a && a.name === boss) || null; }
const events = [];
async function wizardEnterProject(name, boss) { events.push("enter:" + name); WIZ.created = null; return "entered"; }
async function startWizardProjectUp(name, boss) { events.push("up:" + name); return "up"; }
let reply = null, stateReply = null;
function reset() {
  WIZ = {created: {name: "p1", boss: "boss", mode: "boss", workdir: "~/proj"}};
  els.dWizard.open = true; els.wizErr.textContent = ""; events.length = 0;
}
function defer() { let resolve; const p = new Promise(r => resolve = r); return {p, resolve}; }
async function actRes(d) { events.push("act:" + d.act + ":" + d.name); return await reply; }
async function fetchJSON(url) { events.push("fetch:" + url.split("?")[0]); return await stateReply; }
""" + fn + r"""
(async () => {
  const out = {};
  // 1) 已创建并启动：ui.py add 的真实成功返回 + 后端状态里总管在跑
  reset();
  reply = {httpOk: true, ok: true, msg: "已创建 boss，已启动"};
  stateReply = {ok: true, data: {project: "p1", agents: [{name: "boss", boss: true, st: "idle", running: true}]}};
  out.started = await retryWizardBoss();
  out.startedEvents = events.slice(); out.startedErr = els.wizErr.textContent;
  // 2) 已登记未启动：ui.py add 真实失败返回 + 状态里有总管但没运行
  reset();
  reply = {httpOk: true, ok: true, msg: "已登记 boss（deepseek / deepseek-chat）。hub up boss 启动\n会话已创建，但没启动起来：启动失败：需要登录"};
  stateReply = {ok: true, data: {project: "p1", agents: [{name: "boss", boss: true, st: "off", stopped: true, status_label: "已退出"}]}};
  out.registered = await retryWizardBoss();
  out.registeredState = {mode: WIZ.created && WIZ.created.mode, events: events.slice()};
  // 3) 未登记：add 报错 + 状态里没有总管
  reset();
  reply = {httpOk: true, ok: true, msg: "出错：已有同名会话 boss"};
  stateReply = {ok: true, data: {project: "p1", agents: []}};
  out.missing = await retryWizardBoss();
  out.missingState = {mode: WIZ.created && WIZ.created.mode, err: els.wizErr.textContent, events: events.slice()};
  // 4) actRes 在途时关掉重开向导：旧结果必须丢弃，不再查状态/不跳转
  reset();
  const dAct = defer(); reply = dAct.p; stateReply = {ok: true, data: {project: "p1", agents: [{name: "boss", st: "idle"}]}};
  const pAct = retryWizardBoss();
  WIZ = {created: {name: "p2", boss: "boss", mode: "boss", workdir: "/w2"}};
  dAct.resolve({httpOk: true, ok: true, msg: "已创建 boss，已启动"});
  out.staleAct = await pAct; out.staleActEvents = events.slice();
  // 5) 查状态在途时关掉重开向导
  reset();
  reply = Promise.resolve({httpOk: true, ok: true, msg: "已创建 boss，已启动"});
  const dSt = defer(); stateReply = dSt.p;
  const pSt = retryWizardBoss();
  await new Promise(r => setTimeout(r, 0));
  WIZ = {created: {name: "p3", boss: "boss", mode: "boss", workdir: "/w3"}};
  dSt.resolve({ok: true, data: {project: "p1", agents: [{name: "boss", st: "idle"}]}});
  out.staleState = await pSt; out.staleStateEvents = events.slice();
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["started"], "entered")
        self.assertEqual(o["startedEvents"], ["act:add:boss", "fetch:/api/state", "enter:p1"])
        self.assertEqual(o["startedErr"], "")
        self.assertEqual(o["registered"], "up")
        self.assertEqual(o["registeredState"], {"mode": "up", "events": ["act:add:boss", "fetch:/api/state", "lock:up", "up:p1"]})
        self.assertFalse(o["missing"])
        self.assertEqual(o["missingState"]["mode"], "boss")
        self.assertIn("已有同名会话 boss", o["missingState"]["err"])
        self.assertEqual(o["missingState"]["events"], ["act:add:boss", "fetch:/api/state"])
        self.assertFalse(o["staleAct"])
        self.assertEqual(o["staleActEvents"], ["act:add:boss"])
        self.assertFalse(o["staleState"])
        self.assertEqual(o["staleStateEvents"], ["act:add:boss", "fetch:/api/state"])
        start = _between("async function startWizard()", "function autoProjectId")
        self.assertIn('if (WIZ.created.mode === "boss" || WIZ.created.mode === "check") return await retryWizardBoss();', start)
        self.assertIn('mode: "boss"', start)
        self.assertIn('lockWizardFields("boss");', start)
        up = _between("async function startWizardProjectUp", "function wizardBackgroundDone")
        self.assertIn('mode: "up"', up)
        self.assertIn('lockWizardFields("up");', up)
        ow = _between("async function openWizard()", "function wizNameChanged()")
        self.assertIn('lockWizardFields("");', ow)


class R11DisplayNameOptionTest(unittest.TestCase):
    def test_display_name_starting_with_double_dash_is_rejected(self):
        helpers = _between("function wizardWorkdir", "function nonHqProjects")
        js = r"""
""" + helpers + r"""
console.log(JSON.stringify({"--demo": titleOptionProblem("--demo"), "--": titleOptionProblem("--"),
  "-one": titleOptionProblem("-one"), "ok": titleOptionProblem("我的项目"), "empty": titleOptionProblem("")}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["--demo"], "显示名不能以 -- 开头")
        self.assertEqual(o["--"], "显示名不能以 -- 开头")
        self.assertEqual(o["-one"], "")
        self.assertEqual(o["ok"], "")
        self.assertEqual(o["empty"], "")
        start = _between("async function startWizard()", "function autoProjectId")
        self.assertIn("const titleProblem = titleOptionProblem(wizAutoTitle);", start)
        self.assertIn('setWizardFieldError(null, "wizErr", tr(titleProblem))', start)
        cp = _between("async function createProject(", "async function refreshQuickMap()")
        self.assertIn("const titleProblem = titleOptionProblem(title);", cp)
        self.assertIn("return fail(tr(titleProblem));", cp)


class SideFixesTest(unittest.TestCase):
    def test_save_key_uses_css_escape_and_provider_switch_clears_manual_model(self):
        save = _between("async function saveKeyInline(id)", "async function useHelper(id)")
        self.assertIn('document.querySelector(`[data-keyid="${CSS.escape(String(id))}"]`)', save)
        fn = _between("function wizProvChanged()", "async function loadProviders")
        js = r"""
function tr(s) { return s; }
const calls = [];
function $(id) { return id === "wizProv" ? {value: "kimi"} : null; }
function usableProviders() { return [{id: "kimi", name: "Kimi"}]; }
function setWizardFieldError() {}
function fillWizardModel(p, cur, keep) { calls.push({id: p.id, cur, keep}); }
""" + fn + r"""
wizProvChanged();
console.log(JSON.stringify(calls));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        calls = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(calls, [{"id": "kimi", "cur": "", "keep": None}])


class T1QuickRecheckTest(unittest.TestCase):
    def test_recheck_button_on_top_and_auto_recheck_on_focus(self):
        dlg = _between('<dialog id="dQuick"', "</dialog>")
        top = dlg.index("重新检测")
        self.assertLess(top, dlg.index('id="qRec"'))
        self.assertGreaterEqual(dlg.count("openQuick()"), 2)
        self.assertIn('addEventListener("focus", quickFocusRecheck);', HTML)
        fn = _between("function quickFocusRecheck()", "async function quickSilentRecheck()")
        js = r"""
let called = 0, quickAutoAt = 0;
const Date = {now: () => 100000};
const els = {dQuick: {open: true}, dLogin: {open: false}};
function $(id) { return els[id] || null; }
function quickSilentRecheck() { called++; }
function openQuick() { called += 100; }
""" + fn + r"""
const out = {};
quickFocusRecheck(); out.open = called;
els.dQuick.open = false; quickFocusRecheck(); out.closed = called;
els.dQuick.open = true; els.dLogin.open = true; quickFocusRecheck(); out.login = called;
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o, {"open": 1, "closed": 1, "login": 1})


class T2AgyEmptyInstallTest(unittest.TestCase):
    def test_agy_without_install_cmd_shows_official_link_not_empty_copy_box(self):
        helpers = _between("function quickSafeText", "function quickDesc")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
""" + helpers + r"""
console.log(JSON.stringify({
  noCmd: quickInstallHtml({id: "agy", needs_cli: "agy", install_cmd: "", cli_installed: false}),
  hasCmd: quickInstallHtml({id: "agy", needs_cli: "agy", install_cmd: "curl example", cli_installed: false}),
  claudeNoCmd: quickInstallHtml({id: "claude", needs_cli: "claude", install_cmd: "", cli_installed: false})
}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("https://antigravity.google/", o["noCmd"])
        self.assertIn('target="_blank"', o["noCmd"])
        self.assertIn("官网", o["noCmd"])
        self.assertNotIn("data-qcmd", o["noCmd"])
        self.assertNotIn("复制命令", o["noCmd"])
        self.assertNotIn("没有可复制的安装命令", o["noCmd"])
        self.assertIn("data-qcmd", o["hasCmd"])
        self.assertIn("curl example", o["hasCmd"])
        self.assertIn("复制命令", o["hasCmd"])
        self.assertNotIn("data-qcmd", o["claudeNoCmd"])
        self.assertIn("https://docs.claude.com/en/docs/claude-code/overview", o["claudeNoCmd"])
        self.assertIn("打开 Claude Code 官方安装页面", o["claudeNoCmd"])


class T3QuickInstallOnceTest(unittest.TestCase):
    def test_shared_claude_install_command_shown_once_at_top(self):
        dlg = _between('<dialog id="dQuick"', "</dialog>")
        self.assertLess(dlg.index('id="qTopInstall"'), dlg.index('id="qList"'))
        helper_block = _between("function helperBlockReason(id)", "function quickSafeText")
        quick_helpers = _between("function quickSafeText", "function askLabels")
        render = _between("function quickCtx()", "function showKeyChange")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function L(s) { return String(s == null ? "" : s); }
function platformText(p, a, b) { return a; }
function safeSignupUrl(u) { return u || ""; }
const els = {};
function mk(id) { return els[id] = {id, textContent: "", innerHTML: "", open: false, style: {}}; }
["qRec", "qList", "qTopInstall", "dWizard", "dQuick"].forEach(mk);
function $(id) { return els[id] || null; }
let P = [{id: "claude", name: "Claude"}, {id: "deepseek", name: "DeepSeek"}, {id: "agy", name: "agy"}];
let PLATFORM = "mac";
""" + helper_block + "\n" + quick_helpers + "\n" + render + r"""
const cmd = "curl -fsSL https://claude.ai/install.sh | bash";
renderQuick({recommend: "claude", items: [
  {id: "claude", name: "Claude", kind: "account", cli_installed: false, install_cmd: cmd, logged_in: false, available: false},
  {id: "deepseek", name: "DeepSeek", kind: "api", cli_installed: false, install_cmd: cmd, has_key: true, available: false},
  {id: "agy", name: "agy", kind: "account", needs_cli: "agy", cli_installed: false, install_cmd: "", logged_in: false, available: false}
]});
const all = els.qTopInstall.innerHTML + els.qList.innerHTML;
const out = {top: els.qTopInstall.innerHTML, list: els.qList.innerHTML, cmdCount: all.split(cmd).length - 1,
  qcmdCount: (all.match(/data-qcmd/g) || []).length, copyCount: (all.match(/复制命令/g) || []).length};
renderQuick({recommend: "claude", items: [{id: "claude", name: "Claude", kind: "account", cli_installed: true, logged_in: true, available: true}]});
out.emptyTop = els.qTopInstall.innerHTML;
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("需要先安装 Claude Code", o["top"])
        self.assertEqual(o["cmdCount"], 1)
        self.assertEqual(o["qcmdCount"], 1)
        self.assertEqual(o["copyCount"], 1)
        self.assertIn("以下厂商需要先安装 Claude Code 才能用：Claude、DeepSeek", o["top"])
        self.assertIn("按 ⌘+空格，输入“终端”并回车；粘贴上面的命令再按回车；装完回到这里点“重新检测”", o["top"])
        self.assertEqual(o["list"].count("需要先安装 Claude Code 才能用 "), 2)
        self.assertIn("需要先安装 Claude Code 才能用 Claude（安装方法见顶部）", o["list"])
        self.assertIn("需要先安装 Claude Code 才能用 DeepSeek（安装方法见顶部）", o["list"])
        self.assertNotIn("data-qcmd", o["list"])
        self.assertIn("https://antigravity.google/", o["list"])
        self.assertEqual(o["emptyTop"], "")


class T4OllamaWizardModelsTest(unittest.TestCase):
    def test_wizard_ollama_lists_local_models_and_preselects_first(self):
        fn = _between("function fillWizardModel(", "function fillWizardProviders(")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s || ""); }
const els = {};
function mk(id) { return els[id] = {id, value: "", style: {}, textContent: "", innerHTML: ""}; }
["wizProv", "wizModelSel", "wizModel", "wizModelHint"].forEach(mk);
els.wizProv.value = "ollama";
function $(id) { return els[id] || null; }
const calls = [];
function modelSelectFillEls(sel, inp, p, rows, cur) { calls.push({rows: rows === undefined ? "undef" : rows, cur}); if (rows) { inp.value = ""; inp.style.display = "none"; sel.value = cur; } }
function applyKeepModel() {}
function modelOptions() { return []; }
function snapshotModel() { return {cur: ""}; }
function fetchOllamaModelRows() { return Promise.resolve(["qwen2.5:7b", "llama3.2"]); }
function fetchAgyModelRows() { return Promise.resolve([]); }
function agyManualSnapshot() { return {text: null}; }
function agyFillPreservingManual() {}
let wizModelSeq = 0, wizModelEdited = false;
""" + fn + r"""
(async () => {
  const p = {id: "ollama", name: "Ollama"};
  fillWizardModel(p, "", null);
  await new Promise(r => setTimeout(r, 0));
  console.log(JSON.stringify({last: calls.slice(-1)[0], calls: calls.length, sel: els.wizModelSel.value, inpVal: els.wizModel.value, inpDisplay: els.wizModel.style.display}));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["last"], {"rows": ["qwen2.5:7b", "llama3.2"], "cur": "qwen2.5:7b"})
        self.assertEqual(o["sel"], "qwen2.5:7b")
        self.assertEqual(o["inpDisplay"], "none")
        self.assertIn("fetchOllamaModelRows()", fn)
        self.assertIn('p.id === "ollama"', fn)


class T5DisplayNamesTest(unittest.TestCase):
    def test_project_display_name_in_crumb_and_boss_session_labeled_lead(self):
        helpers = _between("function projectBossName(p)", "function projectHover(p)")
        disp_fn = _between("function disp(a)", "function dispTip(a)")
        meta_fn = _between("function projectMeta(p)", "function quotaAlert")
        hover_fn = _between("function projectHover(p)", "function quotaTagInfo(")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s || ""); }
let LANG = "zh";
let HOME_VIEW = false, CUR_PROJECT = "proj-abc";
let META = {multi: true, projects: [{name: "proj-abc", title: "我的项目"}]};
let SIDEBAR = null;
const els = {crumb: {textContent: ""}};
function $(id) { return els[id] || null; }
""" + helpers + "\n" + disp_fn + "\n" + meta_fn + "\n" + hover_fn + r"""
const out = {};
syncCrumb();
out.crumb = els.crumb.textContent;
HOME_VIEW = true; syncCrumb(); out.homeCrumb = els.crumb.textContent;
HOME_VIEW = false; META = {multi: true, projects: []}; SIDEBAR = {projects: [{name: "proj-abc", title: "侧栏项目"}]};
out.sidebarName = projectDisplayName("proj-abc");
out.fallback = projectDisplayName("proj-zzz");
out.disp = [disp({name: "boss", boss: true}), disp({name: "boss", boss: true, label: "老王"}), disp({name: "worker"})];
const mDefault = projectMeta({boss: "boss", tasks: {"进行中": 1, "待验收": 0}, online: 1, agents_count: 2});
const mNamed = projectMeta({boss: "pm", tasks: {"进行中": 1, "待验收": 0}, online: 1, agents_count: 2});
out.meta = {default: mDefault, named: mNamed};
out.hover = projectHover({title: "我的项目", boss: "boss", online: 1, agents_count: 1, tasks: {}});
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["crumb"], "我的项目")
        self.assertEqual(o["homeCrumb"], "大总管")
        self.assertEqual(o["sidebarName"], "侧栏项目")
        self.assertEqual(o["fallback"], "proj-zzz")
        self.assertEqual(o["disp"], ["总管", "老王", "worker"])
        self.assertNotIn("boss", o["meta"]["default"])
        self.assertIn("在线 1/2", o["meta"]["default"])
        self.assertIn("总管 pm", o["meta"]["named"])
        self.assertNotIn("boss", o["hover"])
        self.assertIn("总管", o["hover"])
        route = _between("function route()", "function pcMarkPendingRequestFailed")
        self.assertIn("syncCrumb();", route)
        self.assertNotIn('$("crumb").textContent = CUR_PROJECT', route)
        self.assertIn("syncCrumb();", _between("async function loadSidebar()", "function renderProjectFilters"))
        self.assertIn("syncCrumb();", _between("async function refreshHome()", "async function drawHqScreen()"))
        self.assertIn("projectDisplayName(p.name)", HTML)


class T6LoginBoxTest(unittest.TestCase):
    def test_static_login_box_code_input_links_and_auto_close_hooks(self):
        dlg = _between('<dialog id="dLogin">', "</dialog>")
        self.assertIn('id="loginCodeInput"', dlg)
        self.assertIn("浏览器给了授权码？粘贴到这里", dlg)
        self.assertIn("submitLoginCode()", dlg)
        self.assertIn(">提交</button>", dlg)
        self.assertRegex(dlg, r'id="loginCodeRow"[^>]*style="display:none[^"]*"')
        login_js = _between("async function doLogin(id)", "function closeLogin()")
        self.assertIn("loginInputAvailable(id, project)", login_js)
        self.assertIn("loginCodeRow", login_js)
        self.assertIn("loginTick(id, seq)", login_js)
        tick = _between("async function loginTick(id, seq)", "async function doLogin(id)")
        self.assertIn("await loginCheck(id, seq)", tick)
        self.assertIn("await loginComplete(id, seq)", tick)
        self.assertIn("renderLoginScreen(", tick)

    def test_login_screen_links_https_only_and_open_in_browser(self):
        block = _between("function loginScreenHtml(text)", "function renderLoginScreen(text)")
        js = r"""
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function tr(s) { return s; }
const opened = [];
const window = {open(u, t, f) { opened.push([u, t, f]); return {}; }};
""" + block + r"""
const html = loginScreenHtml("Visit https://claude.ai/oauth/authorize?code=1, then http://evil.example/x and javascript:alert(1) and https://console.anthropic.com/ok. <b>");
const out = {html, openHttps: openLoginUrl("https://claude.ai/oauth/authorize?code=1"), openHttp: openLoginUrl("http://evil.example/x"),
  openJs: openLoginUrl("javascript:alert(1)"), opened};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("https://claude.ai/oauth/authorize?code=1", o["html"])
        self.assertIn("https://console.anthropic.com/ok", o["html"])
        self.assertEqual(o["html"].count("onclick=\"openLoginUrl(this.dataset.url)\""), 2)
        self.assertNotIn('data-url="http://', o["html"])
        self.assertNotIn('data-url="javascript:', o["html"])
        self.assertNotIn("<b>", o["html"])
        self.assertTrue(o["openHttps"])
        self.assertFalse(o["openHttp"])
        self.assertFalse(o["openJs"])
        self.assertEqual(o["opened"], [["https://claude.ai/oauth/authorize?code=1", "_blank", "noopener"]])

    def test_submit_code_clears_and_never_stores_and_redacts_errors(self):
        fn = _between("async function submitLoginCode()", "async function loginCheck(id, seq)")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s == null ? "" : s); }
function redactKey(msg, key) { const k = String(key || ""); return k ? String(msg || "").split(k).join("***") : String(msg || ""); }
function toast() {}
const els = {loginCodeInput: {value: ""}, loginCodeErr: {textContent: ""}, loginName: {textContent: "claude"}};
function $(id) { return els[id] || null; }
let quickLoginId = "claude", loginSeq = 1, loginSubmitSeq = 0, loginSession = {seq: 1, id: "claude", project: "p1"};
const calls = [];
let reply = {httpOk: true, ok: true, msg: "已发送"};
async function actRes(d) { calls.push(d); return reply; }
const stores = [];
const localStorage = {setItem(k, v) { stores.push([k, v]); }};
""" + fn + r"""
(async () => {
  const out = {};
  els.loginCodeInput.value = "sk-auth-CODE-123";
  out.ok = await submitLoginCode();
  out.afterOk = {value: els.loginCodeInput.value, err: els.loginCodeErr.textContent, call: calls.slice(-1)[0], stores: stores.slice()};
  els.loginCodeInput.value = "";
  out.empty = await submitLoginCode();
  out.emptyErr = els.loginCodeErr.textContent;
  const n = calls.length;
  reply = {httpOk: true, ok: false, msg: "登录窗口不存在：sk-auth-CODE-999"};
  els.loginCodeInput.value = "sk-auth-CODE-999";
  out.fail = await submitLoginCode();
  out.afterFail = {value: els.loginCodeInput.value, err: els.loginCodeErr.textContent, callsAdded: calls.length - n};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(o["ok"])
        self.assertEqual(o["afterOk"]["value"], "")
        self.assertEqual(o["afterOk"]["call"], {"act": "login_input", "id": "claude", "text": "sk-auth-CODE-123", "project": "p1"})
        self.assertEqual(o["afterOk"]["stores"], [])
        self.assertFalse(o["empty"])
        self.assertEqual(o["emptyErr"], "请先粘贴授权码")
        self.assertFalse(o["fail"])
        self.assertEqual(o["afterFail"]["value"], "")
        self.assertIn("登录窗口不存在", o["afterFail"]["err"])
        self.assertNotIn("sk-auth-CODE-999", o["afterFail"]["err"])
        self.assertEqual(o["afterFail"]["callsAdded"], 1)
        self.assertNotIn("localStorage", fn)
        self.assertNotIn("sessionStorage", fn)
        self.assertNotIn("DRAFTS", fn)

    def test_old_backend_hides_code_input_new_backend_shows_it(self):
        fn = _between("async function loginInputAvailable(id, project)", "async function submitLoginCode()")
        js = r"""
let reply = {httpOk: true, ok: true, msg: "未知操作"};
const calls = [];
async function actRes(d) { calls.push(d); return reply; }
let loginInputSupport = null;
""" + fn + r"""
(async () => {
  const out = {};
  out.old = await loginInputAvailable("claude");
  out.oldCalls = calls.length;
  loginInputSupport = null; reply = {httpOk: true, ok: true, msg: "授权码不能为空"};
  out.neu = await loginInputAvailable("claude");
  loginInputSupport = null; reply = {httpOk: true, ok: false, msg: "登录窗口不存在"};
  out.winMissing = await loginInputAvailable("claude");
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["old"])
        self.assertEqual(o["oldCalls"], 1)
        self.assertTrue(o["neu"])
        self.assertTrue(o["winMissing"])
        self.assertIn("loginInputSupport", HTML)

    def test_login_tick_renders_links_and_auto_closes_back_to_wizard(self):
        block = _between("async function loginCheck(id, seq)", "async function recheckLogin()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
let quickLoginId = "agy", loginPoll = null, loginChecking = 0, loginSeq = 1, loginSession = {seq: 1, id: "agy", project: "p1"};
const els = {
  dLogin: {open: true, close() { this.open = false; closed = true; }},
  dQuick: {open: true, close() { this.open = false; quickClosed = true; }},
  dWizard: {open: true},
  loginScreen: {innerHTML: ""}
};
let closed = false, quickClosed = false, afterClosed = 0;
const WIZ = {};
function $(id) { return els[id] || null; }
function afterQuickClosed() { afterClosed++; }
function renderLoginScreen(t) { els.loginScreen.innerHTML = loginScreenHtml(t); }
function loginScreenHtml(t) { return "HTML:" + t; }
let P = [], QMAP = {}, QREC = "";
function providerReady(p, q) { return !!(q && (q.available || q.logged_in)); }
async function fetchJSON(url) {
  if (url.startsWith("/api/screen")) return {ok: true, data: {text: "open https://antigravity.google/login"}};
  if (url.startsWith("/api/providers")) return {ok: true, data: [{id: "agy", name: "agy", needs_key: false}]};
  if (url.startsWith("/api/quickconnect")) return {ok: true, data: {recommend: "agy", items: [{id: "agy", available: true, logged_in: true}]}};
  return {ok: true, data: {}};
}
""" + block + r"""
(async () => {
  const done = await loginTick("agy", 1);
  console.log(JSON.stringify({done, closed, quickClosed, pick: WIZ.pickProv, screen: els.loginScreen.innerHTML,
    after: afterClosed, quickOpen: els.dQuick.open, loginOpen: els.dLogin.open, checking: loginChecking}));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(o["done"])
        self.assertTrue(o["closed"])
        self.assertTrue(o["quickClosed"])
        self.assertEqual(o["pick"], "agy")
        self.assertEqual(o["screen"], "HTML:open https://antigravity.google/login")
        self.assertFalse(o["quickOpen"])
        self.assertFalse(o["loginOpen"])
        self.assertEqual(o["checking"], 0)


class T1ReworkSilentRecheckTest(unittest.TestCase):
    def test_focus_recheck_is_throttled_silent_and_never_calls_openQuick(self):
        block = _between("function quickFocusRecheck()", "async function quickSilentRecheck()")
        js = r"""
let now = 100000, quickAutoAt = 0;
const Date = {now: () => now};
const els = {dQuick: {open: true}, dLogin: {open: false}};
function $(id) { return els[id] || null; }
let silent = 0, opened = 0;
function quickSilentRecheck() { silent++; }
function openQuick() { opened++; }
""" + block + r"""
const out = {};
quickFocusRecheck(); out.first = [silent, opened];
quickFocusRecheck(); out.same = [silent, opened];
now += 4999; quickFocusRecheck(); out.under5s = [silent, opened];
now += 1; quickFocusRecheck(); out.at5s = [silent, opened];
els.dLogin.open = true; now += 5000; quickFocusRecheck(); out.loginOpen = [silent, opened];
els.dLogin.open = false; els.dQuick.open = false; now += 5000; quickFocusRecheck(); out.closed = [silent, opened];
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["first"], [1, 0])
        self.assertEqual(o["same"], [1, 0])
        self.assertEqual(o["under5s"], [1, 0])
        self.assertEqual(o["at5s"], [2, 0])
        self.assertEqual(o["loginOpen"], [2, 0])
        self.assertEqual(o["closed"], [2, 0])
        self.assertNotIn("openQuick()", block)

    def test_quick_apply_updates_only_changed_rows_and_preserves_unsaved_input(self):
        block = _between("function quickCtx()", "function showKeyChange")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function L(s) { return String(s == null ? "" : s); }
function platformText(p, a) { return a; }
function safeSignupUrl(u) { return u || ""; }
let PLATFORM = "mac";
function helperBlockReason() { return ""; }
function quickCliName(i) { return (i && (i.needs_cli || (i.id === "agy" ? "agy" : ""))) === "agy" ? "agy" : "Claude Code"; }
function quickSafeText(s) { return String(s || ""); }
function quickInstallHtml() { return "INSTALL"; }
function quickInstallTopHtml() { return "TOP"; }
function quickDesc() { return "DESC"; }
const CSS = {escape(s) { return String(s); }};
globalThis.document = {activeElement: null};
let quickSaving = 0, quickRowSigs = {}, quickLastSig = "";
const P = [];
const els = {qRec: {textContent: ""}, qTopInstall: {innerHTML: ""}, qList: null};
function $(id) { return els[id] || null; }
let replaceCount = 0;
const rows = [];
function mkRow(id, html) {
  const inputs = /data-keyid=/.test(html) ? [{value: ""}] : [];
  const row = {dataset: {qid: id}, _html: html, removed: false, inputs, replaced: 0,
    querySelectorAll(sel) { return sel === "input[data-keyid]" ? row.inputs : []; },
    contains(el) { return row.inputs.includes(el); },
    remove() { row.removed = true; },
    get outerHTML() { return row._html; },
    set outerHTML(v) { row._html = v; row.replaced++; replaceCount++; row.inputs.length = 0; }};
  return row;
}
els.qList = {innerHTML: "", scrollTop: 42,
  querySelectorAll(sel) {
    if (sel === ".member[data-qid]") return rows.filter(r => !r.removed);
    if (sel === "input[data-keyid]") return rows.filter(r => !r.removed).flatMap(r => r.inputs);
    return [];
  },
  querySelector(sel) {
    const m = sel.match(/data-qid="([^"]+)"/);
    return m ? rows.find(r => !r.removed && r.dataset.qid === m[1]) || null : null;
  },
  insertAdjacentHTML(pos, html) { rows.push(mkRow("new", html)); }};
function seed(d) {
  rows.length = 0; replaceCount = 0;
  const v = quickView(d); quickLastSig = v.sig; quickRowSigs = {};
  v.rows.forEach(r => { quickRowSigs[r.id] = r.html; rows.push(mkRow(r.id, r.html)); });
  return rows.slice();
}
""" + block + r"""
const claude = {id: "claude", name: "Claude", kind: "account", cli_installed: true, installed: true, logged_in: false, available: false};
const ds = {id: "deepseek", name: "DeepSeek", kind: "api", cli_installed: true, has_key: false, available: false};
const kimi = {id: "kimi", name: "Kimi", kind: "api", cli_installed: true, has_key: false, available: false};
const d1 = {recommend: "claude", items: [claude, ds, kimi]};
const seedRows = seed(d1);
const claudeRow = seedRows[0], dsRow = seedRows[1], kimiRow = seedRows[2];
const out = {};
const d2 = {recommend: "claude", items: [claude, ds, Object.assign({}, kimi, {has_key: true, available: true})]};
out.changed = quickApply(d2, {skipAllIfUnsaved: true});
out.afterChange = {replaces: replaceCount, claudeReplaced: claudeRow.replaced, dsReplaced: dsRow.replaced, kimiReplaced: kimiRow.replaced,
  listHtml: els.qList.innerHTML, scroll: els.qList.scrollTop};
out.same = quickApply(d2, {});
out.sameReplaces = replaceCount;
dsRow.inputs[0].value = "sk-unsaved-key";
document.activeElement = dsRow.inputs[0];
const d3 = {recommend: "claude", items: [claude, Object.assign({}, ds, {has_key: true, available: true}), Object.assign({}, kimi, {has_key: true, available: true})]};
out.autoBlocked = quickApply(d3, {skipAllIfUnsaved: true});
out.autoReplaces = replaceCount;
const d4 = {recommend: "claude", items: [Object.assign({}, claude, {logged_in: true, available: true}), Object.assign({}, ds, {has_key: true, available: true}), Object.assign({}, kimi, {has_key: true, available: true})]};
out.manual = quickApply(d4, {});
out.manualState = {replaces: replaceCount, dsReplaced: dsRow.replaced, claudeReplaced: claudeRow.replaced,
  dsValue: dsRow.inputs[0].value, scroll: els.qList.scrollTop};
quickSaving = 1; document.activeElement = null; dsRow.inputs[0].value = "";
out.savingBlocked = quickApply({recommend: "claude", items: [claude, ds, kimi]}, {skipAllIfUnsaved: true});
out.savingReplaces = replaceCount;
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(o["changed"])
        self.assertEqual(o["afterChange"], {"replaces": 1, "claudeReplaced": 0, "dsReplaced": 0, "kimiReplaced": 1,
                                            "listHtml": "", "scroll": 42})
        self.assertFalse(o["same"])
        self.assertEqual(o["sameReplaces"], 1)
        self.assertFalse(o["autoBlocked"])
        self.assertEqual(o["autoReplaces"], 1)
        self.assertTrue(o["manual"])
        self.assertEqual(o["manualState"], {"replaces": 2, "dsReplaced": 0, "claudeReplaced": 1, "dsValue": "sk-unsaved-key", "scroll": 42})
        self.assertFalse(o["savingBlocked"])
        self.assertEqual(o["savingReplaces"], 2)


class LabelPrefillTest(unittest.TestCase):
    def test_rename_prefill_uses_real_label_or_session_name_not_translated_lead(self):
        fn = _between("function openLabel(name)", "function closeLabel()")
        js = r"""
function tr(s) { return s; }
const els = {labelInput: {value: "", placeholder: "", focused: 0, selected: 0, focus() { this.focused++; }, select() { this.selected++; }},
  labelBase: {textContent: ""}, labelMsg: {textContent: ""}, dLabel: {open: false, showModal() { this.open = true; }}};
function $(id) { return els[id] || null; }
function disp(a) { return (a && a.boss) ? "总管" : ((a && a.name) || ""); }
const S = {agents: [{name: "worker", boss: true}, {name: "boss", boss: true}, {name: "boss2", boss: true, label: "老王"}, {name: "helper"}]};
function labelPreview() {}
""" + fn + r"""
const out = {};
const snap = () => [els.labelInput.value, els.labelInput.placeholder];
openLabel("worker"); out.worker = snap();
els.dLabel.open = false; openLabel("boss"); out.boss = snap();
els.dLabel.open = false; openLabel("boss2"); out.labelled = snap();
els.dLabel.open = false; openLabel("helper"); out.helper = snap();
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o, {"worker": ["", "worker"], "boss": ["", "boss"], "labelled": ["老王", "留空恢复默认显示"], "helper": ["", "helper"]})


class U2LoginSessionIsolationTest(unittest.TestCase):
    def _run(self):
        block = _between("async function submitLoginCode()", "let keyNonce = null, keyHold = false;")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s == null ? "" : s); }
function redactKey(msg, key) { const k = String(key || ""); return k ? String(msg || "").split(k).join("***") : String(msg || ""); }
function defer() { let resolve; const p = new Promise(r => resolve = r); return {p, resolve}; }
const toasts = [], errs = [];
function toast(m) { toasts.push(String(m)); }
function quickErr(id, m) { errs.push([id, String(m || "")]); return true; }
const els = {};
function mk(id, extra) { return els[id] = Object.assign({id, open: false, value: "", textContent: "", innerHTML: "", style: {}, focus() {}, showModal() { this.open = true; }, close() { this.open = false; }}, extra || {}); }
["dLogin", "dQuick", "dWizard", "loginScreen", "loginCodeRow", "loginCodeErr", "loginCodeInput", "loginName"].forEach(id => mk(id));
function $(id) { return els[id] || null; }
const WIZ = {};
let CUR_PROJECT = "p1", META = {project: "p1", projects: []};
let P = [], QMAP = {}, QREC = "";
let loginPoll = null, quickLoginId = "", loginChecking = 0, loginSeq = 0, loginSession = null, loginStartSeq = 0, loginSubmitSeq = 0;
function providerReady(p, q) { return !!(q && (q.available || q.logged_in)); }
function afterQuickClosed() {}
function openQuick() {}
let loginInputSupport = null;
async function loginInputAvailable() { return true; }
const pendingLogin = [], pendingInput = [], pendingFetches = [];
let autoLoginReply = null, autoSubmitReply = null, autoFetch = null;
async function actRes(d) {
  if (d.act === "login") return autoLoginReply ? autoLoginReply : await new Promise(r => pendingLogin.push({id: d.id, r}));
  if (d.act === "login_input") return autoSubmitReply ? autoSubmitReply : await new Promise(r => pendingInput.push({d, r}));
  return {ok: true, httpOk: true, msg: ""};
}
async function fetchJSON(url) {
  if (autoFetch) return await autoFetch(url);
  if (url.startsWith("/api/providers")) return {ok: true, data: [{id: "claude", name: "Claude", needs_key: false}, {id: "agy", name: "agy", needs_key: false}]};
  if (url.startsWith("/api/quickconnect")) return {ok: true, data: {recommend: "claude", items: [{id: "claude", available: true, logged_in: true}, {id: "agy", available: false, logged_in: false}]}};
  return {ok: true, data: {}};
}
let intervals = [];
function setInterval(fn) { intervals.push(fn); return intervals.length; }
function clearInterval(id) { intervals[id - 1] = null; }
function loginScreenHtml(t) { return "HTML:" + t; }
function renderLoginScreen(t) { els.loginScreen.innerHTML = loginScreenHtml(t); }
""" + block + r"""
(async () => {
  const out = {};
  // A. 启动请求倒序：Claude 晚回不能覆盖新开的 agy；关框再开可正常启动
  autoLoginReply = null; autoSubmitReply = null; autoFetch = null;
  const pClaude = doLogin("claude");
  await new Promise(r => setTimeout(r, 0));
  out.doubleStart = await doLogin("claude");  // 启动防连点
  out.loginCalls = pendingLogin.length;
  closeLogin();
  autoLoginReply = {ok: true, httpOk: true, msg: "启动登录 claude"};
  const pAgy = doLogin("agy");
  await pAgy;
  pendingLogin[0].r({ok: true, httpOk: true, msg: "启动登录 claude"});
  out.staleStart = await pClaude;
  out.afterStaleStart = {id: loginSession && loginSession.id, quick: quickLoginId, name: els.loginName.textContent, open: els.dLogin.open, sessionSeq: loginSession && loginSession.seq, seq: loginSeq};
  // B. 提交授权码在途时关闭换 agy：旧返回不能清新输入、不能报错/选中旧厂商；授权码发出即清
  autoLoginReply = {ok: true, httpOk: true, msg: "启动登录"};
  closeLogin(); await doLogin("claude");
  els.loginCodeInput.value = "old-code-claude";
  const pOldSubmit = submitLoginCode();
  out.oldClearedImmediately = els.loginCodeInput.value;
  await new Promise(r => setTimeout(r, 0));
  closeLogin(); await doLogin("agy");
  els.loginCodeInput.value = "new-code-for-agy";
  out.oldSubmitPendingCall = pendingInput[0] && pendingInput[0].d;
  pendingInput[0].r({httpOk: true, ok: true, msg: "已提交授权码"});
  out.staleSubmit = await pOldSubmit;
  out.afterStaleSubmit = {input: els.loginCodeInput.value, err: els.loginCodeErr.textContent, id: loginSession && loginSession.id, quick: quickLoginId, toasts: toasts.slice(), errs: errs.slice()};
  // C. 同一会话提交防连点
  els.loginCodeInput.value = "code-two-clicks";
  const c1 = submitLoginCode();
  const c2 = submitLoginCode();
  out.secondClick = await c2;
  const nInput = pendingInput.length;
  pendingInput[nInput - 1].r({httpOk: true, ok: true, msg: "已提交授权码"});
  out.firstSubmit = await c1;
  out.submitCalls = nInput;
  // D. loginTick 旧请求晚到不能渲染/关闭新 login 框
  closeLogin(); await doLogin("claude");
  const oldSeq = loginSeq;
  let resolveOldFetch;
  autoFetch = url => { if (url.startsWith("/api/screen")) return new Promise(r => resolveOldFetch = r); return Promise.resolve({ok: true, data: []}); };
  const oldTick = loginTick("claude", oldSeq);
  await new Promise(r => setTimeout(r, 0));
  closeLogin(); await doLogin("agy");
  els.loginScreen.innerHTML = "agy-screen";
  resolveOldFetch({ok: true, data: {text: "https://old-claude-login"}});
  out.staleTick = await oldTick;
  out.afterStaleTick = {screen: els.loginScreen.innerHTML, open: els.dLogin.open, id: loginSession && loginSession.id, quick: quickLoginId};
  // E. 旧 session 的 loginComplete 不能关新框/选旧厂商
  out.staleComplete = await loginComplete("claude", oldSeq);
  out.afterStaleComplete = {open: els.dLogin.open, pick: WIZ.pickProv || "", id: loginSession && loginSession.id};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        return __import__("json").loads(r.stdout.strip().splitlines()[-1])

    def test_reordered_login_start_submit_tick_and_close_reopen_are_isolated(self):
        o = self._run()
        self.assertFalse(o["doubleStart"])
        self.assertEqual(o["loginCalls"], 1)
        self.assertFalse(o["staleStart"])
        self.assertEqual(o["afterStaleStart"], {"id": "agy", "quick": "agy", "name": "agy", "open": True, "sessionSeq": 3, "seq": 3})
        self.assertEqual(o["oldClearedImmediately"], "")
        self.assertEqual(o["oldSubmitPendingCall"], {"act": "login_input", "id": "claude", "text": "old-code-claude", "project": "p1"})
        self.assertFalse(o["staleSubmit"])
        self.assertEqual(o["afterStaleSubmit"]["input"], "new-code-for-agy")
        self.assertEqual(o["afterStaleSubmit"]["err"], "")
        self.assertEqual(o["afterStaleSubmit"]["id"], "agy")
        self.assertEqual(o["afterStaleSubmit"]["quick"], "agy")
        self.assertEqual(o["afterStaleSubmit"]["toasts"], [])
        self.assertEqual(o["afterStaleSubmit"]["errs"], [["claude", ""], ["agy", ""], ["claude", ""], ["agy", ""]])
        self.assertFalse(o["secondClick"])
        self.assertTrue(o["firstSubmit"])
        self.assertEqual(o["submitCalls"], 2)
        self.assertFalse(o["staleTick"])
        self.assertEqual(o["afterStaleTick"], {"screen": "agy-screen", "open": True, "id": "agy", "quick": "agy"})
        self.assertFalse(o["staleComplete"])
        self.assertEqual(o["afterStaleComplete"], {"open": True, "pick": "", "id": "agy"})


class U3SecretCleanupTest(unittest.TestCase):
    def test_login_and_quick_dialog_cleanup_on_close_button_esc_and_auto(self):
        block = _between("function loginDialogClosed()", "let keyNonce = null, keyHold = false;")
        js = r"""
let loginSeq = 3, loginSession = {seq: 3, id: "claude"}, loginStartSeq = 3, loginSubmitSeq = 3, quickLoginId = "claude", loginInputSupport = true, loginPoll = 77;
const cleared = [];
function clearInterval(id) { cleared.push(id); }
let quickDlgSeq = 2, quickRowSigs = {a: "x"}, quickLastSig = "sig";
const els = {
  loginCodeInput: {value: "sk-auth-code"}, loginName: {textContent: "claude"}, loginCodeErr: {textContent: "err"},
  loginScreen: {innerHTML: "text <button>link</button>", textContent: "text"}, loginCodeRow: {style: {display: "block"}},
  dLogin: {open: true, close() { this.open = false; }},
  qList: {innerHTML: "<div class=member>key</div>", scrollTop: 50}, qTopInstall: {innerHTML: "top"}, qRec: {textContent: "rec"}
};
function $(id) { return els[id] || null; }
""" + block + r"""
const out = {};
closeLogin();
out.login = {seq: loginSeq, session: loginSession, quick: quickLoginId, poll: loginPoll, cleared, input: els.loginCodeInput.value,
  name: els.loginName.textContent, err: els.loginCodeErr.textContent, screen: [els.loginScreen.innerHTML, els.loginScreen.textContent],
  row: els.loginCodeRow.style.display, open: els.dLogin.open};
quickDialogClosed();
out.quick = {seq: quickDlgSeq, sigs: quickRowSigs, last: quickLastSig, list: els.qList.innerHTML, scroll: els.qList.scrollTop,
  top: els.qTopInstall.innerHTML, rec: els.qRec.textContent};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["login"]["seq"], 4)
        self.assertIsNone(o["login"]["session"])
        self.assertEqual(o["login"]["quick"], "")
        self.assertIsNone(o["login"]["poll"])
        self.assertEqual(o["login"]["cleared"], [77])
        self.assertEqual(o["login"]["input"], "")
        self.assertEqual(o["login"]["name"], "")
        self.assertEqual(o["login"]["err"], "")
        self.assertEqual(o["login"]["screen"], ["", ""])
        self.assertEqual(o["login"]["row"], "none")
        self.assertFalse(o["login"]["open"])
        self.assertEqual(o["quick"], {"seq": 3, "sigs": {}, "last": "", "list": "", "scroll": 0, "top": "", "rec": ""})
        self.assertIn('$("dQuick").addEventListener("close", () => { if (!$("dQuick").open) quickDialogClosed(); afterQuickClosed(); });', HTML)
        self.assertIn('$("dLogin").addEventListener("close", () => { if (!$("dLogin").open) loginDialogClosed(); });', HTML)
        sub = _between("async function submitLoginCode()", "async function loginCheck(id, seq)")
        clear_pos = sub.index('if (inp) inp.value = "";')
        self.assertLess(clear_pos, sub.index("await actRes("), "授权码必须在发请求前就清掉")


class U4SilentRecheckTest(unittest.TestCase):
    def test_failed_requests_keep_existing_list(self):
        block = _between("function quickDataFrom(res)", "async function openQuick(opts)")
        js = r"""
let quickSeq = 5;
let reply = null;
async function loadProviders() {}
async function fetchJSON() { return reply; }
function $() { return {open: true}; }
const applied = [];
function quickApply(d, o) { applied.push({d, o}); return true; }
""" + block + r"""
(async () => {
  const out = {};
  reply = {ok: false, data: null, status: 500};
  out.failSilent = await quickSilentRecheck();
  out.failManual = await quickRecheckManual();
  out.afterFail = applied.length;
  reply = {ok: true, data: {items: "not-a-list"}};
  out.badShape = await quickRecheckManual();
  out.afterBadShape = applied.length;
  reply = {ok: true, data: {items: [{id: "kimi"}], recommend: "kimi"}};
  out.good = await quickSilentRecheck();
  out.applied = applied.slice(-1)[0];
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["failSilent"])
        self.assertFalse(o["failManual"])
        self.assertEqual(o["afterFail"], 0)
        self.assertFalse(o["badShape"])
        self.assertEqual(o["afterBadShape"], 0)
        self.assertTrue(o["good"])
        self.assertEqual(o["applied"], {"d": {"items": [{"id": "kimi"}], "recommend": "kimi"}, "o": {"skipAllIfUnsaved": True}})

    def test_save_key_races_preserve_new_input_and_new_dialog(self):
        fn = _between("async function saveKeyInline(id)", "async function useHelper(id)")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function redactKey(m) { return String(m || ""); }
function toast() {}
function quickErr() { return true; }
function actLooksFailed(r) { return !r || !r.ok; }
const CSS = {escape(s) { return String(s); }};
let quickSaving = 0, quickDlgSeq = 5, opened = 0, pick = "";
const input = {value: "", isConnected: true};
const WIZ = {};
const els = {dQuick: {open: true, close() { this.open = false; }}, dWizard: {open: false}};
function $(id) { return els[id] || null; }
globalThis.document = {querySelector(sel) { return sel.includes("data-keyid") ? input : null; }};
function openQuick(o) { opened++; }
const calls = [];
let replies = [];
async function actRes(d) { calls.push(d); const step = replies.shift(); return step ? await step : {httpOk: true, ok: true, msg: ""}; }
function defer() { let resolve; const p = new Promise(r => resolve = r); return {p, resolve}; }
""" + fn + r"""
(async () => {
  const out = {};
  // A. 保存期间改填了新内容：成功后不清新内容、不强制重画该行
  quickDlgSeq = 5; quickSaving = 0; opened = 0; calls.length = 0;
  els.dQuick.open = true; els.dWizard.open = false; input.value = "old-key";
  const a1 = defer(), a2 = defer(); replies = [a1.p, a2.p];
  const pA = saveKeyInline("deepseek");
  input.value = "new-typed-key";
  a1.resolve({httpOk: true, ok: true, msg: "已保存"}); a2.resolve({httpOk: true, ok: true, msg: "连接正常"});
  out.A = {ret: await pA, value: input.value, opened, open: els.dQuick.open, calls: calls.map(c => c.act)};
  // B. setkey 在途时关框重开：旧结果丢弃，不清新框、不关框、不选厂商
  quickDlgSeq = 6; quickSaving = 0; opened = 0; calls.length = 0;
  els.dQuick.open = true; els.dWizard.open = false; input.value = "old-key-2";
  const b1 = defer(); replies = [b1.p];
  const pB = saveKeyInline("deepseek");
  quickDlgSeq = 7; input.value = "new-dialog-key";
  b1.resolve({httpOk: true, ok: true, msg: "已保存"});
  out.B = {ret: await pB, value: input.value, opened, open: els.dQuick.open, calls: calls.map(c => c.act), pick: WIZ.pickProv || ""};
  // C. ptest 在途时关框重开（向导里）：旧结果不能关掉新打开的框/选旧厂商
  quickDlgSeq = 8; quickSaving = 0; opened = 0; calls.length = 0;
  els.dQuick.open = true; els.dWizard.open = true; input.value = "old-key-3";
  const c1 = defer(), c2 = defer(); replies = [c1.p, c2.p];
  const pC = saveKeyInline("deepseek");
  c1.resolve({httpOk: true, ok: true, msg: "已保存"});
  await new Promise(r => setTimeout(r, 0));
  quickDlgSeq = 9; input.value = "new-wizard-key";
  c2.resolve({httpOk: true, ok: true, msg: "连接正常"});
  out.C = {ret: await pC, value: input.value, open: els.dQuick.open, pick: WIZ.pickProv || "", calls: calls.map(c => c.act)};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["A"], {"ret": True, "value": "new-typed-key", "opened": 0, "open": True, "calls": ["setkey", "ptest"]})
        self.assertEqual(o["B"], {"ret": False, "value": "new-dialog-key", "opened": 0, "open": True, "calls": ["setkey"], "pick": ""})
        self.assertEqual(o["C"], {"ret": False, "value": "new-wizard-key", "open": True, "pick": "", "calls": ["setkey", "ptest"]})


class U5OllamaAutoSelectTest(unittest.TestCase):
    def test_ollama_preselect_only_when_never_edited_and_empty(self):
        fn = _between("function fillWizardModel(", "function fillWizardProviders(")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s || ""); }
const els = {wizProv: {value: "ollama"}, wizModelSel: {value: "", style: {}, innerHTML: ""}, wizModel: {value: "", style: {}, value2: ""}, wizModelHint: {textContent: ""}};
function $(id) { return els[id] || null; }
const calls = [];
function modelSelectFillEls(sel, inp, p, rows, cur) { calls.push({rows: rows === undefined ? "undef" : rows, cur}); }
function applyKeepModel() {}
function modelOptions() { return []; }
function snapshotModel() { return {cur: ""}; }
function fetchAgyModelRows() { return Promise.resolve([]); }
function agyManualSnapshot() { return {text: null}; }
function agyFillPreservingManual() {}
let wizModelSeq = 0, wizModelEdited = false, resolveFetch = null;
function fetchOllamaModelRows() { return new Promise(r => resolveFetch = r); }
""" + fn + r"""
const tick = () => new Promise(r => setTimeout(r, 0));
(async () => {
  const out = {};
  const p = {id: "ollama", name: "Ollama"};
  // 1. 从没编辑过且为空：预选第一个本机模型
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = false;
  fillWizardModel(p, "", null); resolveFetch(["qwen2.5:7b", "llama3.2"]); await tick();
  out.fresh = {calls: calls.slice(), sel: els.wizModelSel.value, inp: els.wizModel.value};
  // 2. 请求在途时手填了模型：返回后不覆盖
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = false;
  fillWizardModel(p, "", null); els.wizModel.value = "my-manual"; wizModelEdited = true;
  resolveFetch(["qwen2.5:7b", "llama3.2"]); await tick();
  out.typed = {calls: calls.slice(), sel: els.wizModelSel.value, inp: els.wizModel.value};
  // 3. 手填后又清空（编辑过）：不覆盖为空/第一个
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = true;
  fillWizardModel(p, "", null); resolveFetch(["qwen2.5:7b"]); await tick();
  out.editedEmpty = {calls: calls.slice(), sel: els.wizModelSel.value, inp: els.wizModel.value};
  // 4. 已有值（例如从快速接入回来保留的旧值）：不覆盖
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = false;
  fillWizardModel(p, "existing-model", null); els.wizModel.value = "existing-model"; resolveFetch(["qwen2.5:7b"]); await tick();
  out.existing = {calls: calls.slice(), sel: els.wizModelSel.value, inp: els.wizModel.value};
  // 5. 本机没有模型：不覆盖已有输入
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = false;
  fillWizardModel(p, "", null); resolveFetch([]); await tick();
  out.empty = {calls: calls.slice(), sel: els.wizModelSel.value, inp: els.wizModel.value};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["fresh"]["calls"][-1], {"rows": ["qwen2.5:7b", "llama3.2"], "cur": "qwen2.5:7b"})
        self.assertEqual(len(o["fresh"]["calls"]), 2)
        self.assertEqual(len(o["typed"]["calls"]), 1)
        self.assertEqual(o["typed"]["inp"], "my-manual")
        self.assertEqual(len(o["editedEmpty"]["calls"]), 1)
        self.assertEqual(o["editedEmpty"]["inp"], "")
        self.assertEqual(len(o["existing"]["calls"]), 2)
        self.assertEqual(o["existing"]["calls"][-1], {"rows": ["qwen2.5:7b"], "cur": "existing-model"})
        self.assertEqual(o["existing"]["inp"], "existing-model")
        self.assertEqual(len(o["empty"]["calls"]), 1)
        self.assertIn("wizModelEdited=true", HTML)


class X1LoginProjectIsolationTest(unittest.TestCase):
    def _run(self):
        block = _between("async function loginInputAvailable(id, project)", "let keyNonce = null, keyHold = false;")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s == null ? "" : s); }
function redactKey(m) { return String(m || ""); }
function toast() {}
function quickErr() { return true; }
function defer() { let resolve; const p = new Promise(r => resolve = r); return {p, resolve}; }
const els = {};
function mk(id, extra) { return els[id] = Object.assign({id, open: false, value: "", textContent: "", innerHTML: "", style: {}, showModal() { this.open = true; shows++; }, close() { this.open = false; }}, extra || {}); }
let shows = 0, closes = 0;
["dLogin", "dQuick", "dWizard", "loginScreen", "loginCodeRow", "loginCodeErr", "loginCodeInput", "loginName"].forEach(id => mk(id));
els.dLogin.close = function() { this.open = false; closes++; };
function $(id) { return els[id] || null; }
const WIZ = {};
let CUR_PROJECT = "pA", META = {project: "pA", projects: []};
let P = [], QMAP = {}, QREC = "";
function providerReady(p, q) { return !!(q && (q.available || q.logged_in)); }
function afterQuickClosed() {}
function openQuick() {}
let loginInputSupport = null, loginPoll = null, quickLoginId = "", loginChecking = 0, loginSeq = 0, loginSession = null, loginStartSeq = 0, loginSubmitSeq = 0;
let quickDlgSeq = 0, quickRowSigs = {}, quickLastSig = "";
const acts = [], urls = [];
let autoLogin = null;
async function actRes(d) {
  acts.push(Object.assign({}, d));
  if (d.act === "login") return autoLogin ? autoLogin : {ok: true, httpOk: true, msg: "启动登录"};
  if (d.act === "login_input") return {ok: true, httpOk: true, msg: "已提交授权码"};
  return {ok: true, httpOk: true, msg: ""};
}
async function fetchJSON(url) {
  urls.push(url);
  if (url.startsWith("/api/providers")) return {ok: true, data: [{id: "claude", name: "Claude", needs_key: false}]};
  if (url.startsWith("/api/quickconnect")) return {ok: true, data: {recommend: "claude", items: [{id: "claude", available: false, logged_in: false}]}};
  if (url.startsWith("/api/screen")) return {ok: true, data: {text: "waiting"}};
  return {ok: true, data: {}};
}
function setInterval() { return 1; }
function clearInterval() {}
function loginScreenHtml(t) { return String(t || ""); }
function renderLoginScreen(t) { els.loginScreen.innerHTML = loginScreenHtml(t); }
""" + block + r"""
(async () => {
  const out = {};
  // A. 发起登录在 pA，当前项目已切到 pB：取屏/检测/提交都带发起项目 pA
  loginSeq = 1; loginSession = {seq: 1, id: "claude", project: "pA"}; quickLoginId = "claude"; CUR_PROJECT = "pB"; META = {project: "pB"};
  els.loginCodeInput.value = "auth-code";
  out.submit = await submitLoginCode();
  out.submitAct = acts.slice(-1)[0];
  urls.length = 0; els.dLogin.open = true;
  await loginTick("claude", 1);
  els.dLogin.open = false;
  out.tickUrls = urls.slice();
  urls.length = 0; acts.length = 0; loginInputSupport = null;
  await loginInputAvailable("claude", "pA");
  out.probeAct = acts.slice(-1)[0];
  // B. 启动登录请求在途时关掉快速接入：作废本次登录，迟到后不弹框
  const d = defer(); autoLogin = d.p; acts.length = 0; shows = 0;
  CUR_PROJECT = "pA"; META = {project: "pA"};
  const pLogin = doLogin("claude");
  await new Promise(r => setTimeout(r, 0));
  out.startedAct = acts.slice(-1)[0];
  const seqBefore = loginSeq;
  els.dQuick.open = true; quickDialogClosed();
  out.afterQuickClose = {seqAdvanced: loginSeq > seqBefore, session: loginSession, poll: loginPoll, quick: quickLoginId};
  d.resolve({ok: true, httpOk: true, msg: "启动登录"});
  out.lateStart = await pLogin;
  out.afterLate = {open: els.dLogin.open, shows, name: els.loginName.textContent};
  // C. 切换项目作废登录；同项目不受影响
  loginSeq = 10; loginSession = {seq: 10, id: "claude", project: "pA"}; els.dLogin.open = true;
  loginProjectChanged("pA"); out.sameProj = {session: !!loginSession, open: els.dLogin.open};
  loginProjectChanged("pB"); out.switched = {session: loginSession, open: els.dLogin.open, seq: loginSeq};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        return __import__("json").loads(r.stdout.strip().splitlines()[-1])

    def test_login_requests_bind_originating_project_and_invalidate_on_switch_or_quick_close(self):
        o = self._run()
        self.assertTrue(o["submit"])
        self.assertEqual(o["submitAct"], {"act": "login_input", "id": "claude", "text": "auth-code", "project": "pA"})
        self.assertTrue(any(u.startswith("/api/screen?project=pA&name=_login-claude") for u in o["tickUrls"]), o["tickUrls"])
        self.assertTrue(any(u == "/api/providers?project=pA" for u in o["tickUrls"]), o["tickUrls"])
        self.assertTrue(any(u == "/api/quickconnect?project=pA" for u in o["tickUrls"]), o["tickUrls"])
        self.assertEqual(o["probeAct"], {"act": "login_input", "id": "claude", "text": "", "project": "pA"})
        self.assertEqual(o["startedAct"], {"act": "login", "id": "claude", "project": "pA"})
        self.assertEqual(o["afterQuickClose"], {"seqAdvanced": True, "session": None, "poll": None, "quick": ""})
        self.assertFalse(o["lateStart"])
        self.assertEqual(o["afterLate"], {"open": False, "shows": 0, "name": ""})
        self.assertEqual(o["sameProj"], {"session": True, "open": True})
        self.assertEqual(o["switched"], {"session": None, "open": False, "seq": 11})
        route = _between("function route()", "function pcMarkPendingRequestFailed")
        self.assertIn('loginProjectChanged(META.multi ? (target || "hq") : (META.project || ""));', route)
        qd = _between("function quickDialogClosed()", "let keyNonce = null, keyHold = false;")
        self.assertIn("if (loginSession) closeLogin();", qd)


class X2WizardBossUnknownStateTest(unittest.TestCase):
    def test_state_failure_is_unknown_and_retry_only_rechecks(self):
        fn = _between("async function wizardBossAgent", "async function startWizard()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function cleanCliText(s) { return String(s || ""); }
const els = {wizProv: {value: "deepseek"}, wizModelSel: {value: ""}, wizModel: {value: "m"}, wizWorkdir: {value: "~/proj"}, wizErr: {textContent: ""}, dWizard: {open: true}};
function $(id) { return els[id] || null; }
let WIZ = {created: {name: "p1", boss: "boss", mode: "boss", workdir: "~/proj"}};
let location = {hash: "#/"}, WIZ_LEAD = {};
function wizardNavSnapshot() { return {epoch: 1, hash: location.hash}; }
function usableProviders() { return [{id: "deepseek", name: "DeepSeek"}]; }
function modelSelectValue() { return "deepseek-chat"; }
function setWizardFieldError(input, errId, msg) { els.wizErr.textContent = msg; }
function lockWizardFields(m) { events.push("lock:" + m); }
function wizardLooksStarted(a) { return !!(a && (a.running === true || ["idle", "busy", "ask", "menu", "quota"].includes(a.st))); }
function wizardAgentOf(st, boss) { return ((st && st.data && st.data.agents) || []).find(a => a && a.name === boss) || null; }
const events = [];
async function wizardEnterProject(name, boss) { events.push("enter:" + name); WIZ.created = null; return "entered"; }
async function startWizardProjectUp(name, boss) { events.push("up:" + name); return "up"; }
let reply = null, stateReply = null;
function reset() { WIZ = {created: {name: "p1", boss: "boss", mode: "boss", workdir: "~/proj"}}; els.wizErr.textContent = ""; events.length = 0; }
async function actRes(d) { events.push("act:" + d.act); return await reply; }
async function fetchJSON(url) { events.push("fetch:" + url.split("?")[0]); return await stateReply; }
""" + fn + r"""
(async () => {
  const out = {};
  // 1. add 成功但查状态失败（500 / 缺字段）：未知，不能当没创建，错误栏不能出现成功文案
  reset();
  reply = {httpOk: true, ok: true, msg: "已创建 boss，已启动"};
  stateReply = {ok: false, status: 500, data: null};
  out.unknown = await retryWizardBoss();
  out.unknownState = {mode: WIZ.created && WIZ.created.mode, err: els.wizErr.textContent, events: events.slice()};
  // 2. 重试：只重查状态，不再发 add；状态恢复后总管已在跑 -> 进入项目
  reset(); WIZ.created.mode = "check"; events.length = 0;
  reply = {httpOk: true, ok: true, msg: "不应再发 add"};
  stateReply = {ok: true, data: {project: "p1", agents: [{name: "boss", boss: true, st: "idle", running: true}]}};
  out.recheck = await retryWizardBoss();
  out.recheckEvents = events.slice();
  // 3. 重查成功但确认没有总管：不重复创建，提示后再点重试创建
  reset(); WIZ.created.mode = "check"; events.length = 0;
  stateReply = {ok: true, data: {project: "p1", agents: []}};
  out.recheckMissing = await retryWizardBoss();
  out.recheckMissingState = {mode: WIZ.created && WIZ.created.mode, err: els.wizErr.textContent, events: events.slice()};
  // 4. 状态正常但没有总管，而 add 文案是成功的“已创建，已启动”：错误栏只显示中性失败提示
  reset();
  reply = {httpOk: true, ok: true, msg: "已创建 boss，已启动"};
  stateReply = {ok: true, data: {project: "p1", agents: []}};
  out.contradict = await retryWizardBoss();
  out.contradictState = {mode: WIZ.created && WIZ.created.mode, err: els.wizErr.textContent};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["unknown"])
        self.assertEqual(o["unknownState"]["mode"], "check")
        self.assertEqual(o["unknownState"]["err"], "暂时无法确认总管是否已创建，请重试")
        self.assertNotIn("已创建，已启动", o["unknownState"]["err"])
        self.assertEqual(o["unknownState"]["events"], ["act:add", "fetch:/api/state", "lock:up"])
        self.assertEqual(o["recheck"], "entered")
        self.assertEqual(o["recheckEvents"], ["fetch:/api/state", "enter:p1"])
        self.assertFalse(o["recheckMissing"])
        self.assertEqual(o["recheckMissingState"]["mode"], "boss")
        self.assertEqual(o["recheckMissingState"]["events"], ["fetch:/api/state", "lock:boss"])
        self.assertIn("还没有创建总管", o["recheckMissingState"]["err"])
        self.assertFalse(o["contradict"])
        self.assertEqual(o["contradictState"]["mode"], "boss")
        self.assertNotIn("已创建", o["contradictState"]["err"])
        self.assertNotIn("已启动", o["contradictState"]["err"])
        self.assertIn("总管还没有创建", o["contradictState"]["err"])
        self.assertIn('tr("重试确认")', HTML)
        self.assertIn('WIZ.created.mode === "boss" || WIZ.created.mode === "check"', HTML)


class X3RecheckAndSaveTest(unittest.TestCase):
    def test_focus_recheck_skips_while_initial_loading(self):
        fn = _between("function quickFocusRecheck()", "async function quickSilentRecheck()")
        js = r"""
let quickAutoAt = 0, silent = 0, loading = true;
const els = {dQuick: {open: true}, dLogin: {open: false},
  qList: {querySelector(sel) { return sel === ".quick-loading" && loading ? {} : null; }}};
function $(id) { return els[id] || null; }
const Date = {now: () => 100000};
function quickSilentRecheck() { silent++; }
""" + fn + r"""
quickFocusRecheck(); const during = silent;
loading = false; quickFocusRecheck(); const after = silent;
console.log(JSON.stringify({during, after}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o, {"during": 0, "after": 1})

    def test_removed_row_disappears_after_clear_and_force_keeps_new_input(self):
        block = _between("function quickCtx()", "function showKeyChange")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function L(s) { return String(s == null ? "" : s); }
function platformText(p, a) { return a; }
function safeSignupUrl(u) { return u || ""; }
let PLATFORM = "mac";
function helperBlockReason() { return ""; }
function quickCliName(i) { return (i && (i.needs_cli || (i.id === "agy" ? "agy" : ""))) === "agy" ? "agy" : "Claude Code"; }
function quickSafeText(s) { return String(s || ""); }
function quickInstallHtml() { return "INSTALL"; }
function quickInstallTopHtml() { return "TOP"; }
function quickDesc() { return "DESC"; }
const CSS = {escape(s) { return String(s); }};
globalThis.document = {activeElement: null};
let quickSaving = 0, quickRowSigs = {}, quickLastSig = "", quickDlgSeq = 5;
const P = [];
const els = {qRec: {textContent: ""}, qTopInstall: {innerHTML: ""}, qList: null};
function $(id) { return els[id] || null; }
const rows = [];
function mkRow(id, html) {
  const inputs = /data-keyid=/.test(html) ? [{value: ""}] : [];
  const row = {dataset: {qid: id}, _html: html, removed: false, inputs, replaced: 0,
    querySelectorAll(sel) { return sel === "input[data-keyid]" ? row.inputs : []; },
    contains(el) { return row.inputs.includes(el); },
    remove() { row.removed = true; },
    get outerHTML() { return row._html; },
    set outerHTML(v) { row._html = v; row.replaced++; row.inputs.length = 0; }};
  return row;
}
els.qList = {innerHTML: "",
  querySelectorAll(sel) { return sel === ".member[data-qid]" ? rows.filter(r => !r.removed) : (sel === "input[data-keyid]" ? rows.flatMap(r => r.inputs) : []); },
  querySelector(sel) { const m = sel.match(/data-qid="([^"]+)"/); return m ? rows.find(r => !r.removed && r.dataset.qid === m[1]) || null : null; },
  insertAdjacentHTML(pos, html) { const m = html.match(/data-qid="([^"]+)"/); rows.push(mkRow(m ? m[1] : "new", html)); }};
function seed(d) {
  rows.length = 0; const v = quickView(d); quickLastSig = v.sig; quickRowSigs = {};
  v.rows.forEach(r => { quickRowSigs[r.id] = r.html; rows.push(mkRow(r.id, r.html)); });
  return rows.slice();
}
""" + block + r"""
const claude = {id: "claude", name: "Claude", kind: "account", cli_installed: true, installed: true, logged_in: true, available: true};
const kimi = {id: "kimi", name: "Kimi", kind: "api", cli_installed: true, has_key: false, available: false};
const d1 = {recommend: "claude", items: [claude, kimi]};
const d2 = {recommend: "claude", items: [claude]};
const r1 = seed(d1);
const oldSig = quickLastSig;
r1[1].inputs[0].value = "typing-key";
quickApply(d2, {});
const out = {afterRemovedWithInput: {removed: r1[1].removed, sigKept: quickLastSig === oldSig}};
r1[1].inputs[0].value = "";
quickApply(d2, {});
out.afterClear = {removed: r1[1].removed, sigUpdated: quickLastSig !== oldSig};
// 非向导保存后的 forceId 重检：期间新填内容不能被替换
const r2 = seed(d1);
r2[1].inputs[0].value = "new-after-save";
const d3 = {recommend: "claude", items: [claude, Object.assign({}, kimi, {has_key: true, available: true})]};
quickApply(d3, {forceId: "kimi"});
out.forceTyped = {replaced: r2[1].replaced, value: r2[1].inputs[0].value};
r2[1].inputs[0].value = "";
quickApply(d3, {forceId: "kimi"});
out.forceCleared = {replaced: r2[1].replaced, rowUpdated: quickRowSigs.kimi};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["afterRemovedWithInput"], {"removed": False, "sigKept": True})
        self.assertEqual(o["afterClear"], {"removed": True, "sigUpdated": True})
        self.assertEqual(o["forceTyped"], {"replaced": 0, "value": "new-after-save"})
        self.assertEqual(o["forceCleared"]["replaced"], 1)
        self.assertNotEqual(o["forceCleared"]["rowUpdated"], "")

    def test_save_key_with_surrounding_spaces_clears_and_returns(self):
        fn = _between("async function saveKeyInline(id)", "async function useHelper(id)")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function redactKey(m) { return String(m || ""); }
function toast() {}
function quickErr() { return true; }
function actLooksFailed(r) { return !r || !r.ok; }
const CSS = {escape(s) { return String(s); }};
let quickSaving = 0, quickDlgSeq = 5, opened = 0;
const input = {value: "  sk-key-with-spaces  ", isConnected: true};
const WIZ = {};
const els = {dQuick: {open: true, close() { this.open = false; }}, dWizard: {open: false}};
function $(id) { return els[id] || null; }
globalThis.document = {querySelector(sel) { return sel.includes("data-keyid") ? input : null; }};
let lastArg = null;
function openQuick(o) { opened++; lastArg = o; }
const calls = [];
async function actRes(d) { calls.push(d); return d.act === "setkey" ? {httpOk: true, ok: true, msg: "已保存"} : {httpOk: true, ok: true, msg: "连接正常"}; }
""" + fn + r"""
(async () => {
  const ret = await saveKeyInline("kimi");
  console.log(JSON.stringify({ret, value: input.value, opened, arg: lastArg, key: calls[0] && calls[0].key, acts: calls.map(c => c.act), open: els.dQuick.open}));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["ret"], True)
        self.assertEqual(o["value"], "")
        self.assertEqual(o["opened"], 1)
        self.assertEqual(o["arg"], {"forceId": "kimi"})
        self.assertEqual(o["key"], "sk-key-with-spaces")
        self.assertEqual(o["acts"], ["setkey", "ptest"])
        self.assertTrue(o["open"])


class X4OllamaExistingValueDropdownTest(unittest.TestCase):
    def test_existing_or_selected_value_keeps_dropdown_and_selection(self):
        fn = _between("function fillWizardModel(", "function fillWizardProviders(")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function L(s) { return String(s || ""); }
const els = {wizProv: {value: "ollama"}, wizModelSel: {value: "", style: {}, innerHTML: ""}, wizModel: {value: "", style: {}}, wizModelHint: {textContent: ""}};
function $(id) { return els[id] || null; }
const calls = [];
function modelSelectFillEls(sel, inp, p, rows, cur) { calls.push({rows: rows === undefined ? "undef" : rows, cur}); }
function applyKeepModel() {}
function modelOptions() { return []; }
function snapshotModel() { return {cur: ""}; }
function fetchAgyModelRows() { return Promise.resolve([]); }
function agyManualSnapshot() { return {text: null}; }
function agyFillPreservingManual() {}
let wizModelSeq = 0, wizModelEdited = false, resolveFetch = null;
function fetchOllamaModelRows() { return new Promise(r => resolveFetch = r); }
""" + fn + r"""
const tick = () => new Promise(r => setTimeout(r, 0));
(async () => {
  const out = {}, p = {id: "ollama", name: "Ollama"};
  // 已有值不在本机清单：仍列出下拉并保留当前选中值
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = false;
  fillWizardModel(p, "existing-model", null); els.wizModel.value = "existing-model";
  resolveFetch(["qwen2.5:7b", "llama3.2"]); await tick();
  out.existing = calls.slice();
  // 已有值就是本机清单里的一个：保留它选中
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = false;
  fillWizardModel(p, "llama3.2", null); els.wizModel.value = "llama3.2";
  resolveFetch(["qwen2.5:7b", "llama3.2"]); await tick();
  out.inList = calls.slice();
  // 用户正在手填：不覆盖也不改成下拉
  calls.length = 0; els.wizModel.value = ""; wizModelEdited = true;
  fillWizardModel(p, "", null); els.wizModel.value = "typing-manual";
  resolveFetch(["qwen2.5:7b"]); await tick();
  out.typing = calls.slice();
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["existing"][-1], {"rows": ["qwen2.5:7b", "llama3.2"], "cur": "existing-model"})
        self.assertEqual(o["existing"][0], {"rows": [], "cur": "existing-model"})
        self.assertEqual(o["inList"][-1], {"rows": ["qwen2.5:7b", "llama3.2"], "cur": "llama3.2"})
        self.assertEqual(len(o["typing"]), 1)
        self.assertEqual(o["typing"][0], {"rows": [], "cur": ""})


class X5NewbieTextTest(unittest.TestCase):
    def test_texts_rendered_and_six_lang_keys_present(self):
        for token in ("以下厂商需要先安装 Claude Code 才能用：{}",
                      "按 ⌘+空格，输入“终端”并回车；粘贴上面的命令再按回车；装完回到这里点“重新检测”",
                      "打开 Claude Code 官方安装页面",
                      "没有可复制的安装命令，请到官网安装；装完回到这里点“重新检测”",
                      "第三方 API Key（DeepSeek、Kimi、智谱 GLM、通义 Qwen）也要先安装 Claude Code 命令行工具，但不需要购买 Claude 订阅。",
                      "接好后如果没有自动回到向导，请点列表里的「回到向导继续」。",
                      "在浏览器打开 {} 登录链接",
                      "在弹出的浏览器里完成官方登录；登录成功后会自动回到向导。浏览器没有弹出时，点下面带域名的登录链接按钮。",
                      "还没检测到登录，请先在浏览器里完成"):
            self.assertIn(token, HTML, token)
        self.assertIn('id="qKeyNote"', HTML)
        self.assertIn('id="qBackHint" style="display:none"', HTML)
        self.assertIn('id="loginStatus"', HTML)
        self.assertIn('$("qBackHint"); if (bh) bh.style.display =', HTML)
        keys = ("以下厂商需要先安装 Claude Code 才能用：{}",
                "需要先安装 Claude Code 才能用 {}（安装方法见顶部）",
                "按 ⌘+空格，输入“终端”并回车；粘贴上面的命令再按回车；装完回到这里点“重新检测”",
                "打开 Claude Code 官方安装页面",
                "没有可复制的安装命令，请到官网安装；装完回到这里点“重新检测”",
                "第三方 API Key（DeepSeek、Kimi、智谱 GLM、通义 Qwen）也要先安装 Claude Code 命令行工具，但不需要购买 Claude 订阅。",
                "接好后如果没有自动回到向导，请点列表里的「回到向导继续」。",
                "在浏览器打开 {} 登录链接",
                "在弹出的浏览器里完成官方登录；登录成功后会自动回到向导。浏览器没有弹出时，点下面带域名的登录链接按钮。",
                "还没检测到登录，请先在浏览器里完成")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = __import__("json").loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))
        zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        en = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("使用第三方 API Key 不需要购买 Claude 订阅", zh)
        self.assertIn("回到向导继续", zh)
        self.assertIn("does not require a Claude subscription", en)
        self.assertIn("Back to the guide", en)
        # 按钮带域名
        block = _between("function loginScreenHtml(text)", "function openLoginUrl(url)")
        js = r"""
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
""" + block + r"""
console.log(JSON.stringify({html: loginScreenHtml("visit https://claude.ai/oauth/authorize?x=1")}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("在浏览器打开 claude.ai 登录链接", o["html"])

    def test_recheck_in_login_dialog_shows_not_logged_in_message(self):
        fn = _between("async function recheckLogin()", "async function doLogin(id)")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
let quickLoginId = "claude", loginSeq = 4, openedQuick = 0;
const els = {loginStatus: {textContent: ""}, dLogin: {open: true}};
function $(id) { return els[id] || null; }
async function loginCheck() { return false; }
function openQuick() { openedQuick++; }
""" + fn + r"""
(async () => {
  const out = {ret: await recheckLogin()};
  out.open = {status: els.loginStatus.textContent, openedQuick};
  els.dLogin.open = false; els.loginStatus.textContent = "old";
  out.ret2 = await recheckLogin();
  out.closed = {status: els.loginStatus.textContent, openedQuick};
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["ret"])
        self.assertEqual(o["open"], {"status": "还没检测到登录，请先在浏览器里完成", "openedQuick": 0})
        self.assertFalse(o["ret2"])
        self.assertEqual(o["closed"], {"status": "", "openedQuick": 1})


class X6RenameAndTranslationTest(unittest.TestCase):
    def test_label_text_default_and_ja_ko_translation_fixes(self):
        self.assertIn("显示名（最多 20 个字符，中文算 1 个；留空恢复默认显示）", HTML)
        self.assertIn('placeholder="留空恢复默认显示"', HTML)
        self.assertNotIn("留空恢复英文名", HTML)
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = __import__("json").loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in ("显示名（最多 20 个字符，中文算 1 个；留空恢复默认显示）", "留空恢复默认显示"):
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))
        ja = __import__("json").loads((ROOT / "lang" / "ja.json").read_text(encoding="utf-8"))
        ko = __import__("json").loads((ROOT / "lang" / "ko.json").read_text(encoding="utf-8"))
        login_end = "export PATH={}:\"$PATH\"; export TMPDIR={}; {}; echo '[登录流程结束，可关闭本窗口]'"
        self.assertIn("ログイン処理が終了しました", ja[login_end])
        self.assertNotIn("ログインが完了しました", ja[login_end])
        old_ver = "当前 Claude Code 版本太旧，不支持 claude auth login。请先在终端运行 claude update 升级（或重新安装 Claude Code），然后在终端运行 claude 后输入 /login 完成登录。"
        self.assertNotIn("）か、", ja[old_ver])
        self.assertIn("その後", ja[old_ver])
        self.assertNotIn("업그레이드하거나", ko[old_ver])
        self.assertIn("업그레이드(또는 Claude Code 재설치)한 뒤", ko[old_ver])


class X407ProviderNameLocalizationTest(unittest.TestCase):
    def test_english_top_cli_list_uses_localized_provider_names_from_providers_json(self):
        providers = __import__("json").loads((ROOT / "providers.json").read_text(encoding="utf-8"))
        en = __import__("json").loads((ROOT / "lang" / "en.json").read_text(encoding="utf-8"))
        names = {k: providers[k]["name"] for k in ("claude", "deepseek", "agy") if k in providers}
        for n in names.values():
            self.assertIn(n, en, n)
        block = _between("function helperBlockReason(id)", "function askLabels") + "\n" + _between("function quickCtx()", "function showKeyChange")
        js = r"""
const EN = """ + __import__("json").dumps(en, ensure_ascii=False) + r""";
const NAMES = """ + __import__("json").dumps(names, ensure_ascii=False) + r""";
const LANG = "en";
let PLATFORM = "mac";
function fill(t, args) { let i = 0; return String(t).replace(/\{\}/g, () => args[i++]); }
function tr(s, ...a) { const e = Object.prototype.hasOwnProperty.call(EN, s) ? EN[s] : s; return fill(e, a.map(L)); }
function L(v) { return typeof v === "string" && Object.prototype.hasOwnProperty.call(EN, v) ? EN[v] : v; }
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function esc(s) { return escRaw(L(String(s == null ? "" : s))); }
function platformText(p, a, b) { return a; }
function safeSignupUrl(u) { return u || ""; }
function $(id) { return id === "dWizard" ? {open: false} : null; }
const P = [];
""" + block + r"""
const d = {recommend: "", items: [
  {id: "claude", name: NAMES.claude, kind: "account", needs_cli: "claude", cli_installed: false, install_cmd: "curl -fsSL https://claude.ai/install.sh | bash", available: false},
  {id: "deepseek", name: NAMES.deepseek, kind: "api", needs_cli: "claude", cli_installed: false, install_cmd: "curl -fsSL https://claude.ai/install.sh | bash", has_key: true, available: false},
  {id: "agy", name: NAMES.agy, kind: "account", needs_cli: "agy", cli_installed: false, install_cmd: "", available: false}
]};
const v = quickView(d);
console.log(JSON.stringify({top: v.topHtml, rows: v.rows.map(r => r.html).join(""), names: NAMES}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = __import__("json").loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("These providers need Claude Code installed first: Claude (official sign-in), DeepSeek (official Anthropic endpoint)", o["top"])
        self.assertIn("Install Claude Code first to use DeepSeek (official Anthropic endpoint) (see the top of this dialog)", o["rows"])
        self.assertIsNone(__import__("re").search(r"[\u4e00-\u9fff]", o["top"]), o["top"])
        self.assertIsNone(__import__("re").search(r"[\u4e00-\u9fff]", o["rows"]), o["rows"])


if __name__ == "__main__":
    unittest.main()
