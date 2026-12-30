"""v2.1 B2 可视化验收：文件树/逐行差异、快照绑定行内批注、失效历史与带批注返工。"""
import contextlib
import io
import json
import os
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class VisualReviewTest(unittest.TestCase):
    def setUp(self):
        self.root, env = util.isolated_root()
        self.saved_env = dict(os.environ)
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        self.addCleanup(self._restore)
        self.addCleanup(util.safe_rmtree, self.root)
        self.h = util.load_hub(env)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.ensure_hq()
            self.h.cmd_project(["new", "p1", "--title", "项目一"])
        self.ui = util.load_module(ROOT / "ui.py", env)
        self.ui.TOKEN = "test-token"
        with self.ui.use_project("p1"):
            self.ui.HOME.mkdir(parents=True, exist_ok=True)
            (self.ui.HOME / "agents.json").write_text(json.dumps({"boss": "boss", "agents": {
                "boss": {"kind": "claude", "provider": "claude", "cwd": str(self.root)},
                "worker": {"kind": "claude", "provider": "claude", "cwd": str(self.root)},
            }}), encoding="utf-8")
            self.tasks = [
                {"id": 1, "title": "任务一", "owner": "worker", "status": "完成",
                 "delivery_round": 1, "snapshot_gen": 1,
                 "delivery_snapshot": {"mode": "git", "gen": 1, "ts": "2026-12-30 10:00:00"},
                 "reviews": [], "notes": []},
                {"id": 2, "title": "任务二", "owner": "worker", "status": "完成",
                 "delivery_round": 1, "snapshot_gen": 1,
                 "delivery_snapshot": {"mode": "git", "gen": 1, "ts": "2026-12-30 10:00:00"},
                 "reviews": [], "notes": []},
            ]
            self.write_tasks(self.tasks)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self.saved_env)

    def home(self):
        return self.root / "projects" / "p1"

    def write_tasks(self, tasks):
        p = self.home() / "tasks.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"next": 99, "items": tasks}, ensure_ascii=False), encoding="utf-8")

    def comments_path(self, tid=1):
        return self.home() / "state" / "review_comments" / f"{tid}.json"

    def add(self, tid=1, file="src/app.py", line=12, gen=1, text="这里要改", side="new"):
        return self.ui.review_comment_add(tid, file, line, gen, text, side)

    def test_comment_add_get_delete_and_validation(self):
        with self.ui.use_project("p1"):
            out = self.add()
            self.assertTrue(out["ok"], out)
            cid = out["comment"]["id"]
            self.assertEqual(out["comment"]["task_id"], 1)
            self.assertEqual(out["comment"]["file"], "src/app.py")
            self.assertEqual(out["comment"]["line"], 12)
            self.assertEqual(out["comment"]["gen"], 1)
            self.assertEqual(out["comment"]["text"], "这里要改")
            stored = self.comments_path(1)
            self.assertTrue(stored.is_file())
            data = json.loads(stored.read_text(encoding="utf-8"))
            self.assertEqual(data["task_id"], 1)
            self.assertEqual(len(data["comments"]), 1)
            self.assertEqual(data["comments"][0]["id"], cid)
            self.assertEqual(oct(stored.stat().st_mode & 0o777), "0o600")

            payload = self.ui.review_comments_payload(1)
            self.assertTrue(payload["ok"], payload)
            self.assertEqual(payload["current_gen"], 1)
            self.assertEqual(payload["active_count"], 1)
            self.assertEqual(payload["stale_count"], 0)
            self.assertEqual(payload["comments"][0]["id"], cid)
            self.assertFalse(payload["comments"][0]["stale"])

            # 正整数任务 ID / 文件 / 行号 / 正文校验
            for bad_id in (0, -1, "0", "-3", "1/2", "../1", "abc", True, None, ""):
                r = self.ui.review_comments_payload(bad_id)
                self.assertFalse(r["ok"], (bad_id, r))
                r = self.ui.review_comment_add(bad_id, "a.py", 1, 1, "x")
                self.assertFalse(r["ok"], (bad_id, r))
            for bad_file in ("", "../x", "/etc/passwd", "a/../b", "a\\..\\b", "a\x00b"):
                r = self.ui.review_comment_add(1, bad_file, 1, 1, "x")
                self.assertFalse(r["ok"], (bad_file, r))
            for bad_line in (0, -1, "0", "x", None, True):
                r = self.ui.review_comment_add(1, "a.py", bad_line, 1, "x")
                self.assertFalse(r["ok"], (bad_line, r))
            for bad_text in ("", "   ", None, "x" * 4001):
                r = self.ui.review_comment_add(1, "a.py", 1, 1, bad_text)
                self.assertFalse(r["ok"], r)
            self.assertFalse(self.ui.review_comment_add(999, "a.py", 1, 1, "x")["ok"])
            self.assertFalse(self.ui.review_comment_add(1, "a.py", 1, "bad", "x")["ok"])

            # 删除只影响目标批注
            r2 = self.add(file="src/b.py", line=3, text="第二条")
            self.assertTrue(r2["ok"], r2)
            bad_del = self.ui.review_comment_delete(1, "nope")
            self.assertFalse(bad_del["ok"])
            d = self.ui.review_comment_delete(1, cid)
            self.assertTrue(d["ok"], d)
            rows = self.ui.review_comments_payload(1)["comments"]
            self.assertEqual([x["text"] for x in rows], ["第二条"])
            self.assertEqual(len(self.ui.review_comments_payload(2)["comments"]), 0)

    def test_symlink_protection_on_file_base_and_lock(self):
        with self.ui.use_project("p1"):
            state = self.home() / "state"
            state.mkdir(parents=True, exist_ok=True)
            outside = self.root / "outside-review"
            outside.mkdir(parents=True, exist_ok=True)
            base = state / "review_comments"
            if base.exists() or base.is_symlink():
                base.unlink()
            os.symlink(outside, base)
            r = self.ui.review_comment_add(2, "a.py", 1, 1, "x")
            self.assertFalse(r["ok"], r)
            self.assertIn("符号链接", r["error"])
            self.assertFalse((outside / "2.json").exists())
            self.assertFalse(self.ui.review_comments_payload(2)["ok"])
            base.unlink()

            # 真实目录，但目标文件是符号链接：不得读写外部文件
            base.mkdir()
            target = outside / "target.json"
            target.write_text('{"comments": []}', encoding="utf-8")
            os.symlink(target, base / "2.json")
            r = self.ui.review_comment_add(2, "a.py", 1, 1, "x")
            self.assertFalse(r["ok"], r)
            self.assertFalse(self.ui.review_comments_payload(2)["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), '{"comments": []}')
            (base / "2.json").unlink()

            # 锁文件符号链接同样拒绝
            lock_target = outside / "lock"
            lock_target.write_text("", encoding="utf-8")
            if (base / ".lock").exists() or (base / ".lock").is_symlink():
                (base / ".lock").unlink()
            os.symlink(lock_target, base / ".lock")
            r = self.ui.review_comment_add(2, "a.py", 1, 1, "x")
            self.assertFalse(r["ok"], r)
            self.assertEqual(lock_target.read_text(encoding="utf-8"), "")
            # 读写全部走 dir_fd + O_NOFOLLOW，且不再做多余 chmod
            src = ROOT.joinpath("ui.py").read_text(encoding="utf-8")
            blk = src[src.index("_REVIEW_O_DIR"):src.index("def _review_current_gen")]
            self.assertIn("dir_fd=base_fd", blk)
            self.assertIn("O_NOFOLLOW", blk)
            self.assertIn("os.replace(tmp, fname, src_dir_fd=base_fd, dst_dir_fd=base_fd)", blk)
            self.assertNotIn("os.chmod", blk)
            self.assertNotIn("read_text(", blk)
            self.assertNotIn("write_text(", blk)

    def test_new_delivery_marks_old_comments_stale_and_keeps_history(self):
        with self.ui.use_project("p1"):
            old = self.add(gen=1, text="第一轮问题")
            self.assertTrue(old["ok"], old)
            old_id = old["comment"]["id"]
            # 新版交付：第 2 轮
            tasks = json.loads((self.home() / "tasks.json").read_text(encoding="utf-8"))["items"]
            t = next(x for x in tasks if x["id"] == 1)
            t["delivery_round"] = 2
            t["snapshot_gen"] = 2
            t["delivery_snapshot"] = {"mode": "git", "gen": 2, "ts": "2026-12-30 11:00:00"}
            self.write_tasks(tasks)
            p = self.ui.review_comments_payload(1)
            self.assertTrue(p["ok"], p)
            self.assertEqual(p["current_gen"], 2)
            self.assertEqual(p["active_count"], 0)
            self.assertEqual(p["stale_count"], 1)
            c = next(x for x in p["comments"] if x["id"] == old_id)
            self.assertTrue(c["stale"])
            self.assertTrue(c["outdated"])
            # 标记已落盘，旧记录与正文完整保留
            disk = json.loads(self.comments_path(1).read_text(encoding="utf-8"))
            self.assertEqual(len(disk["comments"]), 1)
            self.assertTrue(disk["comments"][0]["stale"])
            self.assertEqual(disk["comments"][0]["text"], "第一轮问题")
            # 新轮批注不传 gen 默认绑定当前轮；旧批注仍在历史里
            new = self.add(gen=None, file="src/app.py", line=20, text="第二轮问题")
            self.assertTrue(new["ok"], new)
            self.assertEqual(new["comment"]["gen"], 2)
            self.assertFalse(new["comment"]["stale"])
            p2 = self.ui.review_comments_payload(1)
            self.assertEqual(p2["active_count"], 1)
            self.assertEqual(p2["stale_count"], 1)
            self.assertEqual({x["id"] for x in p2["comments"]}, {old_id, new["comment"]["id"]})

    def test_http_api_get_post_delete_and_act(self):
        with self.ui.use_project("p1"):
            self.ui.PROJECT = "p1"
            self.ui.MULTI = True
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        headers = {"Origin": "http://127.0.0.1", "Content-Type": "application/json",
                   "X-UI-Token": "test-token"}

        def req(method, path, body=None):
            data = None if body is None else json.dumps(body).encode()
            r = urllib.request.Request(base + path, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                try:
                    b = json.loads(e.read().decode())
                except ValueError:
                    b = {}
                finally:
                    e.close()
                return e.code, b

        try:
            code, j = req("POST", "/api/review_comments?project=p1", {
                "task_id": 1, "file": "src/a.py", "line": 5, "gen": 1, "text": "API 批注", "side": "new"})
            self.assertEqual(code, 200, j)
            self.assertTrue(j["ok"], j)
            cid = j["comment"]["id"]
            code, j = req("GET", "/api/review_comments?project=p1&id=1")
            self.assertEqual(code, 200, j)
            self.assertTrue(j["ok"], j)
            self.assertEqual(len(j["comments"]), 1)
            self.assertEqual(j["comments"][0]["text"], "API 批注")
            code, j = req("POST", "/api/review_comments?project=p1", {
                "op": "delete", "task_id": 1, "comment_id": cid})
            self.assertEqual(code, 200, j)
            self.assertTrue(j["ok"], j)
            code, j = req("GET", "/api/review_comments?project=p1&id=999")
            self.assertEqual(code, 404, j)
            self.assertFalse(j["ok"])
            code, j = req("POST", "/api/review_comments?project=p1", {
                "task_id": 1, "file": "../bad", "line": 1, "gen": 1, "text": "x"})
            self.assertEqual(code, 400, j)
            self.assertFalse(j["ok"])
            code, j = req("POST", "/api/review_comments?project=p1", {"op": "unknown"})
            self.assertEqual(code, 400, j)

            # /api/act 同样可用；错误时 ok=false
            project = "p1"
            ctx = self.ui.use_project(project)
            with ctx:
                msg = self.ui.action({"act": "review_comment_add", "project": project, "task_id": 1,
                                      "file": "src/act.py", "line": 7, "gen": 1, "text": "动作批注"})
                self.assertEqual(msg, "批注已保存")
                bad = self.ui.action({"act": "review_comment_add", "project": project, "task_id": 1,
                                      "file": "../bad", "line": 7, "gen": 1, "text": "x"})
                self.assertTrue(str(bad).startswith("出错："), bad)
        finally:
            srv.shutdown(); srv.server_close(); th.join(timeout=2)

    def test_frontend_visual_review_contracts(self):
        # 严格快照：首屏必带 snapshot_only=1&gen=，缺快照展示 error 不回退 current
        self.assertIn('if (snapOnly) url += "&snapshot_only=1&gen=" + encodeURIComponent(gen);', HTML)
        self.assertIn('if (m.snapshotOnly) url += "&snapshot_only=1";', HTML)
        self.assertIn("if (d.error)", HTML)
        self.assertIn("function rvParseDiff", HTML)
        self.assertIn("function rvTreeHtml", HTML)
        self.assertIn("function rvFileBlockHtml", HTML)
        self.assertIn("function reworkWithComments", HTML)
        self.assertIn('act: "review_comment_add"', HTML)
        self.assertIn('act: "review_comment_delete"', HTML)
        self.assertIn('act: "task_review"', HTML)
        self.assertIn("reworkWithComments()", HTML)
        self.assertIn("rvClickLine(this.dataset.file,this.dataset.line,this.dataset.side)", HTML)
        self.assertIn("old", HTML)

        js = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const start = html.indexOf("function rvCanComment()");
const end = html.indexOf("async function openFile(p)");
const block = html.slice(start, end);
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function L(s) { return s; }
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return escRaw(L(String(s == null ? "" : s))); }
let rvDiff = null, rvComments = [], rvCommentsCurrentGen = null, rvSelectedFile = "", rvPendingLine = null,
    rvDraft = "", rvFormErr = "", rvCommentsSeq = 0, rvCommentBusy = false;
let curCard = {id: 1}, drawerProject = "p1", drawerEpoch = 1, drawerGen = 2;
const els = {};
function $(id) { return els[id] || (els[id] = {innerHTML: "", textContent: "", style: {}, disabled: false, value: "", focus(){}, dataset: {}}); }
function toast() {}
function drawerProjectValid() { return true; }
function diffTruncLabel(d) { return "trunc"; }
let capturedReview = null;
async function cardReview(verdict, reason) { capturedReview = {verdict, reason}; return true; }
eval(block);

const raw = [
"diff --git a/src/app.py b/src/app.py",
"--- a/src/app.py",
"+++ b/src/app.py",
"@@ -10,2 +10,3 @@",
" keep",
"-old line",
"+new line",
"+added line",
"diff --git a/docs/new.md b/docs/new.md",
"new file mode 100644",
"--- /dev/null",
"+++ b/docs/new.md",
"@@ -0,0 +1,1 @@",
"+hello README",
].join("\n");
const meta = new Map([
  ["src/app.py", {path: "src/app.py", added: 2, deleted: 1}],
  ["docs/new.md", {path: "docs/new.md", untracked: true}],
]);
const files = rvParseDiff(raw, meta, ["docs/new.md"]);
const parsed = files.map(f => ({path: f.path, added: f.added, deleted: f.deleted,
  lines: f.lines.filter(x => x.type !== "hunk" && x.type !== "meta").map(x => ({t: x.type, o: x.old, n: x.new, c: x.content}))}));
rvDiff = {snapshotOnly: true, gen: 2, error: "", snapshot: true, cwd: "/repo", rawDiff: raw,
  files: [...meta.values()], untracked: ["docs/new.md"], hasMore: false, truncated: false};
rvComments = [
  {id: "c1", file: "src/app.py", line: 12, side: "new", gen: 2, text: "当前批注", author: "我", created_at: "t1"},
  {id: "c2", file: "src/app.py", line: 1, side: "new", gen: 1, text: "旧批注", stale: true, outdated: true}
];
rvCommentsCurrentGen = 2;
const tree = rvTreeHtml(files, "src/app.py");
const blockHtml = rvFileBlockHtml(files[0], rvComments, true);
const staleHtml = rvStaleCommentsHtml();
const active = rvActiveComments().map(c => c.id);
rvUpdateReworkButton();
const btnShown = els.reworkWithCommentsBtn.style.display === "" && els.reworkWithCommentsBtn.disabled === false;
async function runRework() { await reworkWithComments(); return capturedReview; }
runRework().then(rev => {
  // 渲染整块，确认文件树/逐行高亮/行号/批注/失效历史都出现在 DOM 字符串中
  rvSelectedFile = "";
  renderDiffReview();
  const outHtml = els.diffBox.innerHTML;
  console.log(JSON.stringify({parsed, tree, blockHtml, staleHtml, active, btnShown, rev, outHtml}));
}).catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        by = {f["path"]: f for f in o["parsed"]}
        self.assertEqual(set(by), {"src/app.py", "docs/new.md"})
        self.assertEqual((by["src/app.py"]["added"], by["src/app.py"]["deleted"]), (2, 1))
        # 旧行号 11 -> 新行号 11; 第 12 行删除、第 12/13 行新增
        self.assertIn({"t": "ctx", "o": 10, "n": 10, "c": "keep"}, by["src/app.py"]["lines"])
        self.assertIn({"t": "del", "o": 11, "n": None, "c": "old line"}, by["src/app.py"]["lines"])
        self.assertIn({"t": "add", "o": None, "n": 11, "c": "new line"}, by["src/app.py"]["lines"])
        self.assertIn({"t": "add", "o": None, "n": 12, "c": "added line"}, by["src/app.py"]["lines"])
        self.assertEqual((by["docs/new.md"]["added"], by["docs/new.md"]["deleted"]), (1, 0))
        self.assertIn("rv-tree", o["outHtml"])
        self.assertIn("src/app.py", o["outHtml"])
        self.assertIn("docs/new.md", o["outHtml"])
        self.assertIn("rv-line add", o["outHtml"])
        self.assertIn("rv-line del", o["outHtml"])
        self.assertIn('class="rv-ln old"', o["outHtml"])
        self.assertIn('class="rv-ln new"', o["outHtml"])
        self.assertIn('data-line="12"', o["outHtml"])
        self.assertIn("当前批注", o["outHtml"])
        self.assertIn("当前批注", o["blockHtml"])
        self.assertIn("old", o["blockHtml"])
        self.assertIn("rv-comment stale outdated", o["staleHtml"])
        self.assertIn("旧批注", o["staleHtml"])
        self.assertNotIn("旧批注", o["outHtml"].replace(o["staleHtml"], ""))
        self.assertEqual(o["active"], ["c1"])
        self.assertTrue(o["btnShown"])
        self.assertEqual(o["rev"]["verdict"], "rework")
        self.assertIn("src/app.py:12", o["rev"]["reason"])
        self.assertIn("当前批注", o["rev"]["reason"])
        self.assertNotIn("旧批注", o["rev"]["reason"])

    def test_future_generation_rejected_and_stale_never_revives(self):
        with self.ui.use_project("p1"):
            old = self.add(gen=1, text="第一轮")
            self.assertTrue(old["ok"], old)
            old_id = old["comment"]["id"]
            # 当前交付第 1 轮：拒绝未来代次（gen > 当前交付 gen）
            fut = self.ui.review_comment_add(1, "src/app.py", 10, 2, "未来轮次")
            self.assertFalse(fut["ok"], fut)
            self.assertIn("超过当前交付", fut["error"])
            self.assertIn("刷新", fut["error"])
            rows = self.ui.review_comments_payload(1)["comments"]
            self.assertEqual([x["id"] for x in rows], [old_id])
            # 第 2 轮交付后旧批注标 stale；随后即使轮次回退到 1，旧 stale 也绝不复活
            tasks = json.loads((self.home() / "tasks.json").read_text(encoding="utf-8"))["items"]
            t = next(x for x in tasks if x["id"] == 1)
            t["delivery_round"] = 2
            t["snapshot_gen"] = 2
            t["delivery_snapshot"] = {"mode": "git", "gen": 2, "ts": "2026-12-30 11:00:00"}
            self.write_tasks(tasks)
            p2 = self.ui.review_comments_payload(1)
            self.assertTrue(next(x for x in p2["comments"] if x["id"] == old_id)["stale"])
            # 回退交付轮次（或手工 stale）后 payload 不复活
            t["delivery_round"] = 1
            t["snapshot_gen"] = 1
            t["delivery_snapshot"] = {"mode": "git", "gen": 1, "ts": "2026-12-30 10:00:00"}
            self.write_tasks(tasks)
            pback = self.ui.review_comments_payload(1)
            old_row = next(x for x in pback["comments"] if x["id"] == old_id)
            self.assertTrue(old_row["stale"])
            self.assertTrue(old_row["outdated"])
            self.assertEqual(pback["active_count"], 0)
            # 新增同轮批注时，已 stale 的旧批注仍保持 stale，不因 gen 相同而复活
            new = self.add(gen=1, text="新批注")
            self.assertTrue(new["ok"], new)
            self.assertFalse(new["comment"]["stale"])
            rows = self.ui.review_comments_payload(1)["comments"]
            kept_old = next(x for x in rows if x["id"] == old_id)
            self.assertTrue(kept_old["stale"])
            self.assertTrue(kept_old["outdated"])
            self.assertEqual(self.ui.review_comments_payload(1)["active_count"], 1)
            # 当前交付还是 1，gen=2 仍被拒绝
            self.assertFalse(self.ui.review_comment_add(1, "a.py", 1, 2, "x")["ok"])

    def test_rework_comment_ids_must_match_current_active_set(self):
        with self.ui.use_project("p1"):
            c1 = self.add(file="src/a.py", line=1, gen=1, text="问题一")["comment"]["id"]
            c2 = self.add(file="src/a.py", line=2, gen=1, text="问题二")["comment"]["id"]
            calls = []

            def fake_sh(*args, **kw):
                calls.append(args)
                return "已提交返工"
            self.ui.sh = fake_sh
            with self.ui.use_project("p1"):
                ok_msg = self.ui.action({"act": "task_review", "project": "p1", "id": 1,
                                         "verdict": "rework", "reason": "按批注改",
                                         "round": 1, "comment_ids": [c1, c2]})
                self.assertEqual(ok_msg, "已提交返工")
                self.assertEqual(len(calls), 1)
                self.assertIn("--reason", calls[0])
                self.assertIn("按批注改", calls[0])
                # 删除一条后旧 comment_ids 必须报错提示刷新，且不得再调用 hub
                self.assertTrue(self.ui.review_comment_delete(1, c2)["ok"])
                stale_msg = self.ui.action({"act": "task_review", "project": "p1", "id": 1,
                                            "verdict": "rework", "reason": "按批注改",
                                            "round": 1, "comment_ids": [c1, c2]})
                self.assertTrue(str(stale_msg).startswith("出错："), stale_msg)
                self.assertIn("刷新", str(stale_msg))
                self.assertEqual(len(calls), 1)
                # 新增一条后，集合变动：旧集合、子集、空集合都拒绝
                c3 = self.add(file="src/a.py", line=3, gen=1, text="问题三")["comment"]["id"]
                for ids in ([c1], [c1, c2], []):
                    m = self.ui.action({"act": "task_review", "project": "p1", "id": 1,
                                        "verdict": "rework", "reason": "改", "round": 1,
                                        "comment_ids": ids})
                    self.assertTrue(str(m).startswith("出错："), (ids, m))
                    self.assertIn("刷新", str(m))
                self.assertEqual(len(calls), 1)
                # 当前完整有效集合可以通过
                ok2 = self.ui.action({"act": "task_review", "project": "p1", "id": 1,
                                      "verdict": "rework", "reason": "改", "round": 1,
                                      "comment_ids": [c3, c1]})
                self.assertEqual(ok2, "已提交返工")
                self.assertEqual(len(calls), 2)
                # 新版交付后旧批注失效，即使 round 传新轮次也拒绝
                tasks = json.loads((self.home() / "tasks.json").read_text(encoding="utf-8"))["items"]
                t = next(x for x in tasks if x["id"] == 1)
                t["delivery_round"] = 2
                t["snapshot_gen"] = 2
                t["delivery_snapshot"] = {"mode": "git", "gen": 2, "ts": "2026-12-30 11:00:00"}
                self.write_tasks(tasks)
                m = self.ui.action({"act": "task_review", "project": "p1", "id": 1,
                                    "verdict": "rework", "reason": "改", "round": 2,
                                    "comment_ids": [c1, c3]})
                self.assertTrue(str(m).startswith("出错："), m)
                self.assertIn("刷新", str(m))
                self.assertEqual(len(calls), 2)
                # 另一个项目的批注 ID 不能拿来核验当前项目
                with self.ui.use_project("hq"):
                    self.ui.HOME.mkdir(parents=True, exist_ok=True)
                    (self.ui.HOME / "tasks.json").write_text(json.dumps(
                        {"next": 2, "items": [{"id": 1, "title": "hq", "owner": "boss",
                                              "status": "完成", "delivery_round": 1,
                                              "snapshot_gen": 1, "delivery_snapshot":
                                              {"mode": "git", "gen": 1}}]}, ensure_ascii=False),
                        encoding="utf-8")
                    other = self.ui.review_comment_add(1, "x.py", 1, 1, "别的项目")
                    self.assertTrue(other["ok"], other)
                    other_id = other["comment"]["id"]
                with self.ui.use_project("p1"):
                    m = self.ui.action({"act": "task_review", "project": "p1", "id": 1,
                                        "verdict": "rework", "reason": "改", "round": 2,
                                        "comment_ids": [other_id]})
                    self.assertTrue(str(m).startswith("出错："), m)
                    self.assertEqual(len(calls), 2)

    def test_frontend_save_delete_late_response_does_not_clobber_new_drawer(self):
        js = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const block = html.slice(html.indexOf("function rvCanComment()"), html.indexOf("async function openFile(p)"));
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function L(s) { return s; }
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return escRaw(L(String(s == null ? "" : s))); }
let rvDiff = null, rvComments = [], rvCommentsCurrentGen = null, rvSelectedFile = "", rvPendingLine = null,
    rvDraft = "", rvFormErr = "", rvCommentsSeq = 0, rvCommentBusy = false;
let curCard = null, drawerProject = "", drawerEpoch = 0, drawerGen = null, drawerInstance = 0;
let currentProject = "p1", epochNow = 1;
function drawerProjectValid(p, e) { return currentProject === String(p) && epochNow === e; }
const els = {};
function $(id) { return els[id] || (els[id] = {innerHTML: "", textContent: "", style: {}, disabled: false, value: "", focus(){}, dataset: {}}); }
const toasts = [];
function toast(m) { toasts.push(String(m)); }
const pendingCalls = [];
function actRes(d, opts) { return new Promise(resolve => pendingCalls.push({d, resolve})); }
function diffTruncLabel() { return ""; }
async function cardReview() {}
function drawerCtx(taskId, gen, inst) {
  curCard = {id: taskId}; drawerProject = "p1"; drawerEpoch = 1; drawerInstance = inst;
  rvDiff = {id: String(taskId), snapshotOnly: true, gen, error: "", snapshot: true,
            cwd: "/repo", rawDiff: "", files: [], untracked: [], hasMore: false, truncated: false};
  rvComments = []; rvCommentsCurrentGen = gen; rvCommentBusy = false; rvFormErr = "";
}
eval(block);
// 替换网络/渲染副作用为可观测计数器
let loads = [], renders = 0;
renderDiffReview = function() { renders++; };
loadReviewComments = async function(id, project, epoch) { loads.push([id, project, epoch]); };
const sleep0 = () => new Promise(r => setTimeout(r, 0));
(async () => {
  const out = {};

  // A. 正常保存：上下文一致时清空表单、刷新批注并结束 busy
  drawerCtx(1, 1, 1);
  rvPendingLine = {file: "a.py", line: 1, side: "new"}; rvDraft = "正常批注"; rvFormErr = "";
  els.rvCommentText = {value: "正常批注"};
  let p = rvSaveComment();
  let call = pendingCalls.shift();
  out.saveReqGen = call.d.gen; out.saveReqTask = call.d.task_id;
  call.resolve({httpOk: true, ok: true, msg: "批注已保存"});
  await p;
  out.normal = {pending: rvPendingLine, draft: rvDraft, busy: rvCommentBusy,
                loads: loads.length, renders, toasts: toasts.slice()};

  // B. A 保存返回前切到 B（新抽屉实例，B 正在加载/输入）：A 不得清 B 输入、不得打断 B、不得 toast
  loads = []; renders = 0; toasts.length = 0;
  drawerCtx(2, 2, 2);
  rvPendingLine = {file: "a.py", line: 2, side: "new"}; rvDraft = "A"; rvFormErr = "";
  els.rvCommentText = {value: "A"};
  p = rvSaveComment();
  call = pendingCalls.shift();
  // B 打开：实例+1，任务切换，正在加载，用户已输入草稿；B 自己也在 busy
  drawerInstance = 3; curCard = {id: 3}; rvDiff = null; rvPendingLine = {file: "b.py", line: 9, side: "new"};
  rvDraft = "B 正在输入"; rvFormErr = "B 错误"; rvCommentBusy = true;
  call.resolve({httpOk: true, ok: true, msg: "批注已保存"});
  await p;
  out.afterSwitch = {pending: rvPendingLine, draft: rvDraft, err: rvFormErr, busy: rvCommentBusy,
                     loads: loads.length, renders, toasts: toasts.slice()};

  // C. 同一抽屉实例、同一任务，但 gen 已变：A 迟到响应不得清当前输入
  loads = []; renders = 0; toasts.length = 0;
  drawerCtx(4, 2, 4);
  rvPendingLine = {file: "a.py", line: 4, side: "new"}; rvDraft = "A"; rvFormErr = "";
  els.rvCommentText = {value: "A"};
  p = rvSaveComment();
  call = pendingCalls.shift();
  rvDiff.gen = 3; rvPendingLine = {file: "new.py", line: 7, side: "new"}; rvDraft = "新代次输入";
  call.resolve({httpOk: true, ok: true, msg: "批注已保存"});
  await p;
  out.afterGenChange = {pending: rvPendingLine, draft: rvDraft, loads: loads.length, renders, toasts: toasts.slice()};

  // D. 删除批注迟到响应：切到 B 后不得刷新 B / 清 busy / toast
  loads = []; renders = 0; toasts.length = 0;
  drawerCtx(5, 5, 5);
  p = rvDeleteComment("c-old");
  call = pendingCalls.shift();
  out.delReqCid = call.d.comment_id; out.delReqGen = call.d.gen;
  drawerInstance = 6; curCard = {id: 6}; rvDiff = null; rvCommentBusy = true; rvDraft = "B 删除中";
  call.resolve({httpOk: true, ok: true, msg: "批注已删除"});
  await p;
  out.delAfterSwitch = {busy: rvCommentBusy, draft: rvDraft, loads: loads.length, renders, toasts: toasts.slice()};

  await sleep0();
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((o["saveReqGen"], o["saveReqTask"]), (1, 1))
        self.assertEqual(o["normal"], {"pending": None, "draft": "", "busy": False, "loads": 1,
                                       "renders": 1, "toasts": ["批注已保存"]})
        self.assertEqual(o["afterSwitch"]["draft"], "B 正在输入")
        self.assertEqual(o["afterSwitch"]["err"], "B 错误")
        self.assertEqual(o["afterSwitch"]["pending"], {"file": "b.py", "line": 9, "side": "new"})
        self.assertTrue(o["afterSwitch"]["busy"])
        self.assertEqual((o["afterSwitch"]["loads"], o["afterSwitch"]["renders"], o["afterSwitch"]["toasts"]),
                         (0, 0, []))
        self.assertEqual(o["afterGenChange"]["draft"], "新代次输入")
        self.assertEqual(o["afterGenChange"]["pending"], {"file": "new.py", "line": 7, "side": "new"})
        self.assertEqual((o["afterGenChange"]["loads"], o["afterGenChange"]["renders"],
                          o["afterGenChange"]["toasts"]), (0, 0, []))
        self.assertEqual((o["delReqCid"], o["delReqGen"]), ("c-old", 5))
        self.assertTrue(o["delAfterSwitch"]["busy"])
        self.assertEqual(o["delAfterSwitch"]["draft"], "B 删除中")
        self.assertEqual((o["delAfterSwitch"]["loads"], o["delAfterSwitch"]["renders"],
                          o["delAfterSwitch"]["toasts"]), (0, 0, []))



if __name__ == "__main__":
    unittest.main()
