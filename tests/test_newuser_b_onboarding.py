"""146 新用户上手 B（向导/快速接入/说明文档）前端回归测试。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


def _between(start, end, text=HTML):
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


class NewUserB1QuickConnectTest(unittest.TestCase):
    def test_b1_static_and_no_internal_terms(self):
        self.assertNotIn("PreToolUse", HTML)
        for token in ("cli_installed", "install_cmd", "needs_cli", "需要先安装 Claude Code",
                      "按 ⌘+空格，输入“终端”并回车；粘贴上面的命令再按回车；装完回到这里点“重新检测”", "回到向导继续", "quickCopyInstall",
                      "quickContinueWizard"):
            self.assertIn(token, HTML, token)
        block = _between("function quickSafeText", "function quickContinueWizard")
        self.assertIn("function quickInstallHtml", block)
        self.assertIn("function quickCopyInstall", block)
        self.assertIn("function quickDesc", block)
        self.assertIn("readonly", block)
        self.assertIn("this.select()", block)
        self.assertIn("ptyCopyText", block)

    def test_b1_quick_render_install_cli_and_wizard_return(self):
        quick_helpers = _between("function quickSafeText", "function askLabels")
        render = _between("function quickCtx()", "function showKeyChange")
        helper_block = _between("function helperBlockReason(id)", "function quickSafeText")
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
let P = [{id: "claude", name: "Claude"}, {id: "deepseek", name: "DeepSeek"}];
let PLATFORM = "mac";
""" + helper_block + "\n" + quick_helpers + "\n" + render + r"""
const out = {};
const items = [
  {id: "claude", name: "Claude", kind: "account", needs_cli: "claude", cli_installed: false, install_cmd: "curl -fsSL https://claude.ai/install.sh | bash", available: false, logged_in: false, note: "先用官方登录"},
  {id: "deepseek", name: "DeepSeek", kind: "api", needs_cli: "claude", cli_installed: false, install_cmd: "curl -fsSL https://claude.ai/install.sh | bash", has_key: true, available: false},
  {id: "kimi", name: "Kimi", kind: "api", needs_cli: "claude", cli_installed: true, has_key: false, available: false, signup_url: "https://x"},
  {id: "ollama", name: "Ollama", kind: "local", needs_cli: "claude", cli_installed: true, available: true},
  {id: "deepseek", name: "DeepSeek", kind: "api", has_key: true, available: true},
  {id: "agy", name: "Antigravity", kind: "account", needs_cli: "agy", cli_installed: true, installed: true, logged_in: true, available: true, note: "Bad PreToolUse note"}
];
els.dWizard.open = false;
renderQuick({recommend: "claude", items});
out.basic = els.qTopInstall.innerHTML + els.qList.innerHTML;
out.basicList = els.qList.innerHTML;
out.basicTop = els.qTopInstall.innerHTML;
els.dWizard.open = true;
renderQuick({recommend: "claude", items: [
  {id: "claude", name: "Claude", kind: "account", needs_cli: "claude", cli_installed: true, installed: true, logged_in: true, available: true},
  {id: "kimi", name: "Kimi", kind: "api", needs_cli: "claude", cli_installed: true, has_key: true, available: true}
]});
out.wizard = els.qList.innerHTML;
out.blockAgy = helperBlockReason("agy");
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        basic = o["basic"]
        self.assertIn("需要先安装 Claude Code", basic)
        self.assertIn("curl -fsSL https://claude.ai/install.sh | bash", basic)
        self.assertIn("复制命令", basic)
        self.assertIn("按 ⌘+空格，输入“终端”并回车；粘贴上面的命令再按回车；装完回到这里点“重新检测”", basic)
        self.assertIn("需要先安装 Claude Code 才能用 DeepSeek（安装方法见顶部）", o["basicList"])  # DeepSeek 缺 claude 也先提示，各家从简
        self.assertEqual(basic.count("data-qinstall="), 1)  # 顶部只说一次
        self.assertEqual(o["basicTop"].count("data-qcmd"), 1)
        self.assertNotIn("data-qcmd", o["basicList"])
        self.assertIn("data-keyid=\"kimi\"", basic)  # kimi cli 已装但没 key，仍给 Key 输入
        self.assertNotIn("PreToolUse", basic)
        self.assertIn("适合大多数任务", basic)
        self.assertIn("按量付费", basic)
        self.assertIn("免费", basic)
        self.assertNotIn("Bad PreToolUse note", basic)
        wiz = o["wizard"]
        self.assertIn("回到向导继续", wiz)
        self.assertNotIn("用它建配置助手", wiz)
        self.assertIn("quickContinueWizard(this.dataset.id)", wiz)
        self.assertNotIn("PreToolUse", o["blockAgy"])

    def test_b1_copy_install_command_fallback_selects_on_failure(self):
        helpers = _between("function quickSafeText", "function askLabels")
        js = r"""
function tr(s) { return s; }
function esc(s) { return String(s == null ? "" : s); }
const input = {value: "curl https://claude.ai/install.sh | bash", focused: 0, selected: 0,
  focus() { this.focused++; }, select() { this.selected++; }};
const box = {querySelector(sel) { return sel === "[data-qcmd]" ? input : null; }};
const btn = {closest(sel) { return sel === ".quick-install" ? box : null; }};
let copyOk = false, copied = [];
async function ptyCopyText(t, term) { copied.push([t, term]); return copyOk; }
""" + helpers + r"""
(async () => {
  const fail = await quickCopyInstall(btn);
  copyOk = true;
  const ok = await quickCopyInstall(btn);
  console.log(JSON.stringify({fail, ok, copied, focused: input.focused, selected: input.selected}));
})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["fail"])
        self.assertTrue(o["ok"])
        self.assertEqual(o["copied"], [["curl https://claude.ai/install.sh | bash", None]] * 2)
        self.assertGreaterEqual(o["focused"], 1)
        self.assertGreaterEqual(o["selected"], 1)

    def test_b1_lang_keys_present(self):
        keys = ("需要先安装 Claude Code", "需要先安装 agy", "打开「终端」粘贴回车，装好后点重新检测",
                "回到向导继续", "没有可复制的安装命令", "适合大多数任务；需要 Claude 订阅或按量付费。")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))


class NewUserB2WizardTest(unittest.TestCase):
    def test_b2_markup_minimal_fields_and_intro(self):
        wiz = _between('<dialog id="dWizard">', "</dialog>")
        self.assertIn("起个名字、选个模型，就能开始。你把要做的事告诉项目总管，它来拆分和安排。", wiz)
        self.assertNotIn("大总管 = 替你盯所有项目的助理", wiz)
        self.assertIn("项目名（中文、英文或空格都可以）", wiz)
        self.assertIn('placeholder="我的项目"', wiz)
        self.assertIn('id="wizMore"', wiz)
        more = _between('<details id="wizMore"', "</details>")
        self.assertIn('id="wizTitle"', more)
        self.assertLess(wiz.index('id="wizQuickBtn"'), wiz.index('id="wizName"'),
                        "无厂商时接入模型向导第一步在项目名之前")
        self.assertIn("接入模型", wiz)
        self.assertIn('id="wizCreateBtn"', wiz)
        self.assertRegex(wiz, r'<button[^>]*disabled[^>]*id="wizCreateBtn"')
        self.assertNotRegex(wiz, r'<button[^>]*class="primary"[^>]*id="wizCreateBtn"')
        # 纯函数与向导默认目录/内部 ID
        wd = _between("function wizardWorkdir", "function nonHqProjects")
        self.assertIn("replace(/[^A-Za-z0-9_.-]+/g", wd)
        ow = _between("async function openWizard()", "function wizNameChanged()")
        self.assertIn('$("wizName").value = tr("我的项目")', ow)
        self.assertIn("wizNameChanged();", ow)
        self.assertIn('$("wizMore").open = false', ow)
        self.assertIn('$("wizName").select', ow)

    def test_b2_default_dir_chinese_name_and_no_provider_primary(self):
        wd = _between("function wizardWorkdir", "function nonHqProjects")
        auto = _between("function autoProjectId", "let splitOn = false")
        wnc = _between("function wizNameChanged()", "function wizWorkdirEdited()")
        fill = _between("function fillWizardProviders(", "function wizProvChanged()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function $(id) { return els[id] || null; }
const els = {};
function mk(id, v) { return els[id] = {id, value: v || "", style: {}, dataset: {}, focused: 0, selected: 0, disabled: false,
  classList: {set: new Set(), add(c) { this.set.add(c); }, remove(c) { this.set.delete(c); }, toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); }, contains(c) { return this.set.has(c); }},
  focus() { this.focused++; }, select() { this.selected++; }, setAttribute() {}}; }
["wizName","wizWorkdir","wizTitle","wizMore","wizProv","wizProvWrap","wizModelWrap","wizNoProv","wizQuickRow","wizCreateBtn","wizQuickBtn","wizModelSel","wizModel"].forEach(id => mk(id));
let WIZ = {dirTouched: false, created: null, busy: false, rawName: "", autoName: ""};
function setWizardFieldError() {}
function checkWizWorkdir() {}
function fillWizardModel() {}
""" + wd + "\n" + auto + "\n" + wnc + "\n" + fill + r"""
const out = {};
out.workdir = [wizardWorkdir("alpha", false, ""), wizardWorkdir("中文 名字", false, "")];
els.wizName.value = "我的 项目";
WIZ.rawName = ""; WIZ.autoName = "";
wizNameChanged();
out.chinese = {name: els.wizName.value, auto: WIZ.autoName, wd: els.wizWorkdir.value};
out.auto = autoProjectId("我的 项目", "");
let usable = [];
function usableProviders() { return usable; }
function snapshotModel() { return {cur: ""}; }
fillWizardProviders(false);
out.emptyState = {noProv: els.wizNoProv.style.display, quick: els.wizQuickRow.style.display,
  createDisabled: els.wizCreateBtn.disabled, createPrimary: els.wizCreateBtn.classList.contains("primary"),
  quickPrimary: els.wizQuickBtn.classList.contains("primary"), quickText: els.wizQuickBtn.textContent,
  name: els.wizName.value, wd: els.wizWorkdir.value};
usable = [{id: "claude", name: "Claude", has_key: true}];
fillWizardProviders(true);
out.readyState = {noProv: els.wizNoProv.style.display, quick: els.wizQuickRow.style.display,
  createDisabled: els.wizCreateBtn.disabled, createPrimary: els.wizCreateBtn.classList.contains("primary"),
  quickPrimary: els.wizQuickBtn.classList.contains("primary"), quickText: els.wizQuickBtn.textContent,
  name: els.wizName.value, wd: els.wizWorkdir.value};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["workdir"][0], "~/hub-projects/alpha")
        self.assertNotRegex(o["workdir"][1], r"[\u4e00-\u9fff ]")
        self.assertEqual(o["chinese"]["auto"], o["chinese"]["wd"].split("/")[-1])
        self.assertRegex(o["chinese"]["wd"], r"^~/hub-projects/[A-Za-z0-9_.-]+$")
        self.assertEqual(o["auto"]["title"], "我的 项目")
        es = o["emptyState"]
        self.assertEqual((es["noProv"], es["quick"]), ("block", "block"))
        self.assertTrue(es["createDisabled"])
        self.assertFalse(es["createPrimary"])
        self.assertTrue(es["quickPrimary"])
        self.assertEqual(es["quickText"], "接入模型")
        self.assertEqual(es["name"], "我的 项目")
        rs = o["readyState"]
        self.assertEqual((rs["noProv"], rs["quick"]), ("none", "block"))
        self.assertFalse(rs["quickPrimary"])
        self.assertEqual(rs["quickText"], "接入其他模型")
        self.assertFalse(rs["createDisabled"])
        self.assertTrue(rs["createPrimary"])
        self.assertEqual(rs["name"], "我的 项目")
        self.assertEqual(rs["wd"], o["chinese"]["wd"])

    def test_b2_lang_keys_present(self):
        keys = ("起个名字、选个模型，就能开始。你把要做的事告诉项目总管，它来拆分和安排。",
                "项目名（中文、英文或空格都可以）", "我的项目", "接入模型",
                "还没有可用的模型厂商：先点下面的「接入模型」接好一家，接好后会自动回到这里，已填内容会保留。")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))


class NewUserB3TmuxBannerTest(unittest.TestCase):
    def test_b3_static_banner_and_hooks(self):
        self.assertIn('<div id="envBanner" role="alert" style="display:none"></div>', HTML)
        self.assertIn("grid-template-rows: auto auto 1fr", HTML)
        self.assertIn('<div id="topBars">', HTML)
        self.assertLess(HTML.index('<div id="topBars">'), HTML.index('<div id="envBanner"'))
        self.assertIn("#topBars { grid-column: 1 / -1; grid-row: 2;", HTML)
        self.assertIn("#wbInspector { grid-column: 3; grid-row: 3;", HTML)
        self.assertIn("env_missing", HTML)
        for token in ("updateEnvMissing(d.env_missing)", "updateEnvMissing(HQ_STATE.env_missing)",
                      "updateEnvMissing(res.data.env_missing)", "updateEnvMissing(META.env_missing)",
                      'fetchJSON("/api/env")', "缺少 tmux：会话无法启动。", "copyEnvCmd", "this.select()"):
            self.assertIn(token, HTML, token)
        block = _between("let ENV_MISSING", "let SIDEBAR = null")
        for token in ("function updateEnvMissing", "function renderEnvMissing", "function copyEnvCmd", "ptyCopyText"):
            self.assertIn(token, block, token)

    def test_b3_env_banner_runtime_and_copy_fallback(self):
        block = _between("let ENV_MISSING", "let SIDEBAR = null")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
const els = {};
function mk(id) { return els[id] = {id, innerHTML: "", textContent: "", style: {}, value: ""}; }
mk("envBanner");
function $(id) { return els[id] || null; }
const fetches = [];
let reply = {ok: true, data: {ok: true, items: [
  {id: "tmux", name: "tmux", found: false, install: "brew install tmux"},
  {id: "claude", name: "Claude Code", found: true, install: "curl"}
]}};
function fetchJSON(url) { fetches.push(url); return Promise.resolve(reply); }
let copyOk = false, copied = [];
async function ptyCopyText(t, term) { copied.push([t, term]); return copyOk; }
""" + block + r"""
(async () => {
  const out = {};
  await updateEnvMissing(["tmux"]);
  out.show = {display: els.envBanner.style.display, html: els.envBanner.innerHTML, fetches: fetches.slice()};
  const input = {value: "brew install tmux", focused: 0, selected: 0, focus() { this.focused++; }, select() { this.selected++; }};
  const box = {querySelector(sel) { return sel === "[data-envcmd]" ? input : null; }};
  const btn = {closest(sel) { return sel === "#envBanner" ? box : null; }};
  const fail = await copyEnvCmd(btn);
  copyOk = true;
  const ok = await copyEnvCmd(btn);
  out.copy = {fail, ok, copied, focused: input.focused, selected: input.selected};
  await updateEnvMissing([]);
  out.hide = {display: els.envBanner.style.display, html: els.envBanner.innerHTML};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["show"]["fetches"], ["/api/env"])
        self.assertEqual(o["show"]["display"], "flex")
        html = o["show"]["html"]
        self.assertIn("缺少 tmux：会话无法启动。", html)
        self.assertIn("brew install tmux", html)
        self.assertIn('data-envcmd readonly', html)
        self.assertIn("复制命令", html)
        self.assertIn("打开「终端」粘贴回车，装好后刷新页面", html)
        self.assertFalse(o["copy"]["fail"])
        self.assertTrue(o["copy"]["ok"])
        self.assertEqual(o["copy"]["copied"], [["brew install tmux", None], ["brew install tmux", None]])
        self.assertGreaterEqual(o["copy"]["focused"], 1)
        self.assertGreaterEqual(o["copy"]["selected"], 1)
        self.assertEqual(o["hide"], {"display": "none", "html": ""})

    def test_b3_lang_keys_present(self):
        keys = ("缺少 tmux：会话无法启动。", "安装命令", "正在读取安装命令…", "打开「终端」粘贴回车，装好后刷新页面")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))


class NewUserB4EmptyHomeTest(unittest.TestCase):
    def test_b4_static_empty_home_guide_and_sidebar_dedupe(self):
        home = _between('<section id="home">', '<main id="projectView">')
        self.assertIn('id="homeEmpty"', home)
        self.assertIn("还没有项目：先创建一个项目，再把要做的事告诉项目总管。", home)
        self.assertIn('<button type="button" class="primary" onclick="openWizard()">创建第一个项目</button>', home)
        self.assertIn("body.no-projects #homeEmpty { display: flex; }", HTML)
        self.assertIn("body.no-projects #homeScroll, body.no-projects #hqRow", HTML)
        self.assertIn("body.no-projects #sbNew, body.no-projects #sbNewAgent { display: none !important; }", HTML)
        fallback = _between("}).join(\"\") ||", "const archAll")
        self.assertIn("还没有项目", fallback)
        self.assertNotIn("openProject()", fallback)
        self.assertIn("syncNoProjects();", _between("async function refreshHome()", "async function drawHqScreen()"))

    def test_b4_sync_no_projects_class_runtime(self):
        block = _between("function nonHqProjects", "function chiefHintVisible")
        js = r"""
const bodyClasses = new Set();
const document = {body: {classList: {toggle(c, on) { if (on) bodyClasses.add(c); else bodyClasses.delete(c); }, contains(c) { return bodyClasses.has(c); }}}};
let META = {multi: true, projects: [{name: "hq"}]};
""" + block + r"""
const out = {};
syncNoProjects();
out.none = bodyClasses.has("no-projects");
META = {multi: true, projects: [{name: "hq"}, {name: "p1"}]};
syncNoProjects();
out.some = bodyClasses.has("no-projects");
META = {multi: false, projects: []};
syncNoProjects();
out.single = bodyClasses.has("no-projects");
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o, {"none": True, "some": False, "single": False})

    def test_b4_lang_keys_present(self):
        keys = ("还没有项目：先创建一个项目，再把要做的事告诉项目总管。", "创建第一个项目")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))


class NewUserB5LeadTalkTest(unittest.TestCase):
    def test_b5_static_wizard_enters_lead_page_and_focuses_input(self):
        up = _between("async function startWizardProjectUp", "function wizardBackgroundDone") + _between("async function wizardEnterProject", "async function startWizardProjectUp")
        self.assertIn('WIZ_LEAD.project = name; WIZ_LEAD.boss = boss || "boss";', up)
        self.assertIn('const go = "#/p/" + encodeURIComponent(name);', up)
        self.assertIn("if (location.hash !== go) location.hash = go; else route();", up)
        self.assertNotIn('location.hash = "#/"', up)
        self.assertNotIn("renderChiefUI()", up)
        route = _between("function route()", "function pcMarkPendingRequestFailed")
        self.assertGreaterEqual(route.count("focusLeadForWizard("), 2)
        self.assertIn("drawScreen(); focusLeadForWizard(routeProject);", route)
        fl = _between("function focusLeadForWizard", "function route()")
        self.assertIn('tr("给总管发消息，比如：帮我做一个记账网页（回车发送，Shift+回车换行）")', fl)
        self.assertIn("el.focus()", fl)
        pick = _between("function pick(n)", "async function key(k)")
        self.assertIn('tr("给当前会话发消息：回车发送，Shift+回车换行")', pick)
        self.assertLess(pick.index("ip.placeholder = tr("), pick.index("refresh(); drawScreen(); $(\"input\").focus();"))
        self.assertIn("let WIZ_LEAD = {project: \"\", boss: \"\"};", HTML)

    def test_b5_focus_lead_runtime(self):
        fl = _between("function focusLeadForWizard", "function route()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
const input = {placeholder: "", focused: 0, focus() { this.focused++; }};
function $(id) { return id === "input" ? input : null; }
let WIZ_LEAD = {project: "p1", boss: "boss"};
let S = {agents: [{name: "boss"}, {name: "helper"}]};
let sel = null;
const picked = [];
function pick(n) { picked.push(n); sel = n; }
""" + fl + r"""
const out = {};
out.mismatch = focusLeadForWizard("other");
out.afterMismatch = {picked: picked.slice(), project: WIZ_LEAD.project, focused: input.focused};
WIZ_LEAD = {project: "p1", boss: "boss"}; sel = null; picked.length = 0;
out.ok1 = focusLeadForWizard("p1");
out.first = {picked: picked.slice(), placeholder: input.placeholder, focused: input.focused, project: WIZ_LEAD.project};
input.placeholder = ""; input.focused = 0; picked.length = 0;
WIZ_LEAD = {project: "p1", boss: "boss"}; sel = "boss";
out.ok2 = focusLeadForWizard("p1");
out.second = {picked: picked.slice(), placeholder: input.placeholder, focused: input.focused};
WIZ_LEAD = {project: "p1", boss: "missing"};
out.noBoss = focusLeadForWizard("p1");
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["mismatch"])
        self.assertEqual(o["afterMismatch"], {"picked": [], "project": "p1", "focused": 0})
        self.assertTrue(o["ok1"])
        self.assertEqual(o["first"]["picked"], ["boss"])
        self.assertIn("帮我做一个记账网页", o["first"]["placeholder"])
        self.assertEqual(o["first"]["focused"], 1)
        self.assertEqual(o["first"]["project"], "")
        self.assertTrue(o["ok2"])
        self.assertEqual(o["second"]["picked"], [])
        self.assertIn("帮我做一个记账网页", o["second"]["placeholder"])
        self.assertEqual(o["second"]["focused"], 1)
        self.assertFalse(o["noBoss"])

    def test_b5_lang_keys_present(self):
        keys = ("给总管发消息，比如：帮我做一个记账网页（回车发送，Shift+回车换行）",)
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))


class NewUserB6ReadmeTest(unittest.TestCase):
    def test_b6_mac_dmg_first_both_readmes(self):
        zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        en = (ROOT / "README.md").read_text(encoding="utf-8")
        # 中文：DMG 在命令行安装之前
        self.assertIn("### Mac（推荐：下载 DMG）", zh)
        self.assertIn("拖进“应用程序”", zh)
        self.assertIn("系统设置 → 隐私与安全性", zh)
        self.assertIn("仍要打开", zh)
        self.assertIn("macOS 13 或更高版本", zh)
        self.assertIn("Python 和 tmux 已随 App 自带", zh)
        self.assertIn("不需要 Homebrew 或开发工具", zh)
        self.assertIn("要用的模型工具（例如 Claude Code）需要另外安装", zh)
        self.assertNotIn("苹果命令行工具", zh)
        self.assertNotIn("xcode-select", zh)
        self.assertLess(zh.index("### Mac（推荐：下载 DMG）"), zh.index("bootstrap.sh"))
        self.assertLess(zh.index("### Mac（推荐：下载 DMG）"), zh.index("### Linux"))
        # 英文
        self.assertIn("### Mac (recommended: download the DMG)", en)
        self.assertIn("drag **THub** into Applications", en)
        self.assertIn("System Settings → Privacy & Security", en)
        self.assertIn("Open Anyway", en)
        self.assertIn("macOS 13 or later", en)
        self.assertIn("Python and tmux are bundled", en)
        self.assertIn("Homebrew and developer tools are not required", en)
        self.assertIn("Model tools such as Claude Code need to be installed", en)
        self.assertNotIn("Apple Command Line Tools", en)
        self.assertNotIn("xcode-select", en)
        self.assertLess(en.index("### Mac (recommended: download the DMG)"), en.index("bootstrap.sh"))
        self.assertLess(en.index("### Mac (recommended: download the DMG)"), en.index("### Linux"))
        # 旧说法和“零依赖”不再出现
        for text in (zh, en):
            self.assertNotIn("零依赖", text)
            self.assertNotIn("zero-dependenc", text.lower())
            self.assertNotIn("zero dependenc", text.lower())
        self.assertNotIn("需先用下方一条命令安装后台面板", zh)
        self.assertNotIn("not a standalone server", en)
        # v1.5–v1.7 新功能段落移到 CHANGELOG 链接
        self.assertNotIn("## What's new in v1.5–v1.7", en)
        self.assertIn("CHANGELOG.md", en)
        self.assertIn("v1.5–v1.7", en)


if __name__ == "__main__":
    unittest.main()
