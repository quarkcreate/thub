// #326 独立假面板。默认当前版本，--baseline 从 v1.4.4 取页面，要求每项复现。
const fs = require("fs");
const path = require("path");
const http = require("http");
const {spawn, execFileSync} = require("child_process");
const {testBase, chromePath, panelHtml} = require("./_test_env");
const baseline = process.argv.includes("--baseline");
const RAW = baseline ? execFileSync("git", ["show", "v1.4.4:ui.html"],
  {cwd:__dirname, encoding:"utf8", maxBuffer:4*1024*1024}).replace('/*LANG*/""/*LANG*/', '"zh"') : panelHtml();
const CHROME = chromePath();
const TMP = process.env.SCROLL145_TMP || fs.mkdtempSync(path.join(testBase(), "scroll145-"));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const SAMPLE = Array.from({length:150}, (_,i)=>"terminal row " + i).join("\n");
let revision = 0;
const names = ["pm新", "ollama-DS", "gem", "ollama-GLM", "pm", "codex", "gem2", "qa", "res"];
const agent = (name, extra = {}) => Object.assign({
  name, kind: "claude", provider: "claude", model: "claude-sonnet-5-6", role: "", cwd: "/mock/main", session: "1234abcd",
  st: "idle", status_label: "空闲", ask_text: "", ask_choice: "", ask_sig: "", ask_raw_sig: "",
  boss: false, pending: "", summary_resumed: false, helper: false, model_error: "", queued: 0,
  switch_unconfirmed: false, switch_suspect: "", stopped: false, quota_recovering: false, running: true,
  started: true, images: true, usage: {status: {}, balance: {available: false, reason: "测试"}}
}, extra);
const agents = () => names.map((n, i) => agent(n, {boss: i === 0, st: i === 5 ? "busy" : (i === 4 || i === 6) ? "off" : "idle",
  stopped: i === 4 || i === 6, running: !(i === 4 || i === 6)}));
const tasks = Array.from({length: 40}, (_, i) => ({id: 300 + i, title: `第 ${i + 1} 个任务：把某个模块的说明写清楚并补测试`,
  owner: names[i % names.length], status: i < 3 ? "待办" : i < 6 ? "进行中" : i < 7 ? "受阻" : i < 10 ? "待验收" : "完成",
  by: "pm新", created: "2026-12-28 10:00:00", notes: []}));
const chief = {paused: false, boss: "opus", running: true};
const row = (n, t) => ({name: n, title: t, status: "active", boss: "pm新", workdir: "/mock/" + n, quota: 0, pending: 0,
  boss_label: "", boss_stopped: false, boss_running: true, boss_status: "idle", boss_status_label: "空闲"});
const ROWS = [row("main", "main"), row("mdrust", "mdrust"), row("site", "网站改版")];
const state = pr => ({project: pr, platform: "mac", tmux_session: "hub-" + pr,
  agents: pr === "hq" ? [agent("opus", {boss: true, model: "opus"})] : agents(), tasks: pr === "hq" ? [] : tasks, log: [],
  running: true, deliverd: true, multi: true, version: "1.4.4", iterm_hint: {available: false}, storage_warning: "",
  usage_thresholds: {ok: 60, warn: 20}, backup_ok: true, reconcile: {}, watchdog: {enabled: true, stopped: false, fails: 0}, chief,
  vendors: {}});
const longText = i => `第 ${i} 条：` + "这里是一段比较长的回复，说明做了什么、查了哪些文件、结果怎么样。".repeat(1 + (i % 4));
const messages = Array.from({length: 180}, (_, i) => ({kind: i % 2 ? "ai" : "me", text: longText(i), from: ""}));
const pending = [1, 2].map(i => ({project: "main", name: names[i], label: "", risk: "medium", reason: "要运行命令",
  ask_text: "Bash command\n\n  npm test\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No", ask_choice: "ok", ask_sig: "s" + i}));
const inbox = Array.from({length: 6}, (_, i) => ({id: "u" + i, from: "main/pm新", ts: "2026-12-28 2" + i + ":00:00",
  text: longText(i), read: i > 1}));
const queued = [1, 2, 3, 4].map(i => ({id: "q" + i, no: i, from: "我", ts: "2026-12-28 22:0" + i + ":00", text: longText(i),
  status: "queued", status_label: "排队中", reason: "输入框里还有别的内容，没敢自动发送"}));

// CDP 初始化和假页面共用同一段幂等引导，确保在面板脚本执行前捕获异常。
function installProbe() {
  if (Array.isArray(window.__scroll145Errors)) return;
  const errors = window.__scroll145Errors = [];
  window.addEventListener("error", e => errors.push(String(e.message)));
  window.addEventListener("unhandledrejection", e => errors.push(String(e.reason)));
  localStorage.viewMode = "chat";
  window.setInterval = () => 0;
}
const initScript = "(" + installProbe.toString() + ")();";
const html = RAW.replace("<head>", "<head><script>" + initScript + "</script>");

const server = http.createServer((req, res) => {
  const u = new URL(req.url, "http://127.0.0.1"), q = u.searchParams;
  const send = (obj, code = 200) => {
    res.writeHead(code, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"});
    res.end(JSON.stringify(obj));
  };
  req.resume();
  req.on("end", () => {
    if (u.pathname === "/") {
      res.writeHead(200, {"Content-Type": "text/html; charset=utf-8"});
      return res.end(html);
    }
    if (u.pathname === "/api/projects") return send({multi: true, project: "hq", projects: ROWS, version: "1.4.4", backup_ok: true,
      backup_dir: "", platform: "mac", tmux_session: "hub-hq", storage_warning: "", config: {}, chief,
      chief_hint: {show: false, dismissed: false}, user_unread: 2});
    if (u.pathname === "/api/sidebar") {
      const cur = q.get("project") || "hq", ags = agents();
      const one = r => Object.assign({}, r, {agents: ags, statuses: ags.map(a => a.st), names: ags.map(a => ({name: a.name, label: ""}))});
      return send({multi: true, project: cur, deliverd: true, platform: "mac", tmux_session: "hub-" + cur,
        hq: Object.assign(one(row("hq", "大总管")), {name: "hq", title: "大总管", workdir: ""}), projects: ROWS.map(one), archived: [],
        chief, chief_hint: {show: false, dismissed: false}, user_unread: 2});
    }
    if (u.pathname === "/api/state") return send(state(q.get("project") && q.get("project") !== "hq" ? q.get("project") : "hq"));
    if (u.pathname === "/api/screen") return send({text: SAMPLE + (revision ? "\nrevision-" + revision : ""), suggest: ""});
    if (u.pathname === "/api/conversation") return send({available: true, started: true, more: true,
      messages: messages.slice(-Number(q.get("limit") || 40)).concat(revision ?
        [{kind:"ai",text:"revision-" + revision}] : [])});
    if (u.pathname === "/api/pending") return send({items: pending});
    if (u.pathname === "/api/user_inbox") return send({items: inbox, unread: 2});
    if (u.pathname === "/api/queued") return send({project: q.get("project") || "", name: q.get("name") || "", count: queued.length, items: queued});
    if (u.pathname === "/api/act") return send({ok: true, msg: "好"});
    if (u.pathname === "/api/providers" || u.pathname === "/api/teams") return send([]);
    if (u.pathname === "/api/config") return send({config: {}, version: "1.4.4", backup_ok: true, backup_dir: ""});
    if (u.pathname === "/api/env") return send({items: []});
    send({error: "not found"}, 404);
  });
});
function chrome() {
  const userDir = fs.mkdtempSync(path.join(TMP, "chrome-"));
  const p = spawn(CHROME, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking",
    "--use-mock-keychain", "--password-store=basic",  // 不碰用户钥匙串，避免弹系统框
    "--remote-debugging-port=0", "--user-data-dir=" + userDir, "about:blank"
  ], {stdio: ["ignore", "ignore", "pipe"]});
  let err = "";
  p.stderr.on("data", d => { err += d.toString(); });
  const portFile = path.join(userDir, "DevToolsActivePort");
  return (async () => {
    for (let i = 0; i < 100; i++) {
      if (fs.existsSync(portFile)) {
        const port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim();
        if (port) return {proc: p, port, userDir};
      }
      if (p.exitCode !== null) throw new Error("Chrome 退出：" + err.slice(-800));
      await sleep(100);
    }
    throw new Error("等不到 Chrome DevToolsActivePort：" + err.slice(-800));
  })();
}

async function cdp(port) {
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  let id = 0; const pending = {};
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (pending[m.id]) { const r = pending[m.id]; delete pending[m.id]; r(m); }
  };
  const cmd = (method, params = {}) => new Promise(resolve => {
    pending[++id] = resolve;
    ws.send(JSON.stringify({id, method, params}));
  });
  const evalJs = async expr => {
    const r = await cmd("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
    if (r.error) throw new Error(r.error.message);
    if (r.result && r.result.exceptionDetails) {
      throw new Error(r.result.exceptionDetails.exception?.description || "JS 异常");
    }
    return r.result && r.result.result ? r.result.result.value : undefined;
  };
  return {ws, cmd, evalJs};
}

// 在页面上下文中测量，返回原始数据。准备失败单独报错，不当成旧版复现。
function measure(home) {
  const el = $(home ? "hqScreen" : "screen");
  const panel = $(home ? "homeLeft" : "center");
  const q = $(home ? "hqQueuedBox" : "queuedBox");
  const side = $("sbScroll");
  // Chrome 能为关闭的 details 子节点计算 offsetHeight。读取原生 open
  // 和外框占用高度，确认收起时只剩摘要，展开时确实多占了空间。
  function fold(node) {
    const summary = node?.querySelector(":scope > summary");
    if (!summary || !node.matches("details")) return "missing";
    const h = node.getBoundingClientRect().height;
    const sh = summary.getBoundingClientRect().height;
    if (!sh) return "invisible";
    if (!node.open && Math.abs(h-sh)<2) return "closed";
    if (node.open && h>sh+2) return "open";
    return "unexpected:" + [node.open,h,sh].join("/");
  }
  const queue = fold(q.querySelector("details"));
  const inbox = fold($("userInboxBox"));
  const pending = fold($("pendingFold"));
  const scope = home ? panel : $("projectView");
  const vertical = [scope,...scope.querySelectorAll("*")].filter(x =>
    !x.closest("details:not([open])") && x.clientWidth && x.clientHeight && /auto|scroll/.test(getComputedStyle(x).overflowY) &&
    x.scrollHeight > x.clientHeight + 1).map(x => x.id || x.className);
  const rect = el.getBoundingClientRect();
  return {vertical, id:el.id, top:rect.top, bottom:rect.bottom, viewport:innerHeight,
    sidebar:[side.scrollWidth,side.clientWidth], badges:$("sbHqInbox").textContent,
    queue, inbox, pending, queueClosed:queue==="closed", queueVisible:queue==="open",
    inboxClosed:inbox==="closed", pendingClosed:pending==="closed",
    boardClosed:!$("tasks").offsetHeight && !!$("taskSummary") && !!$("taskSummary").offsetHeight};
}

const results = [];
function check(name, ok, detail) {
  results.push({name,ok});
  console.log(ok ? "PASS" : "FAIL",name,JSON.stringify(detail));
}

async function main() {
  await new Promise((resolve,reject) => server.once("error",reject).listen(0,"127.0.0.1",resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  const ch = await chrome();
  try {
    const {ws,cmd,evalJs} = await cdp(ch.port);
    const frame = () => evalJs("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))");
    async function until(expr) {
      for (let i=0;i<150;i++) {
        try { if (await evalJs(expr)) return; } catch (_) { /* navigation */ }
        await sleep(50);
      }
      throw Error("SETUP failed: " + expr + " " + JSON.stringify(await evalJs("window.__scroll145Errors")));
    }
    // 轮询由每一步显式触发，避免定时刷新与读数竞争。
    await cmd("Page.enable");
    const hook = await cmd("Page.addScriptToEvaluateOnNewDocument",{source:initScript});
    if (!hook.result?.identifier) throw Error("CDP init failed: "+JSON.stringify(hook));
    async function checkErrors() {
      const errors = await evalJs("window.__scroll145Errors");
      if (!Array.isArray(errors)) throw Error("SETUP: missing error listener");
      if (errors.length) throw Error("page errors: "+JSON.stringify(errors));
    }
    await cmd("Page.bringToFront");
    // 首次引导会清除地址中的参数。等它结束后再逐页导航，避免读到上一页。
    await cmd("Page.navigate",{url:base+"/#token=testtoken"});
    await until('typeof TOKEN!=="undefined" && !!TOKEN && !!document.getElementById("hqScreen").textContent.includes("terminal row 149")');
    let nav=0;
    async function load(home) {
      revision=0;
      const url = base + "/?run=" + (++nav);
      await cmd("Page.navigate",{url:url+(home?"#/":"#/p/main")});
      await until('location.search==="?run='+nav+'" && typeof HOME_VIEW!=="undefined" && HOME_VIEW==='+home+
        ' && document.getElementById("'+(home?"hqScreen":"screen")+'").textContent.includes("terminal row 149")'+
        ' && document.querySelector("#sbHqInbox").textContent==="2"'+
        (home?' && document.querySelectorAll(".pendcard").length===2 && !!document.querySelector("#userInboxList .uimsg")':
          ' && !!document.querySelector("#board .card")'));
      // 首页刚启动时收件人从占位名变为实际总管，等状态确定后再取排队区。
      await evalJs("loadQueued()");
      await until('document.querySelectorAll("'+(home?"#hqQueuedBox":"#queuedBox")+' .qitem").length===4');
      await frame();
      await checkErrors();
    }
    for (const [width,height] of [[1440,900],[1280,800],[390,844]]) {
      await cmd("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:width===390});
      for (const home of [true,false]) {
        const label = width + (home?" 首页 ":" 项目 ");
        await load(home);
        const read = () => evalJs("("+measure.toString()+")("+home+")");
        const first = await read();
        check(label+"唯一纵向滚动且对话在视口内",first.vertical.length===1 &&
          first.vertical[0]===first.id && first.top>=0 && first.bottom<=height+1,first);
        if (width===390) check(label+"未读角标不撑宽侧栏",
          first.sidebar[1]>0 && first.sidebar[0]<=first.sidebar[1],first.sidebar);
        const queue = home?"hqQueuedBox":"queuedBox";
        await evalJs('$("'+queue+'").querySelector("summary")?.click()');
        await frame();
        const opened = await read();
        await evalJs('$("'+queue+'").querySelector("summary")?.click()');
        await frame();
        const closed = await read();
        check(label+"排队默认折叠、展开、收起",first.queueClosed && opened.queueVisible &&
          closed.queueClosed && opened.vertical.includes(first.id) && opened.vertical.every(x=>x===first.id || x===queue),[first.queue,opened.queue,closed.queue,opened.vertical]);
        if (home) {
          for (const [id,field] of [["pendingFold","pending"],["userInboxBox","inbox"]]) {
            const click = () => evalJs('document.querySelector("#'+id+' > summary")?.click()');
            await click(); await frame();
            const layout = await read();
            await click(); await frame();
            const final = await read();
            const states = [first[field],layout[field],final[field]];
            check(label+id+" 默认收起并原位展开",states.join(",")==="closed,open,closed" &&
              layout.vertical.includes(first.id) && layout.vertical.every(x=>x===first.id || x===id),{states,scroll:layout.vertical});
          }
        } else {
          const board = await evalJs('(()=>{$("taskSummary")?.click();const t=$("tasks");showDone=true;drawBoard();'+
            'const open=!!t.open && t.scrollHeight>t.clientHeight && t.clientHeight>0;t.close?.();return open&&!t.offsetHeight})()');
          check(label+"任务抽屉能展开长列表再关闭",first.boardClosed && board,{board,closed:first.boardClosed});
        }
        // 使用既有横幅位置模拟高 72px 的状态变化，量实际视口变化与底部距离。
        const el = home?'$("hqScreen")':'$("screen")';
        const draw = home?"drawHqScreen()":"drawScreen()";
        const stats = () => evalJs('((e)=>[e.clientHeight,e.scrollTop,e.scrollHeight-e.scrollTop-e.clientHeight])('+el+')');
        await evalJs('scrollToBottom('+el+')');
        await frame();
        const start = await stats();
        const resize = async h => {
          await evalJs('(()=>{const b=$("'+(home?"hqBanner":"banner")+'");b.style.display="block";b.style.height="'+h+'px";b.style.padding="0";})()');
          await frame();
          return stats();
        };
        const small = await resize(72);
        revision=1;
        await evalJs(draw); await frame();
        const arrived = await evalJs(el+'.textContent.includes("revision-1")');
        const end = await stats();
        check(label+"横幅出现后仍贴底并显示新消息",start[0]-small[0]>40 && small[2]<2 &&
          arrived && end[2]<2,{start,small,arrived,end});
        await resize(0);
        await evalJs(el+'.scrollTop=105'); await frame();
        const before = await stats();
        await evalJs('$("'+queue+'").querySelector("summary")?.click()');
        await frame();
        const queueReading = await stats();
        await evalJs('$("'+queue+'").querySelector("summary")?.click()');
        await frame();
        await resize(72);
        revision=2;
        await evalJs(draw); await frame();
        const after = await stats();
        const held = await evalJs('!'+el+'.textContent.includes("revision-2")');
        const hintUp = await evalJs('getComputedStyle(document.getElementById("'+(home?"hqNewHint":"newHint")+'")).display !== "none"');
        await resize(0);
        await evalJs('document.getElementById("'+(home?"hqNewHint":"newHint")+'").click()');
        await until('document.getElementById("'+(home?"hqScreen":"screen")+'").textContent.includes("revision-2")');
        await frame();
        const endStats = await stats();
        check(label+"排队展开收起后上翻、横幅变化保持位置，点新内容提示后贴底显示",
          before[0]-queueReading[0]>40 && Math.abs(queueReading[1]-before[1])<2 && held && hintUp &&
          Math.abs(before[1]-after[1])<2 && endStats[2] < 2,
          {before,queueReading,after,held,hintUp,endStats});
        await evalJs('$("'+queue+'").querySelector("summary")?.click();'+
          (home?'$("userInboxBox").querySelector("summary")?.click();document.querySelector("#pendingFold summary")?.click()':'$("taskSummary")?.click()'));
        await checkErrors();
        await load(home);
        const reset = await read();
        check(label+"重新载入恢复默认折叠",reset.queueClosed &&
          (home?reset.inboxClosed && reset.pendingClosed:reset.boardClosed),reset);
      }
    }
    ws.close();
  } finally {
    if (ch.proc.exitCode === null && !ch.proc.signalCode) {
      const exited = new Promise(resolve => ch.proc.once("exit",resolve));
      ch.proc.kill("SIGKILL");
      await exited;
    }
  }
  const passed = results.filter(r=>r.ok).length;
  console.log(passed+"/"+results.length+" 项通过");
  if (results.length!==41 || (baseline ? passed!==0 : passed!==results.length)) process.exitCode=1;
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>server.close());
