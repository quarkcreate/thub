"""v2.7.4 新建 Ollama 会话：动态拉取模型并默认选首个；空模型拒绝提交，避免 Claude Code 默认 Opus 404。"""
import json
import os
import re
import subprocess
import unittest
from pathlib import Path

import util
from test_v240_ui_budget import MAX_HTML_LINES, MAX_STYLE_BYTES

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
UI_PY = (ROOT / "ui.py").read_text(encoding="utf-8")


class OllamaDefaultModelTest(unittest.TestCase):
    def test_backend_ollama_models_helper_and_route(self):
        self.assertIn("def ollama_models():", UI_PY)
        self.assertIn('elif u.path == "/api/ollama-models":', UI_PY)
        self.assertIn('{"ok": True, "models": ollama_models()}', UI_PY)
        # 直接验证 helper：本地 tags + 云端 tags 转成 :cloud 名称
        ui = util.load_module(ROOT / "ui.py", dict(os.environ))
        calls = []

        class Resp:
            def __init__(self, data):
                self._b = json.dumps(data).encode()

            def read(self):
                return self._b

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(url, timeout=0):
            calls.append((url, timeout))
            if "ollama.com" in url:
                return Resp({"models": [{"name": "llama3:latest"}, {"name": "qwen2:7b"}]})
            return Resp({"models": [{"name": "local:latest"}]})

        old_open = ui.urllib.request.urlopen
        ui.urllib.request.urlopen = fake_urlopen
        try:
            got = ui.ollama_models()
        finally:
            ui.urllib.request.urlopen = old_open
        self.assertEqual(got, ["local:latest", "llama3:latest-cloud", "qwen2:7b-cloud"])
        self.assertTrue(any("/api/tags" in u for u, _ in calls))
        self.assertTrue(any("ollama.com" in u for u, _ in calls))

    def test_frontend_static_wiring_and_validation(self):
        dlg = HTML[HTML.index('<dialog id="dAgent">'):HTML.index("</dialog>", HTML.index('<dialog id="dAgent">'))]
        self.assertIn('id="aModelErr"', dlg)
        self.assertIn('id="aModelSel"', dlg)
        self.assertIn('id="aModel"', dlg)
        self.assertIn("function fetchOllamaModelRows()", HTML)
        fn = HTML[HTML.index("async function fetchOllamaModelRows()"):HTML.index("let aModelSeq")]
        self.assertIn('"/api/ollama-models"', fn)
        self.assertIn('"/api/models"', fn)
        self.assertIn("d.ollama", fn)
        self.assertIn("d.models", fn)
        fp = HTML[HTML.index("function fillProvider(keep)"):HTML.index("async function afterQuickClosed")]
        self.assertIn('p.id === "agy" || p.id === "ollama"', fp)
        self.assertIn("fetchOllamaModelRows()", fp)
        self.assertIn("modelSelectFillEls($(\"aModelSel\"), $(\"aModel\"), p, rows, live || first)", fp)
        add = HTML[HTML.index("async function addAgent(mkdir = false)"):HTML.index("function taskContextAgents")]
        self.assertIn('p.id === "ollama" && !modelSelectValue("aModelSel", "aModel")', add)
        self.assertIn('setAgentFieldError("aModel", "aModelErr", tr("请选择或填写一个 Ollama 模型名"))', add)
        self.assertLess(add.index("请选择或填写一个 Ollama 模型名"), add.index("await actRes({act: \"add\""),
                        "空 Ollama 模型必须在提交 actRes 之前拒绝")
        self.assertIn('setAgentFieldError("aModel", "aModelErr", "");', HTML)
        # 全部语言目录都有这条提示
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            self.assertIn("请选择或填写一个 Ollama 模型名", d, lang)
            self.assertTrue(d["请选择或填写一个 Ollama 模型名"], lang)
            if lang == "en":
                self.assertNotRegex(d["请选择或填写一个 Ollama 模型名"], r"[\u4e00-\u9fff]", lang)
        # DOM ID / PURE 保留
        for id_ in ("dAgent", "aModelSel", "aModel", "aModelErr", "aProvider", "aName"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_fill_provider_ollama_fetches_and_selects_first_model(self):
        model_helpers = HTML[HTML.index("function modelOptions(provider)"):HTML.index("function modelLabel")]
        model_helpers += HTML[HTML.index("var MANUAL_MODEL"):HTML.index("function modelChosenValue")]
        model_helpers += HTML[HTML.index("function modelChosenValue"):HTML.index("// #177 新任务弹窗")]
        agent_helpers = HTML[HTML.index("function modelSelectChanged(selId, inpId)"):HTML.index("async function afterQuickClosed")]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function L(s) { return String(s == null ? "" : s); }
const els = {};
function mk(id) { return els[id] = {id, value: "", innerHTML: "", textContent: "", placeholder: "", style: {}, dataset: {}}; }
["aModelSel", "aModel", "keyRow", "mhint", "aKeyErr", "aProvider"].forEach(mk);
function $(id) { return els[id] || null; }
let P = [{id: "ollama", name: "Ollama", default_model: null, models: [], tips: "tips"}];
function curProvider() { return (P || []).find(p => p.id === els.aProvider.value) || {}; }
let calls = [], responder = null;
function fetchJSON(url) { calls.push(url); return Promise.resolve(responder(url)); }
function flush() { return new Promise(r => setTimeout(r, 0)); }
""" + model_helpers + "\n" + agent_helpers + r"""
(async () => {
  const out = {};
  els.aProvider.value = "ollama";
  responder = url => ({ok: true, data: {ok: true, models: ["llama3:latest", "qwen2:7b"]}});
  fillProvider();
  await flush();
  out.first = {calls: calls.slice(), value: els.aModelSel.value, html: els.aModelSel.innerHTML,
    selDisplay: els.aModelSel.style.display, inpDisplay: els.aModel.style.display};
  // 专用接口失败时回退 /api/models 的 ollama 列表
  calls = []; els.aModelSel.value = ""; els.aModelSel.innerHTML = ""; els.aModel.value = "";
  responder = url => url === "/api/ollama-models" ? {ok: false} : {ok: true, data: {ollama: ["mistral:latest"]}};
  fillProvider();
  await flush();
  out.fallback = {calls: calls.slice(), value: els.aModelSel.value, html: els.aModelSel.innerHTML};
  // 空列表：显示手动输入框，不默认塞入任何模型
  calls = []; els.aModelSel.value = ""; els.aModelSel.innerHTML = ""; els.aModel.value = "";
  responder = () => ({ok: true, data: {models: []}});
  fillProvider();
  await flush();
  out.empty = {value: els.aModelSel.value, html: els.aModelSel.innerHTML,
    selDisplay: els.aModelSel.style.display, inpDisplay: els.aModel.style.display};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        first = o["first"]
        self.assertEqual(first["calls"][0], "/api/ollama-models")
        self.assertEqual(first["value"], "llama3:latest")
        self.assertIn("llama3:latest", first["html"])
        self.assertIn("qwen2:7b", first["html"])
        self.assertEqual((first["selDisplay"], first["inpDisplay"]), ("", "none"))
        fb = o["fallback"]
        self.assertEqual(fb["calls"], ["/api/ollama-models", "/api/models"])
        self.assertEqual(fb["value"], "mistral:latest")
        self.assertIn("mistral:latest", fb["html"])
        self.assertEqual(o["empty"]["value"], "")
        self.assertEqual(o["empty"]["html"], "")
        self.assertEqual((o["empty"]["selDisplay"], o["empty"]["inpDisplay"]), ("none", ""))

    def test_add_agent_rejects_empty_ollama_model_before_submit(self):
        add_src = HTML[HTML.index("async function addAgent(mkdir = false)"):HTML.index("function taskContextAgents")]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function clearAgentErrors() {}
function clearAgentFormFields() {}
function setAgentCreating() {}
function pickInProject() {} function pick() {}
function toast(m) { toasts.push(String(m)); }
const toasts = [];
function validName() { return true; }
function agentNeedsLabel() { return false; }
function agentDupList() { return []; }
function syncAgentBase() {}
function currentProjectWorkdir() { return "/tmp/w"; }
function modelSelectValue() { return ""; }
function curProvider() { return {id: "ollama", name: "Ollama", default_model: null, models: [], needs_key: false, has_key: true}; }
function launchFailureReason() { return ""; }
function activeTmuxSession() { return "hub"; }
const errors = [];
function setAgentFieldError(inputId, errId, msg) { errors.push({inputId, errId, msg: String(msg || "")}); }
const els = {aName: {value: "newbie"}, aBase: {value: ""}, aRole: {value: ""}, aCwd: {value: "/tmp/w"},
  aMore: {open: false}, aBoss: {checked: false}, aProvider: {value: "ollama"}};
function $(id) { return els[id] || null; }
const acts = [];
async function actRes(d, opts) { acts.push(Object.assign({}, d)); return {ok: true, msg: ""}; }
let HOME_VIEW = false, META = {}, agentCreating = false, agentCreatedName = "", agentCreatedProject = "", agentDialogEpoch = 0;
const dAgent = {open: true, close() {}};
""" + add_src + r"""
(async () => {
  await addAgent();
  console.log(JSON.stringify({errors, acts, creating: agentCreating}));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["acts"], [], "空 Ollama 模型不能提交创建会话请求")
        self.assertEqual(o["creating"], False)
        self.assertTrue(any(e["errId"] == "aModelErr" and e["msg"] == "请选择或填写一个 Ollama 模型名"
                            for e in o["errors"]), o["errors"])

    def test_budget_guard(self):
        css = re.search(r"<style\b[^>]*>(.*?)</style>", HTML, flags=re.S | re.I).group(1)
        self.assertEqual(css.count("{"), css.count("}"))
        self.assertLessEqual(len(css.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
