"""v2.13.0 Wave 3：抽屉默认折叠的启动配方（预览）按需加载、复制命令、风险徽章与重置。"""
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


class Wave3UiTest(unittest.TestCase):
    def test_recipes_static_markup_on_demand_and_no_polling(self):
        drawer = _between('<aside id="drawer">', "</aside>")
        m = re.search(r"<details id=\"cRecipes\"[^>]*>", drawer)
        self.assertIsNotNone(m, "缺少 #cRecipes details")
        self.assertIsNone(re.search(r"\sopen(?:\s|=|>)", m.group(0)), "#cRecipes 默认折叠")
        for token in ("启动配方（预览）", "仅预览，不自动执行", "加载配方", "cRecipesBody",
                      "cRecipesLoadBtn", "wbRecipesLoad"):
            self.assertIn(token, drawer, token)
        self.assertIn("wbRecipesLoad", m.group(0))
        block = _between("function wbRecipesCopy", "function wbRender()")
        for token in ("function wbRecipesCopy", "function wbRecipesLoad(force)", "function wbRecipesHtml()",
                      "function wbRecipesReset()", '"/api/worktree/recipes?project="', '"&task="',
                      "ptyCopyText", "wr-risk", "wr-cmds", "复制命令", "目标目录", "仅预览，不自动执行",
                      "暂无启动配方", "没有命令", "重试"):
            self.assertIn(token, block, token)
        for timer in ("setInterval", "setTimeout"):
            self.assertNotIn(timer, block, "启动配方不得新增轮询 timer")
        self.assertIn("wbRecipesReset();", _between("function openCard(id, opts = {})", "function reviewRoundOf"))
        self.assertIn("wbRecipesReset();", _between("function closeDrawer()", "function knownPrefixes()"))
        self.assertIn(".wr-risk", CSS)
        self.assertIn(".wr-cmds", CSS)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_recipes_runtime_load_render_copy_empty_error_reset(self):
        block = _between("function wbRecipesCopy", "function wbRender()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
const els = {};
function mk(id) { return els[id] = {id, innerHTML: "", textContent: "", style: {}, open: true}; }
["cRecipesBody", "cRecipes"].forEach(mk);
function $(id) { return els[id] || null; }
let curCard = {id: 7, worktree_path: "/fallback/wt"}, drawerProject = "p1";
function currentProjectName() { return "p1"; }
function taskWorktreePath(t) { return t && t.worktree_path || ""; }
const fetched = [], copied = [];
let reply = null;
function fetchJSON(url) { fetched.push(url); return Promise.resolve(reply); }
function ptyCopyText(t, term) { copied.push([t, term]); }
let wbRecipes = {project: "", taskId: "", loading: false, loaded: false, error: "", data: null, seq: 0};
""" + block + r"""
(async () => {
  const out = {};
  out.prompt = wbRecipesHtml();
  reply = {ok: true, data: {cwd: "/work/task-7", risks: ["顶层风险"], recipes: [
    {name: "开发服务器", type: "dev", description: "启动本地开发", commands: ["npm install", "npm run dev"],
     risks: ["占用端口 3000", "高风险：写入数据库"]},
    {name: "空配方", commands: []}
  ]}};
  await wbRecipesLoad();
  out.fetch1 = fetched.slice();
  out.html = els.cRecipesBody.innerHTML;
  await wbRecipesLoad();
  out.fetchCached = fetched.slice();
  wbRecipesCopy("npm install\nnpm run dev");
  wbRecipesCopy({dataset: {commands: "echo hi"}});
  out.copied = copied.slice();
  reply = {ok: true, data: {cwd: "/work/empty", recipes: []}};
  await wbRecipesLoad(true);
  out.emptyHtml = els.cRecipesBody.innerHTML;
  reply = {ok: false, data: {error: "接口忙"}};
  await wbRecipesLoad(true);
  out.errHtml = els.cRecipesBody.innerHTML;
  reply = {ok: true, data: {recipes: [{name: "回退目录", commands: "ls"}]}};
  await wbRecipesLoad(true);
  out.fallbackHtml = els.cRecipesBody.innerHTML;
  wbRecipesReset();
  out.reset = {open: els.cRecipes.open, html: els.cRecipesBody.innerHTML};
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("仅预览，不自动执行", o["prompt"])
        self.assertIn("加载配方", o["prompt"])
        self.assertEqual(o["fetch1"], ["/api/worktree/recipes?project=p1&task=7"])
        self.assertEqual(o["fetchCached"], ["/api/worktree/recipes?project=p1&task=7"],
                         "同任务同项目按需缓存，不重复请求")
        html = o["html"]
        self.assertIn("仅预览，不自动执行", html)
        self.assertIn("目标目录", html)
        self.assertIn("/work/task-7", html)
        for text in ("开发服务器", "dev", "启动本地开发", "npm install", "npm run dev", "占用端口 3000",
                     "高风险：写入数据库", "顶层风险", "空配方", "没有命令", "复制命令"):
            self.assertIn(text, html, text)
        self.assertIn("wr-risk", html)
        self.assertIn("pill danger wr-risk", html)
        self.assertIn("pill warn wr-risk", html)
        self.assertIn('data-commands="npm install\nnpm run dev"', html)
        self.assertEqual(o["copied"], [["npm install\nnpm run dev", None], ["echo hi", None]])
        self.assertIn("暂无启动配方", o["emptyHtml"])
        self.assertIn("/work/empty", o["emptyHtml"])
        self.assertIn("接口忙", o["errHtml"])
        self.assertIn("重试", o["errHtml"])
        self.assertIn("/fallback/wt", o["fallbackHtml"])
        self.assertIn("ls", o["fallbackHtml"])
        self.assertFalse(o["reset"]["open"])
        self.assertIn("加载配方", o["reset"]["html"])

    def test_lang_keys_and_budget(self):
        keys = ("启动配方（预览）", "仅预览，不自动执行", "加载配方", "目标目录", "复制命令",
                "暂无启动配方", "没有命令")
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "style 超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "test_v240 行数预算")


if __name__ == "__main__":
    unittest.main()
