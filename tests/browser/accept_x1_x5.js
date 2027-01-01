// #405 X1/X5：真实 Chrome（中文 + 英文）验证登录项目绑定、登录框提示与新手安装/回向导文字，并截图
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");

const ROOT = path.resolve(__dirname, "../..");
const env = require("./_test_env");
const SAFE_BASE = env.testBase();
const CHROME = env.chromePath();
const TMP = fs.mkdtempSync(path.join(SAFE_BASE, "ui-x1x5-"));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}
const RAW = fs.readFileSync(path.join(ROOT, "ui.html"), "utf8");
const EN = JSON.parse(fs.readFileSync(path.join(ROOT, "lang", "en.json"), "utf8"));
const PROV = JSON.parse(fs.readFileSync(path.join(ROOT, "providers.json"), "utf8"));
const PROV_NAME = {claude: PROV.claude.name, deepseek: PROV.deepseek.name, agy: PROV.agy.name};
const safeJson = o => JSON.stringify(o).replace(/</g, "\\u003c");
function pageHtml(lang) {
  if (lang === "zh") return env.panelHtml();
  return RAW.replace("/*EN*/{}/*EN*/", safeJson(EN))
    .replace("/*CAT*/{}/*CAT*/", "{}")
    .replace('/*LANG*/""/*LANG*/', JSON.stringify("en"))
    .replace("/*LANGS*/[]/*LANGS*/", safeJson([{code: "zh"}, {code: "en"}]));
}
const LOGIN_URL = "https://claude.ai/oauth/authorize?client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e&response_type=code&redirect_uri=https%3A%2F%2Fconsole.anthropic.com%2Foauth%2Fcode%2Fcallback&code=true&state=abcdef";
const CLAUDE_LOGIN_TEXT = "Opening browser to sign in…\nIf the browser didn't open, visit:\n" + LOGIN_URL + "\nPaste code here if prompted >";
const provider = (id, name, extra) => Object.assign({id, name, kind: id === "claude" || id === "agy" ? "account" : id === "ollama" ? "ollama" : "api", needs_key: !["claude", "agy", "ollama"].includes(id), has_key: true, models: []}, extra || {});
const PROJECTS = [
  {name: "hq", title: "大总管", status: "active", boss: "boss", agents: 1, online: 1, tasks: {}, quota: 0, workdir: "/mock/hq"},
  {name: "pA", title: "项目 A", status: "active", boss: "boss", agents: 1, online: 1, tasks: {}, quota: 0, workdir: "/mock/pA"},
  {name: "pB", title: "项目 B", status: "active", boss: "boss", agents: 1, online: 1, tasks: {}, quota: 0, workdir: "/mock/pB"}
];
const QUICK = {recommend: "claude", items: [
  {id: "claude", name: PROV_NAME.claude, kind: "account", needs_cli: "claude", cli_installed: false, install_cmd: "curl -fsSL https://claude.ai/install.sh | bash", installed: false, logged_in: false, available: false},
  {id: "deepseek", name: PROV_NAME.deepseek, kind: "api", needs_cli: "claude", cli_installed: false, install_cmd: "curl -fsSL https://claude.ai/install.sh | bash", has_key: true, available: false},
  {id: "agy", name: PROV_NAME.agy, kind: "account", needs_cli: "agy", cli_installed: false, install_cmd: "", installed: false, logged_in: false, available: false}
]};
const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1");
  const send = o => { res.writeHead(200, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}); res.end(JSON.stringify(o)); };
  if (u.pathname === "/zh" || u.pathname === "/en") { res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"}); return res.end(pageHtml(u.pathname.slice(1))); }
  if (u.pathname === "/api/projects") return send({multi: true, project: "hq", projects: PROJECTS, backup_ok: true, backup_dir: "", storage_warning: "", config: {},
    chief: {paused: true, boss: "boss", label: "", running: false, default_paused: true, manual_paused: false}, chief_hint: {show: false, dismissed: false}, user_unread: 0});
  if (u.pathname === "/api/sidebar") return send({multi: true, project: "hq", deliverd: true, hq: PROJECTS[0], projects: [], archived: []});
  if (u.pathname === "/api/state") return send({project: u.searchParams.get("project") || "hq", agents: [], tasks: [], log: [], running: true, deliverd: true, multi: true, storage_warning: "", usage_thresholds: {ok: 60, warn: 20}, backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0}, user_unread: 0});
  if (u.pathname === "/api/screen") return send({text: "", suggest: ""});
  if (u.pathname === "/api/conversation") return send({available: false, reason: "没有会话记录"});
  if (u.pathname === "/api/pending" || u.pathname === "/api/user_inbox" || u.pathname === "/api/key_request" || u.pathname === "/api/queued") return send({items: [], count: 0});
  if (u.pathname === "/api/providers") return send([provider("claude", "Claude（官方登录）", {has_key: true}), provider("deepseek", "DeepSeek", {has_key: true}), provider("agy", "Google Antigravity（agy / Gemini）", {has_key: true})]);
  if (u.pathname === "/api/quickconnect") return send(QUICK);
  if (u.pathname === "/api/agy-models" || u.pathname === "/api/ollama-models") return send({ok: true, models: []});
  if (u.pathname === "/api/teams") return send([]);
  if (u.pathname === "/api/env") return send({items: []});
  if (u.pathname === "/api/config") return send({config: {tmp_dir: "/tmp/hub-tmp"}, backup_ok: true, backup_dir: ""});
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
  const dir = path.join(SAFE_BASE, "glm-x5-shots");
  fs.mkdirSync(dir, {recursive: true});
  const shot = async name => {
    const r = await cmd("Page.captureScreenshot", {format: "png"});
    fs.writeFileSync(path.join(dir, name), Buffer.from(r.result.data, "base64"));
    console.log("SHOT  " + path.join(dir, name));
  };
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1180, height: 860, deviceScaleFactor: 1, mobile: false});
    for (const lang of ["zh", "en"]) {
      await cmd("Page.navigate", {url: BASE + "/" + lang + "#token=testtoken"});
      await wait(`typeof META !== "undefined" && META.projects && META.projects.length === 3`);
      // X5 快速接入文字 + qKeyNote + qBackHint；打开向导状态以便显示“回到向导继续”提示
      await evalJs(`(() => { document.querySelectorAll("dialog[open]").forEach(d => d.close());
        document.getElementById("dWizard").showModal(); openQuick(); return true; })()`);
      await wait(`document.getElementById("dQuick").open && !!document.querySelector("#qTopInstall .quick-install") && !!document.querySelector("#qList .member")`);
      const q = await evalJs(`(() => ({
        top: document.getElementById("qTopInstall").innerText,
        list: document.getElementById("qList").innerText,
        keyNote: document.getElementById("qKeyNote").innerText,
        keyVis: getComputedStyle(document.getElementById("qKeyNote")).display !== "none",
        back: document.getElementById("qBackHint").innerText,
        backVis: getComputedStyle(document.getElementById("qBackHint")).display !== "none",
        agyHref: (document.querySelector('#qList [data-qinstall="agy"] a') || {}).href || ""
      }))()`);
      if (lang === "zh") {
        check(q.top.includes("以下厂商需要先安装 Claude Code 才能用：Claude（官方登录）、DeepSeek（官方 Anthropic 端点）") &&
          q.top.includes("按 ⌘+空格，输入“终端”并回车；粘贴上面的命令再按回车；装完回到这里点“重新检测”") &&
          q.list.includes("需要先安装 Claude Code 才能用 DeepSeek（官方 Anthropic 端点）（安装方法见顶部）") &&
          q.keyNote.includes("不需要购买 Claude 订阅") && q.keyVis &&
          q.back.includes("回到向导继续") && q.backVis && q.agyHref.startsWith("https://antigravity.google/"),
          "中文：安装提示写明厂商与 Mac 操作步骤、第三方 Key 说明、不自动返回提示和 agy 官网入口", JSON.stringify(q));
      } else {
        check(q.top.includes("These providers need Claude Code installed first: Claude (official sign-in), DeepSeek (official Anthropic endpoint)") &&
          q.top.includes("Press ⌘+Space, type “Terminal” and press Enter; paste the command above and press Enter again; when it finishes, come back here and click “Check again”") &&
          q.list.includes("Install Claude Code first to use DeepSeek (official Anthropic endpoint) (see the top of this dialog)") &&
          q.keyNote.includes("do not need a Claude subscription") && q.keyVis &&
          q.back.includes("Back to the guide") && q.backVis && q.agyHref.startsWith("https://antigravity.google/") &&
          !/[\u4e00-\u9fff]/.test(q.top + q.list + q.keyNote + q.back),
          "English: install hint names providers and Mac steps; no Chinese; third-party key note, back-to-guide hint and agy link", JSON.stringify(q));
      }
      await shot(`x5-quick-${lang}.png`);
      // X5 登录框：域名按钮、重新检测未登录提示
      await evalJs(`(async () => { const closed = ["dQuick", "dWizard"].map(id => document.getElementById(id)).filter(d => d.open).map(d => { const p = new Promise(r => d.addEventListener("close", r, {once: true})); d.close(); return p; });
        await Promise.all(closed);  // 关闭事件异步到达，忙时不止 80 毫秒
        loginSeq = 1; loginSession = {seq: 1, id: "claude", project: "pA"}; quickLoginId = "claude";
        document.getElementById("loginName").textContent = "claude";
        renderLoginScreen(${JSON.stringify(CLAUDE_LOGIN_TEXT)});
        document.getElementById("loginCodeRow").style.display = "block";
        document.getElementById("dLogin").showModal(); return true; })()`);
      await wait(`document.getElementById("dLogin").open && !!document.querySelector("#loginScreen button.login-link")`);
      const l = await evalJs(`(async () => {
        const rf = window.fetch;
        window.fetch = async (u, o) => new Response(JSON.stringify(String(u).includes("/api/providers") ? [{id:"claude",name:"Claude",needs_key:false}] : {recommend:"", items:[{id:"claude",available:false,logged_in:false}]}), {status:200, headers:{"Content-Type":"application/json"}});
        const ret = await recheckLogin();
        window.fetch = rf;
        return {btn: (document.querySelector("#loginScreen button.login-link") || {}).textContent || "",
          title: document.querySelector("#dLogin h3").innerText,
          hint: document.querySelector("#dLogin .hint").textContent,
          status: document.getElementById("loginStatus").textContent, open: document.getElementById("dLogin").open, ret};
      })()`);
      if (lang === "zh") {
        check(l.btn === "在浏览器打开 claude.ai 登录链接" && l.hint.includes("点下面带域名的登录链接按钮") &&
          l.title.includes("登录") && l.status === "还没检测到登录，请先在浏览器里完成" && l.open && !l.ret,
          "中文：登录按钮带域名、提示点域名按钮、未登录时框内给出提示", JSON.stringify(l));
      } else {
        check(l.btn === "Open claude.ai sign-in link in browser" && l.hint.includes("click the sign-in link button with the domain below") &&
          l.title.includes("Sign in") && !/[\u4e00-\u9fff]/.test(l.title + l.hint + l.status) &&
          l.status === "Sign-in not detected yet; please finish it in the browser first" && l.open && !l.ret,
          "English: domain button, hint points to domain button, not-logged-in message in dialog; no Chinese in title/hint/status", JSON.stringify(l));
      }
      await shot(`x5-login-${lang}.png`);
      // X1：取屏/提交/检测带发起项目 pA；关快速接入作废登录
      const x1 = await evalJs(`(async () => {
        const log = [], rf = window.fetch;
        window.fetch = async (u, o) => { let body = null; try { body = o && o.body ? JSON.parse(o.body) : null; } catch (e) {}
          log.push({u: String(u), body}); return new Response(JSON.stringify({ok: true, msg: "启动登录"}), {status: 200, headers: {"Content-Type": "application/json"}}); };
        try {
          document.querySelectorAll("dialog[open]").forEach(d => d.close());
          CUR_PROJECT = "pA"; META = {multi: true, project: "pA", projects: [{name:"pA",title:"A"},{name:"pB",title:"B"}]};
          loginSeq = 1; loginSession = {seq: 1, id: "claude", project: "pA"}; quickLoginId = "claude"; loginInputSupport = null;
          document.getElementById("dLogin").showModal();
          document.getElementById("loginCodeInput").value = "code-xyz";
          await submitLoginCode();
          CUR_PROJECT = "pB";
          await loginTick("claude", 1);
          loginSeq = 5; loginSession = {seq: 5, id: "claude", project: "pA"}; quickLoginId = "claude";
          document.getElementById("dLogin").showModal(); document.getElementById("dQuick").showModal(); document.getElementById("dQuick").close();
          for (let i = 0; i < 100 && (loginSession || document.getElementById("dLogin").open || document.getElementById("dQuick").open); i++) await new Promise(r => setTimeout(r, 30));  // 关闭事件异步到达，忙时不止 80 毫秒
          return {log, session: loginSession, loginOpen: document.getElementById("dLogin").open};
        } finally { window.fetch = rf; }
      })()`);
      const urls = x1.log.map(r => r.u);
      check(x1.log.some(r => r.body && r.body.act === "login_input" && r.body.project === "pA") &&
        urls.some(u => u.startsWith("/api/screen?project=pA&name=_login-claude")) && x1.session === null && !x1.loginOpen,
        lang + " X1: login requests bound to originating project; closing quick invalidates login", JSON.stringify(x1));
    }
  } finally {
    ws.close(); proc.kill("SIGKILL"); server.close();
  }
}
main().then(() => {
  const bad = checks.filter(c => !c.ok).length;
  console.log(`\n${checks.length - bad}/${checks.length} 项通过`);
  process.exit(process.exitCode || 0);
}).catch(e => { console.error("验收失败：", e && e.stack || e); process.exit(1); });
