"""v2.11.0 Wave 1 T2+T3：任务 7 步阶段条 / worktree 复制 / 下一步主按钮 / 高危确认四要素 / 向导概念块。"""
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


class Wave1UiTest(unittest.TestCase):
    def test_static_wave1_markup_and_wiring(self):
        # 7 步阶段条 + worktree + 下一步按钮
        for token in ("待办", "隔离", "执行", "差异", "返工", "验收", "完成"):
            self.assertIn(token, HTML)
        wb = _between("function wbTasksHtml(tasks)", "function wbTreeKey")
        self.assertIn("taskStageBarHtml(t)", wb)
        self.assertIn("taskWorktreeHtml(t)", wb)
        self.assertIn("taskNextBtnHtml(t, true)", wb)
        drawer = _between('<aside id="drawer">', "</aside>")
        for id_ in ("cStages", "cWorktree", "cNext"):
            self.assertIn(f'id="{id_}"', drawer, id_)
        self.assertIn('class="primary" onclick="taskNextActionClick(\'\', false)"', drawer)
        card = _between("function openCard(id, opts = {})", "function reviewRoundOf")
        self.assertIn("taskStageBarHtml(t)", card)
        self.assertIn("taskWorktreePath(t)", card)
        self.assertIn("taskNextInfo(t)", card)
        helper_block = _between("const TASK_STAGE_LABELS", "function wbTaskPr(t)")
        for fn in ("function taskStageIdx(t)", "function taskStageBarHtml(t)", "function taskWorktreePath(t)",
                   "function taskWorktreeHtml(t)", "function taskCopyWorktree(el)", "function taskNextInfo(t)",
                   "function taskNextBtnHtml(t, inWb)", "function taskNextActionClick(id, fromWb)"):
            self.assertIn(fn, helper_block, fn)
        self.assertIn("t.stage", helper_block)
        self.assertIn("t.next_action", helper_block)
        self.assertIn("t.worktree_path", helper_block)
        self.assertIn("ptyCopyText(p, null)", helper_block)
        for tok in ("isolate", "start", "view_diff", "rework", "review", "merge_or_keep", "none"):
            self.assertIn(tok, helper_block, tok)
        self.assertNotIn('cardAct("done")', helper_block, "下一步不得兜底调用 done")
        for token in ("setInterval", "setTimeout"):
            self.assertNotIn(token, helper_block, "task stage helpers 不应新增轮询")
        # #dConfirm 四要素 + 删除/停止/归档项目调用
        confirm = _between('<dialog id="dConfirm"', "</dialog>")
        for token in ("写入目录", "是否启动", "失败恢复", "归档保留", "dConfirmFacts",
                      "dConfirmDir", "dConfirmStart", "dConfirmRecover", "dConfirmKeep"):
            self.assertIn(token, confirm, token)
        for fn in ("stopAgentFromMenu", "deleteAgentFromMenu"):
            seg = _between(f"async function {fn}()", "function openLabel(name)")
            self.assertIn("details:", seg, fn)
            self.assertIn("dir:", seg, fn)
            self.assertIn("recover:", seg, fn)
            self.assertIn("keep:", seg, fn)
        self.assertIn('actRes({act: "project_archive", name}', HTML)
        arch = _between("async function archiveProject(name)", "document.addEventListener(\"click\"")
        self.assertIn("uiConfirm", arch)
        self.assertIn("details:", arch)
        self.assertIn("project_archive", arch)
        # #dWizard 概念说明块（可跳过）
        wiz = _between('<dialog id="dWizard">', "</dialog>")
        self.assertIn('id="wizConcepts"', wiz)
        for token in ("概念速览（可跳过）", "项目", "总管", "会话", "任务", "worktree", "验收", "跳过说明"):
            self.assertIn(token, wiz, token)
        self.assertIn("details", wiz)
        # DOM ID / PURE
        for id_ in ("wbInspector", "drawer", "dConfirm", "dWizard", "cStages", "cWorktree", "cNext"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_stage_worktree_next_helpers_runtime(self):
        block = _between("const TASK_STAGE_LABELS", "function wbTaskPr(t)")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function escRaw(s) { return String(s == null ? "" : s); }
let copied = [], curCard = null;
function ptyCopyText(p, term) { copied.push([p, term]); }
function cardReview(v) { copied.push(["review", v]); }
function cardAct(a) { copied.push(["card", a]); }
function wbOpenTaskDrawer(id) { copied.push(["open", id]); }
function $(id) { return {focus() {}, scrollIntoView() {}}; }
""" + block + r"""
const out = {};
out.idx = {
  stageRun: taskStageIdx({stage: "执行"}),
  stageRework: taskStageIdx({stage: "rework"}),
  stageNum: taskStageIdx({stage: 3}),
  todo: taskStageIdx({status: "待办"}),
  doing: taskStageIdx({status: "进行中"}),
  review: taskStageIdx({status: "待验收"}),
  done: taskStageIdx({status: "完成"}),
  reworkReview: taskStageIdx({status: "完成", reviews: [{verdict: "rework"}]}),
  wtTodo: taskStageIdx({status: "待办", worktree_path: "/tmp/wt"})
};
out.bar = taskStageBarHtml({stage: "执行", status: "进行中"});
out.barDone = taskStageBarHtml({stage: "完成", status: "完成"});
out.noPath = taskWorktreeHtml({status: "进行中"});
out.path = taskWorktreeHtml({worktree_path: "/tmp/wt-1", id: 9});
taskCopyWorktree({dataset: {worktree: "/tmp/wt-1"}});
out.copyCalls = copied.slice();
const tokens = ["isolate", "start", "view_diff", "rework", "review", "merge_or_keep", "none"];
out.tokens = {};
for (const tok of tokens) out.tokens[tok] = taskNextInfo({id: 1, next_action: tok});
out.tokenObj = taskNextInfo({id: 1, next_action: {action: "view_diff", label: "ignored"}});
out.unknown = taskNextInfo({id: 1, next_action: "made_up_token"});
out.unknownObj = taskNextInfo({id: 1, next_action: {action: "made_up", label: "未知"}});
out.labelOnly = taskNextInfo({id: 1, next_action: {label: "仅标签"}});
out.btnNone = taskNextBtnHtml({id: 2, next_action: "none"}, false);
out.btnView = taskNextBtnHtml({id: 3, next_action: "view_diff"}, true);
out.nextFallback = [taskNextInfo({status: "待办"}), taskNextInfo({status: "进行中"}),
  taskNextInfo({status: "待验收"}), taskNextInfo({status: "完成"})];
function runClick(t) { copied = []; curCard = t; taskNextActionClick(1, false); return copied.slice(); }
out.click = {
  viewDiff: runClick({id: 1, status: "进行中", next_action: "view_diff"}),
  rework: runClick({id: 1, status: "已分配", next_action: "rework"}),
  running: runClick({id: 1, status: "进行中"}),
  isolate: runClick({id: 1, next_action: "isolate"}),
  none: runClick({id: 1, next_action: "none"}),
  unknown: runClick({id: 1, next_action: "made_up_token"}),
  review: runClick({id: 1, next_action: "review"}),
  start: runClick({id: 1, next_action: "start"}),
  merge: runClick({id: 1, next_action: "merge_or_keep"})
};
copied = []; curCard = null; taskNextActionClick(7, true);
out.wbOpen = copied.slice();
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["idx"], {"stageRun": 2, "stageRework": 4, "stageNum": 2, "todo": 0, "doing": 2,
                                    "review": 5, "done": 6, "reworkReview": 4, "wtTodo": 1})
        bar = o["bar"]
        for label in ("待办", "隔离", "执行", "差异", "返工", "验收", "完成"):
            self.assertIn(label, bar)
        self.assertIn('class="tstage cur" data-stage="run" aria-current="step"', bar)
        self.assertIn('class="tstage done" data-stage="isolate"', bar)
        self.assertIn('class="tstage done"', o["barDone"])
        self.assertEqual(o["noPath"], "")
        self.assertIn("/tmp/wt-1", o["path"])
        self.assertIn('data-worktree="/tmp/wt-1"', o["path"])
        self.assertIn("taskCopyWorktree(this)", o["path"])
        # 7 个 next_action token 的完整契约
        self.assertEqual(o["tokens"], {
            "isolate": {"label": "隔离工作区", "act": "isolate", "disabled": True},
            "start": {"label": "开始执行", "act": "start", "disabled": False},
            "view_diff": {"label": "查看差异", "act": "view_diff", "disabled": False},
            "rework": {"label": "返工", "act": "rework", "disabled": False},
            "review": {"label": "打开验收", "act": "review", "disabled": False},
            "merge_or_keep": {"label": "合并或保留", "act": "merge_or_keep", "disabled": False},
            "none": {"label": "无下一步", "act": "none", "disabled": True}
        })
        self.assertEqual(o["tokenObj"], {"label": "查看差异", "act": "view_diff", "disabled": False})
        self.assertEqual(o["unknown"], {"label": "made_up_token", "act": "none", "disabled": True})
        self.assertEqual(o["unknownObj"], {"label": "未知", "act": "none", "disabled": True})
        self.assertEqual(o["labelOnly"], {"label": "仅标签", "act": "none", "disabled": True})
        self.assertIn(" disabled", o["btnNone"])
        self.assertNotIn(" disabled", o["btnView"])
        self.assertEqual(o["nextFallback"], [
            {"label": "改派", "act": "assign", "disabled": False},
            {"label": "查看差异", "act": "view_diff", "disabled": False},
            {"label": "打开验收", "act": "review", "disabled": False},
            {"label": "打开验收", "act": "review", "disabled": False}
        ])
        click = o["click"]
        self.assertEqual(click["viewDiff"], [], "view_diff 只定位差异区，绝不调用 done")
        self.assertEqual(click["rework"], [["review", "rework"]], "rework 只走返工，绝不调用 done")
        self.assertEqual(click["running"], [], "进行中(running) 绝不调用 done")
        self.assertEqual(click["isolate"], [], "暂不支持的 isolate 按钮应禁用且无动作")
        self.assertEqual(click["none"], [], "none 按钮应禁用且无动作")
        self.assertEqual(click["unknown"], [], "未知 token 应禁用且无动作")
        self.assertEqual(click["review"], [])
        self.assertEqual(click["start"], [])
        self.assertEqual(click["merge"], [])
        for k, calls in click.items():
            self.assertNotIn(["card", "done"], calls, f"{k} 不得调用 done")
            self.assertNotIn(["card", "complete"], calls, f"{k} 不得调用 done")
        self.assertIn(["open", 7], o["wbOpen"])
        self.assertIn(["/tmp/wt-1", None], o["copyCalls"])

    def test_ui_confirm_renders_four_facts_runtime(self):
        block = _between("let confirmResolve = null;", "function openAgentMenu(x, y, name)")
        js = r"""
function tr(s) { return s; }
const els = {};
function mk(id) { return els[id] = {id, textContent: "", style: {}, open: false, focusCount: 0,
  showModal() { this.open = true; shown++; }, close() { this.open = false; closed++; }, setAttribute() {}, focus() { this.focusCount++; }}; }
["dConfirm", "dConfirmTitle", "dConfirmMsg", "dConfirmOk", "dConfirmCancel", "dConfirmFacts",
 "dConfirmDir", "dConfirmStart", "dConfirmRecover", "dConfirmKeep"].forEach(mk);
function $(id) { return els[id] || null; }
let shown = 0, closed = 0;
""" + block + r"""
(async () => {
  const p = uiConfirm("删除？", {title: "删除", okText: "删除", danger: true,
    details: {dir: "/work/x", start: "否：先停止", recover: "重试", keep: "归档保留"}});
  const out = {facts: {display: els.dConfirmFacts.style.display, dir: els.dConfirmDir.textContent,
    start: els.dConfirmStart.textContent, recover: els.dConfirmRecover.textContent,
    keep: els.dConfirmKeep.textContent}};
  confirmFinish(true);
  out.ok = await p;
  const p2 = uiConfirm("普通确认", {});
  out.plain = {display: els.dConfirmFacts.style.display};
  confirmFinish(false);
  out.cancel = await p2;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["facts"], {"display": "", "dir": "/work/x", "start": "否：先停止",
                                      "recover": "重试", "keep": "归档保留"})
        self.assertTrue(o["ok"])
        self.assertEqual(o["plain"]["display"], "none")
        self.assertFalse(o["cancel"])

    def test_lang_keys_and_budget(self):
        keys = ("隔离", "执行", "写入目录", "是否启动", "失败恢复", "归档保留", "归档项目",
                "概念速览（可跳过）", "跳过说明", "隔离工作区", "开始执行", "查看差异", "合并或保留", "无下一步")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))
            self.assertIn("{}", d["归档项目「{}」？"])
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "style 超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
