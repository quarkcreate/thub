// #416 待处理“投递失败”全部结案：按钮只在 >=2 条 delivery 失败时出现；页内确认固定点击时编号；取消/连点/确认期间新来失败。
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");

const ROOT = path.resolve(__dirname, "../..");
const HTML = require("./_test_env").panelHtml();
const {testBase, chromePath} = require("./_test_env");
const SAFE_BASE = testBase();
const TMP = fs.mkdtempSync(path.join(SAFE_BASE, "ui-416-"));
const SHOTS = process.env.SHOT_DIR || path.join(SAFE_BASE, "qa-416");
fs.mkdirSync(SHOTS, {recursive: true});
const CHROME = chromePath();
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}
const NOW = Math.floor(Date.now() / 1000);
function deliveryItem(id, mid, project = "p1", to = "worker") {
  return {id, category: "failed", kind: "failed", type: "failed", failure_kind: "delivery",
    project, project_title: project === "p1" ? "项目一" : project, object_type: "queue", object_id: mid,
    name: to, title: to, message_id: mid, from: "boss", to, tries: 3,
    reason: "3 次未确认送达", summary: "投递内容 " + mid, first_seen: NOW - 30,
    waiting_since: "2027-01-01 00:00:00", waiting_sec: 30, next_step: "失败",
    dedupe_key: `failed|${project}|delivery|${mid}`, stale: false, actions_disabled: false, can_act: true};
}
let PENDING_ITEMS = [
  deliveryItem("d1", "m1"),
  {id: "s1", category: "failed", failure_kind: "start", project: "p1", project_title: "项目一",
    name: "worker", title: "worker", reason: "启动失败", summary: "启动失败", first_seen: NOW - 25,
    dedupe_key: "failed|p1|start|worker|1", stale: false, can_act: true},
  {id: "b1", category: "failed", failure_kind: "backup", project: "p1", project_title: "项目一",
    name: "p1", title: "p1", reason: "备份盘未连接", summary: "备份盘未连接", first_seen: NOW - 20,
    dedupe_key: "failed|p1|backup|b1", stale: false, can_act: true},
];
const ACTS = [];
function pendingPayload() {
  const items = PENDING_ITEMS.map(x => Object.assign({}, x));
  const failed = items.filter(x => x.category === "failed").length;
  const counts = {ask: 0, review: 0, blocked: 0, quota: 0, failed, all: items.length, total: items.length};
  return {items, pending: items, asks: [], counts, categories: counts, total: items.length,
    projects: [{name: "p1", title: "项目一", count: items.length,
      counts: {ask: 0, review: 0, blocked: 0, quota: 0, failed}}],
    reports: [], report_count: 0, history: [], stale: false,
    sources: {ask: {ok: true}, review: {ok: true}, blocked: {ok: true}, quota: {ok: true},
      failed: {ok: true}, reports: {ok: true}}};
}
const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1");
  const send = (o, code = 200) => { res.writeHead(code, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}); res.end(JSON.stringify(o)); };
  if (u.pathname === "/") { res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"}); return res.end(HTML); }
  if (u.pathname === "/api/projects") return send({multi: true, project: "hq", version: "2.15.2",
    projects: [{name: "p1", title: "项目一", status: "active", boss: "boss", workdir: "/tmp/p1", quota: 0}],
    backup_ok: true, backup_dir: "", storage_warning: "", config: {}, chief: {paused: false, boss: "boss", running: true},
    chief_hint: {show: false, dismissed: false}, user_unread: 0});
  if (u.pathname === "/api/sidebar") return send({multi: true, project: "hq", deliverd: true,
    hq: {name: "hq", title: "大总管", workdir: "", pending: 0, statuses: ["idle"], agents: [], boss: "boss"},
    projects: [{name: "p1", title: "项目一", workdir: "/tmp/p1", pending: PENDING_ITEMS.length, statuses: ["idle"], agents: [], boss: "boss"}],
    archived: [], chief: {paused: false, boss: "boss"}, user_unread: 0});
  if (u.pathname === "/api/state") return send({project: u.searchParams.get("project") || "hq", tmux_session: "hub-hq", onboard: "",
    agents: [], tasks: [], log: [], running: true, deliverd: true, multi: true, storage_warning: "",
    usage_thresholds: {ok: 60, warn: 20}, backup_ok: true, reconcile: {},
    watchdog: {enabled: true, stopped: false, fails: 0}});
  if (u.pathname === "/api/pending") return send(pendingPayload());
  if (u.pathname === "/api/screen") return send({text: "", suggest: ""});
  if (u.pathname === "/api/conversation") return send({available: false, reason: "没有会话记录"});
  if (u.pathname === "/api/user_inbox" || u.pathname === "/api/key_request") return send({items: []});
  if (u.pathname === "/api/queued") return send({project: "", name: "", count: 0, items: []});
  if (u.pathname === "/api/providers") return send([]);
  if (u.pathname === "/api/quickconnect") return send({recommend: "", items: []});
  if (u.pathname === "/api/teams") return send([]);
  if (u.pathname === "/api/env") return send({items: []});
  if (u.pathname === "/api/config") return send({config: {tmp_dir: "/tmp/hub-tmp", backup_dir: "/tmp/backup"}, backup_ok: true, backup_dir: ""});
  if (u.pathname === "/api/_acts") return send(ACTS);
  if (u.pathname === "/api/act") {
    let b = ""; req.on("data", d => b += d.toString());
    req.on("end", () => {
      let d = {}; try { d = JSON.parse(b); ACTS.push(d); } catch (e) {}
      if (d.act === "pending_failure_close_batch") {
        const items = Array.isArray(d.items) ? d.items : [];
        let closed = 0, skipped = 0;
        for (const x of items) {
          const i = PENDING_ITEMS.findIndex(it => it.category === "failed" && it.failure_kind === "delivery" &&
            it.project === x.project && it.id === x.id);
          if (i >= 0) { PENDING_ITEMS.splice(i, 1); closed++; } else skipped++;
        }
        return send({ok: true, msg: `已结案 ${closed} 条，跳过 ${skipped} 条`});
      }
      send({ok: true, msg: ""});
    });
    return;
  }
  res.writeHead(404, {"Content-Type": "application/json"}); res.end("{}");
});
function chrome() {
  const userDir = fs.mkdtempSync(path.join(TMP, "chrome-"));
  const p = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--use-mock-keychain", "--password-store=basic",
    "--remote-debugging-port=0", "--user-data-dir=" + userDir, "about:blank"], {stdio: ["ignore", "ignore", "pipe"]});
  let err = ""; p.stderr.on("data", d => { err += d.toString(); });
  const portFile = path.join(userDir, "DevToolsActivePort");
  return (async () => {
    for (let i = 0; i < 120; i++) {
      if (fs.existsSync(portFile)) { const port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim(); if (port) return {proc: p, port, userDir}; }
      if (p.exitCode !== null) throw new Error("Chrome 退出：" + err.slice(-800));
      await sleep(50);
    }
    throw new Error("等不到 Chrome DevToolsActivePort：" + err.slice(-800));
  })();
}
async function cdp(port) {
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  let id = 0; const pending = {};
  ws.onmessage = e => { const m = JSON.parse(e.data); if (pending[m.id]) { const r = pending[m.id]; delete pending[m.id]; r(m); } };
  const cmd = (method, params = {}) => new Promise(resolve => { pending[++id] = resolve; ws.send(JSON.stringify({id, method, params})); });
  const evalJs = async expr => {
    const r = await cmd("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
    if (r.error) throw new Error(r.error.message);
    if (r.result && r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "JS 异常");
    return r.result && r.result.result ? r.result.result.value : undefined;
  };
  const waitJs = async (expr, desc, ms = 8000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { if (await evalJs(expr)) return true; } catch (e) {} await sleep(50); }
    throw new Error("等待超时：" + desc);
  };
  const screenshot = async name => {
    const r = await cmd("Page.captureScreenshot", {format: "png"});
    const f = path.join(SHOTS, name); const buf = Buffer.from(r.result.data, "base64");
    fs.writeFileSync(f, buf); return {path: f, size: buf.length};
  };
  return {ws, cmd, evalJs, waitJs, screenshot};
}
async function main() {
  await new Promise(r => server.listen(0, "127.0.0.1", r));
  const ch = await chrome();
  const {ws, cmd, evalJs, waitJs, screenshot} = await cdp(ch.port);
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 640, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.addScriptToEvaluateOnNewDocument", {source:
      "window.__browserErrors=[];addEventListener('error',e=>window.__browserErrors.push(String(e.message)));" +
      "addEventListener('unhandledrejection',e=>window.__browserErrors.push(String(e.reason)));"});
    await cmd("Page.navigate", {url: `http://127.0.0.1:${server.address().port}/#token=testtoken`});
    await waitJs(`typeof META !== "undefined" && META.multi === true && typeof PENDING_CENTER !== "undefined" && PENDING_CENTER.loaded`, "首屏加载待处理");
    await evalJs(`openPendingCenter(); true`);
    await waitJs(`document.getElementById("pendingCenterPop").style.display !== "none" && document.querySelectorAll("#pcList .pcitem").length === 3`, "待处理弹出层列出失败项");
    const before = await evalJs(`({bar: !!document.querySelector("#pcList .pc-close-delivery-all"), items: document.querySelectorAll("#pcList .pcitem").length})`);
    // 只有 1 条 delivery + 启动/备份失败：不显示全部结案
    check(!before.bar && before.items === 3, "只有 1 条投递失败（另有启动/备份失败）时不显示“全部结案”", JSON.stringify(before));
    // 再加 1 条投递失败：出现“全部结案”
    PENDING_ITEMS.splice(1, 0, deliveryItem("d2", "m2"));
    await evalJs(`(async () => { await loadPending(); return true; })()`);
    await waitJs(`!!document.querySelector("#pcList .pc-close-delivery-all")`, "全部结案按钮出现");
    const bar = await evalJs(`(() => { const b = document.querySelector("#pcList .pc-close-delivery-all"), g = document.querySelector("#pcList [data-pcgroup='delivery']"); const r = b.getBoundingClientRect(); const m = document.elementFromPoint((r.left+r.right)/2, (r.top+r.bottom)/2); return {text: b.textContent.trim(), group: g ? g.innerText : "", buttons: document.querySelectorAll("#pcList .pc-close-delivery-all").length, inView: r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth, clickable: !!(m && (m===b || b.contains(m)))}; })()`);
    const shotList = await screenshot("n416-pending-list-900x640.png");
    check(bar.text === "全部结案" && bar.buttons === 1 && bar.group.includes("投递失败") && bar.group.includes("(2)") && bar.inView && bar.clickable && shotList.size > 1000,
      "2 条投递失败时显示投递失败组与“全部结案”按钮；900x640 截图",
      JSON.stringify({bar, shot: shotList.path}));
    // 点按钮：页内确认，写明条数和“只是不再显示，原记录保留，不会重发”；取消什么都不做
    await evalJs(`document.querySelector("#pcList .pc-close-delivery-all").click(); true`);
    await waitJs(`document.getElementById("dConfirm").open && document.getElementById("dConfirmMsg").textContent.includes("2")`, "页内确认弹窗");
    const dlg = await evalJs(`({msg: document.getElementById("dConfirmMsg").textContent, title: document.getElementById("dConfirmTitle").textContent, ok: document.getElementById("dConfirmOk").textContent, acts: 0})`);
    const shotConfirm = await screenshot("n416-confirm-900x640.png");
    await evalJs(`document.getElementById("dConfirmCancel").click(); true`);
    await waitJs(`!document.getElementById("dConfirm").open`, "取消关闭确认");
    await sleep(100);
    const afterCancel = await evalJs(`({acts: 0, btn: (() => { const b = document.querySelector("#pcList .pc-close-delivery-all"); return b ? b.textContent.trim() : ""; })()})`);
    check(ACTS.length === 0 && dlg.msg.includes("2") && dlg.msg.includes("不再显示") && dlg.msg.includes("原记录保留") &&
      dlg.msg.includes("不会重发") && dlg.title === "全部结案" && dlg.ok === "全部结案" && shotConfirm.size > 1000 &&
      afterCancel.btn === "全部结案",
      "点“全部结案”弹页内确认（条数、只不再显示/原记录保留/不会重发）；取消不发请求且按钮恢复；900x640 截图",
      JSON.stringify({dlg, afterCancel, acts: ACTS.length, shot: shotConfirm.path}));
    // 再次点按钮并连点：确认期间新来一条失败，确认后只提交点击时固定的 d1+d2，不含新来的 d3
    await evalJs(`(() => { const b = document.querySelector("#pcList .pc-close-delivery-all"); b.click(); pcFailureCloseAllDelivery(b); return true; })()`);
    await waitJs(`document.getElementById("dConfirm").open`, "连点只打开一个确认");
    PENDING_ITEMS.push(deliveryItem("d3", "m3", "p1", "worker"));
    await evalJs(`(async () => { await loadPending(); return true; })()`);
    await waitJs(`document.querySelectorAll("#pcList .pcitem").length === 5`, "确认期间新来失败进入列表");
    await evalJs(`document.getElementById("dConfirmOk").click(); true`);
    await waitJs(`document.getElementById("toast").textContent.includes("已结案 2 条，跳过 0 条")`, "确认后显示结案/跳过条数");
    await waitJs(`document.querySelectorAll("#pcList .pcitem").length === 3 && !document.querySelector("#pcList .pc-close-delivery-all")`, "结案后刷新列表只剩新来的 1 条投递失败和启动/备份失败");
    const done = await evalJs(`({toast: document.getElementById("toast").textContent, items: Array.from(document.querySelectorAll("#pcList .pcitem .pcobj")).map(x => x.textContent), acts: 0})`);
    const batchActs = ACTS.filter(x => x.act === "pending_failure_close_batch");
    check(batchActs.length === 1 && JSON.stringify(batchActs[0].items) === JSON.stringify([{project: "p1", id: "d1"}, {project: "p1", id: "d2"}]) &&
      done.toast.includes("已结案 2 条，跳过 0 条") && done.items.some(x => x.includes("worker")) && !done.items.some(x => x.includes("m1")),
      "连点只发一次请求；确认只提交点击那一刻列出的项目+id（d1/d2），确认期间新来的 d3 不被一起结案；toast 如实显示结案/跳过条数",
      JSON.stringify({batchActs, done}));
    const errs = await evalJs(`window.__browserErrors || []`);
    check(errs.length === 0, "浏览器无脚本异常", JSON.stringify(errs));
  } finally {
    try { ws.close(); } catch (e) {}
    try { server.close(); } catch (e) {}
    try { ch.proc.kill("SIGKILL"); } catch (e) {}
  }
  const passed = checks.filter(x => x.ok).length;
  console.log(`\n${passed}/${checks.length} 项通过`);
  console.log(`SHOTS ${SHOTS}`);
  process.exit(process.exitCode || 0);
}
main().catch(e => { console.error("ERROR", e && e.stack || e); process.exit(1); });
