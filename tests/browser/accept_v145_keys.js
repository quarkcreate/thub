// 1.4.5 菜单用键盘操作：转发规则、整屏显示、会话区不加东西、侧栏和标签上的短标记。接口全是假的；按键用 CDP 送真事件。
// KEYS_ROOT 指到旧代码时应当失败（用来确认这些检查不是摆设）。
const fs = require("fs");
const http = require("http");
const path = require("path");
const {spawn} = require("child_process");
const {testBase, chromePath} = require("./_test_env");

const ROOT = process.env.KEYS_ROOT || path.resolve(__dirname, "../..");
const RAW = fs.readFileSync(path.join(ROOT, "ui.html"), "utf8");
const EN = JSON.stringify(JSON.parse(fs.readFileSync(path.join(ROOT, "lang", "en.json"), "utf8"))).replace(/</g, "\\u003c");
const TMP = fs.mkdtempSync(path.join(testBase(), "ui-145-tmp-"));
const SHOTS = process.env.SHOT_DIR || path.join(testBase(), "ui-145");
fs.mkdirSync(SHOTS, {recursive: true});
const sleep = ms => new Promise(r => setTimeout(r, ms));
function check(ok, name, detail) {
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail !== undefined ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}

const MOCK = {lang: "zh", paused: false, acts: [], keyReply: null, worker: {}};
const SCREEN = ["上面的内容", "────────────────────", "  Teach auto mode about your environment?", "", "  ❯ How you use Claude here     ‹ Mixed ›",
  "    Also scan shell history     on", "", "  enter to confirm · esc to cancel"].join("\n");
const MENU = {st: "menu", status_label: "停在菜单上", menu: true, menu_sig: "sigA"};
const IDLE = {st: "idle", status_label: "空闲", menu: false, menu_sig: ""};
const agent = (name, extra = {}) => Object.assign({
  name, kind: "claude", provider: "claude", model: "opus", role: "", cwd: "/mock", session: "1234abcd",
  ask_text: "", ask_choice: "", ask_sig: "", ask_raw_sig: "",
  boss: false, pending: "", summary_resumed: false, helper: false, model_error: "", queued: 0,
  switch_unconfirmed: false, switch_suspect: "", stopped: false, quota_recovering: false, running: true,
  started: true, images: true, usage: {status: {}, balance: {available: false, reason: "测试"}}
}, IDLE, extra);
const agents = () => [agent("worker", Object.assign({boss: true}, MOCK.worker)), agent("other")];
const chief = () => ({paused: MOCK.paused, boss: "worker", running: true});
const row = name => ({name, title: "项目 " + name, status: "active", boss: "worker", workdir: "/mock/" + name, quota: 0, pending: 0,
  boss_label: "", boss_stopped: false, boss_running: true, boss_status: "idle", boss_status_label: "空闲"});

const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1"), q = u.searchParams, pr = q.get("project") || "hq";
  const send = (obj, code = 200) => {
    res.writeHead(code, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"});
    res.end(JSON.stringify(obj));
  };
  const chunks = [];
  req.on("data", d => chunks.push(d));
  req.on("end", () => {
    if (u.pathname === "/") {
      res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"});
      return res.end(RAW.replace("/*EN*/{}/*EN*/", EN).replace('/*LANG*/""/*LANG*/', JSON.stringify(MOCK.lang)));
    }
    if (u.pathname === "/api/projects") {
      return send({multi: true, project: "hq", projects: [row("p1")], version: "1.4.5", backup_ok: true, backup_dir: "",
        platform: "mac", tmux_session: "hub-hq", storage_warning: "", config: {}, chief: chief(),
        chief_hint: {show: false, dismissed: false}, user_unread: 0});
    }
    if (u.pathname === "/api/sidebar") {
      const ags = agents();
      const full = n => Object.assign(row(n), {agents: ags, statuses: ags.map(a => a.st), names: ags.map(a => ({name: a.name, label: ""}))});
      return send({multi: true, project: pr, deliverd: true, platform: "mac", tmux_session: "hub-" + pr,
        hq: Object.assign(full("hq"), {title: "大总管", workdir: ""}), projects: [full("p1")], archived: [], chief: chief(),
        chief_hint: {show: false, dismissed: false}, user_unread: 0});
    }
    if (u.pathname === "/api/state") {
      return send({project: pr, platform: "mac", tmux_session: "hub-" + pr, agents: agents(), tasks: [], log: [],
        running: true, deliverd: true, multi: true, version: "1.4.5", iterm_hint: {available: false}, storage_warning: "",
        usage_thresholds: {ok: 60, warn: 20}, backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0}, chief: chief()});
    }
    if (u.pathname === "/api/screen") return send(q.get("only") === "suggest" ? {suggest: ""} : {text: SCREEN, suggest: ""});
    if (u.pathname === "/api/act") {
      const d = JSON.parse(Buffer.concat(chunks).toString() || "{}");
      MOCK.acts.push(d);
      if (d.act === "key" && MOCK.keyReply) return send(MOCK.keyReply);
      return send({ok: true, msg: d.act === "send" ? "消息已排队" : "好了", code: ""});
    }
    if (u.pathname === "/api/queued") return send({project: pr, name: q.get("name") || "", count: 0, items: []});
    if (u.pathname === "/api/conversation") return send({available: false, reason: "没有", started: false});
    if (u.pathname === "/api/pending" || u.pathname === "/api/user_inbox") return send({items: [], unread: 0});
    if (u.pathname === "/api/providers" || u.pathname === "/api/teams") return send([]);
    if (u.pathname === "/api/config") return send({config: {}, version: "1.4.5", backup_ok: true, backup_dir: ""});
    if (u.pathname === "/api/env") return send({items: []});
    if (u.pathname === "/api/key_request") return send({});
    send({error: "not found"}, 404);
  });
});

function chrome() {
  const userDir = fs.mkdtempSync(path.join(TMP, "chrome-"));
  const p = spawn(chromePath(), ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--use-mock-keychain", "--password-store=basic",
    "--remote-debugging-port=0", "--user-data-dir=" + userDir, "about:blank"], {stdio: ["ignore", "ignore", "pipe"]});
  let err = "";
  p.stderr.on("data", d => { err += d.toString(); });
  const portFile = path.join(userDir, "DevToolsActivePort");
  return (async () => {
    for (let i = 0; i < 150; i++) {
      if (fs.existsSync(portFile)) {
        const port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim();
        if (port) return {proc: p, port};
      }
      if (p.exitCode !== null) break;
      await sleep(100);
    }
    p.kill();
    throw new Error("Chrome 没起来：" + err.slice(-800));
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
    if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "JS 异常");
    return r.result.result ? r.result.result.value : undefined;
  };
  const shot = async name => {
    const r = await cmd("Page.captureScreenshot", {format: "png"});
    fs.writeFileSync(path.join(SHOTS, name), Buffer.from(r.result.data, "base64"));
  };
  return {ws, cmd, evalJs, shot};
}

const CODES = {ArrowUp: 38, ArrowDown: 40, ArrowLeft: 37, ArrowRight: 39, " ": 32, Tab: 9, Enter: 13, Escape: 27};

async function main() {
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const url = `http://127.0.0.1:${server.address().port}/#token=testtoken`;
  const ch = await chrome();
  let ws;
  try {
    const c = await cdp(ch.port);
    ws = c.ws;
    const {cmd, evalJs, shot} = c;
    const J = JSON.stringify;
    const waitJs = async (expr, ms = 9000) => {
      const end = Date.now() + ms;
      while (Date.now() < end) {
        try { if (await evalJs(expr)) return true; } catch (e) {}
        await sleep(50);
      }
      return false;
    };
    const must = async (expr, desc, ms) => { check(await waitJs(expr, ms), desc, J(await evalJs(`({banner: $("banner").textContent, toast: $("toast").textContent, errs: window.__errs})`))); };
    const keyEvent = (type, key, extra = {}) => cmd("Input.dispatchKeyEvent", Object.assign({type, key,
      code: key === " " ? "Space" : key, windowsVirtualKeyCode: CODES[key]}, extra));
    const press = async (key, modifiers = 0, wait = 250) => {
      const text = modifiers ? undefined : key === "Enter" ? "\r" : key === " " ? " " : undefined;
      await keyEvent(text ? "keyDown" : "rawKeyDown", key, text ? {modifiers, text} : {modifiers});
      await keyEvent("keyUp", key, {modifiers});
      await sleep(wait);
    };
    const hold = async (key, times) => {
      const text = key === "Enter" ? {text: "\r"} : {};
      await keyEvent(text.text ? "keyDown" : "rawKeyDown", key, text);
      for (let i = 0; i < times; i++) {
        await sleep(120);
        await keyEvent(text.text ? "keyDown" : "rawKeyDown", key, Object.assign({autoRepeat: true}, text));
      }
      await keyEvent("keyUp", key);
      await sleep(400);
    };
    const keys = () => MOCK.acts.filter(a => a.act === "key");
    const names = () => keys().map(a => a.key);
    const reset = () => { MOCK.acts.length = 0; };
    const focus = id => evalJs(id ? `$("${id}").focus(); true` : `document.activeElement && document.activeElement.blur(); true`);
    const click = async id => {
      const at = await evalJs(`(() => { const e = $("${id}"); e.scrollIntoView({block: "center"}); const r = e.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()`);
      for (const type of ["mousePressed", "mouseReleased"]) await cmd("Input.dispatchMouseEvent", {type, x: at.x, y: at.y, button: "left", clickCount: 1});
      await sleep(250);
    };
    const setWorker = async (patch, page = "p") => {
      MOCK.worker = patch;
      await evalJs(page === "p" ? `refresh().then(() => true)` : `refreshHqState().then(() => true)`);
      await sleep(100);
    };
    const load = async (lang = "zh", hash = "#/p/p1") => {
      MOCK.lang = lang;
      await cmd("Page.navigate", {url: "about:blank"});
      await cmd("Page.navigate", {url});
      await waitJs(`typeof S !== "undefined" && S.projects !== null`);
      await evalJs(`location.hash = ${J(hash)}; true`);
      await waitJs(hash === "#/" ? `HOME_VIEW === true && HQ_STATE && hqBossName() === "worker"`
        : `HOME_VIEW === false && S.project === "p1" && sel === "worker"`);
    };

    await cmd("Page.enable");
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1280, height: 800, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.addScriptToEvaluateOnNewDocument", {source:
      "window.__errs=[];addEventListener('error',e=>window.__errs.push(String(e.message)));" +
      "addEventListener('unhandledrejection',e=>window.__errs.push(String(e.reason)));"});

    // ---- 会话区：只是整屏和输入框 ----
    const area = () => evalJs(`({pinned: getComputedStyle($("pinned")).display, screen: $("screen").textContent, banner: getComputedStyle($("banner")).display,
      buttons: [...$("center").querySelectorAll("button")].filter(b => b.offsetParent && !b.closest("#tabs")).map(b => b.textContent.trim()),
      hint: $("menuHint") && getComputedStyle($("menuHint")).display !== "none" ? $("menuHint").textContent : "",
      lines: $("menuHint") ? Math.round($("menuHint").offsetHeight) : 99})`);
    await load();
    await sleep(2500);
    const idle = await area();
    check(!idle.hint, "平时没有菜单小字", J(idle));
    MOCK.worker = MENU;
    await setWorker(MENU);
    await evalJs(`drawScreen().then(() => true)`); await sleep(2500);
    const menu = await area();
    check(menu.pinned === "none" && menu.screen.includes("enter to confirm · esc to cancel") && menu.screen.includes("Also scan shell history"),
      "停在菜单上整屏显示，没有固定区", J(menu));
    check(menu.banner === "none" && J(menu.buttons) === J(idle.buttons), "会话区没有新加的卡片和按钮", J([idle.buttons, menu.buttons, menu.banner]));
    check(menu.hint === "在菜单里：直接按 ↑ ↓ 回车 Esc" && menu.lines < 30, "输入框上方只有一行小字", J(menu));
    await shot("menu.png");
    // ---- 侧栏和标签 ----
    const marked = Object.assign({undelivered: {count: 2, why: "menu"}}, MENU);
    await setWorker(marked);
    await evalJs(`loadSidebar().then(() => true)`); await sleep(400);
    const marks = () => evalJs(`(() => { const q = s => document.querySelector(s); const tab = q('#tabs .tab[data-name="worker"]'), side = q('.sbagent[data-agent="worker"]');
      const un = tab.querySelector(".undelivered");
      return {tab: tab.textContent.replace(/\s+/g, " ").trim(), side: side.textContent.replace(/\s+/g, " ").trim(), title: un && un.title, sideTitle: side.title,
        dots: [tab, side].map(x => x.querySelector(".sbdot").classList.contains("red")), height: tab.offsetHeight,
        other: q('#tabs .tab[data-name="other"]').offsetHeight}; })()`);
    const m = await marks();
    check(m.tab.includes("菜单") && m.tab.includes("2 未送") && m.side.includes("菜单") && m.side.includes("2 未送"), "侧栏和标签显示菜单、2 未送", J(m));
    check(m.title === "2 条没送到：停在菜单上" && m.sideTitle.includes("停在菜单上") && m.dots.every(Boolean), "悬停有完整说明，圆点用等确认的颜色", J(m));
    check(m.height === m.other, "标记不另起一行", J(m));
    check(await evalJs(`(() => { const n = document.querySelector('.sbagent[data-agent="worker"] .sbname'); return n.scrollWidth <= n.clientWidth; })()`), "侧栏里会话名没被挤掉", J(m));
    check(await evalJs(`statusText("menu") === "停在菜单上" && agentShort({st: "menu"}) === "菜单" && !$("banner").offsetParent`), "不算空闲，也不算等确认");
    await shot("marks.png");
    await setWorker(MENU);
    await evalJs(`loadSidebar().then(() => true)`); await sleep(400);
    check(await evalJs(`!document.querySelector(".undelivered")`), "送到了标记就消失");
    await focus("input");
    reset();
    for (const k of ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", " ", "Tab", "Enter", "Escape"]) await press(k);
    await press("Tab", 8);
    check(J(names()) === J(["up", "down", "left", "right", "space", "tabkey", "enter", "esc", "tab"]), "空输入框里这几个键都转给会话", J(names()));
    check(keys().every(a => a.menu_sig === "sigA" && a.name === "worker" && a.project === "p1"), "带菜单指纹、发给当前会话", J(keys()[0]));
    check(await evalJs(`document.activeElement === $("input") && $("input").value === ""`), "Tab 没有移走焦点，空格没有打进框里");
    reset();
    await evalJs(`for (const key of ["Enter", " ", "ArrowDown", "Escape"]) for (const el of [document.body, $("input")]) el.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true, cancelable: true})); true`);
    await sleep(300);
    check(keys().length === 0, "脚本造的按键不转发", J(names()));
    for (const [k, m] of [["ArrowDown", 1], ["ArrowDown", 2], ["ArrowDown", 4], ["ArrowDown", 8], ["Enter", 8], ["Enter", 2], [" ", 8]]) await press(k, m, 100);
    check(keys().length === 0, "带 Alt/Ctrl/⌘/Shift 的不转发（Shift+Tab 除外）", J(names()));
    await evalJs(`$("input").value = "打了字"; true`);
    for (const k of ["ArrowUp", "ArrowDown", " ", "Tab", "Escape"]) { await focus("input"); await press(k, 0, 100); }
    check(keys().length === 0, "框里有字时不转发", J(names()));
    await evalJs(`$("input").value = ""; true`);

    // ---- 按住不放 ----
    reset(); await focus("input"); await hold("Enter", 4);
    check(names().length === 1, "按住回车只发一次", J(names()));
    reset(); await hold("ArrowDown", 4);
    check(names().length >= 3 && names().every(k => k === "down"), "按住方向键连发", J(names()));

    // ---- 焦点在面板按钮上 ----
    await load();
    reset();
    await evalJs(`window.__clicks = 0; $("keysBtn").addEventListener("click", () => window.__clicks++); true`);
    await focus("keysBtn");
    await press(" "); await press("Enter"); await hold("Enter", 3); await hold(" ", 3);
    check(J(names()) === J(["space", "enter", "enter", "space"]) && await evalJs(`window.__clicks`) === 0,
      "空格和回车只给会话，不同时点到面板按钮", J([names(), await evalJs(`window.__clicks`)]));

    // ---- 弹窗开着、菜单关了 ----
    reset();
    await evalJs(`const d = document.createElement("dialog"); d.id = "t145"; document.body.appendChild(d); d.showModal(); true`);
    await press("ArrowDown");
    check(keys().length === 0, "弹窗开着不转发", J(names()));
    await evalJs(`$("t145").close(); $("t145").remove(); true`);
    MOCK.keyReply = {ok: true, msg: "菜单已经关了，这次没按", code: "menu_gone"};
    await focus("input"); await press("Enter");
    await must(`$("toast").textContent.includes("菜单已经关了，这次没按")`, "后台说菜单关了，页面照实提示");
    MOCK.keyReply = null;
    await setWorker(IDLE);
    reset(); await focus("input");
    for (const k of ["ArrowUp", "ArrowDown", "Escape", "Tab"]) await press(k, 0, 100);
    check(keys().length === 0, "没有菜单时不转发", J(names()));
    await focus("keysBtn"); await press(" ");
    check(await evalJs(`keysOpen`), "没有菜单时空格照旧点按钮");
    await evalJs(`setKeysBar(false, false); true`);

    // ---- 确认框：照旧，同样只认真按键 ----
    await setWorker({st: "ask", status_label: "等你确认", ask_text: "Do you want to proceed?\n❯ 1. Yes\n  2. No", ask_choice: "ok"});
    reset(); await focus("input");
    await evalJs(`$("input").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true, cancelable: true})); true`);
    await sleep(300);
    check(keys().length === 0, "确认框：脚本造的回车不转发", J(names()));
    await press("ArrowDown"); await press(" "); await press("ArrowLeft");
    check(J(names()) === J(["down", "space"]) && keys().every(a => !("menu_sig" in a)), "确认框：方向和空格照转，左右仍只给问卷，不带菜单指纹", J(keys()));

    // ---- 大总管页 ----
    MOCK.worker = MENU;
    await load("zh", "#/");
    await must(`getComputedStyle($("hqMenuHint")).display !== "none" && !$("hqBanner").textContent`, "总管页也只有一行小字，没有卡片");
    reset(); await focus("hqInput"); await press("ArrowDown"); await press("Enter");
    check(J(names()) === J(["down", "enter"]) && keys().every(a => a.project === "hq" && a.menu_sig === "sigA") && !MOCK.acts.some(a => a.act === "send"),
      "总管页也能用键盘选，不会发出消息", J(MOCK.acts));
    MOCK.paused = true; await load("zh", "#/");
    reset(); await focus("hqInput"); await press("ArrowDown");
    check(keys().length === 0, "大总管暂停时不转发", J(names()));
    MOCK.paused = false;

    // ---- 英文 ----
    MOCK.worker = Object.assign({undelivered: {count: 2, why: "input"}}, MENU);
    await load("en");
    await must(`$("menuHint").textContent.startsWith("In a menu") && document.querySelector("#tabs .undelivered").textContent === "2 unsent" && !/[\\u4e00-\\u9fff]/.test($("menuHint").textContent + $("tabs").textContent + document.querySelector("#tabs .undelivered").title)`, "英文界面没有漏翻");
    await shot("menu-en.png");
    const errs = await evalJs(`window.__errs`);
    check(!errs.length, "页面没有报错", J(errs));
  } finally {
    if (ws) ws.close();
    ch.proc.kill();
    server.close();
    fs.rmSync(TMP, {recursive: true, force: true, maxRetries: 10});
  }
}
main().then(() => process.exit(process.exitCode || 0), e => { console.error(e); process.exit(1); });
