"""v1.5.0 内嵌真终端后端测试：WebSocket 编解码、票据、Origin、PTY、冲突/takeover、只读、回收、install 清单。"""
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import util

HERE = Path(__file__).resolve().parents[1]
PTY = util.load_module(HERE / "hubpty.py")


def client_frame(opcode, payload=b"", mask=b"\x01\x02\x03\x04", fin=True):
    return PTY.encode_frame(opcode, payload, fin=fin, mask=mask)


def recv_frame(sock, timeout=3.0, buf=None):
    sock.settimeout(timeout)
    data = bytearray(buf or b"")
    while True:
        f = PTY.decode_frame(data)
        if f is not None:
            del data[:f.consumed]
            return f, bytes(data)
        chunk = sock.recv(65536)
        if not chunk:
            raise EOFError("socket closed")
        data.extend(chunk)


def recv_until_close(sock, timeout=3.0):
    """读服务端帧直到 close；返回 [(opcode,payload)], close_code。"""
    frames = []
    buf = b""
    end = time.time() + timeout
    while time.time() < end:
        f, buf = recv_frame(sock, max(0.05, end - time.time()), buf)
        frames.append((f.opcode, f.payload))
        if f.opcode == 0x8:
            code = struct.unpack("!H", f.payload[:2])[0] if len(f.payload) >= 2 else None
            return frames, code
    raise AssertionError("没有收到 close 帧")


class CodecTest(unittest.TestCase):
    def test_accept_key_rfc(self):
        self.assertEqual(PTY.ws_accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
        self.assertTrue(PTY.valid_ws_key("dGhlIHNhbXBsZSBub25jZQ=="))
        self.assertFalse(PTY.valid_ws_key("bad"))
        self.assertFalse(PTY.valid_ws_key(""))

    def test_frame_codec_lengths_and_mask(self):
        for n in (0, 1, 125, 126, 1000, 65535, 65536):
            payload = bytes([i & 255 for i in range(n)])
            for mask in (None, b"abcd"):
                raw = PTY.encode_frame(0x2, payload, mask=mask)
                f = PTY.decode_frame(raw)
                self.assertEqual((f.fin, f.opcode, bool(f.masked), f.payload, f.consumed),
                                 (True, 0x2, mask is not None, payload, len(raw)))
        # 不完整帧返回 None
        raw = client_frame(0x2, b"hello")
        self.assertIsNone(PTY.decode_frame(raw[:-1]))
        # 客户端帧必须带掩码（由 WSConnection 检查）；RSV/控制帧规则
        self.assertTrue(PTY.decode_frame(PTY.encode_frame(0x1, b"x")).masked is False)
        with self.assertRaises(PTY.WSProtocolError):
            PTY.decode_frame(bytes([0xF0, 0x00]))
        with self.assertRaises(PTY.WSProtocolError):
            PTY.decode_frame(bytes([0x89, 0x7E, 0x00, 0x7E]))
        self.assertEqual(PTY.encode_close(4009)[0], 0x88)

    def test_fragmentation_and_control(self):
        a, b = socket.socketpair()
        try:
            ws = PTY.WSConnection(a)
            b.sendall(client_frame(0x1, b"hel", fin=False))
            b.sendall(client_frame(0x9, b"pi"))  # 控制帧可穿插
            b.sendall(client_frame(0x0, b"lo", fin=True))
            self.assertTrue(ws.recv_available())
            msgs = ws.parse_frames()
            self.assertEqual(msgs, [(0x1, b"hello")])
            # 服务端回应了 pong
            f, left = recv_frame(b)
            self.assertEqual((f.opcode, f.payload), (0xA, b"pi"))
            # 未掩码的客户端帧拒绝
            b.sendall(PTY.encode_frame(0x2, b"x"))
            self.assertTrue(ws.recv_available())
            with self.assertRaises(PTY.WSProtocolError):
                ws.parse_frames()
        finally:
            a.close(); b.close()

    def test_origin_validation(self):
        self.assertTrue(PTY.origin_allowed("http://127.0.0.1:8765", "127.0.0.1:8765"))
        self.assertTrue(PTY.origin_allowed("http://localhost:8765", "127.0.0.1:8765"))
        self.assertFalse(PTY.origin_allowed("http://evil.example:8765", "127.0.0.1:8765"))
        self.assertFalse(PTY.origin_allowed("http://127.0.0.1:9999", "127.0.0.1:8765"))
        self.assertFalse(PTY.origin_allowed("null", "127.0.0.1:8765"))
        self.assertFalse(PTY.origin_allowed("file:///tmp/x", "127.0.0.1:8765"))
        self.assertTrue(PTY.origin_allowed("", "127.0.0.1:8765"))
        self.assertTrue(PTY.origin_allowed(None, "127.0.0.1:8765"))
        # 知道实际监听端口时，Origin 和 Host 都必须匹配实际端口
        self.assertTrue(PTY.origin_allowed("http://127.0.0.1:8765", "127.0.0.1:8765", 8765))
        self.assertFalse(PTY.origin_allowed("http://127.0.0.1:9999", "127.0.0.1:8765", 8765))
        self.assertTrue(PTY.origin_allowed("http://127.0.0.1:8765", "127.0.0.1:8765", 8765))
        self.assertFalse(PTY.origin_allowed("http://127.0.0.1:8765", "127.0.0.1:9999", 8765))
        self.assertFalse(PTY.origin_allowed("http://127.0.0.1", "127.0.0.1:8765", 8765))
        self.assertFalse(PTY.origin_allowed("http://localhost:8765", "127.0.0.1:1", 8765))

    def test_spawn_pty_uses_start_new_session_without_preexec(self):
        seen = {}
        class P:
            pid = 12345
        def fake_popen(argv, **kw):
            seen.update(kw)
            seen["argv"] = argv
            return P()
        with mock.patch.object(PTY.subprocess, "Popen", side_effect=fake_popen):
            fd, proc = PTY.spawn_pty(["tmux", "attach-session", "-t", "x"], 80, 24, {"PATH": "/usr/bin:/bin"})
        try:
            self.assertTrue(seen.get("start_new_session"))
            self.assertNotIn("preexec_fn", seen)
            self.assertEqual(seen.get("stdin"), seen.get("stdout"))
            self.assertEqual(seen.get("stdout"), seen.get("stderr"))
            self.assertIs(proc.pid, 12345)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def test_ticket_once_and_expiry(self):
        now = [100.0]
        st = PTY.TicketStore(ttl=30, clock=lambda: now[0])
        info = st.issue("p1", "w")
        self.assertEqual(info["expires_in"], 30)
        self.assertEqual(len(info["ticket"]), 43)
        self.assertEqual(st.consume(info["ticket"]), {"project": "p1", "name": "w"})
        self.assertIsNone(st.consume(info["ticket"]))  # 单次
        info2 = st.issue("p1", "w")
        now[0] += 30.1
        self.assertIsNone(st.consume(info2["ticket"]))  # 过期


class FakeSpawn:
    """用真 PTY 跑一个测试脚本，替代 tmux attach；记录启动参数和 pid。"""

    def __init__(self):
        self.calls = []
        self.procs = []

    def __call__(self, argv, cols, rows, env):
        self.calls.append((list(argv), cols, rows, env))
        code = (
            "import os,sys,fcntl,termios,struct\n"
            "print('READY', flush=True)\n"
            "while True:\n"
            "    b = os.read(0, 4096)\n"
            "    if not b: break\n"
            "    if b.strip() == b'quit': break\n"
            "    os.write(1, b'ECHO:' + b)\n"
        )
        fd, proc = PTY.spawn_pty([sys.executable, "-u", "-c", code], cols, rows, env)
        self.procs.append(proc)
        return fd, proc


class FakeTmux:
    """模拟 tmux grouped session 的状态机，用来确定性验证分组隔离、窗口绑定与清理。"""

    def __init__(self, session="hub-x", windows=None):
        self.session = session
        self.windows = dict(windows or {"worker": "@10", "boss": "@11"})
        self.sessions = {session: {"windows": dict(self.windows), "active": next(iter(self.windows)),
                                   "group": session}}
        self.calls = []
        self.killed_groups = []
        self.killed_original = False

    def _res(self, rc=0, out=""):
        return subprocess.CompletedProcess(["tmux"], rc, out, "")

    def _target(self, target):
        sess, sep, win = str(target).partition(":")
        if sep:
            return sess, win
        return sess, None

    def _active(self, sess):
        st = self.sessions.get(sess)
        if not st:
            return None, None
        name = st.get("active")
        return name, st["windows"].get(name)

    def remove_window(self, window, session=None):
        for st in self.sessions.values():
            if window in st["windows"]:
                del st["windows"][window]
                if st.get("active") == window:
                    st["active"] = next(iter(st["windows"]), None)
        return True

    def __call__(self, *args, **kw):
        self.calls.append(tuple(args))
        if not args:
            return self._res(1)
        cmd = args[0]
        if cmd == "new-session":
            target = args[args.index("-t") + 1] if "-t" in args else self.session
            group = args[args.index("-s") + 1] if "-s" in args else None
            if target not in self.sessions or not group:
                return self._res(1)
            self.sessions[group] = {"windows": dict(self.sessions[target]["windows"]),
                                    "active": next(iter(self.sessions[target]["windows"])),
                                    "group": target}
            return self._res(0)
        if cmd == "select-window":
            sess, win = self._target(args[args.index("-t") + 1])
            st = self.sessions.get(sess)
            if not st or win not in st["windows"]:
                return self._res(1)
            st["active"] = win
            return self._res(0)
        if cmd == "display-message":
            target = args[args.index("-t") + 1]
            fmt = args[-1]
            sess, win = self._target(target)
            st = self.sessions.get(sess)
            if not st:
                return self._res(1)
            if win is not None:
                if win not in st["windows"]:
                    return self._res(1)
                wid = st["windows"][win]
                if fmt == "#{window_id}":
                    return self._res(0, wid + "\n")
                if fmt == "#{window_id} #{window_name}":
                    return self._res(0, wid + " " + win + "\n")
                return self._res(0, wid + "\n")
            active = st.get("active")
            if active not in st["windows"]:
                return self._res(1)
            wid = st["windows"][active]
            if fmt == "#{window_id}":
                return self._res(0, wid + "\n")
            if fmt == "#{window_id} #{window_name}":
                return self._res(0, wid + " " + active + "\n")
            return self._res(0, wid + "\n")
        if cmd == "kill-session":
            target = args[args.index("-t") + 1]
            if target == self.session:
                self.killed_original = True
                return self._res(1)
            if target in self.sessions:
                del self.sessions[target]
                self.killed_groups.append(target)
                return self._res(0)
            return self._res(1)
        if cmd == "list-windows":
            st = self.sessions.get(self.session)
            if not st:
                return self._res(1)
            return self._res(0, "\n".join(st["windows"]) + "\n")
        if cmd == "list-clients":
            return self._res(0, "")
        return self._res(1)


class FakeWS:
    def __init__(self):
        self.sock = object()
        self.sent = []

    def send_json(self, obj, timeout=None):
        self.sent.append(obj)

    def shutdown(self):
        pass


class FakeProc:
    def __init__(self):
        self.pid = 424242
        self.returncode = None
        self.terminated = 0
        self.killed = 0
        self.waits = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1
        self.returncode = -15

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        self.waits += 1
        return self.returncode


class BlockingSpawn:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.proc = FakeProc()
        r, w = os.pipe()
        self.fd, self.peer = r, w

    def __call__(self, argv, cols, rows, env):
        self.entered.set()
        if not self.release.wait(5):
            raise RuntimeError("spawn timeout")
        return self.fd, self.proc


class PtyUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.saved = dict(os.environ)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(HERE / "ui.py", env)
        self.ui.PTY_MANAGER = self.ui.hubpty.PtyManager()
        self.ui.SESSION = "hub-x"
        self.fake = FakeSpawn()
        self.ui.PTY_MANAGER.spawn_fn = self.fake
        self.fake_tmux = FakeTmux("hub-x", {"worker": "@10", "boss": "@11"})
        self.ui.tmux = self.fake_tmux
        self.ui.PTY_MANAGER.window_check_interval = 0.1
        self.ui.TOKEN = "test-token"
        self.ui.windows = lambda: {"worker", "boss"}
        self.ui._pty_external_attached = lambda session, panel_pids=None: False

    def tearDown(self):
        try:
            self.ui.PTY_MANAGER.close_all()
        finally:
            try:
                self.ui.srv.shutdown(); self.ui.srv.server_close()
            except Exception:
                pass
            os.environ.clear(); os.environ.update(self.saved)
            util.safe_rmtree(self.tmp)

    def _setup_http(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.ui.srv = self.srv
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def _write_agents(self, boss="boss", stopped=None):
        p = self.ui.HOME / "agents.json"
        self.ui.HOME.mkdir(parents=True, exist_ok=True)
        stopped = stopped or {}
        agents = {}
        for n in ("boss", "worker"):
            a = {"kind": "claude", "provider": "claude", "cwd": str(self.tmp)}
            if stopped.get(n):
                a["stopped"] = True
            agents[n] = a
        p.write_text(json.dumps({"boss": boss, "agents": agents}, ensure_ascii=False))

    def _post_ticket(self, body, token="test-token", origin=None):
        h = {"Content-Type": "application/json"}
        if token is not None:
            h["X-UI-Token"] = token
        if origin is not None:
            h["Origin"] = origin
        req = urllib.request.Request(self.base + "/api/pty/ticket",
                                     data=json.dumps(body).encode(), method="POST", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                b = json.loads(e.read().decode())
            except ValueError:
                b = {}
            return e.code, b

    def _raw_http(self, method, path, headers=None, body=b""):
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in h.items()]
        if body:
            lines.append(f"Content-Length: {len(body)}")
        req = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(req)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        return s, head.decode("latin1"), rest

    def _ws_connect(self, ticket, cols=80, rows=24, takeover=False, origin=None, extra_headers=None):
        key = base64.b64encode(b"0123456789abcdef").decode()
        q = f"/api/pty?ticket={ticket}&cols={cols}&rows={rows}" + ("&takeover=1" if takeover else "")
        h = {"Host": f"127.0.0.1:{self.port}", "Upgrade": "websocket", "Connection": "keep-alive, Upgrade",
             "Sec-WebSocket-Key": key, "Sec-WebSocket-Version": "13"}
        h["Origin"] = f"http://127.0.0.1:{self.port}" if origin is None else origin
        h.update(extra_headers or {})
        lines = [f"GET {q} HTTP/1.1"] + [f"{k}: {v}" for k, v in h.items()]
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        status = int(head.split(b" ", 2)[1]) if head.startswith(b"HTTP/") else 0
        return s, status, head.decode("latin1"), rest

    def test_static_info_and_ticket_http(self):
        self._write_agents()
        self._setup_http()
        # 静态白名单：无需 token，带缓存头
        for path, ctype in (("/static/xterm/xterm.js", "application/javascript"),
                            ("/static/xterm/xterm.css", "text/css"),
                            ("/static/xterm/addon-fit.js", "application/javascript")):
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers.get_content_type(), ctype)
                self.assertIn("public, max-age=86400", r.headers.get("Cache-Control", ""))
                self.assertGreater(len(r.read()), 100)
        for bad in ("/static/xterm/../ui.html", "/static/xterm/nope.js", "/static/xterm/"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(self.base + bad, timeout=5)
            self.assertEqual(cm.exception.code, 404)
        # info 需要 token
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/api/pty/info", timeout=5)
        self.assertEqual(cm.exception.code, 403)
        req = urllib.request.Request(self.base + "/api/pty/info", headers={"X-UI-Token": "test-token"})
        with urllib.request.urlopen(req, timeout=5) as r:
            j = json.loads(r.read().decode())
        self.assertEqual(j, {"available": True, "reason": "", "max_sessions": 16})
        # ticket 校验
        code, j = self._post_ticket({"name": "worker"}, token=None)
        self.assertEqual(code, 403)
        code, j = self._post_ticket({"name": "nobody"})
        self.assertEqual(code, 404)
        self.ui.windows = lambda: {"boss"}
        code, j = self._post_ticket({"name": "worker"})
        self.assertEqual(code, 404)
        self.assertIn("窗口", j.get("error", ""))
        self.ui.windows = lambda: {"worker", "boss"}
        code, j = self._post_ticket({"name": "worker"})  # 无 Origin 也允许（契约只强制 token+local）
        self.assertEqual(code, 200, j)
        self.assertEqual(set(j), {"ticket", "project", "name", "expires_in", "already_open", "open_reason"})
        self.assertEqual((j["name"], j["expires_in"], j["already_open"], j["open_reason"]), ("worker", 30, False, ""))
        # 外部已连接
        self.ui._pty_external_attached = lambda session, panel_pids=None: True
        code, j = self._post_ticket({"name": "worker"})
        self.assertEqual((j["already_open"], j["open_reason"]), (True, "external"))
        self.ui._pty_external_attached = lambda session, panel_pids=None: False
        # ticket 的 Origin 也约束实际监听端口
        code, j = self._post_ticket({"name": "worker"}, origin="http://127.0.0.1:9999")
        self.assertEqual(code, 403)
        code, j = self._post_ticket({"name": "worker"}, origin=self.base)
        self.assertEqual(code, 200, j)
        # ticket 请求体上限，超过 16KB 返回 413
        code, j = self._post_ticket({"name": "worker", "pad": "x" * 20000})
        self.assertEqual(code, 413)
        # 静态路径 Host 只允许本机
        s, head, rest = self._raw_http("GET", "/static/xterm/xterm.js", {"Host": "evil.example"})
        self.assertIn(" 403 ", head)
        s.close()

    def test_ws_auth_ticket_once_origin_and_conflict_takeover(self):
        self._write_agents()
        self._setup_http()
        # 无 ticket / 坏 ticket / 错 Origin / 缺 Upgrade
        s, status, head, rest = self._ws_connect("nope")
        self.assertEqual(status, 403); s.close()
        code, j = self._post_ticket({"name": "worker"})
        tk = j["ticket"]
        s, status, head, rest = self._ws_connect(tk, origin="http://127.0.0.1:1")
        self.assertEqual(status, 403); s.close()
        # ticket 已被上面错误 Origin 消费？我们设计为消费后校验，故重新申请
        code, j = self._post_ticket({"name": "worker"})
        tk = j["ticket"]
        s, status, head, rest = self._ws_connect(tk, extra_headers={"Upgrade": "h2c"})
        # 缺/错 Upgrade 在消费 ticket 前检查
        self.assertEqual(status, 400); s.close()
        code, j = self._post_ticket({"name": "worker"})
        tk = j["ticket"]
        s, status, head, rest = self._ws_connect(tk)
        self.assertEqual(status, 101, head)
        frames = []
        buf = rest
        # 第一条 ready（可能有先到的 PTY 输出；找文本 ready）
        deadline = time.time() + 3
        ready = None
        while time.time() < deadline:
            f, buf = recv_frame(s, max(0.05, deadline - time.time()), buf)
            if f.opcode == 0x1:
                ready = json.loads(f.payload.decode())
                break
            frames.append((f.opcode, f.payload))
        self.assertEqual({k: ready.get(k) for k in ("type", "readonly", "cols", "rows")},
                         {"type": "ready", "readonly": False, "cols": 80, "rows": 24})
        self.assertEqual((ready.get("client_cols"), ready.get("client_rows")), (80, 24))
        # ticket 单次：重放 403
        s2, status2, head2, rest2 = self._ws_connect(tk)
        self.assertEqual(status2, 403); s2.close()
        # 第二个有效连接不带 takeover -> conflict + close 4009；旧连接仍在
        code, j = self._post_ticket({"name": "worker"})
        self.assertEqual(j["already_open"], True)
        self.assertEqual(j["open_reason"], "panel")
        s2, status2, head2, rest2 = self._ws_connect(j["ticket"])
        self.assertEqual(status2, 101)
        fr, code4009 = recv_until_close(s2)
        self.assertEqual(code4009, 4009)
        texts = [json.loads(p.decode()) for op, p in fr if op == 0x1]
        self.assertEqual(texts[0]["type"], "conflict")
        self.assertEqual(texts[0]["where"], "panel")
        s2.close()
        # takeover=1：旧连接先收到 taken_over，新连接拿到 ready
        code, j = self._post_ticket({"name": "worker"})
        s3, status3, head3, rest3 = self._ws_connect(j["ticket"], takeover=True)
        self.assertEqual(status3, 101)
        # 旧连接读 taken_over/close
        old_frames, old_code = recv_until_close(s, timeout=3)
        old_texts = [json.loads(p.decode()) for op, p in old_frames if op == 0x1]
        self.assertTrue(any(t.get("type") == "taken_over" for t in old_texts), old_texts)
        # 新连接 ready
        new_texts = []
        buf3 = rest3
        deadline = time.time() + 3
        while time.time() < deadline and not any(t.get("type") == "ready" for t in new_texts):
            f, buf3 = recv_frame(s3, max(0.05, deadline - time.time()), buf3)
            if f.opcode == 0x1:
                new_texts.append(json.loads(f.payload.decode()))
        self.assertTrue(any(t.get("type") == "ready" for t in new_texts), new_texts)
        s.close(); s3.close()

    def test_pty_io_resize_readonly_disconnect_cleanup(self):
        self._write_agents()
        self._setup_http()
        # 非暂停：输入输出、resize、ping、断开回收
        code, j = self._post_ticket({"name": "worker"})
        s, status, head, rest = self._ws_connect(j["ticket"], cols=90, rows=30)
        self.assertEqual(status, 101)
        buf = rest
        got_text = []
        got_bin = bytearray()
        deadline = time.time() + 3
        while time.time() < deadline:
            f, buf = recv_frame(s, 0.2, buf)
            if f.opcode == 0x1:
                got_text.append(json.loads(f.payload.decode()))
                if any(t.get("type") == "ready" for t in got_text):
                    break
            elif f.opcode == 0x2:
                got_bin.extend(f.payload)
        self.assertTrue(any(t.get("type") == "ready" for t in got_text), got_text)
        group = self.fake.calls[0][0][-1]
        self.assertTrue(group.startswith("hubpty-"), group)
        self.assertEqual(self.fake.calls[0][0][-3:], ["attach-session", "-t", group])
        self.assertEqual(self.fake_tmux.sessions[group]["active"], "worker")
        self.assertNotEqual(group, "hub-x")
        self.assertEqual((self.fake.calls[0][1], self.fake.calls[0][2]), (90, 30))
        # 发输入（二进制）和 resize/ping
        s.sendall(client_frame(0x2, b"hello\n"))
        s.sendall(client_frame(0x1, json.dumps({"type": "resize", "cols": 999, "rows": 1}).encode()))
        s.sendall(client_frame(0x1, json.dumps({"type": "ping"}).encode()))
        pong = False
        echo = bytearray()
        deadline = time.time() + 3
        while time.time() < deadline and not (pong and b"ECHO:hello" in echo):
            try:
                f, buf = recv_frame(s, 0.2, buf)
            except Exception:
                break
            if f.opcode == 0x1:
                m = json.loads(f.payload.decode())
                if m.get("type") == "pong":
                    pong = True
            elif f.opcode == 0x2:
                echo.extend(f.payload)
        self.assertTrue(pong)
        self.assertIn(b"ECHO:hello", echo)
        # resize 夹紧到 400x5
        conn = list(self.ui.PTY_MANAGER.connections.values())[0]
        deadline = time.time() + 2
        while time.time() < deadline and (conn.cols, conn.rows) != (400, 5):
            time.sleep(0.02)
        self.assertEqual((conn.cols, conn.rows), (400, 5))
        pid = conn.pid
        master = conn.master_fd
        s.close()
        # 断开后子进程和 fd 被回收
        deadline = time.time() + 4
        while time.time() < deadline and (self.ui.PTY_MANAGER.connections or self.ui.PTY_MANAGER.by_target):
            time.sleep(0.05)
        self.assertEqual(self.ui.PTY_MANAGER.connections, {})
        self.assertEqual(self.ui.PTY_MANAGER.by_target, {})
        proc = self.fake.procs[0]
        self.assertIsNotNone(proc.poll())
        self.assertIn(group, self.fake_tmux.killed_groups)
        self.assertFalse(self.fake_tmux.killed_original)
        self.assertIn("hub-x", self.fake_tmux.sessions)

        # 大总管/项目总管暂停：只读，拒写，推 readonly
        self._write_agents(stopped={"boss": True})
        self.ui.windows = lambda: {"boss"}
        code, j = self._post_ticket({"name": "boss"})
        self.assertEqual(code, 200)
        s, status, head, rest = self._ws_connect(j["ticket"], cols=80, rows=24)
        self.assertEqual(status, 101)
        buf = rest
        texts = []
        bins = bytearray()
        deadline = time.time() + 3
        while time.time() < deadline:
            f, buf = recv_frame(s, 0.2, buf)
            if f.opcode == 0x1:
                m = json.loads(f.payload.decode())
                texts.append(m)
                if (any(t.get("type") == "ready" and t.get("readonly") is True for t in texts)
                        and any(t.get("type") == "readonly" for t in texts)):
                    break
            elif f.opcode == 0x2:
                bins.extend(f.payload)
        self.assertTrue(any(t.get("type") == "ready" and t.get("readonly") is True for t in texts), texts)
        self.assertTrue(any(t.get("type") == "readonly" and t.get("readonly") is True for t in texts), texts)
        s.sendall(client_frame(0x2, b"secret\n"))
        time.sleep(0.25)
        # 不应收到 ECHO（服务端没有写 PTY）
        try:
            while True:
                f, buf = recv_frame(s, 0.05, buf)
                if f.opcode == 0x2:
                    bins.extend(f.payload)
        except Exception:
            pass
        self.assertNotIn(b"ECHO:secret", bins)
        s.close()
        deadline = time.time() + 3
        while time.time() < deadline and self.ui.PTY_MANAGER.connections:
            time.sleep(0.05)
        self.assertEqual(self.ui.PTY_MANAGER.connections, {})

    def _read_ready(self, s, rest):
        buf = rest
        deadline = time.time() + 3
        while time.time() < deadline:
            f, buf = recv_frame(s, max(0.05, deadline - time.time()), buf)
            if f.opcode == 0x1:
                m = json.loads(f.payload.decode())
                if m.get("type") == "ready":
                    return m, buf
        self.fail("no ready frame")

    def test_grouped_sessions_isolation_cleanup_and_window_change(self):
        self._write_agents()
        self._setup_http()
        # 同一项目两个窗口：各用独立 grouped session，各自锁自己的窗口，原始 session 的当前窗口不被改
        code, j = self._post_ticket({"name": "worker"})
        s1, st1, h1, rest1 = self._ws_connect(j["ticket"])
        self.assertEqual(st1, 101)
        self._read_ready(s1, rest1)
        code, j = self._post_ticket({"name": "boss"})
        s2, st2, h2, rest2 = self._ws_connect(j["ticket"])
        self.assertEqual(st2, 101)
        self._read_ready(s2, rest2)
        groups = [c[0][-1] for c in self.fake.calls]
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(set(groups)), 2)
        self.assertTrue(all(g.startswith("hubpty-") for g in groups))
        self.assertEqual(self.fake_tmux.sessions[groups[0]]["active"], "worker")
        self.assertEqual(self.fake_tmux.sessions[groups[1]]["active"], "boss")
        self.assertEqual(self.fake_tmux.sessions["hub-x"]["active"], "worker")
        # 没有任何 select-window 作用在原始 session 上
        for call in self.fake_tmux.calls:
            if call and call[0] == "select-window":
                self.assertTrue(call[call.index("-t") + 1].startswith("hubpty-"), call)
        # 关闭第一个连接：只销毁它自己的 grouped session，原始 session 还在，另一个连接不受影响
        s1.close()
        deadline = time.time() + 3
        while time.time() < deadline and groups[0] not in self.fake_tmux.killed_groups:
            time.sleep(0.03)
        self.assertIn(groups[0], self.fake_tmux.killed_groups)
        self.assertNotIn(groups[1], self.fake_tmux.killed_groups)
        self.assertIn("hub-x", self.fake_tmux.sessions)
        self.assertFalse(self.fake_tmux.killed_original)
        # 删除目标窗口（第二个连接停在 boss 上）：发输入立即停写并断开
        self.fake_tmux.remove_window("boss")
        s2.sendall(client_frame(0x2, b"after-close\n"))
        frames, code = recv_until_close(s2, timeout=3)
        bins = b"".join(p for op, p in frames if op == 0x2)
        self.assertNotIn(b"ECHO:after-close", bins)
        deadline = time.time() + 3
        while time.time() < deadline and groups[1] not in self.fake_tmux.killed_groups:
            time.sleep(0.03)
        self.assertIn(groups[1], self.fake_tmux.killed_groups)
        self.assertFalse(self.fake_tmux.killed_original)
        s2.close()

    def test_readonly_fail_closed_resume_and_segmented_write(self):
        # 状态/身份不确定 fail-closed
        self._write_agents()
        self.assertFalse(self.ui._pty_readonly("", "worker"))
        self.assertFalse(self.ui._pty_readonly("", "boss"))
        self._write_agents(stopped={"boss": True})
        self.assertTrue(self.ui._pty_readonly("", "boss"))
        self._write_agents()
        (self.ui.HOME / "agents.json").write_text(json.dumps({"agents": {"worker": {"kind": "claude"}}}))
        self.assertTrue(self.ui._pty_readonly("", "worker"))  # 缺 boss
        (self.ui.HOME / "agents.json").write_text("{broken")
        self.assertTrue(self.ui._pty_readonly("", "worker"))  # 登记表读不了
        try:
            (self.ui.HOME / "agents.json").unlink()
        except OSError:
            pass
        self.assertTrue(self.ui._pty_readonly("", "worker"))  # 登记表没了
        self._write_agents()
        with mock.patch.object(self.ui, "chief_ui_info", side_effect=RuntimeError("boom")):
            self.assertTrue(self.ui._pty_readonly("", "boss"))  # 暂停查询异常
        with mock.patch.object(self.ui, "MULTI", True), \
                mock.patch.object(self.ui, "use_project", side_effect=ValueError("gone")):
            self.assertTrue(self.ui._pty_readonly("gone", "worker"))  # 项目消失/切换失败
        # 大块输入分段写：第二段前变只读，必须立刻停写并发 readonly
        ws = FakeWS()
        conn = self.ui.hubpty.PtyConnection(ws, "", "worker", "hub-x", "worker", ["x"], 80, 24)
        conn.master_fd = 999
        state = {"n": 0}
        def ro():
            state["n"] += 1
            return state["n"] >= 2
        conn._is_readonly = ro
        writes = []
        with mock.patch.object(self.ui.hubpty.os, "write", side_effect=lambda fd, buf: (writes.append(len(buf)), len(buf))[1]):
            self.assertFalse(conn._write_pty(b"x" * (PTY.WRITE_CHUNK + 100)))
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0] <= PTY.WRITE_CHUNK)
        self.assertTrue(any(m.get("type") == "readonly" and m.get("readonly") is True for m in ws.sent))
        # 恢复后向存活连接推送 readonly:false，并可继续输入
        state2 = [True]
        a, b = socket.socketpair()
        mgr = self.ui.hubpty.PtyManager(spawn_fn=self.fake,
                                        tmux_run=self.fake_tmux, window_check_interval=0.1)
        th = threading.Thread(target=lambda: mgr.open(
            a, "", "worker", "hub-x", "worker", None, 80, 24,
            tmux_cmd=["tmux"], tmux_run=self.fake_tmux,
            readonly_fn=lambda: state2[0]), daemon=True)
        th.start()
        frames, buf = [], b""
        ready = None; ro_true = False
        deadline = time.time() + 3
        while time.time() < deadline:
            f, buf = recv_frame(b, 0.2, buf)
            if f.opcode == 0x1:
                m = json.loads(f.payload.decode())
                if m.get("type") == "ready":
                    ready = m
                elif m.get("type") == "readonly" and m.get("readonly") is True:
                    ro_true = True
                if ready is not None and ro_true:
                    break
        self.assertEqual(ready.get("readonly"), True)
        self.assertTrue(ro_true)
        state2[0] = False
        got_false = False
        deadline = time.time() + 3
        while time.time() < deadline and not got_false:
            f, buf = recv_frame(b, 0.2, buf)
            if f.opcode == 0x1:
                m = json.loads(f.payload.decode())
                if m.get("type") == "readonly" and m.get("readonly") is False and m.get("message") == "":
                    got_false = True
        self.assertTrue(got_false)
        b.sendall(client_frame(0x2, b"resumed\n"))
        echo = bytearray()
        deadline = time.time() + 3
        while time.time() < deadline and b"ECHO:resumed" not in echo:
            try:
                f, buf = recv_frame(b, 0.2, buf)
            except Exception:
                break
            if f.opcode == 0x2:
                echo.extend(f.payload)
        self.assertIn(b"ECHO:resumed", echo)
        b.close(); a.close()
        th.join(timeout=3)

    def test_spawn_race_takeover_cleans_late_fd_proc_and_group(self):
        self._write_agents()
        blocker = BlockingSpawn()
        mgr = self.ui.hubpty.PtyManager(spawn_fn=blocker,
                                        tmux_run=self.fake_tmux, window_check_interval=0.1)
        a, b = socket.socketpair()
        th = threading.Thread(target=lambda: mgr.open(
            a, "", "worker", "hub-x", "worker", None, 80, 24,
            tmux_cmd=["tmux"], tmux_run=self.fake_tmux), daemon=True)
        th.start()
        self.assertTrue(blocker.entered.wait(3))
        deadline = time.time() + 3
        conn = None
        while time.time() < deadline and conn is None:
            conn = mgr.by_target.get(("", "worker"))
            if conn is None:
                time.sleep(0.02)
        self.assertIsNotNone(conn)
        group = None
        for name in self.fake_tmux.sessions:
            if name.startswith("hubpty-"):
                group = name
        self.assertIsNotNone(group)
        conn.takeover_close()
        blocker.release.set()
        th.join(timeout=4)
        self.assertFalse(th.is_alive())
        self.assertEqual(mgr.connections, {})
        self.assertGreaterEqual(blocker.proc.terminated, 1)
        self.assertGreaterEqual(blocker.proc.waits, 1)
        with self.assertRaises(OSError):
            os.fstat(blocker.fd)
        try:
            os.close(blocker.peer)
        except OSError:
            pass
        self.assertIn(group, self.fake_tmux.killed_groups)
        self.assertFalse(self.fake_tmux.killed_original)
        b.close(); a.close()

    def test_slow_client_send_timeout_and_takeover_wake(self):
        a, b = socket.socketpair()
        try:
            a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            ws = PTY.WSConnection(a)
            conn = PTY.PtyConnection(ws, "", "worker", "hub-x", "worker", ["x"], 80, 24)
            done = threading.Event()
            def sender():
                try:
                    ws.send_frame(0x2, b"x" * 2_000_000, timeout=5.0)
                except OSError:
                    pass
                finally:
                    done.set()
            th = threading.Thread(target=sender, daemon=True)
            th.start()
            time.sleep(0.2)
            t0 = time.monotonic()
            conn.takeover_close()
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.8)
            self.assertTrue(done.wait(2.0))
            self.assertTrue(conn.closed)
            self.assertFalse(th.is_alive())
        finally:
            for s in (a, b):
                try:
                    s.close()
                except OSError:
                    pass

    def test_external_conflict_takeover_and_capacity(self):
        self._write_agents()
        self._setup_http()
        self.ui._pty_external_attached = lambda session, panel_pids=None: True
        code, j = self._post_ticket({"name": "worker"})
        self.assertEqual((j["already_open"], j["open_reason"]), (True, "external"))
        s, status, head, rest = self._ws_connect(j["ticket"])
        self.assertEqual(status, 101)
        fr, code4009 = recv_until_close(s)
        self.assertEqual(code4009, 4009)
        texts = [json.loads(p.decode()) for op, p in fr if op == 0x1]
        self.assertEqual(texts[0], {"type": "conflict", "where": "external",
                                    "message": PTY.CONFLICT_MESSAGE})
        s.close()
        # takeover=1 对外部允许独立 attach，不 kill-client
        calls = []
        orig_tmux = self.ui.tmux
        self.ui.tmux = lambda *a, **k: (calls.append(a), orig_tmux(*a, **k))[1]
        try:
            code, j = self._post_ticket({"name": "worker"})
            s, status, head, rest = self._ws_connect(j["ticket"], takeover=True)
            self.assertEqual(status, 101)
            buf = rest
            ready = False
            deadline = time.time() + 3
            while time.time() < deadline and not ready:
                f, buf = recv_frame(s, 0.2, buf)
                if f.opcode == 0x1 and json.loads(f.payload.decode()).get("type") == "ready":
                    ready = True
            self.assertTrue(ready)
            self.assertFalse(any("kill-client" in a for a in calls))
            s.close()
            deadline = time.time() + 3
            while time.time() < deadline and self.ui.PTY_MANAGER.connections:
                time.sleep(0.05)
        finally:
            self.ui.tmux = orig_tmux
        # 容量：16 个活跃连接后第 17 个返回 429
        mgr = self.ui.hubpty.PtyManager(max_sessions=2, spawn_fn=self.fake)
        r1 = mgr.reserve(); r2 = mgr.reserve()
        self.assertIsNotNone(r1); self.assertIsNotNone(r2)
        self.assertIsNone(mgr.reserve())
        mgr.release_reservation(r1)
        self.assertIsNotNone(mgr.reserve())

    def test_client_close_frame_cleans_up_without_extra_exit(self):
        self._write_agents()
        a, b = socket.socketpair()
        mgr = self.ui.hubpty.PtyManager(spawn_fn=self.fake)
        th = threading.Thread(target=lambda: mgr.open(
            a, "", "worker", "hub-x", "worker",
            ["tmux", "attach-session", "-t", "hub-x"], 80, 24), daemon=True)
        th.start()
        # 先读 ready
        f, buf = recv_frame(b, 3.0)
        if f.opcode != 0x1:
            f, buf = recv_frame(b, 3.0, buf)
        self.assertEqual(json.loads(f.payload.decode()).get("type"), "ready")
        b.sendall(client_frame(0x8, struct.pack("!H", 1000)))
        frames, code = recv_until_close(b, timeout=3)
        self.assertEqual(code, 1000)
        texts = [json.loads(p.decode()) for op, p in frames if op == 0x1 and p]
        self.assertFalse(any(t.get("type") == "exit" for t in texts), texts)
        th.join(timeout=3)
        self.assertFalse(th.is_alive())
        self.assertEqual(mgr.connections, {})
        self.assertIsNotNone(self.fake.procs[-1].poll())
        b.close(); a.close()

    def test_idle_timeout_and_atexit_cleanup(self):
        self._write_agents()
        a, b = socket.socketpair()
        mgr = self.ui.hubpty.PtyManager(idle_timeout=0.25, ping_interval=0, spawn_fn=self.fake)
        t = threading.Thread(target=lambda: mgr.open(
            a, "", "worker", "hub-x", "worker",
            ["tmux", "attach-session", "-t", "hub-x"], 80, 24), daemon=True)
        t.start()
        # 读 ready/readonly 直到 close（无输入应超时退出）
        frames, code = recv_until_close(b, timeout=4)
        self.assertTrue(any(op == 0x1 for op, _ in frames))
        self.assertEqual(code, 1000)
        t.join(timeout=3)
        self.assertFalse(t.is_alive())
        self.assertIsNotNone(self.fake.procs[0].poll())
        b.close(); a.close()
        # close_all 清空全部连接
        mgr2 = self.ui.hubpty.PtyManager(spawn_fn=self.fake)
        sa, sb = socket.socketpair()
        th = threading.Thread(target=lambda: mgr2.open(
            sa, "", "worker", "hub-x", "worker",
            ["tmux", "attach-session", "-t", "hub-x"], 80, 24), daemon=True)
        th.start()
        deadline = time.time() + 2
        while time.time() < deadline and not mgr2.connections:
            time.sleep(0.02)
        self.assertEqual(len(mgr2.connections), 1)
        mgr2.close_all()
        self.assertEqual(mgr2.connections, {})
        th.join(timeout=3)
        sb.close(); sa.close()


class InstallListTest(unittest.TestCase):
    def test_install_manifest(self):
        text = (HERE / "install.sh").read_text()
        self.assertGreaterEqual(text.count("hubpty.py"), 2)
        for f in ("static/xterm/xterm.js", "static/xterm/xterm.css", "static/xterm/addon-fit.js"):
            self.assertIn(f, text)
            self.assertTrue((HERE / f).is_file(), f)
        self.assertIn("static/xterm", text)


if __name__ == "__main__":
    unittest.main()
