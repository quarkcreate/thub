"""N6 终端视图尺寸变化时用 xterm 可见行与真实 tmux capture-pane 逐行比对（真实 PTY）。"""
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import util

ROOT = util.ROOT
CHROME = util.chrome_path()
hubpty_mod = util.load_module(ROOT / "hubpty.py")


class N6PtyLayoutTest(unittest.TestCase):
    def test_confirm_bar_layout_redraw_matches_tmux(self):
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
            script = root / "gen.sh"
            pause = root / "pause"
            script.write_text("#!/bin/sh\ni=0\nwhile :; do\n  if [ -f \"$1\" ]; then sleep 0.05; continue; fi\n  i=$((i+1)); echo \"OUT-$i line of output for layout test\"; sleep 0.05\ndone\n")
            script.chmod(0o755)
            subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
            subprocess.run(["tmux", "-L", sock, "new-session", "-d", "-s", "hub-p1", "-n", "w1", "-x", "100", "-y", "25",
                            "/bin/bash -c \"sh " + str(script) + " " + str(pause) + "; exit\""], check=True, capture_output=True)
            subprocess.run(["tmux", "-L", sock, "set-option", "-t", "hub-p1", "status", "off"], check=True, capture_output=True)
            ready = False
            for _ in range(80):
                cp = subprocess.run(["tmux", "-L", sock, "capture-pane", "-p", "-t", "hub-p1:w1"], capture_output=True, text=True)
                if "OUT-" in (cp.stdout or ""):
                    ready = True; break
                time.sleep(0.05)
            self.assertTrue(ready, "tmux 测试窗口没有开始输出")
            ui = util.load_module(ROOT / "ui.py", env)
            ui.TOKEN = "testtoken"
            ui.SESSION = "hub-p1"

            srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.H)
            ui.srv = srv
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            nenv = dict(os.environ, CHROME_BIN=str(CHROME), N6_BASE=base, N6_SOCK=sock, N6_TOKEN="testtoken", N6_PAUSE=str(pause), N6_PROFILE_DIR=str(root / "chrome-profile"))
            r = subprocess.run(["node", str(ROOT / "tests/browser/accept_n6_pty_layout.js")],
                               cwd=str(ROOT), env=nenv, capture_output=True, text=True, timeout=150)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("PASS  N6", r.stdout)
        finally:
            try:
                if srv is not None:
                    srv.shutdown(); srv.server_close()
            except Exception:
                pass
            subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
            os.environ.clear(); os.environ.update(saved)
            util.safe_rmtree(root)


def _recv_ws(sock, timeout=3.0, buf=None):
    sock.settimeout(timeout)
    data = bytearray(buf or b"")
    while True:
        f = hubpty_mod.decode_frame(data)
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


def _wait_until(fn, timeout=4.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    return None


class H1ResizeWindowTest(unittest.TestCase):
    """H1：面板改尺寸不再用 resize-window 把窗口锁成 manual；外部大客户端接上/面板断开后按 latest 恢复尺寸。"""

    def test_resize_does_not_lock_window_size_manual(self):
        if not shutil.which("tmux"):
            self.skipTest("没有 tmux")
        root, env = util.isolated_root()
        sock = env["HUB_TMUX_SOCKET"]
        saved = dict(os.environ)
        conn = None
        cli_sock = None
        ext_fd = None
        ext_proc = None
        try:
            for k, v in env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = str(v)
            (root / "files").mkdir(parents=True, exist_ok=True)
            tmux_cmd = ["tmux", "-L", sock]
            subprocess.run([*tmux_cmd, "kill-server"], capture_output=True)
            subprocess.run([*tmux_cmd, "new-session", "-d", "-s", "hub-p1", "-n", "w1", "-x", "120", "-y", "40",
                            "sh -c 'sleep 60'"], check=True, capture_output=True)
            subprocess.run([*tmux_cmd, "set-option", "-g", "window-size", "latest"], check=True, capture_output=True)
            subprocess.run([*tmux_cmd, "set-option", "-g", "status", "off"], check=True, capture_output=True)
            ui = util.load_module(ROOT / "ui.py", env)
            pty = ui.hubpty
            srv_sock, cli_sock = socket.socketpair()
            ws = pty.WSConnection(srv_sock)
            conn = pty.PtyConnection(ws, "p1", "w1", "hub-p1", "w1", [], 100, 25,
                                     tmux_cmd=tmux_cmd, spawn_fn=None, idle_timeout=30,
                                     ping_interval=0, window_check_interval=0.1)
            th = threading.Thread(target=conn.serve, daemon=True)
            th.start()
            buf = b""
            ready = None
            end = time.time() + 5
            while time.time() < end:
                f, buf = _recv_ws(cli_sock, timeout=1.0, buf=buf)
                if f is None:
                    continue
                if f.opcode == 0x1:
                    obj = json.loads(f.payload.decode("utf-8"))
                    if obj.get("type") == "ready":
                        ready = obj; break
            self.assertTrue(ready, "PTY 连接未 ready")
            self.assertTrue(_wait_until(lambda: subprocess.run([*tmux_cmd, "display-message", "-p", "-t", "hub-p1:w1",
                "#{window_width}x#{window_height}"], capture_output=True, text=True).stdout.strip() == "100x25"),
                "初始窗口尺寸未按面板 100x25")
            # 面板改尺寸：只 set_winsize + SIGWINCH + redraw，不得出现 window-size manual
            msg = json.dumps({"type": "resize", "cols": 90, "rows": 22}).encode()
            cli_sock.sendall(pty.encode_frame(0x1, msg, mask=b"\x01\x02\x03\x04"))
            self.assertTrue(_wait_until(lambda: subprocess.run([*tmux_cmd, "display-message", "-p", "-t", "hub-p1:w1",
                "#{window_width}x#{window_height}"], capture_output=True, text=True).stdout.strip() == "90x22"),
                "面板 resize 后窗口尺寸未变 90x22")
            opt = subprocess.run([*tmux_cmd, "show-options", "-w", "-t", "hub-p1:w1", "window-size"],
                                 capture_output=True, text=True).stdout
            self.assertNotIn("manual", opt, "resize 后窗口被锁成 manual：" + opt)
            # 另一个更大的外部客户端接上（140x45），面板随后断开，窗口应恢复成该客户端尺寸
            ext_fd, ext_proc = pty.spawn_pty([*tmux_cmd, "attach-session", "-t", "hub-p1"], 140, 45, pty.build_env())
            self.assertTrue(_wait_until(lambda: subprocess.run([*tmux_cmd, "display-message", "-p", "-t", "hub-p1:w1",
                "#{window_width}x#{window_height}"], capture_output=True, text=True).stdout.strip() == "140x45"),
                "外部大客户端接上后窗口未变大到 140x45")
            # 关闭面板 WS；服务端应断开连接并销毁 grouped session
            try:
                cli_sock.sendall(pty.encode_frame(0x8, struct.pack("!H", 1000), mask=b"\x01\x02\x03\x04"))
            except OSError:
                pass
            _wait_until(lambda: not th.is_alive() or conn.closed, timeout=4.0)
            self.assertTrue(_wait_until(lambda: subprocess.run([*tmux_cmd, "display-message", "-p", "-t", "hub-p1:w1",
                "#{window_width}x#{window_height}"], capture_output=True, text=True).stdout.strip() == "140x45"),
                "面板断开后窗口未保持外部客户端尺寸 140x45")
            opt2 = subprocess.run([*tmux_cmd, "show-options", "-w", "-t", "hub-p1:w1", "window-size"],
                                  capture_output=True, text=True).stdout
            self.assertNotIn("manual", opt2, "面板断开后窗口选项仍为 manual：" + opt2)
        finally:
            try:
                if conn is not None: conn.close()
            except Exception:
                pass
            try:
                if cli_sock is not None: cli_sock.close()
            except Exception:
                pass
            try:
                if ext_proc is not None:
                    ext_proc.terminate()
                    try: ext_proc.wait(timeout=2.0)
                    except Exception:
                        ext_proc.kill()
                        try: ext_proc.wait(timeout=1.0)
                        except Exception: pass
            except Exception:
                pass
            try:
                if ext_fd is not None: os.close(ext_fd)
            except Exception:
                pass
            subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
            os.environ.clear(); os.environ.update(saved)
            util.safe_rmtree(root)


if __name__ == "__main__":
    unittest.main()
