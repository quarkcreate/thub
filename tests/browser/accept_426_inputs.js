// #426 桌面 WKWebView 输入框：静态和动态 textarea/文字类 input 都关闭自动大写/纠错/拼写；
// 中文组字期间回车不发送，组字结束后回车正常发送原文。
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");
const {testBase, chromePath, panelHtml} = require("./_test_env");

const TMP = fs.mkdtempSync(path.join(testBase(), "ui-426-"));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail !== undefined ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}
const MOCK = {acts: []};
const agent = () => ({
  name: "boss", kind: "claude", provider: "claude", model: "opus", role: "", cwd: "/mock", session: "1234abcd",
  st: "idle", status_label: "空闲", menu: false, menu_sig: "", ask_text: "", ask_choice: "", ask_sig: "", ask_raw_sig: "",
  boss: true, pending: "", summary_resumed: false, helper: false, model_error: "", queued: 0,
  switch_unconfirmed: false, switch_suspect: "", stopped: false, quota_recovering: false, running: true,
  started: true, images: true, usage: {status: {}, balance: {available: false, reason: "测试"}}
});
const CHIEF = {paused: false, boss: "boss", running: true, label: "大总管"};
const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1"), q = u.searchParams;
  const send = (obj, code = 200) => {
    res.writeHead(code, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"});
    res.end(JSON.stringify(obj));
  };
  const chunks = [];
  req.on("data", d => chunks.push(d));
  req.on("end", () => {
    if (u.pathname === "/") {
      res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"});
      return res.end(panelHtml());
    }
    if (u.pathname === "/api/projects") {
      return send({multi: true, project: "hq", version: "2.15.2", backup_ok: true, backup_dir: "", platform: "mac",
        tmux_session: "hub-hq", storage_warning: "", config: {},
        projects: [{name: "hq", title: "大总管", status: "active", boss: "boss", workdir: "", quota: 0}],
        chief: CHIEF, chief_hint: {show: false, dismissed: false}, user_unread: 0});
    }
    if (u.pathname === "/api/sidebar") {
      const hq = {name: "hq", title: "大总管", status: "active", boss: "boss", boss_label: "大总管", boss_stopped: false,
        boss_running: true, boss_status: "idle", boss_status_label: "空闲", workdir: "/mock", quota: 0,
        agents: [agent()], statuses: ["idle"], names: [{name: "boss", label: ""}]};
      return send({multi: true, project: "hq", deliverd: true, platform: "mac", tmux_session: "hub-hq",
        hq, projects: [], archived: [], chief: CHIEF, chief_hint: {show: false, dismissed: false}, user_unread: 0});
    }
    if (u.pathname === "/api/state") {
      return send({project: q.get("project") || "hq", platform: "mac", tmux_session: "hub-hq", agents: [agent()],
        tasks: [], log: [], running: true, deliverd: true, multi: true, version: "2.15.2",
        iterm_hint: {available: false}, storage_warning: "", usage_thresholds: {ok: 60, warn: 20},
        backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0}, chief: CHIEF});
    }
    if (u.pathname === "/api/act") {
      let d = {};
      try { d = JSON.parse(Buffer.concat(chunks).toString() || "{}"); } catch (e) {}
      MOCK.acts.push(d);
      return send({ok: true, msg: d.act === "send" ? "消息已排队" : "好了", code: ""});
    }
    if (u.pathname === "/api/screen") return send({text: "", suggest: ""});
    if (u.pathname === "/api/conversation") return send({available: false, reason: "没有", started: false});
    if (u.pathname === "/api/queued") return send({project: q.get("project") || "hq", name: q.get("name") || "", count: 0, items: []});
    if (u.pathname === "/api/pending" || u.pathname === "/api/user_inbox") return send({items: [], unread: 0, count: 0});
    if (u.pathname === "/api/providers" || u.pathname === "/api/teams") return send([]);
    if (u.pathname === "/api/config") return send({config: {}, version: "2.15.2", backup_ok: true, backup_dir: ""});
    if (u.pathname === "/api/env") return send({items: []});
    if (u.pathname === "/api/key_request") return send({});
    send({error: "not found"}, 404);
  });
});

async function main() {
  await new Promise(r => server.listen(0, "127.0.0.1", r));
  const base = "http://127.0.0.1:" + server.address().port;
  const userDir = fs.mkdtempSync(path.join(TMP, "chrome-"));
  const proc = spawn(chromePath(), ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--use-mock-keychain", "--password-store=basic",
    "--remote-debugging-port=0", "--user-data-dir=" + userDir, "about:blank"], {stdio: ["ignore", "ignore", "pipe"]});
  let err = ""; proc.stderr.on("data", d => err += d.toString());
  process.on("exit", () => { try { proc.kill("SIGKILL"); } catch (e) {} });
  const portFile = path.join(userDir, "DevToolsActivePort"); let port = "";
  for (let i = 0; i < 150 && !port; i++) {
    if (fs.existsSync(portFile)) port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim();
    if (!port) await sleep(100);
  }
  if (!port) throw new Error("Chrome 端口没出来：" + err.slice(-400));
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl); await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let id = 0; const pending = {};
  ws.onmessage = e => { const m = JSON.parse(e.data); if (pending[m.id]) { pending[m.id](m); delete pending[m.id]; } };
  const cmd = (method, params = {}) => new Promise(res => { pending[++id] = res; ws.send(JSON.stringify({id, method, params})); });
  const ev = async expr => {
    const r = await cmd("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
    if (r.result && r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "JS 异常");
    return r.result && r.result.result ? r.result.result.value : undefined;
  };
  const wait = async (expr, desc, ms = 10000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { if (await ev(expr)) return; } catch (e) {} await sleep(60); }
    let dbg = null;
    try { dbg = await ev(`({hash: location.hash, home: typeof HOME_VIEW !== "undefined" ? HOME_VIEW : null, meta: typeof META !== "undefined" ? META.multi : null, hq: typeof HQ_STATE !== "undefined" ? !!HQ_STATE : null, off: document.getElementById("hqInput") ? !!document.getElementById("hqInput").offsetParent : null, errs: window.__errs || [], toast: document.getElementById("toast") ? document.getElementById("toast").textContent : ""})`); } catch (e) {}
    throw new Error("等待超时：" + desc + " " + JSON.stringify(dbg));
  };
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1100, height: 800, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.addScriptToEvaluateOnNewDocument", {source:
      "window.__errs=[];addEventListener('error',e=>window.__errs.push(String(e.message)));" +
      "addEventListener('unhandledrejection',e=>window.__errs.push(String(e.reason)));"});
    await cmd("Page.navigate", {url: base + "/#token=testtoken"});
    await wait(`typeof META !== "undefined" && META.multi === true`, "面板加载");
    await ev(`location.hash = "#/"; true`);
    await wait(`typeof HOME_VIEW !== "undefined" && HOME_VIEW === true && typeof HQ_STATE !== "undefined" && !!HQ_STATE && !!document.getElementById("hqInput")`, "首页加载");
    const staticScan = await ev(`(() => {
      const textLike = el => {
        if (el.tagName === "TEXTAREA") return true;
        if (el.tagName !== "INPUT") return false;
        const t = String(el.getAttribute("type") || "").trim().toLowerCase();
        return ["", "text", "search", "email", "url", "tel", "password"].includes(t);
      };
      const els = [...document.querySelectorAll("textarea, input")].filter(textLike);
      const bad = els.filter(el => el.getAttribute("autocorrect") !== "off" ||
        el.getAttribute("autocapitalize") !== "off" || el.getAttribute("spellcheck") !== "false")
        .map(el => el.id || el.outerHTML.slice(0, 90));
      return {count: els.length, bad};
    })()`);
    check(staticScan.count >= 10 && staticScan.bad.length === 0,
      "426 静态：页面所有 textarea 和文字类 input 都带 autocorrect=off / autocapitalize=off / spellcheck=false",
      JSON.stringify(staticScan));

    const dyn = await ev(`(async () => {
      const box = document.createElement("div"); box.id = "safeDyn";
      box.innerHTML = '<textarea id="dynTa"></textarea><input id="dynIn"><input id="dynSearch" type="search"><input id="dynPw" type="password"><input id="dynEmail" type="email"><input id="dynCb" type="checkbox"><input id="dynNum" type="number">';
      document.body.appendChild(box);
      await new Promise(r => setTimeout(r, 0));
      const attrs = el => el ? [el.getAttribute("autocorrect"), el.getAttribute("autocapitalize"), el.getAttribute("spellcheck")] : null;
      const got = {};
      for (const x of ["dynTa", "dynIn", "dynSearch", "dynPw", "dynEmail"]) got[x] = attrs(document.getElementById(x));
      const cb = document.getElementById("dynCb"), num = document.getElementById("dynNum");
      const cbBefore = attrs(cb);
      cb.setAttribute("type", "text");
      await new Promise(r => setTimeout(r, 0));
      const cbAfter = attrs(cb);
      const ta = document.createElement("textarea"); ta.id = "dynTa2"; box.appendChild(ta);
      await new Promise(r => setTimeout(r, 0));
      const taAppended = attrs(ta);
      const numAttrs = attrs(num);
      box.remove();
      return {got, cbBefore, cbAfter, taAppended, numAttrs};
    })()`);
    const good = a => Array.isArray(a) && a[0] === "off" && a[1] === "off" && a[2] === "false";
    check(Object.values(dyn.got).every(good) && good(dyn.cbAfter) && good(dyn.taAppended) &&
      dyn.cbBefore.every(v => v === null) && dyn.numAttrs.every(v => v === null),
      "426 动态：innerHTML 注入 / appendChild / type 改为文字类型后都统一补上三属性，非文字类 input 不动",
      JSON.stringify(dyn));

    await ev(`(() => {
      const el = document.getElementById("hqInput");
      el.focus(); el.value = "你好"; el.dispatchEvent(new Event("input", {bubbles: true}));
      el.dispatchEvent(new CompositionEvent("compositionstart", {bubbles: true}));
      el.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true, cancelable: true, isComposing: true}));
      return true;
    })()`);
    await sleep(180);
    const during = await ev(`({value: document.getElementById("hqInput").value, sends: ${JSON.stringify(MOCK.acts)}.filter(a => a.act === "send").length})`);
    check(during.value === "你好" && MOCK.acts.filter(a => a.act === "send").length === 0,
      "426 中文组字期间按回车不发送，输入内容不受影响",
      JSON.stringify(during));

    await ev(`(() => {
      const el = document.getElementById("hqInput");
      el.dispatchEvent(new CompositionEvent("compositionend", {bubbles: true}));
      return true;
    })()`);
    await sleep(180);
    await ev(`(() => {
      const el = document.getElementById("hqInput");
      el.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true, cancelable: true}));
      return true;
    })()`);
    for (let i = 0; i < 40 && !MOCK.acts.some(a => a.act === "send"); i++) await sleep(50);
    // 收到确认后才清空输入框，不能请求一到就看
    let sent = null;
    for (let i = 0; i < 60; i++) { sent = await ev(`({value: document.getElementById("hqInput").value})`); if (sent.value === "") break; await sleep(50); }
    const sends = MOCK.acts.filter(a => a.act === "send");
    check(sends.length === 1 && sends[0].text === "你好" && sends[0].project === "hq" && sends[0].name === "boss" && sent.value === "",
      "426 中文组字结束后回车正常发送原文并清空输入框",
      JSON.stringify({sends, sent}));

    const errs = await ev(`window.__errs || []`);
    check(errs.length === 0, "426 浏览器无脚本异常", JSON.stringify(errs));
  } finally {
    try { ws.close(); } catch (e) {}
    try { proc.kill("SIGKILL"); } catch (e) {}
  }
  const passed = checks.filter(x => x.ok).length;
  console.log(`\n${passed}/${checks.length} 项通过`);
  process.exit(process.exitCode || 0);
}
main().catch(e => { console.error("ERROR", e && e.stack || e); process.exit(1); }).finally(() => { server.close(); });
