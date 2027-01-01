// 410 P1/P2/P3 补改真 Chrome 验收：已退出/空态卡片、矮容器按钮可见、待确认卡片横排按钮、任务失败草稿。
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");

const ROOT = path.resolve(__dirname, "../..");
const HTML = require("./_test_env").panelHtml();
const {testBase, chromePath} = require("./_test_env");
const SAFE_BASE = testBase();
const TMP = fs.mkdtempSync(path.join(SAFE_BASE, "ui-410-extra-"));
const SHOTS = process.env.SHOT_DIR || path.join(SAFE_BASE, "qa-410-p1");
fs.mkdirSync(SHOTS, {recursive: true});
const CHROME = chromePath();
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}
const agent = (name, extra = {}) => Object.assign({
  name, kind: "claude", provider: "claude", model: "opus", role: "", cwd: "/tmp/" + name, session: "s-" + name,
  st: "off", status_label: "已退出", ask_text: "", ask_choice: "", ask_sig: "", boss: false, pending: "",
  summary_resumed: false, helper: false, model_error: "", queued: 0, switch_unconfirmed: false, switch_suspect: "",
  stopped: false, quota_recovering: false, running: false, started: true, images: true,
  usage: {status: {}, balance: {available: false, reason: "测试"}}
}, extra);
const P_EX_CONTENT = agent("ex_content", {screen: "EXITED-CONTENT-LINE\n[hub] ex_content 已退出，hub up ex_content 可重开"});
const P_EX_EMPTY = agent("ex_empty", {screen: ""});
let HQ_SCREEN = "HQ-EXITED-CONTENT\n[hub] boss 已退出，hub up boss 可重开";
let HQ_AGENT = agent("boss", {boss: true, screen: HQ_SCREEN});
let PENDING_ITEMS = [];
let ACT_FAIL_ONCE = true;
const ACTS = [];
const stateFor = pr => ({
  project: pr, agents: pr === "hq" ? [HQ_AGENT] : [P_EX_CONTENT, P_EX_EMPTY], tasks: [], log: [], running: true,
  deliverd: true, multi: true, version: "2.15.2", storage_warning: "", usage_thresholds: {ok: 60, warn: 20},
  backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0},
  chief: {paused: false, boss: "boss", running: true}
});
const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1"), q = u.searchParams;
  const send = (obj, code = 200) => { res.writeHead(code, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}); res.end(JSON.stringify(obj)); };
  const body = () => new Promise(r => { const cs = []; req.on("data", d => cs.push(d)); req.on("end", () => { try { r(JSON.parse(Buffer.concat(cs).toString())); } catch (e) { r({}); } }); });
  if (u.pathname === "/") { res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"}); return res.end(HTML); }
  if (u.pathname === "/api/projects") return send({multi: true, project: "hq", version: "2.15.2",
    projects: [{name: "p1", title: "项目一", status: "active", boss: "ex_content", workdir: "/tmp/p1", quota: 0}],
    backup_ok: true, backup_dir: "", storage_warning: "", config: {}, chief: {paused: false, boss: "boss", running: true},
    chief_hint: {show: false, dismissed: false}, user_unread: 0});
  if (u.pathname === "/api/sidebar") {
    const cur = q.get("project") || "hq";
    return send({multi: true, project: cur, deliverd: true,
      hq: {name: "hq", title: "大总管", workdir: "", pending: 0, statuses: ["off"], agents: [HQ_AGENT], boss: "boss", boss_status: "off"},
      projects: [{name: "p1", title: "项目一", workdir: "/tmp/p1", pending: 0, quota: 0, statuses: ["off", "off"], agents: [P_EX_CONTENT, P_EX_EMPTY], boss: "ex_content"}],
      archived: [], chief: {paused: false, boss: "boss", running: true}, user_unread: 0});
  }
  if (u.pathname === "/api/state") return send(stateFor(q.get("project") || "hq"));
  if (u.pathname === "/api/screen") {
    const pr = q.get("project") || "hq", nm = q.get("name") || "";
    if (pr === "hq" || nm === "boss") return send({text: HQ_AGENT.screen || "", suggest: ""});
    const a = [P_EX_CONTENT, P_EX_EMPTY].find(x => x.name === nm);
    return send({text: (a && a.screen) || "", suggest: ""});
  }
  if (u.pathname === "/api/pending") return send({items: PENDING_ITEMS});
  if (u.pathname === "/api/queued") return send({project: q.get("project") || "", name: q.get("name") || "", count: 0, items: []});
  if (u.pathname === "/api/user_inbox") return send({items: [], unread: 0});
  if (u.pathname === "/api/providers") return send([]);
  if (u.pathname === "/api/teams") return send([]);
  if (u.pathname === "/api/quickconnect") return send({items: [], recommend: ""});
  if (u.pathname === "/api/env") return send({items: []});
  if (u.pathname === "/api/key_request") return send({});
  if (u.pathname === "/api/config") return send({config: {tmp_dir: "/tmp/hub-tmp", backup_dir: "/tmp/backup", backup_dir_ok: true, backup_ok: true},
    version: "2.15.2", backup_ok: true, backup_dir: ""});
  if (u.pathname === "/api/agy-models") return send({ok: true, cached: true, models: []});
  if (u.pathname === "/api/_acts") return send(ACTS);
  if (u.pathname === "/api/act") {
    body().then(d => {
      ACTS.push(d);
      if (d.act === "up") {
        if (ACT_FAIL_ONCE && d.name === "ex_content") { ACT_FAIL_ONCE = false; return send({ok: true, msg: "ex_content: 启动失败——模拟恢复失败（缺少 claude 配置）"}); }
        const arr = d.project === "hq" || d.name === "boss" ? [HQ_AGENT] : [P_EX_CONTENT, P_EX_EMPTY];
        const a = arr.find(x => x.name === d.name);
        if (a) { a.running = true; a.started = true; a.st = "idle"; a.status_label = "空闲"; if (a.screen) a.screen += "\nRESUMED-OK"; }
        return send({ok: true, msg: `${d.name}: 恢复会话`});
      }
      if (d.act === "task_add") {
        const fail = /失败/.test(String(d.title || ""));
        if (/部分/.test(String(d.title || ""))) return send({ok: true, msg: "出错：任务 #321 已创建，但属性未保存（部分创建）：模拟属性错误"});
        if (fail) return send({ok: true, msg: "出错：依赖校验失败（未知依赖或格式错误）：missing task 999"});
        return send({ok: true, msg: "任务 #" + (200 + ACTS.length) + " 已建"});
      }
      send({ok: true, msg: ""});
    });
    return;
  }
  res.writeHead(404, {"Content-Type": "application/json"}); res.end(JSON.stringify({error: "not found"}));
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
  const waitJs = async (expr, desc, ms = 6000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { if (await evalJs(expr)) return true; } catch (e) {} await sleep(40); }
    throw new Error("等待超时：" + desc);
  };
  const screenshot = async name => {
    const r = await cmd("Page.captureScreenshot", {format: "png"});
    const f = path.join(SHOTS, name); const buf = Buffer.from(r.result.data, "base64");
    fs.writeFileSync(f, buf); return {path: f, size: buf.length};
  };
  return {ws, cmd, evalJs, waitJs, screenshot};
}
const btnInfo = (rootSel, name) => `(() => {
  const root = document.querySelector(${JSON.stringify(rootSel)});
  const b = root && root.querySelector('button[data-start-name=${JSON.stringify(name)}]');
  if (!b) return null;
  const r = b.getBoundingClientRect(), m = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
  return {text: b.textContent.trim(), t: Math.round(r.top), b: Math.round(r.bottom), l: Math.round(r.left), r: Math.round(r.right),
    vh: innerHeight, vw: innerWidth, inView: r.top >= 0 && r.bottom <= innerHeight + 1 && r.left >= 0 && r.right <= innerWidth + 1,
    clickable: !!(m && (m === b || b.contains(m))), disabled: b.disabled};
})()`;

async function main() {
  await new Promise(r => server.listen(0, "127.0.0.1", r));
  const ch = await chrome();
  const {ws, cmd, evalJs, waitJs, screenshot} = await cdp(ch.port);
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1400, height: 900, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.addScriptToEvaluateOnNewDocument", {source:
      "window.__browserErrors=[];addEventListener('error',e=>window.__browserErrors.push(String(e.message)));" +
      "addEventListener('unhandledrejection',e=>window.__browserErrors.push(String(e.reason)));"});
    await cmd("Page.navigate", {url: `http://127.0.0.1:${server.address().port}/#token=testtoken`});

    // ===== P1a 首页总管已退出（有内容）：保留内容 + 恢复按钮；900x640 / 1400x900 都在可见区并可点 =====
    await waitJs(`document.getElementById("hqScreen").textContent.includes("HQ-EXITED-CONTENT") && !!document.querySelector("#hqScreen .exited-bar button[data-start-name='boss']")`, "首页总管已退出内容+恢复条");
    const home1400 = await evalJs(btnInfo("#hqScreen", "boss"));
    const shotHome1400 = await screenshot("p1a-home-1400x900.png");
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 640, deviceScaleFactor: 1, mobile: false});
    await waitJs(`innerWidth === 900 && innerHeight === 640`, "900x640");
    await sleep(150);
    const home900 = await evalJs(btnInfo("#hqScreen", "boss"));
    const shotHome900 = await screenshot("p1a-home-900x640.png");
    const homeBar = await evalJs(`({text: document.getElementById("hqScreen").textContent, bar: (document.querySelector("#hqScreen .exited-bar") || {}).textContent || ""})`);
    check(home1400 && home1400.text === "恢复" && home1400.inView && home1400.clickable &&
      home900 && home900.text === "恢复" && home900.inView && home900.clickable &&
      homeBar.bar.includes("这个会话已退出") && homeBar.text.includes("HQ-EXITED-CONTENT") &&
      shotHome1400.size > 1000 && shotHome900.size > 1000,
      "P1a 首页总管已退出（有内容）：保留原内容并在上方给恢复按钮；900x640/1400x900 可见区可点",
      JSON.stringify({home1400, home900, homeBar: homeBar.bar, shotHome1400: shotHome1400.path, shotHome900: shotHome900.path}));

    // 首页总管已退出（无内容）：空态卡片 + 恢复按钮
    HQ_AGENT.screen = "";
    await evalJs(`(async () => { lastHqScreen = ""; await drawHqScreen(); return true; })()`);
    await waitJs(`!!document.querySelector("#hqConv .exited-empty button[data-start-name='boss']") && document.getElementById("hqConv").textContent.includes("这个会话已退出")`, "首页总管已退出空态卡片");
    const homeEmpty900 = await evalJs(btnInfo("#hqConv", "boss"));
    const homeEmptyText = await evalJs(`document.getElementById("hqConv").textContent`);
    check(homeEmpty900 && homeEmpty900.text === "恢复" && homeEmpty900.inView && homeEmpty900.clickable &&
      homeEmptyText.includes("这个会话已退出") && !homeEmptyText.includes("还没启动"),
      "P1a 首页总管已退出（无内容）：空态卡片写“这个会话已退出”+恢复按钮，可见可点",
      JSON.stringify({homeEmpty900, homeEmptyText}));

    // ===== P1a 项目页已退出（有内容 / 无内容） =====
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1400, height: 900, deviceScaleFactor: 1, mobile: false});
    await waitJs(`innerWidth === 1400`, "回 1400");
    await evalJs(`location.hash = "#/p/p1"; true`);
    await waitJs(`S.project === "p1" && document.querySelectorAll('#tabs .tab').length >= 2`, "进入 p1");
    await evalJs(`pick("ex_content"); true`);
    await waitJs(`!!document.querySelector("#screen .exited-bar button[data-start-name='ex_content']") && document.getElementById("screen").textContent.includes("EXITED-CONTENT-LINE")`, "已退出会话页内容+恢复条");
    const proj1400 = await evalJs(btnInfo("#screen", "ex_content"));
    const shotProj1400 = await screenshot("p1a-project-1400x900.png");
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 640, deviceScaleFactor: 1, mobile: false});
    await waitJs(`innerWidth === 900 && innerHeight === 640`, "项目 900x640");
    await sleep(150);
    const proj900 = await evalJs(btnInfo("#screen", "ex_content"));
    const shotProj900 = await screenshot("p1a-project-900x640.png");
    const projBar = await evalJs(`({text: document.getElementById("screen").textContent, bar: (document.querySelector("#screen .exited-bar") || {}).textContent || ""})`);
    // 点恢复：模拟失败，原处显示原因、按钮恢复可点；再点成功
    const beforeActs = ACTS.length;
    await evalJs(`document.querySelector("#screen .exited-bar button[data-start-name='ex_content']").click(); true`);
    await waitJs(`!!document.querySelector("#screen .exited-bar .field-err") && document.querySelector("#screen .exited-bar .field-err").textContent.includes("缺少 claude 配置") && !document.querySelector("#screen .exited-bar button[data-start-name='ex_content']").disabled`, "已退出恢复失败原处显示原因");
    const failBar = await evalJs(`({text: document.getElementById("screen").textContent, err: document.querySelector("#screen .exited-bar .field-err").textContent, btn: !!document.querySelector("#screen .exited-bar button[data-start-name='ex_content']")})`);
    const upActs = ACTS.slice(beforeActs).filter(a => a.act === "up");
    check(proj1400 && proj1400.text === "恢复" && proj1400.inView && proj1400.clickable &&
      proj900 && proj900.text === "恢复" && proj900.inView && proj900.clickable &&
      projBar.bar.includes("这个会话已退出") && projBar.text.includes("EXITED-CONTENT-LINE") &&
      failBar.text.includes("EXITED-CONTENT-LINE") && failBar.err.includes("启动失败") && failBar.err.includes("缺少 claude 配置") && failBar.btn &&
      upActs.length === 1 && upActs[0].name === "ex_content" && upActs[0].project === "p1" &&
      shotProj1400.size > 1000 && shotProj900.size > 1000,
      "P1a 项目页已退出（有内容）：保留原内容+恢复按钮；900x640/1400x900 可见可点；失败原因原位显示、按钮恢复",
      JSON.stringify({proj1400, proj900, projBar: projBar.bar, failBar, shotProj1400: shotProj1400.path, shotProj900: shotProj900.path}));

    await evalJs(`pick("ex_empty"); true`);
    await waitJs(`!!document.querySelector("#screen .exited-empty button[data-start-name='ex_empty']") && document.getElementById("screen").textContent.includes("这个会话已退出")`, "已退出空内容卡片");
    const emptyCard = await evalJs(btnInfo("#screen", "ex_empty"));
    const emptyText = await evalJs(`document.getElementById("screen").textContent`);
    check(emptyCard && emptyCard.text === "恢复" && emptyCard.inView && emptyCard.clickable && emptyText.includes("这个会话已退出"),
      "P1a 项目页已退出（无内容）：空态卡片写“这个会话已退出”+恢复按钮，可见可点",
      JSON.stringify({emptyCard, emptyText}));

    // ===== P1b 900x640 有待确认卡片时，首页总管未启动空态卡片文字+按钮仍可见可点 =====
    const LONG_ASK = "Do you want to proceed?\n" + Array.from({length: 8}, (_, i) => "command line " + (i + 1) + " with some detail").join("\n") + "\n❯ 1. Yes\n  2. No";
    PENDING_ITEMS = ["a1", "a2", "a3", "a4"].map(n => ({project: "p1", name: n, ask_text: LONG_ASK,
      ask_choice: "partial", ask_sig: "sig-" + n, action: "ask_user", reason: "面板认不出确认框选项", risk: "medium"}));
    HQ_AGENT = agent("boss", {boss: true, started: false, stopped: false, st: "off", status_label: "未运行", running: false, screen: ""});
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 640, deviceScaleFactor: 1, mobile: false});
    await evalJs(`location.hash = "#/"; true`);
    await waitJs(`HOME_VIEW === true && document.querySelectorAll("#pendingBox .pendcard").length >= 4`, "首页待确认卡片就绪");
    await evalJs(`if (!document.getElementById("pendingFold").open) document.getElementById("pendingBrief").click(); true`);
    await waitJs(`!!document.querySelector("#hqConv .never-started button[data-start-name='boss']") && document.getElementById("hqConv").textContent.includes("还没启动")`, "首页总管未启动空态卡片");
    await sleep(180);
    const p1b900 = await evalJs(btnInfo("#hqConv", "boss"));
    const p1bRects = await evalJs(`(() => { const r = id => { const e = document.getElementById(id); const b = e.getBoundingClientRect(); return {t: Math.round(b.top), b: Math.round(b.bottom), h: Math.round(b.height)}; };
      return {hqConv: r("hqConv"), hqRow: r("hqRow"), vh: innerHeight}; })()`);
    const shotP1b900 = await screenshot("p1b-home-900x640.png");
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1400, height: 900, deviceScaleFactor: 1, mobile: false});
    await waitJs(`innerWidth === 1400 && innerHeight === 900`, "P1b 1400x900");
    await sleep(180);
    const p1b1400 = await evalJs(btnInfo("#hqConv", "boss"));
    const shotP1b1400 = await screenshot("p1b-home-1400x900.png");
    check(p1b900 && p1b900.text === "启动" && p1b900.inView && p1b900.clickable &&
      p1bRects.hqConv.h > 0 && p1bRects.hqConv.b <= p1bRects.hqRow.t + 1 && p1bRects.hqRow.b <= p1bRects.vh &&
      p1b1400 && p1b1400.text === "启动" && p1b1400.inView && p1b1400.clickable &&
      shotP1b900.size > 1000 && shotP1b1400.size > 1000,
      "P1b 900x640 有待确认卡片时：首页总管未启动空态文字+启动按钮在可见区且可点；1400x900 同样可见可点",
      JSON.stringify({p1b900, p1bRects, p1b1400, shotP1b900: shotP1b900.path, shotP1b1400: shotP1b1400.path}));

    // ===== P2a 首页待确认卡片按钮横排、正常宽度，正文至少露出 5 行；允许条件不变 =====
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 640, deviceScaleFactor: 1, mobile: false});
    await waitJs(`innerWidth === 900 && innerHeight === 640`, "P2a 900x640");
    PENDING_ITEMS[1] = Object.assign({}, PENDING_ITEMS[1], {kind: "codex", ask_choice: "unknown_top", ask_raw_sig: "raw-a2"});
    await evalJs(`(async () => { await loadPending(); return true; })()`);
    await waitJs(`document.querySelectorAll("#pendingBox .pendcard").length >= 4 && !!document.querySelector('#pendingBox .pendcard[data-name="a2"] button')`, "待确认卡片刷新");
    await evalJs(`if (!document.getElementById("pendingFold").open) document.getElementById("pendingBrief").click(); true`);
    await sleep(150);
    const p2a = await evalJs(`(() => {
      const card = document.querySelector('#pendingBox .pendcard[data-name="a1"]');
      const card2 = document.querySelector('#pendingBox .pendcard[data-name="a2"]');
      const pre = card && card.querySelector("pre");
      const btns = card ? [...card.querySelectorAll("button")].map(b => { const r = b.getBoundingClientRect(); return {t: Math.round(r.top), w: Math.round(r.width), text: b.textContent.trim()}; }) : [];
      const btns2 = card2 ? [...card2.querySelectorAll("button")].map(b => { const r = b.getBoundingClientRect(); return {t: Math.round(r.top), w: Math.round(r.width), text: b.textContent.trim()}; }) : [];
      const cs = pre ? getComputedStyle(pre) : {};
      const lh = parseFloat(cs.lineHeight) || 16;
      const cr = card ? card.getBoundingClientRect() : null;
      const fold = document.getElementById("pendingFold"), pb = document.getElementById("pendingBox");
      return {cardH: cr ? Math.round(cr.height) : 0, foldH: fold ? Math.round(fold.getBoundingClientRect().height) : 0,
        pbH: pb ? Math.round(pb.getBoundingClientRect().height) : 0, preStyleH: cs.maxHeight,
        cardW: cr ? Math.round(cr.width) : 0, preH: pre ? Math.round(pre.clientHeight) : 0, lh,
        lines: pre ? pre.clientHeight / lh : 0, btns, btns2, allow: !!card && !!card.querySelector("button.warn"),
        text: card ? card.innerText : ""};
    })()`);
    const shotP2a = await screenshot("p2a-home-900x640.png");
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1400, height: 900, deviceScaleFactor: 1, mobile: false});
    await waitJs(`innerWidth === 1400 && innerHeight === 900`, "P2a 1400x900");
    await sleep(150);
    const p2a1400 = await evalJs(`(() => { const c = document.querySelector('#pendingBox .pendcard[data-name="a1"]');
      const pre = c && c.querySelector("pre"), cs = pre ? getComputedStyle(pre) : {};
      const lh = parseFloat(cs.lineHeight) || 16, cr = c ? c.getBoundingClientRect() : null;
      return {cardW: cr ? Math.round(cr.width) : 0, preH: pre ? Math.round(pre.clientHeight) : 0, lh,
        lines: pre ? pre.clientHeight / lh : 0, allow: !!c && !!c.querySelector("button.warn"),
        btns: c ? [...c.querySelectorAll("button")].map(b => { const r = b.getBoundingClientRect(); return {t: Math.round(r.top), w: Math.round(r.width), text: b.textContent.trim()}; }) : []}; })()`);
    const shotP2a1400 = await screenshot("p2a-home-1400x900.png");
    const rowOk = (list, cw) => list.length >= 2 && Math.max(...list.map(b => b.t)) - Math.min(...list.map(b => b.t)) <= 2 &&
      list.every(b => b.w < cw * 0.7);
    check(p2a.lines >= 4.8 && p2a.preH >= 5 * p2a.lh - 1 && rowOk(p2a.btns, p2a.cardW) && rowOk(p2a.btns2, p2a.cardW) &&
      p2a1400.lines >= 4.8 && p2a1400.preH >= 5 * p2a1400.lh - 1 && rowOk(p2a1400.btns, p2a1400.cardW) &&
      !p2a.allow && !p2a1400.allow && p2a.btns.some(b => b.text.includes("看全")) && p2a.btns2.some(b => b.text.includes("看原始屏幕")) &&
      p2a.btns.every(b => b.text !== "我看过了，允许" && b.text !== "允许") &&
      shotP2a.size > 1000 && shotP2a1400.size > 1000,
      "P2a 900x640/1400x900 待确认卡片按钮横排正常宽度、正文至少露 5 行；未看全时仍不显示允许按钮",
      JSON.stringify({p2a, p2a1400, shotP2a: shotP2a.path, shotP2a1400: shotP2a1400.path}));

    const errs = await evalJs(`window.__browserErrors || []`);
    check(errs.length === 0, "浏览器无脚本异常", JSON.stringify(errs));
  } finally {
    try { ws.close(); } catch (e) {}
    try { server.close(); } catch (e) {}
    try { ch.proc.kill("SIGTERM"); } catch (e) {}
  }
  const passed = checks.filter(x => x.ok).length;
  console.log(`\n${passed}/${checks.length} 项通过`);
  console.log(`SHOTS ${SHOTS}`);
  process.exit(process.exitCode || 0);
}
main().catch(e => { console.error("ERROR", e && e.stack || e); process.exit(1); });
