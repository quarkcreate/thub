"""v2.12.0 Wave 2：检查器按需动态时间线、addTask/cardSaveMeta 草稿保留、向导 title 透传。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util
from test_v240_ui_budget import MAX_HTML_LINES, MAX_STYLE_BYTES

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
CSS = re.search(r"<style\b[^>]*>(.*?)</style>", HTML, flags=re.S | re.I).group(1)


def _between(start, end, text=HTML):
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


class Wave2UiTest(unittest.TestCase):
    def test_wave2_static_markup_and_contracts(self):
        tabs = _between('<div class="wb-tabs insp-tabs"', "</div>")
        self.assertIn('data-wbtab="timeline"', tabs)
        self.assertIn('id="wbTimelineTab"', tabs)
        self.assertIn("wbSetTab('timeline')", tabs)
        self.assertIn("动态", tabs)
        tl = _between("const WB_TL_FILTERS", "function wbRender()")
        for token in ("function wbTimelineLoad(force)", "function wbTimelineHtml()", "function wbTimelineFilter(tok)",
                      "function wbTimelineRead(id)", "function wbTimelineReadAll()", "function wbTimelineEventHtml(ev)",
                      '"/api/timeline?project="', "timeline_read", "valid === false", 'class="wtl-invalid"',
                      'class="wtl-ev${invalid ? " invalid"', "标为已读", "全部已读"):
            self.assertIn(token, tl, token)
        for label in ("全部", "开始", "进度", "阻塞", "交付", "验收", "恢复"):
            self.assertIn(label, tl, label)
        for timer in ("setInterval", "setTimeout"):
            self.assertNotIn(timer, tl, "时间线不得有轮询 timer")
        self.assertIn("wbTab === \"timeline\"", HTML)
        self.assertIn('.wtl-ev.invalid { opacity:.5; }', CSS)
        # addTask 透传字段 + 失败/部分成功保留草稿
        add = _between("async function addTask()", "function openCard")
        self.assertIn("workspace_mode: workspaceMode, depends_on: dependsOn", add)
        self.assertIn("if (!m || partial)", add)
        self.assertIn("dTask.close();", add)
        self.assertLess(add.index("if (!m || partial)"), add.index("dTask.close();"),
                        "失败或部分成功必须在关闭/清空表单之前返回")
        self.assertIn("resetTaskForm();", add)
        self.assertLess(add.index("if (!m || partial)"), add.index("resetTaskForm();"))
        self.assertIn('$("tTitleErr")', add)
        self.assertIn("创建任务失败", add)
        # cardSaveMeta 失败不清空
        csm = _between("async function cardSaveMeta()", "function closeDrawer()")
        self.assertIn("if (!r || !r.httpOk || !r.ok) return;", csm)
        self.assertIn("task_update", csm)
        # 首次向导 title 透传 + 输入框
        wiz = _between('<dialog id="dWizard">', "</dialog>")
        self.assertIn('id="wizTitle"', wiz)
        self.assertIn("显示名（中文/任意语言，可留空）", wiz)
        # startWizardProjectUp 在 startWizard 前面：改为取到下一个 section
        start = HTML[HTML.index("async function startWizard()"):HTML.index("let splitOn = false", HTML.index("async function startWizard()"))]
        self.assertIn('title: wizAutoTitle', start)
        open_wiz = _between("async function openWizard()", "function wizNameChanged()")
        self.assertIn('$("wizTitle").value = ""', open_wiz)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_timeline_on_demand_filters_read_and_invalid_runtime(self):
        block = _between("const WB_TL_FILTERS", "function wbRender()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
const els = {};
function mk(id) { return els[id] = {id, textContent: "", style: {}, innerHTML: "", scrollTop: 0}; }
["wbTimelineUnread", "wbInspectorBody"].forEach(mk);
function $(id) { return els[id] || null; }
let wbOpen = true, wbTab = "timeline", rendered = 0;
function wbRender() { rendered++; }
function wbProject() { return "p1"; }
function toast() {}
const fetches = [], acts = [];
let reply = null;
function fetchJSON(url) { fetches.push(url); return Promise.resolve(reply); }
async function actRes(d, opts) { acts.push(Object.assign({}, d)); return {ok: true, httpOk: true, msg: "已读"}; }
let wbTimeline = {project: "", events: [], loading: false, loaded: false, error: "", filter: "all", invalidOpen: false, seq: 0};
""" + block + r"""
(async () => {
  reply = {ok: true, data: {events: [
    {id: "e1", type: "start", text: "任务开始", ts: "T1", read: false},
    {id: "e2", type: "progress", text: "正在执行", ts: "T2"},
    {id: "e3", type: "blocked", text: "卡住了"},
    {id: "e4", type: "delivery", text: "已交付"},
    {id: "e5", type: "review", text: "验收通过"},
    {id: "e6", type: "recovery", text: "已恢复"},
    {id: "e7", type: "progress", text: "旧进度", valid: false, read: false}
  ]}};
  const out = {};
  await wbTimelineLoad();
  out.fetch1 = fetches.slice();
  out.htmlAll = wbTimelineHtml();
  out.badge1 = els.wbTimelineUnread.textContent;
  await wbTimelineLoad();
  out.fetch2 = fetches.slice();
  wbTimelineFilter("start");
  out.htmlStart = wbTimelineHtml();
  wbTimelineFilter("blocked");
  out.htmlBlocked = wbTimelineHtml();
  wbTimelineFilter("delivery");
  out.htmlDelivery = wbTimelineHtml();
  wbTimelineFilter("review");
  out.htmlReview = wbTimelineHtml();
  wbTimelineFilter("recovery");
  out.htmlRecovery = wbTimelineHtml();
  wbTimelineFilter("all");
  out.invalidDefaultOpen = wbTimelineHtml().includes('wtl-invalid" open');
  wbTimelineInvalidToggle(true);
  out.invalidOpened = wbTimelineHtml().includes('wtl-invalid" open');
  await wbTimelineRead("e1");
  out.readAct = acts.slice(-1)[0];
  out.e1Read = wbTimeline.events.find(e => e.id === "e1").read;
  out.htmlAfterE1 = wbTimelineHtml();
  await wbTimelineReadAll();
  out.allAct = acts.slice(-1)[0];
  out.unreadAfter = wbTimelineUnreadCount();
  out.badgeAfter = els.wbTimelineUnread.textContent;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["fetch1"], ["/api/timeline?project=p1"])
        self.assertEqual(o["fetch2"], ["/api/timeline?project=p1"], "同一项目按需缓存，不重复拉取")
        html = o["htmlAll"]
        for label in ("全部", "开始", "进度", "阻塞", "交付", "验收", "恢复"):
            self.assertIn(label, html)
        for ev in ("任务开始", "正在执行", "卡住了", "已交付", "验收通过", "已恢复"):
            self.assertIn(ev, html)
        self.assertIn('class="wtl-ev invalid"', html)
        self.assertIn('data-valid="false"', html)
        self.assertIn("旧进度", html)
        self.assertIn("标为已读", html)
        self.assertEqual(o["badge1"], "7")
        self.assertIn("任务开始", o["htmlStart"])
        self.assertNotIn("正在执行", o["htmlStart"])
        self.assertIn("卡住了", o["htmlBlocked"])
        self.assertIn("已交付", o["htmlDelivery"])
        self.assertIn("验收通过", o["htmlReview"])
        self.assertIn("已恢复", o["htmlRecovery"])
        self.assertFalse(o["invalidDefaultOpen"], "失效事件默认折叠")
        self.assertTrue(o["invalidOpened"])
        self.assertEqual(o["readAct"], {"act": "timeline_read", "project": "p1", "id": "e1"})
        self.assertTrue(o["e1Read"])
        self.assertNotIn('data-wtl-read="e1"', o["htmlAfterE1"])
        self.assertEqual(o["allAct"], {"act": "timeline_read", "project": "p1", "all": True})
        self.assertEqual(o["unreadAfter"], 0)
        self.assertEqual(o["badgeAfter"], "")

    def test_add_task_keeps_draft_on_failure_and_partial_success(self):
        block = _between("async function addTask()", "function openCard")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
const OUT_OTHER = "__other__";
let tModelTouched = false;
const els = {};
function mk(id, v) { return els[id] = {id, value: v || "", textContent: "", style: {}, innerHTML: ""}; }
mk("tTitle", "整理发布清单"); mk("tTitleErr"); mk("tTo", ""); mk("tOutSel", ""); mk("tOut", "");
mk("tModelSel", ""); mk("tModel", ""); mk("tWorkspace", "worktree"); mk("tDepends", "12, 15");
function $(id) { return els[id] || null; }
let actMsg = "", actCalls = [], resetCount = 0, closed = 0, remembered = [], toasts = [];
let taskOpenSeq = 1, taskSubmittingSeq = 0, taskFailedDraft = null, CUR_PROJECT = "p1";
function taskFormSnapshot() { return {title: els.tTitle.value, to: els.tTo.value, outSel: els.tOutSel.value,
  out: els.tOut.value, modelSel: els.tModelSel.value, model: els.tModel.value, modelTouched: tModelTouched,
  workspace: els.tWorkspace.value, depends: els.tDepends.value, moreOpen: false}; }
function resetTaskForm() { resetCount++; }
const dTask = {open: true, close() { closed++; this.open = false; }};
els.dTask = dTask;
function taskContextAgents() { return []; }
function wbWorkspaceValue(v) { return v; }
function wbParseDepsInput(v) { return ["12", "15"]; }
function taskSuggestModel() { return ""; }
async function applySuggestedModel() { return {}; }
function rememberSwitch(id, prev) { remembered.push([id, prev]); }
function toast(m) { toasts.push(String(m)); }
async function act(d) { actCalls.push(Object.assign({}, d)); return actMsg; }
""" + block + r"""
(async () => {
  const out = {};
  actMsg = "出错：依赖不存在";
  await addTask();
  out.fail = {title: els.tTitle.value, ws: els.tWorkspace.value, deps: els.tDepends.value,
    closed, reset: resetCount, err: els.tTitleErr.textContent, errShown: els.tTitleErr.style.display,
    act: actCalls.slice(-1)[0], remembered: remembered.slice()};
  actCalls = []; remembered = []; toasts = [];
  actMsg = "任务 #42 已建，但设置工作区模式失败";
  await addTask();
  out.partial = {title: els.tTitle.value, ws: els.tWorkspace.value, deps: els.tDepends.value,
    closed, reset: resetCount, err: els.tTitleErr.textContent, errShown: els.tTitleErr.style.display,
    act: actCalls.slice(-1)[0], remembered: remembered.slice(), draft: taskFailedDraft};
  actCalls = []; remembered = []; toasts = [];
  actMsg = "任务 #12 已建";
  await addTask();
  out.ok = {closed, reset: resetCount, remembered: remembered.slice(), act: actCalls.slice(-1)[0]};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        fail = o["fail"]
        self.assertEqual((fail["title"], fail["ws"], fail["deps"]), ("整理发布清单", "worktree", "12, 15"))
        self.assertEqual((fail["closed"], fail["reset"]), (0, 0))
        self.assertIn("依赖不存在", fail["err"])
        self.assertEqual(fail["errShown"], "block")
        self.assertEqual(fail["act"]["workspace_mode"], "worktree")
        self.assertEqual(fail["act"]["depends_on"], ["12", "15"])
        self.assertEqual(fail["remembered"], [])
        part = o["partial"]
        self.assertEqual((part["title"], part["ws"], part["deps"]), ("整理发布清单", "worktree", "12, 15"))
        self.assertEqual((part["closed"], part["reset"]), (0, 0))
        self.assertIn("任务 #42", part["err"])
        self.assertIn("失败", part["err"])
        self.assertEqual(part["remembered"], [["42", None]])
        self.assertIsNone(part["draft"], "部分成功已建任务 #42，不存草稿避免重复建")
        ok = o["ok"]
        self.assertEqual((ok["closed"], ok["reset"]), (1, 1))
        self.assertEqual(ok["remembered"], [["12", None]])

    def test_add_task_project_fixed_when_switching_during_model_wait(self):
        """#414 G6：await applySuggestedModel 期间切项目，换模型/task_add/失败草稿仍用提交开始时的项目。"""
        fn = _between("async function addTask()", "function openCard")
        self.assertIn('const mine = taskOpenSeq, taskProject = CUR_PROJECT || "";', fn)
        self.assertIn("applySuggestedModel(suggest, to, toAgent, taskProject)", fn)
        self.assertIn('act: "task_add", project: taskProject', fn)
        self.assertIn("taskFailedDraft = Object.assign({}, snap, {error: errMsg, project: taskProject})", fn)
        self.assertNotIn('act: "task_add", project: CUR_PROJECT', fn)
        sw = _between("async function applySuggestedModel(", "async function assignTo(")
        self.assertIn('project: project !== undefined ? project : (CUR_PROJECT || "")', sw)
        block = _between("async function addTask()", "function openCard")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
const OUT_OTHER = "__other__";
let tModelTouched = false;
const els = {};
function mk(id, v) { return els[id] = {id, value: v || "", textContent: "", style: {}, innerHTML: ""}; }
mk("tTitle", "等待期间切项目"); mk("tTitleErr"); mk("tTo", "worker"); mk("tOutSel", ""); mk("tOut", "");
mk("tModelSel", "sonnet"); mk("tModel", ""); mk("tWorkspace", "default"); mk("tDepends", "");
function $(id) { return els[id] || null; }
let actCalls = [], switchCalls = [], resetCount = 0, closed = 0, remembered = [], toasts = [];
let taskOpenSeq = 1, taskSubmittingSeq = 0, taskFailedDraft = null, CUR_PROJECT = "p1", actMode = "fail";
function taskFormSnapshot() { return {title: els.tTitle.value, to: els.tTo.value, outSel: els.tOutSel.value,
  out: els.tOut.value, modelSel: els.tModelSel.value, model: els.tModel.value, modelTouched: tModelTouched,
  workspace: els.tWorkspace.value, depends: els.tDepends.value, moreOpen: false}; }
function resetTaskForm() { resetCount++; }
const dTask = {open: true, close() { closed++; this.open = false; }};
els.dTask = dTask;
function taskContextAgents() { return [{name: "worker", provider: "claude", model: "opus"}]; }
function wbWorkspaceValue(v) { return v; }
function wbParseDepsInput(v) { return []; }
function taskSuggestModel() { return "sonnet"; }
async function applySuggestedModel(suggest, to, a, project) {
  switchCalls.push({suggest, to, project, curAtCall: CUR_PROJECT});
  await Promise.resolve();
  CUR_PROJECT = "p2";  // 等模型切换响应期间用户切到 p2
  return {prev: {name: to, provider: "claude", model: "opus"}};
}
function rememberSwitch(id, prev) { remembered.push([id, prev]); }
function toast(m) { toasts.push(String(m)); }
async function act(d) {
  actCalls.push(Object.assign({}, d));
  if (d.act === "task_add") {
    if (actMode === "fail") { dTask.open = false; return "出错：模型切换失败"; }
    return "任务 #9 已建";
  }
  return "";
}
""" + block + r"""
(async () => {
  const out = {};
  await addTask();
  out.fail = {cur: CUR_PROJECT, switchCalls: switchCalls.slice(), actCalls: actCalls.slice(),
    draft: taskFailedDraft, toasts: toasts.slice(), closed, reset: resetCount};
  taskFailedDraft = null; actCalls = []; switchCalls = []; toasts = []; remembered = [];
  CUR_PROJECT = "p1"; actMode = "ok"; dTask.open = true; els.tTitle.value = "等待期间切项目成功";
  await addTask();
  out.ok = {cur: CUR_PROJECT, switchCalls: switchCalls.slice(), actCalls: actCalls.slice(),
    draft: taskFailedDraft, remembered: remembered.slice(), closed, reset: resetCount};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        fail = o["fail"]
        self.assertEqual(fail["cur"], "p2")
        self.assertEqual(fail["switchCalls"][0]["project"], "p1")
        self.assertEqual(fail["actCalls"][0]["act"], "task_add")
        self.assertEqual(fail["actCalls"][0]["project"], "p1")
        self.assertIsNotNone(fail["draft"])
        self.assertEqual(fail["draft"]["project"], "p1")
        self.assertEqual(fail["draft"]["title"], "等待期间切项目")
        self.assertTrue(any("等待期间切项目" in t and "模型切换失败" in t for t in fail["toasts"]))
        ok = o["ok"]
        self.assertEqual(ok["cur"], "p2")
        self.assertEqual(ok["switchCalls"][0]["project"], "p1")
        self.assertEqual(ok["actCalls"][0]["project"], "p1")
        self.assertIsNone(ok["draft"])
        self.assertEqual(ok["remembered"], [["9", {"name": "worker", "provider": "claude", "model": "opus"}]])

    def test_card_save_meta_failure_keeps_inputs(self):
        block = _between("async function cardSaveMeta()", "function closeDrawer()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
const els = {cWorkspace: {value: "worktree"}, cDepends: {value: "12, 15"}};
function $(id) { return els[id] || null; }
let curCard = {id: 1}, drawerProject = "p1", drawerEpoch = 1, toasts = [], refreshes = 0, renders = 0;
function drawerProjectValid() { return true; }
function wbWorkspaceValue(v) { return v || "default"; }
function wbParseDepsInput(v) { return String(v || "").split(/[\s,]+/).map(x => x.trim()).filter(Boolean); }
function toast(m) { toasts.push(String(m)); }
function wbRender() { renders++; }
async function refresh() { refreshes++; }
async function actRes(d, opts) { return fail ? {httpOk: true, ok: false, msg: "依赖失败"} : {httpOk: true, ok: true, msg: "已保存"}; }
let fail = true;
""" + block + r"""
(async () => {
  await cardSaveMeta();
  const bad = {ws: els.cWorkspace.value, deps: els.cDepends.value, refreshes, renders, toasts: toasts.slice(),
    card: Object.assign({}, curCard)};
  fail = false;
  await cardSaveMeta();
  const good = {ws: els.cWorkspace.value, deps: els.cDepends.value, refreshes, renders, toasts: toasts.slice(),
    card: Object.assign({}, curCard)};
  console.log(JSON.stringify({bad, good}));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        bad = o["bad"]
        self.assertEqual((bad["ws"], bad["deps"]), ("worktree", "12, 15"))
        self.assertEqual((bad["refreshes"], bad["renders"]), (0, 0))
        self.assertIn("依赖失败", bad["toasts"][-1])
        self.assertNotIn("workspace_mode", bad["card"])
        self.assertEqual(o["good"]["card"], {"id": 1, "workspace_mode": "worktree", "depends_on": ["12", "15"]})
        self.assertEqual(o["good"]["refreshes"], 1)

    def test_lang_keys_and_budget(self):
        keys = ("动态", "进度", "交付", "全部已读", "暂无动态", "已失效事件", "标为已读",
                "显示名（中文/任意语言，可留空）", "比如 我的项目", "创建任务失败")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "style 超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
