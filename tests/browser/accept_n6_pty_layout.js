// N6 终端视图画花：确认条出现→消失期间持续输出，稳定后 xterm 可见行应与 tmux capture-pane 逐行一致。
const fs = require("fs");
const {spawn, execFileSync} = require("child_process");
const BASE = process.env.N6_BASE || "";
const SOCK = process.env.N6_SOCK || "";
const TOKEN = process.env.N6_TOKEN || "testtoken";
const CHROME = process.env.CHROME_BIN || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PAUSE = process.env.N6_PAUSE || "";
const sleep = ms => new Promise(r => setTimeout(r, ms));
const USER = process.env.N6_PROFILE_DIR || fs.mkdtempSync(require("./_test_env.js").testBase() + "/n6-chrome-");
function tmuxCapture() {
  const out = execFileSync("tmux", ["-L", SOCK, "capture-pane", "-p", "-t", "hub-p1:w1"], {encoding: "utf8"});
  return out.replace(/\n$/, "").split("\n").map(s => s.replace(/\s+$/, ""));
}
function tmuxSize() {
  return execFileSync("tmux", ["-L", SOCK, "list-panes", "-t", "hub-p1:w1", "-F", "#{pane_width}x#{pane_height}"], {encoding: "utf8"}).trim();
}
(async () => {
  if (!BASE || !SOCK) throw new Error("需要 N6_BASE 和 N6_SOCK");
  const proc = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--use-mock-keychain", "--password-store=basic",
    "--remote-debugging-port=0", "--user-data-dir=" + USER, "about:blank"], {stdio: ["ignore", "ignore", "pipe"]});
  let err = ""; proc.stderr.on("data", d => err += d.toString());
  process.on("exit", () => { try { proc.kill("SIGKILL"); } catch (e) {} });
  const portFile = USER + "/DevToolsActivePort";
  let port = "";
  for (let i = 0; i < 1200 && !port; i++) {
    if (fs.existsSync(portFile)) port = fs.readFileSync(portFile, "utf8").split("\n")[0].trim();
    if (!port) await sleep(50);
  }
  if (!port) throw new Error("Chrome 端口没出来：" + err.slice(-400));
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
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
    let dbg = null; try { dbg = await ev(`({href: location.href, pty: typeof ptyState !== "undefined" ? [ptyState, ptyReady, !!(typeof ptyTerm !== "undefined" && ptyTerm), ptyFailKey] : null, toast: document.getElementById("toast") ? document.getElementById("toast").textContent : "", errs: window.__n6errs || []})`); } catch (e) {}
    throw new Error("等待超时：" + desc + " " + JSON.stringify(dbg));
  };
  try {
    await cmd("Emulation.setDeviceMetricsOverride", {width: 1000, height: 800, deviceScaleFactor: 1, mobile: false});
    await cmd("Page.navigate", {url: `${BASE}/#token=${TOKEN}`});
    await wait(`typeof TOKEN !== "undefined" && TOKEN && typeof META !== "undefined" && META.multi === true`, "面板加载");
    await ev(`location.hash = "#/p/p1"; true`);
    await wait(`typeof S !== "undefined" && S.project === "p1"`, "进入 p1");
    await ev(`(() => { window.__wslog = []; const os = WebSocket.prototype.send; WebSocket.prototype.send = function(d) { if (typeof d === "string") window.__wslog.push(d); return os.call(this, d); }; return true; })()`);
    await ev(`pick("w1"); true`);
    await wait(`typeof ptyTerm !== "undefined" && ptyTerm && ptyState === "open" && ptyReady && !!document.querySelector(".xterm")`, "终端连接");
    await wait(`(() => { const b = ptyTerm.buffer.active; for (let y = 0; y < b.length; y++) { const l = b.getLine(y); if (l && l.translateToString(true).includes("OUT-")) return true; } return false; })()`, "终端有输出");
    // 确认条出现 → 消失，期间 tmux 持续输出
    await ev(`(() => { const b = document.getElementById("banner"); b.style.display = "block"; b.innerHTML = '<div style="height:110px">确认框：测试确认条出现又消失</div>'; return true; })()`);
    await sleep(200);
    await ev(`(() => { const b = document.getElementById("banner"); b.style.display = "none"; b.innerHTML = ""; return true; })()`);
    await sleep(800);
    if (PAUSE) fs.writeFileSync(PAUSE, "1");
    const readX = async () => ev(`(() => { const b = ptyTerm.buffer.active, out = [];
      for (let y = 0; y < ptyTerm.rows; y++) { const l = b.getLine(b.viewportY + y); out.push(l ? l.translateToString(true) : ""); }
      const h = document.getElementById("termHost"), cs = getComputedStyle(h), el = document.querySelector(".xterm");
      const dims = ptyTerm._core && ptyTerm._core._renderService && ptyTerm._core._renderService.dimensions;
      return {rows: ptyTerm.rows, cols: ptyTerm.cols, lines: out, viewportY: b.viewportY, baseY: b.baseY, blen: b.length,
        dbg: {baseY: b.baseY, blen: b.length, wslog: window.__wslog || [], hostH: h.clientHeight, cssH: cs.height, hostW: h.clientWidth, elH: el ? el.clientHeight : 0,
          sent: [ptySentCols, ptySentRows], lastHost: [ptyTerm._lastHostH, ptyTerm._lastHostW],
          cell: dims && dims.css && dims.css.cell ? [dims.css.cell.width, dims.css.cell.height] : null,
          banner: getComputedStyle(document.getElementById("banner")).display}}; })()`);
    const sameRows = (x, t) => x.rows === t.length && x.lines.every((l, i) => String(l).replace(/\s+$/, "") === String(t[i] || ""));
    for (let i = 0; i < 80; i++) {
      await sleep(120);
      if (sameRows(await readX(), tmuxCapture())) break;
    }
    const xr = await ev(`(() => { const b = ptyTerm.buffer.active, out = [];
      for (let y = 0; y < ptyTerm.rows; y++) { const l = b.getLine(b.viewportY + y); out.push(l ? l.translateToString(true) : ""); }
      const h = document.getElementById("termHost"), cs = getComputedStyle(h), el = document.querySelector(".xterm");
      const dims = ptyTerm._core && ptyTerm._core._renderService && ptyTerm._core._renderService.dimensions;
      return {rows: ptyTerm.rows, cols: ptyTerm.cols, lines: out, viewportY: b.viewportY, baseY: b.baseY, blen: b.length,
        dbg: {baseY: b.baseY, blen: b.length, wslog: window.__wslog || [], hostH: h.clientHeight, cssH: cs.height, hostW: h.clientWidth, elH: el ? el.clientHeight : 0,
          sent: [ptySentCols, ptySentRows], lastHost: [ptyTerm._lastHostH, ptyTerm._lastHostW],
          cell: dims && dims.css && dims.css.cell ? [dims.css.cell.width, dims.css.cell.height] : null,
          banner: getComputedStyle(document.getElementById("banner")).display}}; })()`);
    const tm = tmuxCapture();
    const rows = Math.min(xr.rows, tm.length);
    const diffs = [];
    for (let i = 0; i < rows; i++) {
      const a = String(xr.lines[i] || "").replace(/\s+$/, "");
      const b = String(tm[i] || "");
      if (a !== b) diffs.push({line: i + 1, xterm: a.slice(0, 100), tmux: b.slice(0, 100)});
    }
    const size = tmuxSize();
    let tinfo = "";
    try {
      tinfo = execFileSync("tmux", ["-L", SOCK, "list-panes", "-t", "hub-p1:w1", "-F", "pane=#{pane_width}x#{pane_height} win=#{window_width}x#{window_height} status=#{status}"], {encoding: "utf8"}).trim();
      tinfo += " | " + execFileSync("tmux", ["-L", SOCK, "list-clients", "-F", "client=#{client_width}x#{client_height} sess=#{client_session}"], {encoding: "utf8"}).trim();
    } catch (e) {}
    const ok = diffs.length === 0 && `${xr.cols}x${xr.rows}` === size;
    console.log(`${ok ? "PASS" : "FAIL"}  N6 确认条出现消失+持续输出后，xterm 可见行与 tmux capture-pane 逐行一致 [${JSON.stringify({xtermSize: `${xr.cols}x${xr.rows}`, tmuxSize: size, tinfo, rowCount: xr.rows, tmuxLines: tm.length, dbg: xr.dbg, xfirst: xr.lines[0], xlast: xr.lines[xr.lines.length - 1], tfirst: tm[0], tlast: tm[tm.length - 1], diffs: diffs.slice(0, 2)})}]`);
    process.exitCode = ok ? 0 : 1;
  } finally {
    try { ws.close(); } catch (e) {}
    try { proc.kill("SIGKILL"); } catch (e) {}
  }
})().catch(e => { console.error("ERROR", e && e.stack || e); process.exit(1); });
