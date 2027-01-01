// #421 面板终端错行/重行：真实 Chrome（WebGL）复现尺寸不一致错行，验证尺寸回报重发、重画时机、WebGL 恢复与滚动/焦点/历史保持。
const fs = require("fs");
const {spawn, execFileSync} = require("child_process");
const BASE = process.env.N421_BASE || "";
const SOCK = process.env.N421_SOCK || "";
const TOKEN = process.env.N421_TOKEN || "testtoken";
const CHROME = process.env.CHROME_BIN || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PAUSE = process.env.N421_PAUSE || "";
const USER = process.env.N421_PROFILE_DIR || fs.mkdtempSync(require("./_test_env.js").testBase() + "/n421-chrome-");
const DIAG_DIR = process.env.N421_DIAG_DIR || "";
const sleep = ms => new Promise(r => setTimeout(r, ms));
const checks = [];
function check(ok, name, detail) {
  checks.push({ok, name, detail});
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${!ok && detail ? "  [" + detail + "]" : ""}`);
  if (!ok) process.exitCode = 1;
}
function tmuxCapture() {
  const out = execFileSync("tmux", ["-L", SOCK, "capture-pane", "-p", "-t", "hub-p1:w1"], {encoding: "utf8"});
  return out.replace(/\n$/, "").split("\n").map(s => s.replace(/\s+$/, ""));
}
function tmuxWindowSize() {
  return execFileSync("tmux", ["-L", SOCK, "display-message", "-p", "-t", "hub-p1:w1", "#{window_width}x#{window_height}"],
    {encoding: "utf8"}).trim();
}
function paneInMode() {
  try {
    return execFileSync("tmux", ["-L", SOCK, "display-message", "-p", "-t", "hub-p1:w1", "#{pane_in_mode}"], {encoding: "utf8"}).trim();
  } catch (e) { return "0"; }
}
function clientSessions() {
  try {
    return execFileSync("tmux", ["-L", SOCK, "list-clients", "-F", "#{client_session}"], {encoding: "utf8"})
      .split(/\s+/).filter(Boolean);
  } catch (e) { return []; }
}
function copyTargets() {
  const out = ["hub-p1:w1"];
  for (const cs of clientSessions()) {
    const t = cs + ":w1";
    if (!out.includes(t)) out.push(t);
  }
  return out;
}
function cancelCopyMode() {
  for (const t of copyTargets()) {
    try { execFileSync("tmux", ["-L", SOCK, "send-keys", "-t", t, "-X", "cancel"], {stdio: "ignore"}); } catch (e) {}
  }
}
function anyCopyMode() {
  for (const t of copyTargets()) {
    try {
      const v = execFileSync("tmux", ["-L", SOCK, "display-message", "-p", "-t", t, "#{pane_in_mode}"], {encoding: "utf8"}).trim();
      if (v === "1") return true;
    } catch (e) {}
  }
  return false;
}
async function cancelCopyModeAndWait() {
  for (let i = 0; i < 30; i++) {
    cancelCopyMode();
    await sleep(80);
    if (!anyCopyMode()) {
      await sleep(200);
      if (!anyCopyMode()) return true;
    }
  }
  return !anyCopyMode();
}
const PY_PEER = `import os, pty, sys, fcntl, termios, struct, signal
sock = sys.argv[1]; cols = int(sys.argv[2]); rows = int(sys.argv[3])
pid, fd = pty.fork()
if pid == 0:
    try:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except Exception:
        pass
    try:
        os.execvp("tmux", ["tmux", "-L", sock, "attach-session", "-t", "hub-p1"])
    finally:
        os._exit(1)
try:
    while True:
        try:
            if not os.read(fd, 65536):
                break
        except OSError:
            break
finally:
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
`;
function spawnPeer(cols, rows) {
  const env = Object.assign({}, process.env, {TERM: "xterm-256color"});
  delete env.TMUX; delete env.TMUX_PANE;
  return spawn("python3", ["-c", PY_PEER, SOCK, String(cols), String(rows)],
    {stdio: "ignore", detached: true, env});
}
function killPeer(p) {
  if (!p) return;
  try { process.kill(-p.pid, "SIGTERM"); } catch (e) { try { p.kill("SIGKILL"); } catch (x) {} }
}
function diagFiles() {
  try { return fs.readdirSync(DIAG_DIR).filter(n => /^garble-.*\.json$/.test(n)).length; } catch (e) { return 0; }
}
function tmuxHistory() {
  const out = execFileSync("tmux", ["-L", SOCK, "capture-pane", "-p", "-S", "-500", "-t", "hub-p1:w1"], {encoding: "utf8"});
  return out.replace(/\n$/, "").split("\n").map(s => s.replace(/\s+$/, ""));
}
function cleanCopyLine(s) {
  return String(s || "").replace(/\s+\d{2}:\d{2}\s+\[\d+\/\d+\]\s*$/, "").replace(/\s+$/, "");
}
function sliceOk(lines, hist) {
  const clean = lines.map(cleanCopyLine);
  for (let st = 0; st < hist.length; st++) {
    if (hist[st] !== clean[0]) continue;
    if (clean.every((l, i) => l === (hist[st + i] || ""))) return true;
  }
  return false;
}
(async () => {
  if (!BASE || !SOCK) throw new Error("需要 N421_BASE 和 N421_SOCK");
  const proc = spawn(CHROME, ["--headless=new", "--no-first-run", "--no-default-browser-check", "--enable-webgl",
    "--disable-extensions", "--disable-background-networking", "--use-mock-keychain", "--password-store=basic",
    "--remote-debugging-port=0", "--user-data-dir=" + USER, "about:blank"], {stdio: ["ignore", "ignore", "pipe"]});
  let err = ""; proc.stderr.on("data", d => err += d.toString());
  process.on("exit", () => { try { proc.kill("SIGKILL"); } catch (e) {} });
  const portFile = USER + "/DevToolsActivePort"; let port = "";
  for (let i = 0; i < 1200 && !port; i++) { if (fs.existsSync(portFile)) port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim(); if (!port) await sleep(50); }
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
  const wait = async (expr, desc, ms = 30000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { if (await ev(expr)) return; } catch (e) {} await sleep(80); }
    let dbg = null; try { dbg = await ev(`({href:location.href, pty:typeof ptyState!=="undefined"?[ptyState,ptyReady,!!(typeof ptyTerm!=="undefined"&&ptyTerm),ptyFailKey]:null, buf: typeof ptyTerm!=="undefined"&&ptyTerm?{baseY:ptyTerm.buffer.active.baseY,blen:ptyTerm.buffer.active.length,rows:ptyTerm.rows,cols:ptyTerm.cols,line0:ptyTerm.buffer.active.getLine(0)?.translateToString(true)?.slice(0,80)}:null, tm: typeof tmuxCapture==="function"?tmuxCapture().slice(0,3):null, errs:window.__browserErrors||[]})`); } catch (e) {}
    throw new Error("等待超时：" + desc + " " + JSON.stringify(dbg));
  };
  const waitFor = async (fn, desc, ms = 6000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { const v = await fn(); if (v) return v; } catch (e) {} await sleep(80); }
    throw new Error("等待超时：" + desc);
  };
  const wslog = () => ev(`window.__wslog || []`);
  const redraws = async () => (await wslog()).filter(x => { try { return JSON.parse(x).type === "redraw"; } catch (e) { return false; } }).length;
  const resizeMsgs = async () => (await wslog()).map(x => { try { return JSON.parse(x); } catch (e) { return null; } })
    .filter(x => x && x.type === "resize");
  const readX = async () => ev(`(() => { const b = ptyTerm.buffer.active, out = [];
    for (let y = 0; y < ptyTerm.rows; y++) { const l = b.getLine(b.viewportY + y); out.push(l ? l.translateToString(true).replace(/\\s+$/, "") : ""); }
    return {rows: ptyTerm.rows, cols: ptyTerm.cols, lines: out, viewportY: b.viewportY, baseY: b.baseY, blen: b.length,
      webgl: !!ptyWebglAddon, sent: [ptySentCols, ptySentRows]}; })()`);
  const diffCount = (x, tm) => {
    const tr = tm.slice(-x.rows); let n = 0;
    for (let i = 0; i < x.rows; i++) if (String(x.lines[i] || "") !== String(tr[i] || "")) n++;
    return n;
  };
  let peerProc = null;
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1000, height: 800, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.addScriptToEvaluateOnNewDocument", {source:
      "window.__browserErrors=[];addEventListener('error',e=>window.__browserErrors.push(String(e.message)));" +
      "addEventListener('unhandledrejection',e=>window.__browserErrors.push(String(e.reason)));"});
    await cmd("Page.navigate", {url: `${BASE}/#token=${TOKEN}`});
    await wait(`typeof TOKEN !== "undefined" && TOKEN && typeof META !== "undefined" && META.multi === true`, "面板加载");
    await ev(`location.hash = "#/p/p1"; true`);
    await wait(`typeof S !== "undefined" && S.project === "p1"`, "进入 p1");
    await ev(`(() => { window.__wslog = []; const os = WebSocket.prototype.send; WebSocket.prototype.send = function(d) { if (typeof d === "string") window.__wslog.push(d); return os.call(this, d); }; return true; })()`);
    await ev(`pick("w1"); true`);
    await wait(`typeof ptyTerm !== "undefined" && ptyTerm && ptyState === "open" && ptyReady && !!document.querySelector(".xterm")`, "终端连接");
    await wait(`(() => { const b = ptyTerm.buffer.active; return b.baseY >= 1; })()`, "终端积累历史", 12000);
    if (PAUSE) fs.writeFileSync(PAUSE, "1");
    await sleep(700);
    const baseX = await readX();
    const baseTm = tmuxCapture();
    const h0 = parseInt(tmuxWindowSize().split("x")[1], 10);
    check(baseX.rows === baseTm.length && baseX.rows === h0 && diffCount(baseX, baseTm) === 0,
      "421 基线：真实 Chrome+WebGL 终端可见行与 tmux capture-pane 逐行一致（数据正确）",
      JSON.stringify({rows: baseX.rows, tmRows: baseTm.length, win: tmuxWindowSize(), webgl: baseX.webgl, diffs: diffCount(baseX, baseTm)}));
    check(baseX.webgl, "421 WebGL 渲染已启用（真实 Chrome WebGL 路径）", JSON.stringify({webgl: baseX.webgl}));

    // 1) 尺寸不一致：服务端/ tmux 实际行列被改成 R+1，面板应从 size 回报发现不一致，重发一次尺寸并重画，不循环
    const R = baseX.rows, C = baseX.cols;
    const logBefore = (await wslog()).length;
    await ev(`(() => { ptyWs.send(JSON.stringify({type: "resize", cols: ptyTerm.cols, rows: ptyTerm.rows + 1})); return true; })()`);
    await waitFor(async () => parseInt(tmuxWindowSize().split("x")[1], 10) === R, "尺寸回报后 tmux 回到面板行数", 5000);
    await sleep(1100);
    const afterMismatchX = await readX();
    const afterMismatchTm = tmuxCapture();
    const logSlice = (await wslog()).slice(logBefore).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    const resends = logSlice.filter(x => x.type === "resize" && x.rows === R);
    const redAfter = logSlice.filter(x => x.type === "redraw").length;
    const resizeCount1 = (await resizeMsgs()).length;
    await sleep(900);
    const resizeCount2 = (await resizeMsgs()).length;
    check(afterMismatchX.rows === R && parseInt(tmuxWindowSize().split("x")[1], 10) === R && resends.length === 1 &&
      redAfter >= 1 && resizeCount2 === resizeCount1 && diffCount(afterMismatchX, afterMismatchTm) === 0,
      "421 服务端回报 tmux 实际行列：对不上时面板重发一次尺寸并重画，不循环；可见行恢复与 tmux 一致",
      JSON.stringify({R, resends, redAfter, resizeCount1, resizeCount2, win: tmuxWindowSize(), diffs: diffCount(afterMismatchX, afterMismatchTm), logSlice}));

    // 2) 滚轮上翻、翻看时不重画；滚动停下对齐时不重画；回到底部画面仍一致
    const red0 = await redraws();
    const pos = await ev(`(() => { const r = document.getElementById("termHost").getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()`);
    const baseLine0 = tmuxCapture()[0];
    for (let i = 0; i < 6; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: -120}); await sleep(50); }
    await sleep(550);
    const scrolled = await readX();
    const scrolledHist = tmuxHistory();
    const red1 = await redraws();
    for (let i = 0; i < 14; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: 120}); await sleep(50); }
    await sleep(500);
    if (paneInMode() === "1" || clientSessions().length) await cancelCopyModeAndWait();
    const backX = await readX();
    const backTm = tmuxCapture();
    check(scrolled.lines[0] !== baseX.lines[0] && sliceOk(scrolled.lines, scrolledHist) && red1 === red0 &&
      diffCount(backX, backTm) === 0,
      "421 滚轮上翻/翻看（tmux 历史）不重画（不在每次滚动都重画），回到底部画面仍与 tmux 逐行一致",
      JSON.stringify({baseLine0, scrolledLine0: scrolled.lines[0], scrollOk: sliceOk(scrolled.lines, scrolledHist), red0, red1, backDiffs: diffCount(backX, backTm)}));

    // 2b) 滚动停下后发现行列不一致：补一次尺寸+重画，不循环
    const redS0 = await redraws(), logS0 = (await wslog()).length;
    await ev(`(() => { ptyTerm._srvRows = ptyTerm.rows + 1; return true; })()`);
    await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: -120});
    await waitFor(async () => (await redraws()) > redS0, "滚动停下发现不一致后重画", 2500);
    await sleep(800);
    const sLog = (await wslog()).slice(logS0).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    const sRes = sLog.filter(x => x.type === "resize" && x.rows === R);
    const sRed = sLog.filter(x => x.type === "redraw").length;
    for (let i = 0; i < 4; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: 120}); await sleep(40); }
    await sleep(350);
    if (paneInMode() === "1") await cancelCopyModeAndWait();
    let sX = await readX();   // 退出翻看后画面要一点时间恢复，最多等 5 秒
    for (let i = 0; i < 50 && diffCount(sX, tmuxCapture()) !== 0; i++) { await sleep(100); sX = await readX(); }
    const sRes2 = (await resizeMsgs()).length;
    check(sRes.length === 1 && sRed >= 1 && diffCount(sX, tmuxCapture()) === 0,
      "421 滚动停下后发现行列不一致：重发一次尺寸并重画，不循环",
      JSON.stringify({sRes, sRed, sRes2, diffs: diffCount(sX, tmuxCapture())}));

    // 3) 面板本地改尺寸（前后总数相同）也要补一次整屏重画，合并且间隔至少 300ms
    const redLocal0 = await redraws();
    const tLocal = Date.now();
    await ev(`(() => { const cc = ptyTerm.cols, rr = ptyTerm.rows; ptyTerm.resize(cc, rr - 1); ptyTerm.resize(cc, rr); return true; })()`);
    await waitFor(async () => (await redraws()) > redLocal0, "本地尺寸变化后整屏重画", 2500);
    const localElapsed = Date.now() - tLocal;
    await sleep(500);
    const redLocal1 = await redraws();
    check(redLocal1 === redLocal0 + 1 && localElapsed >= 280 && localElapsed <= 1200,
      "421 面板终端本地改尺寸（前后总数相同）补一次整屏重画，合并且至少间隔 300ms",
      JSON.stringify({redLocal0, redLocal1, localElapsed}));

    // 4) 页面从后台回来：清 WebGL 字形缓存并刷新，补整屏重画；不打断翻看位置、不抢焦点、不清历史
    for (let i = 0; i < 6; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: -120}); await sleep(50); }
    await sleep(550);
    const beforeVis = await readX();
    await ev(`(() => { const b = document.getElementById("topNewAgentBtn"); if (b) b.focus(); window.__atlas = 0; if (ptyWebglAddon && ptyWebglAddon.clearTextureAtlas) { const o = ptyWebglAddon.clearTextureAtlas.bind(ptyWebglAddon); ptyWebglAddon.clearTextureAtlas = () => { window.__atlas++; return o(); }; } return true; })()`);
    const focusBefore = await ev(`(document.activeElement && (document.activeElement.id || document.activeElement.tagName)) || ""`);
    const redVis0 = await redraws();
    const tVis = Date.now();
    await ev(`document.dispatchEvent(new Event("visibilitychange")); true`);
    await waitFor(async () => (await redraws()) > redVis0, "回到前台整屏重画", 2500);
    const visElapsed = Date.now() - tVis;
    await sleep(500);
    const afterVis = await readX();
    const visInfo = await ev(`({atlas: window.__atlas || 0, focus: (document.activeElement && (document.activeElement.id || document.activeElement.tagName)) || "", blen: ptyTerm.buffer.normal.length + ptyTerm.buffer.alternate.length})`);
    check(beforeVis.lines[0] !== baseX.lines[0] && sliceOk(beforeVis.lines, tmuxHistory()) && visElapsed >= 280 && visInfo.atlas >= 1 &&
      afterVis.lines.every((l, i) => l === beforeVis.lines[i]) && visInfo.blen >= beforeVis.blen &&
      visInfo.focus === focusBefore && (await redraws()) > redVis0,
      "421 页面从后台回来：清 WebGL 字形缓存并刷新、补整屏重画；翻看位置/焦点/历史不变",
      JSON.stringify({baseLine0: baseX.lines[0], beforeLine0: beforeVis.lines[0], beforePos: [beforeVis.viewportY, beforeVis.baseY], afterLine0: afterVis.lines[0], scrollOk: sliceOk(beforeVis.lines, tmuxHistory()), sameAfter: afterVis.lines.every((l, i) => l === beforeVis.lines[i]), blenBefore: beforeVis.blen, visInfo, focusBefore, visElapsed}));

    // 4b) 新证据：输出停止后自动比对，往 xterm 写脏几行 1.5 秒内自动恢复；并落本机诊断（600/700，最多 5 份）
    for (let i = 0; i < 22; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: 120}); await sleep(30); }
    await sleep(350);
    await cancelCopyModeAndWait();
    await sleep(2600);  // 滚轮翻看保护窗口（2.5 秒）过期后再写脏，验证恢复本身在 1.5 秒内
    const DIRT = "\x1b[2;1H\x1b[2K GARBLED-LINE-1\r\n\x1b[3;1H\x1b[2K OLD-REMAINS-2";
    const logD0 = (await wslog()).length, tD = Date.now();
    await ev(`(() => { ptyTerm.write(${JSON.stringify(DIRT)}); return true; })()`);
    await waitFor(async () => diffCount(await readX(), tmuxCapture()) === 0, "xterm 写脏后自动恢复", 2200);
    const dirtyRecoverMs = Date.now() - tD;
    await sleep(450);
    const dLog = (await wslog()).slice(logD0).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    const dCap = dLog.filter(x => x.type === "capture").length, dRed = dLog.filter(x => x.type === "redraw").length, dDiag = dLog.filter(x => x.type === "diag").length;
    let diagInfo = {dirMode: 0, names: [], fileMode: 0, diffCount: 0, recentBytes: 0, hasLines: false,
      renderer: "", rendererPref: "", dpr: 0, uptimeMs: 0};
    try {
      diagInfo.dirMode = fs.statSync(DIAG_DIR).mode & 0o777;
      const names = fs.readdirSync(DIAG_DIR).filter(n => /^garble-.*\.json$/.test(n)).sort();
      diagInfo.names = names.length;
      if (names.length) {
        const files = names.map(n => ({n, p: DIAG_DIR + "/" + n, mt: fs.statSync(DIAG_DIR + "/" + n).mtimeMs})).sort((a, b) => b.mt - a.mt);
        diagInfo.fileMode = fs.statSync(files[0].p).mode & 0o777;
        const j = JSON.parse(fs.readFileSync(files[0].p, "utf8"));
        diagInfo.diffCount = Array.isArray(j.diff) ? j.diff.length : 0;
        diagInfo.recentBytes = Number(j.recent_bytes || 0);
        diagInfo.hasLines = Array.isArray(j.xterm_lines) && Array.isArray(j.tmux_lines) && j.xterm_lines.length > 0;
        diagInfo.renderer = String(j.renderer || "");
        diagInfo.rendererPref = String(j.renderer_pref || "");
        diagInfo.dpr = Number(j.dpr || 0);
        diagInfo.uptimeMs = Number(j.uptime_ms || 0);
      }
    } catch (e) {}
    check(dirtyRecoverMs <= 1500 && dCap >= 1 && dRed >= 1 && dDiag >= 1 &&
      diagInfo.dirMode === 0o700 && diagInfo.names >= 1 && diagInfo.names <= 5 && diagInfo.fileMode === 0o600 &&
      diagInfo.diffCount >= 1 && diagInfo.hasLines && diagInfo.recentBytes > 0 &&
      diagInfo.renderer === "webgl" && diagInfo.dpr > 0 && diagInfo.uptimeMs > 0,
      "421 输出停下自动比对：写脏 xterm 1.5 秒内本地重绘+tmux 重画恢复；诊断文件仅本人可读、最多 5 份、含差异/最近输出/渲染方式/DPR/页面时长",
      JSON.stringify({dirtyRecoverMs, dCap, dRed, dDiag, diagInfo}));

    // 4c) 空闲/new输出才比：恢复后无新输出不产生请求
    await sleep(1300);
    const idle0 = (await wslog()).length;
    await sleep(1400);
    const idle1 = (await wslog()).length;
    check(idle1 === idle0, "421 空闲时不产生 capture/redraw 请求（没有新输出就不比）", JSON.stringify({idle0, idle1}));

    // 4c2) 本地整屏重绘独立触发：数据一致时输出停下 600ms 也重绘一次；持续输出 5 秒最多一次
    const redIP0 = await redraws();
    await ev(`(() => { window.__refreshes = []; const orig = ptyTerm.refresh.bind(ptyTerm); window.__origRefresh = ptyTerm.refresh;
      ptyTerm.refresh = function(a, b) { window.__refreshes.push(Date.now()); return orig(a, b); }; return true; })()`);
    await ev(`(() => { ptyTerm.write("\x1b[0m"); return true; })()`);
    await sleep(950);
    const ipN = await ev(`window.__refreshes.length`);
    const ipTimes = await ev(`window.__refreshes.slice()`);
    const redIP1 = await redraws();
    check(ipN >= 1 && redIP1 === redIP0,
      "421 本地整屏重绘独立触发：数据一致时输出停下 600ms 也重绘（term.refresh/清字形缓存），不依赖比对不一致",
      JSON.stringify({ipN, ipTimes, redIP0, redIP1}));
    await ev(`(() => { window.__refreshes = []; window.__contEnd = Date.now() + 5400;
      window.__contTimer = setInterval(() => { if (Date.now() < window.__contEnd) ptyTerm.write("\\x1b[0m"); else clearInterval(window.__contTimer); }, 120);
      return true; })()`);
    const contStart = Date.now();
    const contEnd = await ev(`window.__contEnd`);
    await sleep(5800);
    const contAll = await ev(`window.__refreshes.slice()`);
    const contTimes = contAll.filter(t => t <= contEnd);
    const contN = contTimes.length;
    await ev(`(() => { if (window.__origRefresh) ptyTerm.refresh = window.__origRefresh; return true; })()`);
    check(contN === 1, "421 持续输出时本地整屏重绘每 5 秒最多一次（5.4 秒内恰好 1 次）",
      JSON.stringify({contN, contTimes, contAll, contStart, contEnd, contElapsed: Date.now() - contStart}));
    await sleep(800);

    // 4d) 输入法组字时不打断：不比对/不重画，组字结束可恢复
    const logC0 = (await wslog()).length;
    await ev(`window.dispatchEvent(new CompositionEvent("compositionstart")); true`);
    await ev(`(() => { ptyTerm.write("\x1b[2;1H\x1b[2K COMPOSE-DIRTY"); return true; })()`);
    await sleep(1000);
    const compBusy = await readX();
    const compLog = (await wslog()).slice(logC0).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    await ev(`window.dispatchEvent(new CompositionEvent("compositionend")); true`);
    await waitFor(async () => diffCount(await readX(), tmuxCapture()) === 0, "组字结束后恢复", 2500);
    const compX = await readX();
    check(compBusy.lines.join("\n").includes("COMPOSE-DIRTY") && !compLog.some(x => x.type === "capture" || x.type === "redraw") &&
      diffCount(compX, tmuxCapture()) === 0,
      "421 输入法组字时不比对/不重画（不打断组字），组字结束输出后可恢复",
      JSON.stringify({busyDirty: compBusy.lines.join("\n").includes("COMPOSE-DIRTY"), compLog}));

    // 4e) 选字时不打断、不丢选区
    await ev(`(() => { ptyTerm.select(0, 0, 12); return true; })()`);
    const sel0 = await ev(`ptyTerm.getSelection() || ""`);
    const logSel0 = (await wslog()).length;
    await ev(`(() => { ptyTerm.write("\x1b[2;1H\x1b[2K SELECT-DIRTY"); return true; })()`);
    await sleep(1000);
    const selBusy = await readX();
    const sel1 = await ev(`ptyTerm.getSelection() || ""`);
    const selLog = (await wslog()).slice(logSel0).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    await ev(`(() => { ptyTerm.clearSelection(); return true; })()`);
    await waitFor(async () => diffCount(await readX(), tmuxCapture()) === 0, "取消选字后恢复", 2500);
    check(sel0.length > 0 && sel1 === sel0 && selBusy.lines.join("\n").includes("SELECT-DIRTY") &&
      !selLog.some(x => x.type === "capture" || x.type === "redraw"),
      "421 选字/有选区时不比对/不重画，选区不丢；取消选字后可恢复",
      JSON.stringify({sel0: sel0.slice(0, 20), sel1: sel1.slice(0, 20), selLog}));

    // 4f) 翻看历史时不打断；回到底部后可用“视图”旁 ↻ 手动重画一次，不用切视图
    for (let i = 0; i < 6; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: -120}); await sleep(40); }
    await sleep(250);
    const logSc0 = (await wslog()).length;
    await ev(`(() => { ptyTerm.write("\x1b[2;1H\x1b[2K SCROLL-DIRTY"); return true; })()`);
    await sleep(1000);
    const scDirty = await readX();
    const scLog = (await wslog()).slice(logSc0).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    for (let i = 0; i < 24; i++) { await cmd("Input.dispatchMouseEvent", {type: "mouseWheel", x: pos.x, y: pos.y, deltaX: 0, deltaY: 120}); await sleep(25); }
    await sleep(300);
    await cancelCopyModeAndWait();
    const viewBefore = await ev(`viewMode`);
    const redM0 = await redraws();
    await ev(`document.getElementById("termRedrawBtn").click(); true`);
    await waitFor(async () => diffCount(await readX(), tmuxCapture()) === 0 && (await redraws()) > redM0, "手动重画恢复", 2500);
    const viewAfter = await ev(`viewMode`);
    const manualRed = (await redraws()) > redM0;
    check(scDirty.lines.join("\n").includes("SCROLL-DIRTY") && !scLog.some(x => x.type === "capture" || x.type === "redraw") &&
      manualRed && viewBefore === "term" && viewAfter === "term",
      "421 翻看历史时不比对/不重画不打断；回到底部点视图旁 ↻ 可手动重画一次且不切换视图",
      JSON.stringify({scDirty: scDirty.lines.join("\n").includes("SCROLL-DIRTY"), scLog, manualRed, viewBefore, viewAfter}));

    // 4g) 渲染方式：桌面应用 WebKit 默认 DOM，Chrome 保持 WebGL；配置可切回 WebGL/DOM/自动
    const renderCfg = await ev(`(() => {
      const origUA = navigator.userAgent;
      let desktopMode = "", desktopDom = false, forcedWebgl = false, chromeMode = "", chromeWebgl = false, labels = [];
      try {
        Object.defineProperty(navigator, "userAgent", {value: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)", configurable: true});
        window.__TAURI_INTERNALS__ = {};
        localStorage.termRenderer = "auto";
        syncTermRenderMenuLabel();
        desktopMode = termRendererMode();
        labels.push(document.getElementById("termRenderMenuBtn").textContent);
        applyTermRenderer();
        desktopDom = !ptyWebglAddon;
        localStorage.termRenderer = "webgl";
        syncTermRenderMenuLabel();
        labels.push(document.getElementById("termRenderMenuBtn").textContent);
        applyTermRenderer();
        forcedWebgl = !!ptyWebglAddon;
        localStorage.termRenderer = "auto";
        delete window.__TAURI_INTERNALS__;
        Object.defineProperty(navigator, "userAgent", {value: origUA, configurable: true});
        syncTermRenderMenuLabel();
        labels.push(document.getElementById("termRenderMenuBtn").textContent);
        applyTermRenderer();
        chromeMode = termRendererMode();
        chromeWebgl = !!ptyWebglAddon;
      } finally {
        try { delete window.__TAURI_INTERNALS__; } catch (e) {}
        try { Object.defineProperty(navigator, "userAgent", {value: origUA, configurable: true}); } catch (e) {}
        localStorage.termRenderer = "auto";
      }
      return {desktopMode, desktopDom, forcedWebgl, chromeMode, chromeWebgl, labels};
    })()`);
    check(renderCfg.desktopMode === "dom" && renderCfg.desktopDom && renderCfg.forcedWebgl &&
      renderCfg.chromeMode === "webgl" && renderCfg.chromeWebgl &&
      /DOM/.test(renderCfg.labels[0]) && /WebGL/.test(renderCfg.labels[1]) && /自动/.test(renderCfg.labels[2]),
      "421 桌面应用 WebKit 默认 DOM 渲染、Chrome 保持 WebGL；配置可切回 WebGL/DOM/自动",
      JSON.stringify(renderCfg));

    // 4h) iTerm 与面板大小不同：跳过文本比对，不重画/不写诊断，只本地重绘；总限 1 分钟最多 4 次比对重画、10 分钟最多 1 份诊断
    await sleep(2600);
    const panelSz = await readX();
    const logPv0 = (await wslog()).length, redPv0 = await redraws(), filesPv0 = diagFiles();
    await ev(`(() => { window.__peerRefresh = 0; window.__peerOrigRefresh = ptyTerm.refresh;
      const orig = ptyTerm.refresh.bind(ptyTerm);
      ptyTerm.refresh = function(a, b) { window.__peerRefresh++; return orig(a, b); }; return true; })()`);
    const peer = spawnPeer(160, 50); peerProc = peer;
    await waitFor(async () => tmuxWindowSize() === "160x50", "第二客户端把窗口改成 160x50", 5000);
    const peerStart = Date.now();
    for (let i = 0; i < 10; i++) {
      try { fs.unlinkSync(PAUSE); } catch (e) {}
      await sleep(220);
      fs.writeFileSync(PAUSE, "1");
      await sleep(1000);
    }
    const pvLog = (await wslog()).slice(logPv0).map(x => { try { return JSON.parse(x); } catch (e) { return null; } }).filter(Boolean);
    const pvRed = pvLog.filter(x => x.type === "redraw").length, pvDiag = pvLog.filter(x => x.type === "diag").length;
    const pvCap = pvLog.filter(x => x.type === "capture").length;
    const redPv1 = await redraws(), filesPv1 = diagFiles();
    const peerRefresh = await ev(`(() => { const n = window.__peerRefresh; if (window.__peerOrigRefresh) ptyTerm.refresh = window.__peerOrigRefresh; return n; })()`);
    const pvElapsed = Date.now() - peerStart;
    check(tmuxWindowSize() === "160x50" && redPv1 === redPv0 && pvRed === 0 && pvDiag === 0 && filesPv0 === 1 && filesPv1 === filesPv0 && peerRefresh > 0,
      "421 iTerm/面板窗口大小不同（160x50 vs 面板）时跳过文本比对：持续输出 10 次停下，重画和诊断都是 0，只做本地重绘",
      JSON.stringify({tmux: tmuxWindowSize(), panel: [panelSz.cols, panelSz.rows], redPv0, redPv1, pvRed, pvDiag, pvCap, filesPv0, filesPv1, peerRefresh, pvElapsed}));
    killPeer(peer); peerProc = null;
    await waitFor(async () => tmuxWindowSize() === panelSz.cols + "x" + panelSz.rows, "窗口回到面板大小", 5000);
    const redRec0 = await redraws(), tRec = Date.now();
    await ev(`(() => { ptyTerm.write("\\x1b[2;1H\\x1b[2K PEER-DIRTY"); return true; })()`);
    await waitFor(async () => diffCount(await readX(), tmuxCapture()) === 0, "大小恢复后写脏仍能自动恢复", 3000);
    const redRec1 = await redraws();
    const filesRec = diagFiles();
    check(diffCount(await readX(), tmuxCapture()) === 0 && redRec1 > redRec0 && filesRec === filesPv0,
      "421 大小一致后写脏仍能自动恢复（iTerm 断开、窗口回到面板大小）；同连接 10 分钟内诊断仍只 1 份",
      JSON.stringify({tmux: tmuxWindowSize(), panel: [panelSz.cols, panelSz.rows], redRec0, redRec1, filesRec, recoverMs: Date.now() - tRec}));

    // 5) WebGL 丢失上下文：清字形缓存并刷新；反复丢失退回普通渲染
    const lost1 = await ev(`(() => { const cs = [...document.querySelectorAll("#termHost canvas")]; cs.forEach(c => c.dispatchEvent(new Event("webglcontextlost", {cancelable: true}))); return {n: cs.length, addon: !!ptyWebglAddon}; })()`);
    await sleep(3400);
    const afterLoss1 = await ev(`({addon: !!ptyWebglAddon, losses: ptyTerm._webglLosses || 0, disabled: !!ptyTerm._webglDisabled})`);
    const lost2 = await ev(`(() => { const cs = [...document.querySelectorAll("#termHost canvas")]; cs.forEach(c => c.dispatchEvent(new Event("webglcontextlost", {cancelable: true}))); return {n: cs.length}; })()`);
    await sleep(3400);
    const afterLoss2 = await ev(`({addon: !!ptyWebglAddon, losses: ptyTerm._webglLosses || 0, disabled: !!ptyTerm._webglDisabled})`);
    check(lost1.n > 0 && afterLoss1.addon && afterLoss1.losses >= 1 && !afterLoss1.disabled &&
      lost2.n > 0 && afterLoss2.losses >= 2 && afterLoss2.disabled && !afterLoss2.addon,
      "421 WebGL 上下文丢失后重建并清字形缓存刷新；反复丢失退回普通渲染",
      JSON.stringify({lost1, afterLoss1, lost2, afterLoss2}));
    const errs = await ev(`window.__browserErrors || []`);
    check(errs.length === 0, "421 浏览器无脚本异常", JSON.stringify(errs));
  } finally {
    killPeer(peerProc);
    try { ws.close(); } catch (e) {}
    try { proc.kill("SIGKILL"); } catch (e) {}
  }
  const passed = checks.filter(x => x.ok).length;
  console.log(`\n${passed}/${checks.length} 项通过`);
  process.exit(process.exitCode || 0);
})().catch(e => { console.error("ERROR", e && e.stack || e); process.exit(1); });
