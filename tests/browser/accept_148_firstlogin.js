// #148 N4/N1 + #414 G1–G5 真 Chrome 验收：向导登录文案（已登录/未登录）、首次使用引导面板（真实屏幕样本与 ask_text 摘录）。
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");

const ROOT = path.resolve(__dirname, "../..");
const HTML = require("./_test_env").panelHtml();
const {testBase, chromePath} = require("./_test_env");
const SAFE_BASE = testBase();
const TMP = fs.mkdtempSync(path.join(SAFE_BASE, "ui-148-"));
const SHOTS = process.env.SHOT_DIR || path.join(SAFE_BASE, "qa-414");
fs.mkdirSync(SHOTS, {recursive: true});
const CHROME = chromePath();
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}
// G4：直接取后端测试里的真实首屏样本和真实 dialog_text 摘录（带 ask_text、st=ask）。
const ONB_PY = fs.readFileSync(path.join(ROOT, "tests/test_newuser_onboard_first_login.py"), "utf8");
function pySample(name) {
  const re = new RegExp("^" + name + ' = """([\\s\\S]*?)"""', "m");
  const m = ONB_PY.match(re);
  if (!m) throw new Error("样本缺失：" + name);
  return m[1];
}
const THEME_TEXT = pySample("THEME");
const SECURITY_TEXT = pySample("SECURITY");
const TRUST_TEXT = pySample("TRUST");
const THEME_REFLOW = THEME_TEXT.replace("Choose the text style that looks best with your terminal",
  "Choose the text style that looks best with\nyour terminal");
const THEME_ASK = " Let's get started.\n Choose the text style that looks best with your terminal\n To change this later, run /theme\n ❯ ✔ Auto (match terminal)\n     Dark mode\n     Light mode\n ↑/↓ to navigate · enter to continue · ctrl+t to disable highlighting";
const SECURITY_ASK = " Security notes:\n 1. Claude can make mistakes.\n    You're responsible for Claude's actions and should always\n    review them, especially when running code.\n 2. Due to prompt injection risks, only use it with code you trust\n    Learn more: https://code.claude.com/docs/en/security\n Press Enter to continue";
function trimScreen(t) {
  const a = String(t || "").replace(/\r/g, "").split("\n");
  while (a.length && !a[0].trim()) a.shift();
  while (a.length && !a[a.length - 1].trim()) a.pop();
  return a.join("\n");
}
// K3：真实抓屏带滚动历史；安全说明框只显示当前这一屏，从 Security notes 开始
const SECURITY_HISTORY = "[hub] start marker\n╭──────────────────────────╮\n│  Welcome to Claude Code  │\n╰──────────────────────────╯\n";
const SECURITY_FULL = SECURITY_HISTORY + SECURITY_TEXT;
const expectedSecurityDisplay = (() => {
  const a = SECURITY_TEXT.replace(/\r/g, "").split("\n");
  let start = 0;
  for (let i = a.length - 1; i >= 0; i--) if (/^\s*Security notes:?\s*$/.test(a[i])) { start = i; break; }
  return trimScreen(a.slice(start).join("\n")).replace(/^[ \t]+/, "");
})();
let LOGGED = true;
let ASK_TEXT_OVERRIDE = "";
let ASK_SIG_OVERRIDE = "";
let ADVANCE_DELAY = 0;
let HOLD_ADVANCE = false;
let QUICK_DELAY = 0;
const ACTS = [];
const ONBOARD = {p1: "", hq: ""};
const SCREEN = {p1: "", hq: ""};
let UNDELIVERED = false;
function agent(pr) {
  const ob = ONBOARD[pr] || "";
  return {name: "boss", boss: true, kind: "claude", provider: "claude", model: "opus", role: "", cwd: "/tmp/" + pr,
    session: "sess-" + pr, st: "ask", status_label: "等你处理", onboard: ob,
    ask_text: ob === "theme" ? THEME_ASK : ob === "security_notes" ? SECURITY_ASK : ASK_TEXT_OVERRIDE,
    ask_choice: "", ask_sig: ASK_SIG_OVERRIDE, pending: "", summary_resumed: false, helper: false, model_error: "", queued: 0,
    switch_unconfirmed: false, switch_suspect: "", stopped: false, quota_recovering: false, running: true, started: true,
    images: true, usage: {status: {}, balance: {available: false, reason: "测试"}}};
}
function stateFor(pr) {
  const a = agent(pr);
  if (UNDELIVERED && pr === "p1") a.undelivered = {count: 1, why: "dialog"};
  return {project: pr, tmux_session: "hub-" + pr, onboard: ONBOARD[pr] || "", agents: [a], tasks: [], log: [],
    running: true, deliverd: true, multi: true, storage_warning: "", usage_thresholds: {ok: 60, warn: 20},
    backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0}};
}
const provider = () => [{id: "claude", name: "Claude（官方登录）", kind: "claude-shell", needs_key: false, has_key: true,
  default_model: "opus", models: ["opus", "sonnet"], tips: "用 Claude 账号：先在终端运行一次 claude 登录；这里不用填接口地址和密钥。"}];
const quick = () => ({recommend: "claude", items: [{id: "claude", name: "Claude", kind: "account", installed: true,
  logged_in: LOGGED, available: LOGGED, needs_cli: "claude", cli_installed: true, has_key: false,
  note: LOGGED ? "已登录，可直接用" : "已安装，点登录"}]});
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
    projects: [{name: "p1", title: "项目一", workdir: "/tmp/p1", pending: 0, statuses: ["idle"], agents: [], boss: "boss"}],
    archived: [], chief: {paused: false, boss: "boss"}, user_unread: 0});
  if (u.pathname === "/api/state") return send(stateFor(u.searchParams.get("project") || "hq"));
  if (u.pathname === "/api/screen") return send({text: SCREEN[u.searchParams.get("project") || "hq"] || "", suggest: ""});
  if (u.pathname === "/api/conversation") return send({available: false, reason: "没有会话记录"});
  if (u.pathname === "/api/pending" || u.pathname === "/api/user_inbox" || u.pathname === "/api/key_request") return send({items: []});
  if (u.pathname === "/api/queued") return send({project: "", name: "", count: 0, items: []});
  if (u.pathname === "/api/providers") return send(provider());
  if (u.pathname === "/api/quickconnect") {
    const reply = () => send(quick());
    if (QUICK_DELAY > 0) { setTimeout(reply, QUICK_DELAY); return; }
    return reply();
  }
  if (u.pathname === "/api/teams") return send([]);
  if (u.pathname === "/api/env") return send({items: []});
  if (u.pathname === "/api/agy-models" || u.pathname === "/api/ollama-models") return send({ok: true, models: []});
  if (u.pathname === "/api/config") return send({config: {tmp_dir: "/tmp/hub-tmp", backup_dir: "/tmp/backup"}, backup_ok: true, backup_dir: ""});
  if (u.pathname === "/api/_acts") return send(ACTS);
  if (u.pathname === "/api/act") {
    let b = ""; req.on("data", d => b += d.toString());
    req.on("end", () => {
      let d = {}; try { d = JSON.parse(b); ACTS.push(d); } catch (e) {}
      if (d.act === "onboard_continue" && ONBOARD[d.project] === d.kind) {
        const advance = () => {
          if (d.kind === "theme") { ONBOARD[d.project] = "security_notes"; SCREEN[d.project] = SECURITY_FULL; }
          else if (d.kind === "security_notes") { ONBOARD[d.project] = ""; SCREEN[d.project] = ""; }
        };
        if (!HOLD_ADVANCE) {
          if (ADVANCE_DELAY > 0) setTimeout(advance, ADVANCE_DELAY); else advance();
        }
        return send({ok: true, msg: "已继续"});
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
const btnInfo = `(() => { const b = document.getElementById("banner"), btn = b.querySelector(".onboard-continue"); if (!btn) return null; const r = btn.getBoundingClientRect(); const m = document.elementFromPoint((r.left+r.right)/2, (r.top+r.bottom)/2); return {text: b.innerText, btn: btn.textContent.trim(), buttons: Array.from(b.querySelectorAll("button")).map(x => x.textContent.trim()), pre: (b.querySelector(".askbox") || {}).textContent || "", inView: r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth, clickable: !!(m && (m===btn || btn.contains(m)))}; })()`;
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
    await waitJs(`typeof META !== "undefined" && META.multi === true`, "首屏加载");
    // H3：QMAP.claude 还没取到时不下结论；取到已登录后刷新
    QUICK_DELAY = 700;
    await evalJs(`openWizard(); true`);
    await waitJs(`document.getElementById("dWizard").open`, "H3 向导打开");
    await sleep(120);
    const h3wUnloaded = await evalJs(`({hint: document.getElementById("wizModelHint").textContent})`);
    await waitJs(`document.getElementById("wizModelHint").textContent.includes("已登录 Claude 账号，可以直接用")`, "已登录向导文案");
    const logged = await evalJs(`({hint: document.getElementById("wizModelHint").textContent, all: document.getElementById("dWizard").innerText})`);
    const shotLogged = await screenshot("n4-wizard-logged-900x640.png");
    check(logged.hint === "已登录 Claude 账号，可以直接用" && !logged.all.includes("先在终端运行") && !logged.all.includes("claude 登录") &&
      shotLogged.size > 1000,
      "N4 已登录 Claude 时向导模型说明为“已登录 Claude 账号，可以直接用”，不再提示终端登录；900x640 截图",
      JSON.stringify({logged, shot: shotLogged.path}));
    await evalJs(`document.getElementById("dWizard").close(); QMAP = {}; true`);
    QUICK_DELAY = 700;
    await evalJs(`openAgent(); true`);
    await waitJs(`document.getElementById("dAgent").open`, "H3 新会话打开");
    await sleep(120);
    const h3aUnloaded = await evalJs(`({hint: document.getElementById("mhint").textContent, show: getComputedStyle(document.getElementById("mConnectBtn")).display !== "none"})`);
    await waitJs(`document.getElementById("mhint").textContent === "已登录 Claude 账号，可以直接用"`, "H3 新会话取到已登录后刷新");
    const h3aLoaded = await evalJs(`({hint: document.getElementById("mhint").textContent, show: getComputedStyle(document.getElementById("mConnectBtn")).display !== "none"})`);
    QUICK_DELAY = 0;
    await evalJs(`document.getElementById("dAgent").close(); true`);
    check(!h3wUnloaded.hint.includes("接入模型") && !h3wUnloaded.hint.includes("连接模型") &&
      !h3aUnloaded.hint.includes("接入模型") && !h3aUnloaded.hint.includes("连接模型") && !h3aUnloaded.show &&
      h3aLoaded.hint === "已登录 Claude 账号，可以直接用" && !h3aLoaded.show,
      "H3 QMAP.claude 未取到前，向导和新会话窗口都不显示未登录提示/按钮；取到已登录后刷新为已登录说明且不显示接入模型按钮",
      JSON.stringify({h3wUnloaded, h3aUnloaded, h3aLoaded}));
    // H4：登录检测延迟 4 秒时，loadProviders 后立刻填厂商下拉框和模型；期间用户改的模型与已填内容不被检测结果覆盖
    LOGGED = true; QUICK_DELAY = 4000;
    await evalJs(`openAgent(); true`);
    await waitJs(`document.getElementById("dAgent").open`, "H4 新会话打开");
    await waitJs(`document.getElementById("aProvider").options.length >= 2 && document.getElementById("aProvider").value === "claude" && document.getElementById("aModelSel").options.length >= 2`, "H4 立刻填好厂商下拉和模型", 3000);
    const h4Immediate = await evalJs(`({providers: [...document.getElementById("aProvider").options].map(o => o.value), models: [...document.getElementById("aModelSel").options].map(o => o.value), hint: document.getElementById("mhint").textContent, btnShow: getComputedStyle(document.getElementById("mConnectBtn")).display !== "none"})`);
    await evalJs(`(() => { const p = document.getElementById("aProvider"); p.value = "claude"; p.dispatchEvent(new Event("change")); const ms = document.getElementById("aModelSel"); ms.value = "sonnet"; ms.dispatchEvent(new Event("change")); document.getElementById("aName").value = "延迟测试会话"; document.getElementById("aCwd").value = "/tmp/delay-cwd"; document.getElementById("aRole").value = "自定义角色"; return true; })()`);
    const h4t0 = Date.now();
    await waitJs(`document.getElementById("mhint").textContent === "已登录 Claude 账号，可以直接用"`, "H4 四秒后检测回来刷新提示", 9000);
    const h4Elapsed = Date.now() - h4t0;
    const h4After = await evalJs(`({provider: document.getElementById("aProvider").value, model: document.getElementById("aModelSel").value, name: document.getElementById("aName").value, cwd: document.getElementById("aCwd").value, role: document.getElementById("aRole").value, hint: document.getElementById("mhint").textContent, btnShow: getComputedStyle(document.getElementById("mConnectBtn")).display !== "none"})`);
    QUICK_DELAY = 0;
    await evalJs(`document.getElementById("dAgent").close(); true`);
    check(h4Immediate.providers.includes("claude") && h4Immediate.providers.includes("shell") && h4Immediate.models.includes("opus") && h4Immediate.models.includes("sonnet") &&
      !h4Immediate.hint.includes("接入模型") && !h4Immediate.btnShow && h4Elapsed >= 3600 && h4After.provider === "claude" && h4After.model === "sonnet" &&
      h4After.name === "延迟测试会话" && h4After.cwd === "/tmp/delay-cwd" && h4After.role === "自定义角色" && h4After.hint === "已登录 Claude 账号，可以直接用" && !h4After.btnShow,
      "H4 登录检测延迟 4 秒：loadProviders 后立刻填好厂商下拉框和模型，不等检测；期间用户改的模型/名称/目录/角色不被覆盖，检测回来只刷新提示与按钮",
      JSON.stringify({h4Immediate, h4Elapsed, h4After}));
    // H4：窗口已关或重新打开时丢弃旧的登录检测结果
    LOGGED = false; QUICK_DELAY = 900;
    await evalJs(`openAgent(); true`);
    await waitJs(`document.getElementById("dAgent").open && document.getElementById("aProvider").options.length >= 2`, "旧检测窗口打开");
    await sleep(100);
    await evalJs(`document.getElementById("dAgent").close(); true`);
    LOGGED = true; QUICK_DELAY = 300;
    await evalJs(`openAgent(); true`);
    await waitJs(`document.getElementById("mhint").textContent === "已登录 Claude 账号，可以直接用"`, "重开后新检测结果", 3000);
    await sleep(950);
    const h4Stale = await evalJs(`({hint: document.getElementById("mhint").textContent, btnShow: getComputedStyle(document.getElementById("mConnectBtn")).display !== "none", qmap: !!(QMAP.claude && (QMAP.claude.logged_in || QMAP.claude.available))})`);
    QUICK_DELAY = 0;
    await evalJs(`document.getElementById("dAgent").close(); true`);
    check(h4Stale.hint === "已登录 Claude 账号，可以直接用" && !h4Stale.btnShow && h4Stale.qmap,
      "H4 窗口关闭或重新打开后丢弃旧的登录检测结果，不闪回未登录提示",
      JSON.stringify(h4Stale));
    LOGGED = false;
    await evalJs(`(async () => { await refreshQuickMap(); await openAgent(); return true; })()`);
    await waitJs(`document.getElementById("dAgent").open && document.getElementById("mhint").textContent === "点“接入模型”登录"`, "未登录登录文案");
    const unlogged = await evalJs(`({hint: document.getElementById("mhint").textContent, all: document.getElementById("dAgent").innerText,
      select: document.getElementById("aProvider").value, btn: (() => { const b = document.getElementById("mConnectBtn"); const r = b.getBoundingClientRect(); return {show: getComputedStyle(b).display !== "none", text: b.textContent.trim(), w: r.width, h: r.height}; })()})`);
    const shotUnlogged = await screenshot("n4-unlogged-900x640.png");
    await evalJs(`document.getElementById("mConnectBtn").click(); true`);
    await waitJs(`document.getElementById("dQuick").open && document.getElementById("qList").innerText.includes("Claude")`, "未登录点接入模型打开登录入口");
    const quickOpen = await evalJs(`({open: document.getElementById("dQuick").open, text: document.getElementById("qList").innerText})`);
    await evalJs(`document.getElementById("dQuick").close(); document.getElementById("dAgent").close(); true`);
    check(unlogged.hint === "点“接入模型”登录" && unlogged.select === "claude" && unlogged.btn.show &&
      unlogged.btn.text === "接入模型" && unlogged.btn.w > 10 && unlogged.btn.h > 10 &&
      !unlogged.all.includes("先在终端运行") && !unlogged.all.includes("claude 登录") && shotUnlogged.size > 1000 &&
      quickOpen.open && quickOpen.text.includes("Claude"),
      "N4/G3 未登录 Claude 时提示为“点“接入模型”登录”且窗口里有可点的「接入模型」按钮，点了打开登录入口；900x640 截图",
      JSON.stringify({unlogged, quickOpen, shot: shotUnlogged.path}));
    // ===== N1/G1/G2/G4/G5：项目页首次使用引导（真实样本 + ask_text 摘录 + st=ask） =====
    ONBOARD.p1 = "theme"; SCREEN.p1 = THEME_TEXT; ADVANCE_DELAY = 1500;
    await evalJs(`location.hash = "#/p/p1"; true`);
    await waitJs(`S && S.project === "p1" && !!document.querySelector("#banner .onboard-continue[data-kind='theme']")`, "项目主题引导");
    const n1t = await evalJs(btnInfo);
    const shotN1Theme = await screenshot("n1-project-theme-900x640.png");
    // G4：终端重排改变整屏文字（不再等于 ask_text 摘录），第一次点击仍须成功
    SCREEN.p1 = THEME_REFLOW;
    const g1Theme = await evalJs(`({ask: S.agents[0].ask_text, st: S.agents[0].st})`);
    const beforeTheme = ACTS.filter(a => a.act === "onboard_continue" && a.project === "p1" && a.kind === "theme").length;
    await evalJs(`(() => { const b = document.querySelector("#banner .onboard-continue"); b.click(); b.click(); return true; })()`);
    await waitJs(`document.getElementById("toast").textContent.includes("已继续")`, "主题继续成功提示");
    await sleep(150);
    const g2Hide = await evalJs(`(() => { const b = document.getElementById("banner"); return {display: getComputedStyle(b).display, hasBtn: !!b.querySelector(".onboard-continue"), state: S.onboard}; })()`);
    const themeActs = ACTS.filter(a => a.act === "onboard_continue" && a.project === "p1" && a.kind === "theme");
    check(n1t && n1t.text.includes("Claude Code 第一次使用，还差几步") && n1t.btn === "用默认主题继续" && n1t.inView && n1t.clickable &&
      n1t.buttons.includes("用默认主题继续") && !n1t.buttons.some(x => /允许|拒绝/.test(x)) &&
      THEME_REFLOW !== THEME_TEXT && g1Theme.ask !== THEME_REFLOW && g1Theme.st === "ask" && themeActs.length - beforeTheme === 1 &&
      shotN1Theme.size > 1000,
      "N1/G1/G4/G5 项目主题屏用真实样本与 ask_text 摘录(st=ask)：引导条原文、只有继续按钮；画面重排后第一次点击成功；900x640 可见可点",
      JSON.stringify({n1t, g1Theme: {st: g1Theme.st, askHead: g1Theme.ask.slice(0, 30), screenHead: THEME_REFLOW.slice(0, 30)}, themeActs, shot: shotN1Theme.path}));
    check(g2Hide.display === "none" && !g2Hide.hasBtn && g2Hide.state === "theme" && themeActs.length - beforeTheme === 1,
      "G2 后端返回成功后立即收起引导条（旧状态还在时也不露出、不重复发回车）；连点只发一次",
      JSON.stringify({g2Hide, beforeTheme, acts: themeActs.length}));
    await waitJs(`!!document.querySelector("#banner .onboard-continue[data-kind='security_notes']") && document.getElementById("banner").innerText.includes("Security notes")`, "安全说明引导显示当前屏原文", 10000);
    const n1s = await evalJs(btnInfo);
    const n1sExtra = await evalJs(`({ask: S.agents[0].ask_text, ob: S.agents[0].onboard, st: S.agents[0].st})`);
    const k3p = await evalJs(`(() => { const pre = document.querySelector("#banner .askbox"), r = pre.getBoundingClientRect(); return {scrollH: pre.scrollHeight, clientH: pre.clientHeight, expand: !!document.querySelector("#banner .expandText"), top: r.top, bottom: r.bottom}; })()`);
    const shotN1Sec = await screenshot("n1-project-security-900x640.png");
    check(n1s && n1s.text.includes("Claude Code 第一次使用，还差几步") && n1s.btn === "我看过了，继续" && n1s.inView && n1s.clickable &&
      n1s.pre === expectedSecurityDisplay && n1s.pre.startsWith("Security notes:") &&
      !n1s.pre.includes("[hub] start marker") && !n1s.pre.includes("Welcome to Claude Code") &&
      !n1s.pre.startsWith("\n") && !n1s.pre.endsWith("\n") &&
      n1sExtra.st === "ask" && n1sExtra.ob === "security_notes" && !n1sExtra.ask.includes("Welcome to Claude Code") &&
      n1s.buttons.includes("我看过了，继续") && !n1s.buttons.some(x => /允许|拒绝/.test(x)) &&
      !k3p.expand && k3p.scrollH <= k3p.clientH + 1 && k3p.top >= 0 && k3p.bottom <= 640 &&
      !(await evalJs(`!!document.querySelector("#banner [data-act='approve'], #banner [data-act='deny'], #banner .askrawallow")`)) && shotN1Sec.size > 1000,
      "N1/G1/G4/G5/K3 安全说明屏只显示当前屏（从 Security notes 开始，不带滚动历史/欢迎图案，不折叠），引导条只有“我看过了，继续”，同屏不出现允许/拒绝；900x640 截图",
      JSON.stringify({n1s: {...n1s, pre: n1s.pre.slice(0, 80)}, k3p, n1sExtra: {st: n1sExtra.st, ob: n1sExtra.ob, askHead: n1sExtra.ask.slice(0, 40)}, shot: shotN1Sec.path}));
    // G1：状态里的 onboard 已变（会话/项目/步骤不一致）时不发回车并提示
    const beforeBad = ACTS.filter(a => a.act === "onboard_continue").length;
    await evalJs(`document.getElementById("toast").textContent = ""; S.onboard = ""; S.agents[0].onboard = ""; document.querySelector("#banner .onboard-continue").click(); true`);
    await waitJs(`document.getElementById("toast").textContent.includes("这一步已经变了")`, "状态变化提示");
    await sleep(100);
    const badState = await evalJs(`({btn: !!document.querySelector("#banner .onboard-continue[data-kind='security_notes']")})`);
    const afterBad = ACTS.filter(a => a.act === "onboard_continue").length;
    await evalJs(`S.onboard = "security_notes"; S.agents[0].onboard = "security_notes"; true`);
    check(afterBad === beforeBad && badState.btn,
      "G1 前端只复核项目/会话/最新 onboard 状态：状态变了不发 onboard_continue 并提示，引导条保留",
      JSON.stringify({beforeBad, afterBad, badState}));
    ADVANCE_DELAY = 400;
    await evalJs(`(() => { const b = document.querySelector("#banner .onboard-continue"); b.click(); b.click(); return true; })()`);
    await waitJs(`S && !S.onboard && !document.querySelector("#banner .onboard-continue")`, "安全说明继续完成", 10000);
    const secActs = ACTS.filter(a => a.act === "onboard_continue" && a.project === "p1" && a.kind === "security_notes");
    check(secActs.length === 1 && secActs[0].name === "boss",
      "G1/G2 安全说明继续成功且连点只发一次 onboard_continue（安全说明）",
      JSON.stringify({secActs}));
    // H2：成功后最多隐藏 6 秒；回车没生效、状态仍是同一屏时重新显示按钮
    HOLD_ADVANCE = true; ONBOARD.p1 = "security_notes"; SCREEN.p1 = SECURITY_FULL;
    await evalJs(`(async () => { await refresh(); drawHead(); return true; })()`);
    await waitJs(`!!document.querySelector("#banner .onboard-continue[data-kind='security_notes']") && document.getElementById("banner").innerText.includes("Security notes")`, "H2 安全说明引导出现");
    const h2Before = ACTS.filter(a => a.act === "onboard_continue" && a.project === "p1" && a.kind === "security_notes").length;
    const h2t0 = Date.now();
    await evalJs(`document.getElementById("toast").textContent = ""; document.querySelector("#banner .onboard-continue").click(); true`);
    await waitJs(`document.getElementById("toast").textContent.includes("已继续")`, "H2 首次继续成功");
    await sleep(150);
    const h2Hidden = await evalJs(`(() => { const b = document.getElementById("banner"); return {display: getComputedStyle(b).display, hasBtn: !!b.querySelector(".onboard-continue"), state: S.onboard}; })()`);
    await waitJs(`!!document.querySelector("#banner .onboard-continue[data-kind='security_notes']")`, "H2 六秒后同一屏重新显示", 8500);
    const h2Elapsed = Date.now() - h2t0;
    const h2Acts = ACTS.filter(a => a.act === "onboard_continue" && a.project === "p1" && a.kind === "security_notes").length;
    check(h2Hidden.display === "none" && !h2Hidden.hasBtn && h2Hidden.state === "security_notes" &&
      h2Acts - h2Before === 1 && h2Elapsed >= 5600 && h2Elapsed <= 7500,
      "H2 成功后先收起引导条；回车没生效、状态仍是同一屏时最多隐藏 6 秒后重新显示按钮",
      JSON.stringify({h2Hidden, h2Elapsed, before: h2Before, after: h2Acts}));
    HOLD_ADVANCE = false; ONBOARD.p1 = ""; SCREEN.p1 = "";
    await evalJs(`(async () => { await refresh(); drawHead(); return true; })()`);
    // 排队消息文案：标签页只写 N 条未送达，整句放引导条
    ONBOARD.p1 = "theme"; SCREEN.p1 = THEME_TEXT; UNDELIVERED = true;
    await evalJs(`(async () => { await refresh(); drawTabs(); return true; })()`);
    await waitJs(`!!document.querySelector("#tabs .undelivered") && document.querySelector("#tabs .undelivered").textContent === "1 条未送达" && document.getElementById("banner").innerText.includes("1 条消息已排队，设置完成后会自动发出")`, "K2 排队消息标签与引导条文案");
    const qmark = await evalJs(`({text: document.querySelector("#tabs .undelivered").textContent, title: document.querySelector("#tabs .undelivered").title, guide: document.getElementById("banner").innerText, tabName: (document.querySelector("#tabs .tabname") || {}).textContent || "", scrollW: document.getElementById("tabs").scrollWidth, clientW: document.getElementById("tabs").clientWidth})`);
    check(qmark.text === "1 条未送达" && !qmark.text.includes("设置完成后") && qmark.title.includes("设置完成后会自动发出") &&
      qmark.guide.includes("1 条消息已排队，设置完成后会自动发出") && qmark.tabName === "总管" && qmark.scrollW <= qmark.clientW + 1,
      "K2/N1 首次设置期间有排队消息时标签页只写“1 条未送达”（不挤会话名、不横向滚动），整句放进引导条", JSON.stringify(qmark));
    UNDELIVERED = false; ONBOARD.p1 = ""; SCREEN.p1 = "";
    // 首页总管安全说明引导
    ADVANCE_DELAY = 0;
    ONBOARD.hq = "security_notes"; SCREEN.hq = SECURITY_FULL;
    await evalJs(`location.hash = "#/"; true`);
    await waitJs(`HOME_VIEW === true && !!document.querySelector("#hqBanner .onboard-continue[data-kind='security_notes']") && ((document.querySelector("#hqBanner .askbox") || {}).textContent || "") === ${JSON.stringify(expectedSecurityDisplay)}`, "首页总管安全说明引导当前屏原文");
    const n1h = await evalJs(`(() => { const b = document.getElementById("hqBanner"), btn = b.querySelector(".onboard-continue"); const r = btn.getBoundingClientRect(); const m = document.elementFromPoint((r.left+r.right)/2, (r.top+r.bottom)/2); return {text: b.innerText, btn: btn.textContent.trim(), buttons: Array.from(b.querySelectorAll("button")).map(x => x.textContent.trim()), inView: r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth, clickable: !!(m && (m===btn || btn.contains(m))), expand: !!b.querySelector(".expandText")}; })()`);
    const shotN1Home = await screenshot("n1-home-security-900x640.png");
    // K1 复现：按下后状态刷新一次（重画引导条）再松开，第一次点击不能丢
    const k1pos = await evalJs(`(() => { const b = document.querySelector("#hqBanner .onboard-continue"); const r = b.getBoundingClientRect(); return {x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2}; })()`);
    await cmd("Input.dispatchMouseEvent", {type: "mousePressed", x: k1pos.x, y: k1pos.y, button: "left", buttons: 1, clickCount: 1});
    await evalJs(`(async () => { await refreshHqState(); renderHqBanner(); return true; })()`);
    await sleep(60);
    await cmd("Input.dispatchMouseEvent", {type: "mouseReleased", x: k1pos.x, y: k1pos.y, button: "left", buttons: 0, clickCount: 1});
    await waitJs(`!document.querySelector("#hqBanner .onboard-continue")`, "K1 首页安全说明按下后刷新再松开仍继续完成", 2500);
    const hqActs = ACTS.filter(a => a.act === "onboard_continue" && a.project === "hq" && a.kind === "security_notes");
    check(n1h.text.includes("Claude Code 第一次使用，还差几步") && n1h.text.includes("Security notes") &&
      !n1h.text.includes("[hub] start marker") && !n1h.text.includes("Welcome to Claude Code") &&
      n1h.btn === "我看过了，继续" && n1h.buttons.includes("我看过了，继续") && !n1h.buttons.some(x => /允许|拒绝/.test(x)) &&
      n1h.inView && n1h.clickable && !n1h.expand && hqActs.length === 1 && shotN1Home.size > 1000,
      "N1/G1/G3/G5/K1/K3 首页总管首次使用引导：只显示安全说明当前屏（无滚动历史/欢迎图案、无看全），只有“我看过了，继续”按钮、无允许/拒绝；按下后刷新再松开第一次点击仍成功；900x640 截图",
      JSON.stringify({n1h: {...n1h, text: n1h.text.slice(0, 120)}, hqActs, shot: shotN1Home.path}));
    // K1：同类的信任/允许确认条，按下后刷新一次再松开也不能丢点击
    ONBOARD.p1 = ""; ONBOARD.hq = ""; SCREEN.p1 = ""; ASK_TEXT_OVERRIDE = TRUST_TEXT; ASK_SIG_OVERRIDE = "trust-sig-1";
    await evalJs(`location.hash = "#/p/p1"; true`);
    await waitJs(`!HOME_VIEW && !!document.querySelector("#banner [data-act='approve']")`, "K1 信任确认条出现");
    const k1pos2 = await evalJs(`(() => { const b = document.querySelector("#banner [data-act='approve']"); const r = b.getBoundingClientRect(); return {x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2, text: b.textContent.trim()}; })()`);
    const beforeApprove = ACTS.filter(a => a.act === "approve" && a.project === "p1").length;
    await cmd("Input.dispatchMouseEvent", {type: "mousePressed", x: k1pos2.x, y: k1pos2.y, button: "left", buttons: 1, clickCount: 1});
    await evalJs(`(async () => { await refresh(); drawHead(); return true; })()`);
    await sleep(60);
    await cmd("Input.dispatchMouseEvent", {type: "mouseReleased", x: k1pos2.x, y: k1pos2.y, button: "left", buttons: 0, clickCount: 1});
    await waitJs(`!document.getElementById("banner").innerText.includes("信任此文件夹") || document.getElementById("banner").textContent.includes("信任此文件夹")`, "K1 信任确认条刷新后仍存在", 1000);
    await sleep(250);
    const afterApprove = ACTS.filter(a => a.act === "approve" && a.project === "p1").length;
    ASK_TEXT_OVERRIDE = ""; ASK_SIG_OVERRIDE = "";
    check(k1pos2.text === "信任此文件夹" && afterApprove - beforeApprove === 1,
      "K1 同类的信任/允许确认条按下后刷新一次再松开仍能点中（内容未变不重写 innerHTML）",
      JSON.stringify({k1pos2, beforeApprove, afterApprove}));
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
