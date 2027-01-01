"""#421 面板终端错行/重行：真实 Chrome+WebGL 复现与修复验收；服务端 ready/resize 回报 tmux 实际行列。"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
CHROME = util.chrome_path()


def _recv_ws(sock, timeout=3.0, buf=None):
    sock.settimeout(timeout)
    data = bytearray(buf or b"")
    while True:
        f = _PTY.decode_frame(data)
        if f is not None:
            del data[:f.consumed]
            return f, bytes(data)
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            return None, bytes(data)
        if not chunk:
            raise EOFError("socket closed")
        data.extend(chunk)


_PTY = util.load_module(ROOT / "hubpty.py")


class ServerSizeReportTest(unittest.TestCase):
    def test_terminal_diag_permissions_and_max_five_files(self):
        root, env = util.isolated_root()
        saved = dict(os.environ)
        try:
            for k, v in env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = str(v)
            pty = util.load_module(ROOT / "hubpty.py", env)
            out = []
            for i in range(7):
                out.append(pty.save_terminal_diag("p1", {"diff": [{"row": 1, "xterm": str(i), "tmux": "ok"}],
                                                         "recent_b64": "YWJj", "recent_bytes": 3}))
            d = root / "projects" / "p1" / "diagnostics" / "terminal-garble"
            self.assertEqual(d.stat().st_mode & 0o777, 0o700)
            files = sorted(d.glob("garble-*.json"))
            self.assertEqual(len(files), 5, "最多保留 5 份诊断")
            newest = max(files, key=lambda p: p.stat().st_mtime)
            self.assertEqual(newest.stat().st_mode & 0o777, 0o600)
            j = json.loads(newest.read_text(encoding="utf-8"))
            self.assertEqual(j.get("project"), "p1")
            self.assertTrue(j.get("diff"))
            self.assertTrue(j.get("recent_b64"))
        finally:
            os.environ.clear(); os.environ.update(saved)
            util.safe_rmtree(root)

    def test_ready_and_resize_report_actual_tmux_client_size(self):
        if not shutil.which("tmux"):
            self.skipTest("没有 tmux")
        root, env = util.isolated_root()
        sock = env["HUB_TMUX_SOCKET"]
        saved = dict(os.environ)
        conn = None
        cli_sock = None
        try:
            for k, v in env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = str(v)
            tmux_cmd = ["tmux", "-L", sock]
            subprocess.run([*tmux_cmd, "kill-server"], capture_output=True)
            subprocess.run([*tmux_cmd, "new-session", "-d", "-s", "hub-p1", "-n", "w1", "-x", "120", "-y", "40",
                            "sh -c 'sleep 60'"], check=True, capture_output=True)
            subprocess.run([*tmux_cmd, "set-option", "-g", "window-size", "latest"], check=True, capture_output=True)
            subprocess.run([*tmux_cmd, "set-option", "-g", "status", "off"], check=True, capture_output=True)
            ui = util.load_module(ROOT / "ui.py", env)
            pty = ui.hubpty
            srv_sock, cli_sock = socket.socketpair()
            conn = pty.PtyConnection(pty.WSConnection(srv_sock), "p1", "w1", "hub-p1", "w1", [], 100, 25,
                                     tmux_cmd=tmux_cmd, spawn_fn=None, idle_timeout=30,
                                     ping_interval=0, window_check_interval=0.1)
            threading.Thread(target=conn.serve, daemon=True).start()
            buf = b""
            ready = None
            end = time.time() + 5
            while time.time() < end:
                f, buf = _recv_ws(cli_sock, timeout=1.0, buf=buf)
                if f and f.opcode == 0x1:
                    obj = json.loads(f.payload.decode("utf-8"))
                    if obj.get("type") == "ready":
                        ready = obj
                        break
            self.assertTrue(ready, "PTY 连接未 ready")
            self.assertIn("client_cols", ready)
            self.assertEqual((ready.get("client_cols"), ready.get("client_rows")), (100, 25))
            actual = subprocess.run([*tmux_cmd, "list-clients", "-t", conn.group_session,
                                     "-F", "#{client_width} #{client_height}"], capture_output=True, text=True).stdout.strip()
            self.assertEqual(actual, "100 25")
            cli_sock.sendall(pty.encode_frame(0x1, json.dumps({"type": "resize", "cols": 90, "rows": 22}).encode(),
                                              mask=b"\x01\x02\x03\x04"))
            size_msg = None
            end = time.time() + 4
            while time.time() < end:
                f, buf = _recv_ws(cli_sock, timeout=1.0, buf=buf)
                if not f:
                    continue
                if f.opcode == 0x1:
                    obj = json.loads(f.payload.decode("utf-8"))
                    if obj.get("type") == "size":
                        size_msg = obj
                        break
            self.assertTrue(size_msg, "resize 后未收到 size 回报")
            self.assertEqual((size_msg.get("cols"), size_msg.get("rows")), (90, 22))
            actual2 = subprocess.run([*tmux_cmd, "list-clients", "-t", conn.group_session,
                                      "-F", "#{client_width} #{client_height}"], capture_output=True, text=True).stdout.strip()
            self.assertEqual(actual2, "90 22")
        finally:
            try:
                if conn is not None: conn.close()
            except Exception:
                pass
            try:
                if cli_sock is not None: cli_sock.close()
            except Exception:
                pass
            subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
            os.environ.clear(); os.environ.update(saved)
            util.safe_rmtree(root)


class Browser421Test(unittest.TestCase):
    def test_terminal_garble_421_real_chrome_webgl(self):
        if not shutil.which("node") or not CHROME.exists() or not shutil.which("tmux"):
            self.skipTest("需要 node、Chrome、tmux")
        root, env = util.isolated_root()
        sock = env["HUB_TMUX_SOCKET"]
        saved = dict(os.environ)
        srv = None
        try:
            for k, v in env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = str(v)
            (root / "projects" / "p1" / "state").mkdir(parents=True)
            (root / "projects" / "hq" / "state").mkdir(parents=True)
            files = root / "files"; files.mkdir(parents=True, exist_ok=True)
            (root / "tmp").mkdir(); (root / "backup").mkdir()
            (root / "config.json").write_text(json.dumps({"tmp_dir": str(root / "tmp"), "backup_dir": str(root / "backup"),
                "watchdog": False, "watchdog_recover_boss": False}))
            (root / "projects" / "p1" / "agents.json").write_text(json.dumps({"boss": "w1",
                "agents": {"w1": {"kind": "claude", "provider": "claude", "model": "x", "cwd": str(files)}}}))
            (root / "projects.json").write_text(json.dumps({"projects": {
                "hq": {"name": "hq", "title": "大总管", "status": "active", "dir": str(root / "projects" / "hq"), "session": "hub-hq", "workdir": str(files)},
                "p1": {"name": "p1", "title": "p1", "status": "active", "dir": str(root / "projects" / "p1"), "session": "hub-p1", "workdir": str(files)}}}))
            gen = root / "gen.py"
            gen.write_text('''import os, sys, time
pause = sys.argv[1]
foot = ["", "✻ Working… (0s)", "", "─" * 80, "❯ ", "─" * 80, "  ⏵⏵ auto mode on (shift+tab to cycle)"]
up = lambda n: "\\x1b[%dA" % n
w = sys.stdout.write
for j in range(1, 81):
    w("⏺ INIT-%03d history line abcdefghijklmnopqrstuvwxyz 中文输出\\n" % j)
w("\\n".join(foot)); sys.stdout.flush()
i = 0
while True:
    if os.path.exists(pause):
        time.sleep(0.05); continue
    i += 1
    w("\\r" + up(len(foot) - 1) + "\\x1b[J")
    w("⏺ %03d history line abcdefghijklmnopqrstuvwxyz 中文输出\\n" % i)
    foot[1] = "✻ Working… (%ds)" % i
    w("\\n".join(foot)); sys.stdout.flush()
    time.sleep(0.04)
''')
            pause = root / "pause"
            subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
            subprocess.run(["tmux", "-L", sock, "new-session", "-d", "-s", "hub-p1", "-n", "w1", "-x", "100", "-y", "25",
                            "/bin/bash -c 'python3 " + str(gen) + " " + str(pause) + "; true'"], check=True, capture_output=True)
            subprocess.run(["tmux", "-L", sock, "set-option", "-g", "window-size", "latest"], check=True, capture_output=True)
            subprocess.run(["tmux", "-L", sock, "set-option", "-g", "status", "off"], check=True, capture_output=True)
            subprocess.run(["tmux", "-L", sock, "set-option", "-g", "history-limit", "5000"], check=True, capture_output=True)
            subprocess.run(["tmux", "-L", sock, "set-option", "-g", "mouse", "on"], check=True, capture_output=True)
            time.sleep(0.7)
            ui = util.load_module(ROOT / "ui.py", env)
            ui.TOKEN = "testtoken"
            ui.SESSION = "hub-p1"
            from http.server import ThreadingHTTPServer
            srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.H)
            ui.srv = srv
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            shots = util.TMPBASE / "qa-421"
            nenv = dict(os.environ, CHROME_BIN=str(CHROME), N421_BASE=base, N421_SOCK=sock, N421_TOKEN="testtoken",
                        N421_PAUSE=str(pause), N421_PROFILE_DIR=str(root / "chrome-profile"), SHOT_DIR=str(shots),
                        N421_DIAG_DIR=str(root / "projects" / "p1" / "diagnostics" / "terminal-garble"))
            r = subprocess.run(["node", str(ROOT / "tests/browser/accept_421_terminal_garble.js")],
                               cwd=str(ROOT), env=nenv, capture_output=True, text=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("19/19 项通过", r.stdout)
        finally:
            try:
                if srv is not None:
                    srv.shutdown(); srv.server_close()
            except Exception:
                pass
            subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
            os.environ.clear(); os.environ.update(saved)
            util.safe_rmtree(root)


class Split421StaticTest(unittest.TestCase):
    def test_split_terminal_same_size_and_redraw_handling(self):
        html = (ROOT / "ui.html").read_text(encoding="utf-8")
        start = html.index("// ---------- v2.3.0 B4 双真实 PTY")
        end = html.index("// ---------- v1.6.0 全局命令面板", start)
        blk = html[start:end]
        for token in ("function termApplyServerSize", "function termCheckSize", "function termSendSize",
                      "function sptySizeSent", "function sptySizeRedraw", "function sptyScrollCheckSoon",
                      "function sptyOnVisible", "sptyTerm._localResize", "sptyTerm._sizeResent",
                      'm.type === "size"', "term.onResize", "term.onScroll", 'type: "wheel"'):
            self.assertIn(token, blk, token)
        vis = html[html.index('document.addEventListener("visibilitychange"'):]
        self.assertIn("sptyOnVisible()", vis)
        self.assertIn("ptyOnVisible()", vis)
        self.assertIn("ptyWebglRefresh", html)
        self.assertIn("clearTextureAtlas", html)
        self.assertIn("_webglDisabled", html)
        for token in ("function isDesktopWebKit", "function termRendererMode", "function applyTermRenderer",
                      "function toggleTermRenderer", 'id="termRenderMenuBtn"', 'id="termRedrawBtn"',
                      'id="hqTermRedrawBtn"', "term-repair.js"):
            self.assertIn(token, html, token)
        repair = (ROOT / "static" / "xterm" / "term-repair.js").read_text(encoding="utf-8")
        for token in ("lastRepaint", "5000", "scheduleStopRepaint", "localRepaint", "renderer", "dpr",
                      "uptime_ms", "termRepairManual", "compositionstart", "hasSelection", "copy_mode",
                      "recent_bytes", "65536", "sptyCreateTerminal", "sptyOnMessage", "typeof ret === \"object\"",
                      "redrawTimes", "60000", "600000", "window_width", "window_height", "lastDiagAt"):
            self.assertIn(token, repair, token)
        hubpty_src = (ROOT / "hubpty.py").read_text(encoding="utf-8")
        for token in ("def terminal_diag_dir", "def save_terminal_diag", "def _tmux_capture_visible",
                      "refresh-client", 'kind == "capture"', 'kind == "diag"', "0o700", "0o600",
                      "window_width", "window_height"):
            self.assertIn(token, hubpty_src, token)
        self.assertIn("static/xterm/term-repair.js", (ROOT / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("term-repair.js", (ROOT / "ui.py").read_text(encoding="utf-8"))
        if shutil.which("node"):
            js = """
const fs = require("fs");
globalThis.window = globalThis;
const listeners = {};
window.addEventListener = (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); };
globalThis.document = {getElementById: () => null};
globalThis.localStorage = {};
globalThis.navigator = {};
globalThis.performance = {now: () => 0};
let ptyTerm = null, ptyWs = null, ptyConnSeq = 1, sptyTerm = null, sptyWs = null, sptySeq = 2;
function mkTerm() {
  return {rows: 3, write(d, cb) { if (cb) cb(); }, refresh() {},
    onSelectionChange() {}, onScroll() {},
    buffer: {active: {viewportY: 0, baseY: 0, getLine: () => ({translateToString: () => ""})}}};
}
window.ptyCreateTerminal = () => { ptyTerm = mkTerm(); return ptyTerm; };
window.ptyOnMessage = () => {};
window.sptyCreateTerminal = () => { sptyTerm = mkTerm(); return true; };
window.sptyOnMessage = () => {};
require("vm").runInThisContext(fs.readFileSync(process.argv[1], "utf8"));
(listeners["DOMContentLoaded"] || []).forEach(fn => fn());
const ok = !!window.sptyCreateTerminal(2, 80, 24) && sptyTerm.__termRepairAttached === true;
const okPty = window.ptyCreateTerminal(0, 80, 24) === ptyTerm && ptyTerm.__termRepairAttached === true;
sptyTerm.write("x"); ptyTerm.write("y");
console.log(JSON.stringify({ok, okPty}));
process.exit(ok && okPty ? 0 : 1);
"""
            r = subprocess.run(["node", "-e", js, str(ROOT / "static" / "xterm" / "term-repair.js")],
                               capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('"ok":true,"okPty":true', r.stdout)


if __name__ == "__main__":
    unittest.main()
