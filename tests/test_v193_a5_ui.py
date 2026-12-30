"""v1.9.3 A5 前端入口一致性：旧 chat 隐藏与偏好迁移、ptyEffectiveMode 同步、applyViewMode、⌘K 上下文。"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class TestV193A5Ui(unittest.TestCase):
    def test_chat_entries_hidden_and_buttons_have_view_state(self):
        home = HTML.split('<div id="hqViewKeys">', 1)[1].split("</div>", 1)[0]
        keys = HTML.split('<div id="keys">', 1)[1].split("</div>", 1)[0]
        for bar, fn in ((home, "setHqView"), (keys, "setView")):
            self.assertRegex(bar, rf'<button data-view="chat" aria-pressed="false" onclick="{fn}\(\'chat\'\)" style="display:none">对话</button>')
            self.assertIn(f'data-view="raw" aria-pressed="false" onclick="{fn}(\'raw\')">原始屏幕</button>', bar)
            self.assertIn(f'data-view="term" aria-pressed="false" onclick="{fn}(\'term\')">终端</button>', bar)
        self.assertIn('#hqViewKeys button[aria-pressed="true"], #keys button[aria-pressed="true"]', HTML)
        act = HTML.split("function cmdPaletteActionItems()", 1)[1].split("function cmdPaletteFilterItems", 1)[0]
        self.assertNotIn('add("view-chat"', act)
        self.assertNotIn('setV("chat")', act)
        self.assertIn('add("view-raw"', act)
        self.assertIn('add("view-term"', act)
        self.assertIn('if (viewMode === "chat") viewMode = "term";', HTML)
        self.assertIn("storedViewPref = viewMode;", HTML)
        self.assertIn("try { localStorage.viewMode = storedViewPref; } catch (e) {}", HTML)
        mode_fn = HTML.split("function ptyEffectiveMode()", 1)[1].split("function ptyShowHint", 1)[0]
        self.assertIn('if (ptyInfoCache && (ptyInfoCache.state === "unavailable" || ptyInfoCache.state === "old")) return "raw";', mode_fn)
        self.assertIn('return "raw";', mode_fn)
        self.assertNotIn('"chat"', mode_fn)

    def test_sync_uses_effective_mode_and_recalculates_after_fallback(self):
        sync = HTML.split("function syncTermComposerUI()", 1)[1].split("function toggleTermComposer()", 1)[0]
        self.assertIn("const effective = ptyEffectiveMode();", sync)
        self.assertIn('const isTerm = effective === "term";', sync)
        self.assertIn('document.body.classList.toggle("view-term", isTerm);', sync)
        self.assertIn('for (const box of [$("hqViewKeys"), $("keys")])', sync)
        self.assertIn('b.setAttribute("aria-pressed", b.dataset.view === effective ? "true" : "false");', sync)
        for fn, nxt in (("function ptyLegacyFallback(seq, home)", "function ptyFallback(seq, home, reason)"),
                        ("function ptyFallback(seq, home, reason)", "async function ptyInfo(seq)")):
            block = HTML.split(fn, 1)[1].split(nxt, 1)[0]
            self.assertIn("syncTermComposerUI();", block, fn)
        route = HTML.split("function route()", 1)[1].split("async function loadPending", 1)[0]
        self.assertIn("syncTermComposerUI();", route)

    def test_apply_view_mode_shared_and_mac_option_selection(self):
        apply = HTML.split("function applyViewMode(m, home)", 1)[1].split("function setView(m)", 1)[0]
        self.assertIn('const mode = m === "raw" ? "raw" : "term";', apply)
        self.assertIn("viewMode = mode; storedViewPref = mode;", apply)
        self.assertIn("if (home) {", apply)
        self.assertIn("drawHqScreen();", apply)
        self.assertIn("renderStatus(selectedStatusAgent(S.agents, sel));", apply)
        self.assertIn("drawScreen();", apply)
        sv = HTML.split("function setView(m)", 1)[1].split("let keysOpen", 1)[0]
        self.assertIn("return applyViewMode(m, false);", sv)
        hqv = HTML.split("function setHqView(m)", 1)[1].split("function frameResizeObserver", 1)[0]
        self.assertIn("return applyViewMode(m, true);", hqv)
        self.assertIn("macOptionClickForcesSelection: true", HTML)

    def test_palette_context_and_hq_state_helpers(self):
        act = HTML.split("function cmdPaletteActionItems()", 1)[1].split("function cmdPaletteFilterItems", 1)[0]
        self.assertIn('if (!HOME_VIEW && sel) add("model"', act)
        self.assertIn("const setV = m => () => applyViewMode(m, HOME_VIEW);", act)
        self.assertIn("const pausedHome = HOME_VIEW && chiefPaused();", act)
        self.assertIn('if (ptyEffectiveMode() === "term" && !pausedHome) add("queue"', act)
        self.assertNotIn("S.agents", act)
        rq = HTML.split("function refreshQuotaStrip()", 1)[1].split("function refreshQuotaVendor", 1)[0]
        self.assertIn("if (HOME_VIEW) { refreshHome(); return; }", rq)
        tc = HTML.split("function taskContextAgents()", 1)[1].split("let tModelTouched", 1)[0]
        self.assertIn("HOME_VIEW ? ((HQ_STATE && HQ_STATE.agents) || [])", tc)
        add = HTML.split("async function addTask()", 1)[1].split("function openCard", 1)[0]
        self.assertIn("taskContextAgents().find(x => x.name === to)", add)
        self.assertIn("const outAgents = taskContextAgents();", HTML)

    def test_node_behavior_view_migration_sync_palette_and_context(self):
        js = r"""
const html = require("fs").readFileSync(process.argv[1], "utf8");
const out = {};
const initSrc = html.slice(html.indexOf("let storedViewPref"), html.indexOf("let lastRecTs"));
function initPref(p) {
  const localStorage = {viewMode: p};
  return eval(initSrc + "\n;({viewMode, storedViewPref, persisted: localStorage.viewMode})");
}
out.initChat = initPref("chat");
out.initRaw = initPref("raw");
out.initBad = initPref("weird");
out.initTerm = initPref("term");

out.sync = (() => {
  const syncSrc = html.slice(html.indexOf("function syncTermComposerUI()"), html.indexOf("function toggleTermComposer()"));
  let effective = "term", termComposerOpen = true;
  const bodyClasses = {};
  const document = {body: {classList: {toggle(c, on) { bodyClasses[c] = on; }}}};
  const mkBtn = v => ({dataset: {view: v}, attrs: {}, setAttribute(k, val) { this.attrs[k] = val; }});
  const hqBtns = [mkBtn("chat"), mkBtn("raw"), mkBtn("term")];
  const keyBtns = [mkBtn("chat"), mkBtn("raw"), mkBtn("term")];
  function $(id) {
    if (id === "hqViewKeys") return {querySelectorAll: () => hqBtns};
    if (id === "keys") return {querySelectorAll: () => keyBtns};
    return null;
  }
  function ptyEffectiveMode() { return effective; }
  function syncTermAskBar() {}
  eval(syncSrc);
  syncTermComposerUI();
  const term = {cls: bodyClasses["view-term"], hq: hqBtns.map(b => b.attrs["aria-pressed"]),
    keys: keyBtns.map(b => b.attrs["aria-pressed"])};
  effective = "raw"; syncTermComposerUI();
  return {term, raw: {cls: bodyClasses["view-term"], hq: hqBtns.map(b => b.attrs["aria-pressed"]),
    keys: keyBtns.map(b => b.attrs["aria-pressed"])}};
})();

out.apply = (() => {
  const applySrc = html.slice(html.indexOf("function applyViewMode(m, home)"), html.indexOf("function setView(m)"));
  let viewMode = "", storedViewPref = "", localStorage = {}, closeQuota = 0, rendered = 0;
  let ptyFailKey = "old", ptyInfoCache = {state: "unavailable"}, hqSeq = 0, screenSeq = 0;
  let lastHqScreen = "x", lastScreen = "x", S = {agents: [{name: "a"}]}, sel = "a";
  const draws = [];
  function ptyStop() {}
  function ptyHideHint() {}
  function closeQuotaPop() { closeQuota++; }
  function syncTermComposerUI() {}
  function drawHqScreen() { draws.push("hq"); }
  function drawScreen() { draws.push("project"); }
  function renderStatus() { rendered++; }
  function selectedStatusAgent() { return null; }
  eval(applySrc);
  applyViewMode("chat", false);
  const chat = {viewMode, storedViewPref, persisted: localStorage.viewMode, draws: draws.slice(),
    closeQuota, rendered, failKey: ptyFailKey, screenSeq};
  draws.length = 0; closeQuota = 0; rendered = 0;
  applyViewMode("raw", true);
  return {chat, homeRaw: {viewMode, storedViewPref, persisted: localStorage.viewMode, draws: draws.slice(),
    closeQuota, failKey: ptyFailKey, hqSeq}};
})();

out.pal = (() => {
  const palSrc = html.slice(html.indexOf("function cmdPaletteActionItems()"), html.indexOf("function cmdPaletteFilterItems"));
  let HOME_VIEW = true, sel = "stale", paused = false, eff = "term";
  const calls = [];
  function tr(s) { return s; }
  function chiefPaused() { return paused; }
  function openTask() { calls.push("task"); }
  function openAgent() { calls.push("agent"); }
  function openModel(n) { calls.push("model:" + n); }
  function toggleTermComposer() { calls.push("queue"); }
  function refreshQuotaStrip() { calls.push("quota"); }
  function openTerminal() { calls.push("iterm"); }
  function applyViewMode(m, home) { calls.push("view:" + m + ":" + home); }
  function ptyEffectiveMode() { return eff; }
  eval(palSrc);
  const ids = () => cmdPaletteActionItems().map(x => x.id);
  const run = id => cmdPaletteActionItems().find(x => x.id === id).run();
  const homeIds = ids();
  run("view-term"); run("refresh-quota"); run("new-task");
  const homeCalls = calls.slice(); calls.length = 0;
  paused = true; const pausedIds = ids(); paused = false;
  eff = "raw"; const rawIds = ids(); eff = "term";
  HOME_VIEW = false; sel = "proj1";
  const projectIds = ids();
  run("model");
  return {homeIds, homeCalls, pausedIds, rawIds, projectIds, projectCalls: calls.slice()};
})();

out.task = (() => {
  const taskSrc = html.slice(html.indexOf("function taskContextAgents()"), html.indexOf("let tModelTouched"));
  let HOME_VIEW = true;
  const HQ_STATE = {agents: [{name: "hqboss", model: "m1"}]};
  const S = {agents: [{name: "stale", model: "m2"}]};
  function tr(s) { return s; }
  function esc(s) { return String(s); }
  function disp(a) { return a.name; }
  eval(taskSrc);
  const homeAgents = taskContextAgents().map(a => a.name);
  const homeOpts = agentOptions("");
  HOME_VIEW = false;
  return {homeAgents, homeOpts, projectAgents: taskContextAgents().map(a => a.name)};
})();

out.quota = (() => {
  const rqSrc = html.slice(html.indexOf("function refreshQuotaStrip()"), html.indexOf("function refreshQuotaVendor"));
  let homeRefreshes = 0, projectRefreshes = 0, HOME_VIEW = true;
  function refreshHome() { homeRefreshes++; }
  function refresh() { projectRefreshes++; }
  function selectedStatusAgent() { return null; }
  function showAgyRefresh() { return false; }
  eval(rqSrc);
  refreshQuotaStrip();
  const home = [homeRefreshes, projectRefreshes];
  HOME_VIEW = false; refresh();
  return {home, project: [homeRefreshes, projectRefreshes]};
})();

console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["initChat"], {"viewMode": "term", "storedViewPref": "term", "persisted": "term"})
        self.assertEqual(o["initRaw"], {"viewMode": "raw", "storedViewPref": "raw", "persisted": "raw"})
        self.assertEqual(o["initBad"], {"viewMode": "term", "storedViewPref": "term", "persisted": "term"})
        self.assertEqual(o["initTerm"], {"viewMode": "term", "storedViewPref": "term", "persisted": "term"})
        self.assertEqual(o["sync"]["term"], {"cls": True, "hq": ["false", "false", "true"], "keys": ["false", "false", "true"]})
        self.assertEqual(o["sync"]["raw"], {"cls": False, "hq": ["false", "true", "false"], "keys": ["false", "true", "false"]})
        self.assertEqual(o["apply"]["chat"]["viewMode"], "term")
        self.assertEqual(o["apply"]["chat"]["storedViewPref"], "term")
        self.assertEqual(o["apply"]["chat"]["persisted"], "term")
        self.assertEqual(o["apply"]["chat"]["draws"], ["project"])
        self.assertEqual(o["apply"]["chat"]["failKey"], "")
        self.assertEqual(o["apply"]["chat"]["screenSeq"], 1)
        self.assertEqual(o["apply"]["homeRaw"]["viewMode"], "raw")
        self.assertEqual(o["apply"]["homeRaw"]["draws"], ["hq"])
        self.assertEqual(o["apply"]["homeRaw"]["hqSeq"], 0)
        pal = o["pal"]
        self.assertNotIn("view-chat", pal["homeIds"])
        self.assertNotIn("model", pal["homeIds"])
        self.assertIn("view-raw", pal["homeIds"])
        self.assertIn("view-term", pal["homeIds"])
        self.assertIn("queue", pal["homeIds"])
        self.assertEqual(pal["homeCalls"], ["view:term:true", "quota", "task"])
        self.assertNotIn("view-raw", pal["pausedIds"])
        self.assertNotIn("queue", pal["pausedIds"])
        self.assertNotIn("queue", pal["rawIds"])
        self.assertNotIn("view-chat", pal["projectIds"])
        self.assertIn("model", pal["projectIds"])
        self.assertIn("queue", pal["projectIds"])
        self.assertEqual(pal["projectCalls"], ["model:proj1"])
        self.assertEqual(o["task"]["homeAgents"], ["hqboss"])
        self.assertIn("hqboss", o["task"]["homeOpts"])
        self.assertNotIn("stale", o["task"]["homeOpts"])
        self.assertEqual(o["task"]["projectAgents"], ["stale"])
        self.assertEqual(o["quota"]["home"], [1, 0])
        self.assertEqual(o["quota"]["project"], [1, 1])


if __name__ == "__main__":
    unittest.main()
