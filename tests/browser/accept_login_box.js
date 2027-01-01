// #396 登录框：真实 Chrome 验证登录画面里的 https 链接按钮在 460px 框内完整可见且能点到，并截图
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");

const ROOT = path.resolve(__dirname, "../..");
const env = require("./_test_env");
const HTML = env.panelHtml();
const SAFE_BASE = env.testBase();
const CHROME = env.chromePath();
const TMP = fs.mkdtempSync(path.join(SAFE_BASE, "ui-login-box-"));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}

const LOGIN_URL = "https://claude.ai/oauth/authorize?client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e&response_type=code&redirect_uri=https%3A%2F%2Fconsole.anthropic.com%2Foauth%2Fcode%2Fcallback&scope=org%3Acreate_api_key+user%3Aprofile+user%3Ainference&code=true&state=abcdef1234567890";
// 真机 claude auth login 的四行真实输出格式
const CLAUDE_LOGIN_TEXT = "Opening browser to sign in…\nIf the browser didn't open, visit:\n" + LOGIN_URL + "\nPaste code here if prompted >";

const provider = (id, name, extra) => Object.assign({id, name, kind: id === "claude" ? "account" : "api", needs_key: id !== "claude", has_key: true, models: []}, extra || {});
const PROJECTS = [
  {name: "hq", title: "大总管", status: "active", boss: "boss", agents: 1, online: 1, tasks: {}, quota: 0, workdir: "/mock/hq"},
  {name: "p1", title: "我的项目", status: "active", boss: "boss", agents: 1, online: 1, tasks: {}, quota: 0, workdir: "/mock/p1"}
];
const LOGIN_ACTS = [];
const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1");
  const send = o => { res.writeHead(200, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}); res.end(JSON.stringify(o)); };
  if (u.pathname === "/") { res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"}); return res.end(HTML); }
  if (u.pathname === "/api/projects") return send({multi: true, project: "hq", projects: PROJECTS, backup_ok: true, backup_dir: "", storage_warning: "", config: {},
    chief: {paused: true, boss: "boss", label: "", running: false, default_paused: true, manual_paused: false}, chief_hint: {show: false, dismissed: false}, user_unread: 0});
  if (u.pathname === "/api/sidebar") return send({multi: true, project: "hq", deliverd: true,
    hq: {name: "hq", title: "大总管", workdir: "/mock/hq", pending: 0, statuses: ["off"], agents: [], boss: "boss"},
    projects: [{name: "p1", title: "我的项目", workdir: "/mock/p1", pending: 0, statuses: ["idle"], agents: [], boss: "boss", online: 0, agents_count: 0, tasks: {}}],
    archived: [], chief: {paused: true, boss: "boss"}, chief_hint: {show: false, dismissed: false}, user_unread: 0});
  if (u.pathname === "/api/state") return send({project: "hq", agents: [], tasks: [], log: [], running: true, deliverd: true, multi: true,
    storage_warning: "", usage_thresholds: {ok: 60, warn: 20}, backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0}, user_unread: 0});
  if (u.pathname === "/api/screen") return send({text: "", suggest: ""});
  if (u.pathname === "/api/conversation") return send({available: false, reason: "没有会话记录"});
  if (u.pathname === "/api/pending" || u.pathname === "/api/user_inbox" || u.pathname === "/api/key_request") return send({items: []});
  if (u.pathname === "/api/queued") return send({project: "", name: "", count: 0, items: []});
  if (u.pathname === "/api/providers") return send([provider("claude", "Claude（官方登录）", {has_key: true})]);
  if (u.pathname === "/api/quickconnect") return send({recommend: "claude", items: [{id: "claude", name: "Claude", kind: "account", installed: true, logged_in: true, available: true, needs_cli: "claude", cli_installed: true}]});
  if (u.pathname === "/api/agy-models" || u.pathname === "/api/ollama-models") return send({ok: true, models: []});
  if (u.pathname === "/api/teams") return send([]);
  if (u.pathname === "/api/env") return send({items: []});
  if (u.pathname === "/api/config") return send({config: {tmp_dir: "/tmp/hub-tmp"}, backup_ok: true, backup_dir: ""});
  if (u.pathname === "/api/act") {
    let body = ""; req.on("data", d => body += d.toString());
    req.on("end", () => { let d = {}; try { d = JSON.parse(body); } catch (e) {} LOGIN_ACTS.push(d); send({ok: true, msg: "授权码已提交"}); });
    return;
  }
  if (u.pathname === "/api/_acts") return send(LOGIN_ACTS);
  res.writeHead(404, {"Content-Type": "application/json"}); res.end("{}");
});

async function main() {
  await new Promise(r => server.listen(0, "127.0.0.1", r));
  const BASE = "http://127.0.0.1:" + server.address().port;
  const userDir = fs.mkdtempSync(path.join(TMP, "chrome-"));
  const proc = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
    "--use-mock-keychain", "--password-store=basic", "--remote-debugging-port=0", "--user-data-dir=" + userDir, "about:blank"], {stdio: ["ignore", "ignore", "pipe"]});
  const portFile = path.join(userDir, "DevToolsActivePort");
  let port = "";
  for (let i = 0; i < 100 && !port; i++) {
    if (fs.existsSync(portFile)) port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim();
    if (!port) await sleep(100);
  }
  if (!port) throw new Error("Chrome DevTools 端口没出来");
  const t = await (await fetch("http://127.0.0.1:" + port + "/json/new?about:blank", {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let id = 0; const pending = {};
  ws.onmessage = e => { const m = JSON.parse(e.data); if (pending[m.id]) { const r = pending[m.id]; delete pending[m.id]; r(m); } };
  const cmd = (method, params = {}) => new Promise(res => { pending[++id] = res; ws.send(JSON.stringify({id, method, params})); });
  const evalJs = async expr => {
    const r = await cmd("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
    if (r.result && r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "JS 异常");
    return r.result && r.result.result ? r.result.result.value : undefined;
  };
  const wait = async (expr, ms = 8000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { if (await evalJs(expr)) return true; } catch (e) {} await sleep(100); }
    throw new Error("等待超时：" + expr);
  };
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 760, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.navigate", {url: BASE + "/#token=testtoken"});
    await wait(`typeof META !== "undefined" && META.projects && META.projects.length === 2`);
    await evalJs(`(() => {
      document.querySelectorAll("dialog[open]").forEach(d => d.close());
      window.__opened = [];
      window.open = function(u, t, f) { window.__opened.push([u, t, f]); return null; };
      quickLoginId = "claude";
      document.getElementById("loginName").textContent = "claude";
      renderLoginScreen(${JSON.stringify(CLAUDE_LOGIN_TEXT)});
      document.getElementById("loginCodeRow").style.display = "block";
      document.getElementById("dLogin").showModal();
      return true;
    })()`);
    await wait(`document.getElementById("dLogin").open && !!document.querySelector("#loginScreen button.login-link")`);
    const m = await evalJs(`(() => {
      const dlg = document.getElementById("dLogin"), scr = document.getElementById("loginScreen");
      const btn = scr.querySelector("button.login-link"), raw = scr.querySelector(".login-raw");
      const dr = dlg.getBoundingClientRect(), sr = scr.getBoundingClientRect(), br = btn.getBoundingClientRect();
      const cx = br.left + br.width / 2, cy = br.top + br.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      return {dialogW: dr.width, dialogH: dr.height, scr: {l: sr.left, r: sr.right, t: sr.top, b: sr.bottom, sw: scr.scrollWidth, cw: scr.clientWidth, sh: scr.scrollHeight, ch: scr.clientHeight},
        btn: {l: br.left, r: br.right, t: br.top, b: br.bottom, w: br.width, h: br.height, text: btn.textContent, url: btn.dataset.url, cx, cy},
        hitBtn: !!(hit && (hit === btn || btn.contains(hit))), hitTag: hit ? hit.tagName + "." + hit.className : "",
        rawWrap: raw.scrollWidth <= raw.clientWidth + 1, rawRect: {w: raw.getBoundingClientRect().width, h: raw.getBoundingClientRect().height},
        win: {w: window.innerWidth, h: window.innerHeight}, vw: innerWidth, vh: innerHeight};
    })()`);
    const okSize = m.dialogW <= 461 && m.dialogW >= 400 && m.btn.w > 40 && m.btn.h > 10;
    const okInside = m.btn.l >= m.scr.l - 0.5 && m.btn.r <= m.scr.r + 0.5 && m.btn.t >= m.scr.t - 0.5 && m.btn.b <= m.scr.b + 0.5 &&
      m.btn.l >= 0 && m.btn.t >= 0 && m.btn.r <= m.win.w && m.btn.b <= m.win.h && m.btn.b <= m.dialogH + 40;
    check(okSize, "登录框宽 460px 内，链接按钮有正常尺寸", JSON.stringify({w: m.dialogW, btn: m.btn}));
    check(okInside && m.rawWrap && m.scr.sw <= m.scr.cw + 1 && m.scr.sh <= m.scr.ch + 1,
      "长登录网址在 460px 框内自动换行；按钮在文字下方单独一行、在画面可见区域内不被裁掉",
      JSON.stringify({scr: m.scr, btn: m.btn, rawWrap: m.rawWrap, rawRect: m.rawRect}));
    check(m.hitBtn, "按钮中心 elementFromPoint 命中按钮本身（可点到，不被遮挡）", JSON.stringify({hit: m.hitTag, btn: m.btn}));
    // 真实鼠标点击按钮中心
    await cmd("Input.dispatchMouseEvent", {type: "mousePressed", x: m.btn.cx, y: m.btn.cy, button: "left", clickCount: 1});
    await cmd("Input.dispatchMouseEvent", {type: "mouseReleased", x: m.btn.cx, y: m.btn.cy, button: "left", clickCount: 1});
    await sleep(200);
    const opened = await evalJs(`window.__opened`);
    check(Array.isArray(opened) && opened.length === 1 && opened[0][0] === LOGIN_URL && opened[0][1] === "_blank" && opened[0][2] === "noopener",
      "真实点击按钮会在新窗口打开 https 登录链接", JSON.stringify(opened));
    const dir = path.join(SAFE_BASE, "glm-r396-shots");
    fs.mkdirSync(dir, {recursive: true});
    const shotPath = path.join(dir, "login-box.png");
    const shot = await cmd("Page.captureScreenshot", {format: "png"});
    fs.writeFileSync(shotPath, Buffer.from(shot.result.data, "base64"));
    console.log("SHOT  " + shotPath);
    // U3：Esc、自动 close、按钮关闭都要清掉授权码、画面文字、链接和错误
    const dirty = `(() => { const s = document.getElementById("loginScreen"); s.innerHTML = '<div class="login-raw">secret url</div><div class="login-links"><button class="login-link">x</button></div>';
      document.getElementById("loginCodeInput").value = "secret-code-123"; document.getElementById("loginCodeErr").textContent = "secret err";
      document.getElementById("loginName").textContent = "claude"; document.getElementById("loginCodeRow").style.display = "block"; return true; })()`;
    const dump = `({open: document.getElementById("dLogin").open, input: document.getElementById("loginCodeInput").value,
      err: document.getElementById("loginCodeErr").textContent, screen: document.getElementById("loginScreen").innerHTML,
      links: document.querySelectorAll("#loginScreen .login-link").length, row: document.getElementById("loginCodeRow").style.display})`;
    const waitClean = async (ms = 1500) => {
      const end = Date.now() + ms;
      let last = null;
      while (Date.now() < end) {
        last = await evalJs(dump);
        if (!last.open && last.input === "" && last.err === "" && last.screen === "" && last.links === 0 && last.row === "none") return last;
        await sleep(30);
      }
      return last;
    };
    await evalJs(dirty);
    await cmd("Input.dispatchKeyEvent", {type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
    await cmd("Input.dispatchKeyEvent", {type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
    const escClosed = await waitClean();
    check(!escClosed.open && escClosed.input === "" && escClosed.err === "" && escClosed.screen === "" && escClosed.links === 0 && escClosed.row === "none",
      "Esc 关登录框也会清空授权码、画面文字、链接和错误", JSON.stringify(escClosed));
    await evalJs(`(() => { document.getElementById("dLogin").showModal(); return true; })()`);
    await evalJs(dirty);
    await evalJs(`document.getElementById("dLogin").close(); true`);
    const autoClosed = await waitClean();
    await evalJs(`(() => { document.getElementById("dLogin").showModal(); return true; })()`);
    await evalJs(dirty);
    await evalJs(`document.querySelector('#dLogin button[onclick="closeLogin()"]').click(); true`);
    const btnClosed = await waitClean();
    check([autoClosed, btnClosed].every(x => !x.open && x.input === "" && x.err === "" && x.screen === "" && x.links === 0 && x.row === "none"),
      "自动关闭和按钮关闭登录框同样清空所有敏感输入", JSON.stringify({autoClosed, btnClosed}));
    // N3：授权码输入框禁止自动大写/纠错/拼写，回车提交原样小写授权码
    await cmd("Emulation.setDeviceMetricsOverride", {width: 900, height: 640, deviceScaleFactor: 1, mobile: false});
    await sleep(120);
    const n3 = await evalJs(`(() => {
      const inp = document.getElementById("loginCodeInput");
      document.querySelectorAll("dialog[open]").forEach(d => d.close());
      loginSeq = 20; loginSession = {seq: 20, id: "claude", project: "hq"}; quickLoginId = "claude";
      document.getElementById("loginName").textContent = "claude";
      renderLoginScreen(${JSON.stringify(CLAUDE_LOGIN_TEXT)});
      document.getElementById("loginCodeRow").style.display = "block";
      const errEl = document.getElementById("loginCodeErr"); if (errEl) errEl.textContent = "";
      inp.value = "wrong-code"; document.getElementById("dLogin").showModal(); inp.focus();
      const b = inp.getBoundingClientRect(), bb = document.getElementById("loginCodeBtn").getBoundingClientRect();
      return {auto: inp.getAttribute("autocapitalize"), corr: inp.getAttribute("autocorrect"), spell: inp.getAttribute("spellcheck"),
        val: inp.value, inView: b.top >= 0 && b.bottom <= innerHeight && b.left >= 0 && b.right <= innerWidth,
        btnInView: bb.top >= 0 && bb.bottom <= innerHeight && bb.left >= 0 && bb.right <= innerWidth};
    })()`);
    const dirN3 = path.join(SAFE_BASE, "glm-r396-shots");
    fs.mkdirSync(dirN3, {recursive: true});
    const shotN3 = path.join(dirN3, "login-box-900x640.png");
    const capN3 = await cmd("Page.captureScreenshot", {format: "png"});
    fs.writeFileSync(shotN3, Buffer.from(capN3.result.data, "base64"));
    await cmd("Input.dispatchKeyEvent", {type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13});
    await cmd("Input.dispatchKeyEvent", {type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13});
    let n3acts = [];
    for (let i = 0; i < 40; i++) { n3acts = await (await fetch(BASE + "/api/_acts")).json(); if (n3acts.some(a => a.act === "login_input" && a.text === "wrong-code")) break; await sleep(50); }
    const n3inp = await evalJs(`({val: document.getElementById("loginCodeInput").value, open: document.getElementById("dLogin").open})`);
    check(n3.auto === "off" && n3.corr === "off" && n3.spell === "false" && n3.val === "wrong-code" &&
      n3.inView && n3.btnInView &&
      n3acts.some(a => a.act === "login_input" && a.text === "wrong-code" && a.project === "hq") && n3inp.val === "",
      "N3 授权码输入框禁止自动大写/纠错/拼写，回车提交原样小写授权码；900x640 可见", JSON.stringify({n3, n3acts, n3inp, shot: shotN3}));
    // X1：取屏、检测、提交授权码都带发起登录时的项目；关快速接入作废登录
    const x1 = await evalJs(`(async () => {
      const log = [], realFetch = window.fetch;
      window.fetch = async (u, o) => { let body = null; try { body = o && o.body ? JSON.parse(o.body) : null; } catch (e) {}
        log.push({u: String(u), body}); return new Response(JSON.stringify({ok: true, msg: "启动登录"}), {status: 200, headers: {"Content-Type": "application/json"}}); };
      try {
        document.querySelectorAll("dialog[open]").forEach(d => d.close());
        META = {multi: true, project: "pA", projects: [{name: "pA", title: "A"}, {name: "pB", title: "B"}]};
        CUR_PROJECT = "pA"; loginSeq = 1; loginSession = {seq: 1, id: "claude", project: "pA"}; quickLoginId = "claude"; loginInputSupport = null;
        document.getElementById("dLogin").showModal();
        document.getElementById("loginCodeInput").value = "code-xyz";
        await submitLoginCode();
        CUR_PROJECT = "pB";
        await loginTick("claude", 1);
        loginSeq = 5; loginSession = {seq: 5, id: "claude", project: "pA"}; quickLoginId = "claude";
        document.getElementById("dQuick").showModal(); document.getElementById("dQuick").close();
        for (let i = 0; i < 100 && (loginSession || document.getElementById("dLogin").open || document.getElementById("dQuick").open); i++) await new Promise(r => setTimeout(r, 30));  // 关闭事件异步到达，忙时不止 80 毫秒
        return {log, session: loginSession, loginOpen: document.getElementById("dLogin").open, quickOpen: document.getElementById("dQuick").open};
      } finally { window.fetch = realFetch; }
    })()`);
    const x1Urls = x1.log.map(r => r.u);
    check(x1.log.some(r => r.body && r.body.act === "login_input" && r.body.project === "pA" && r.body.text === "code-xyz") &&
      x1Urls.some(u => u.startsWith("/api/screen?project=pA&name=_login-claude")) &&
      x1Urls.some(u => u === "/api/providers?project=pA") && x1Urls.some(u => u === "/api/quickconnect?project=pA") &&
      x1.session === null && !x1.loginOpen && !x1.quickOpen,
      "X1 登录请求显式绑定发起项目；关闭快速接入作废登录并关闭登录框", JSON.stringify(x1));
  } finally {
    ws.close(); proc.kill("SIGKILL"); server.close();
  }
}
main().then(() => {
  const bad = checks.filter(c => !c.ok).length;
  console.log(`\n${checks.length - bad}/${checks.length} 项通过`);
  process.exit(process.exitCode || 0);
}).catch(e => { console.error("验收失败：", e && e.stack || e); process.exit(1); });
