"""内嵌真终端后端：PTY + 最小 RFC 6455 WebSocket + 单次票据 / 冲突 / 只读保护。

只依赖标准库；Windows 或缺少 pty/termios 时 capabilities() 报不可用，调用方降级回抓屏视图。
每个连接只执行固定的 tmux attach 命令（参数列表，绝不经 shell），退出/断开/at-exit 一定回收
master fd 和子进程。
"""
import atexit
import base64
import binascii
import errno
import hashlib
import json
import os
import re
import secrets
import select
import signal
import stat
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

try:
    import pty
    import fcntl
    import termios
    _HAVE_PTY = os.name != "nt" and hasattr(termios, "TIOCSWINSZ")
except Exception:  # pragma: no cover - Windows / 精简平台
    pty = None
    fcntl = None
    termios = None
    _HAVE_PTY = False

MAX_SESSIONS = 16
TICKET_TTL = 30.0
IDLE_TIMEOUT = 120.0
PING_INTERVAL = 30.0
MIN_COLS, MAX_COLS = 20, 400
MIN_ROWS, MAX_ROWS = 5, 200
MAX_WS_PAYLOAD = 4 * 1024 * 1024
TMUX_CMD_TIMEOUT = 3.0
WINDOW_CHECK_INTERVAL = 0.5
WRITE_CHUNK = 4096
WS_SEND_TIMEOUT = 2.0
WS_CONTROL_TIMEOUT = 0.5
GROUP_PREFIX = "hubpty-"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL = 1002
CLOSE_POLICY = 1008
CLOSE_TOO_BIG = 1009
CLOSE_CONFLICT = 4009
TYPING_THROTTLE_SEC = 0.5
TYPING_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,32}")
_TYPING_LOCK = threading.RLock()
_TYPING_LAST = {}

CONFLICT_MESSAGE = "该会话已在别处打开，点击「接管」后可在此窗口继续操作"
TAKEN_OVER_MESSAGE = "会话已在另一窗口接管"
READONLY_MESSAGE = "大总管已暂停，当前为只读模式"
EXIT_MESSAGE = "终端连接已关闭"
TOO_MANY_MESSAGE = "终端连接数已达上限"
TICKET_EXPIRED_MESSAGE = "票据已过期或无效"


def capabilities():
    if not _HAVE_PTY:
        return {"available": False, "reason": "unsupported_platform", "max_sessions": 0}
    return {"available": True, "reason": "", "max_sessions": MAX_SESSIONS}


# ---------------------------------------------------------------- 用户输入避让标记（投递器读取）
def _valid_typing_name(name):
    return isinstance(name, str) and bool(TYPING_NAME_RE.fullmatch(name)) and name not in (".", "..")


def typing_marker_path(state_dir, name):
    """安全返回 state_dir/typing-<name>.ts；非法会话名/目录返回 None（防路径穿越）。"""
    if state_dir is None or not _valid_typing_name(name):
        return None
    try:
        return Path(state_dir) / ("typing-%s.ts" % name)
    except (TypeError, ValueError, OSError):
        return None


def _default_state_dir(project=""):
    """推断当前项目的 state 目录：单项目 HUB_HOME/state，多项目 ROOT/projects/<name>/state。"""
    env = os.environ
    hub_home = env.get("HUB_HOME")
    if hub_home:
        return Path(hub_home) / "state"
    root = env.get("TMUXHUB_ROOT") or env.get("AGENTHUB_ROOT")
    if not root:
        home = os.path.expanduser("~")
        new, old = os.path.join(home, "tmuxhub"), os.path.join(home, "agenthub")
        markers = ("projects.json", "config.json", "agents.json")
        is_new = any(os.path.isfile(os.path.join(new, m)) for m in markers)
        is_old = any(os.path.isfile(os.path.join(old, m)) for m in markers)
        root = old if (not is_new and is_old) else new
    proj = str(project or "").strip() or "hq"
    if not _valid_typing_name(proj):
        return None
    return Path(root) / "projects" / proj / "state"


_DIAG_O_DIR = getattr(os, "O_DIRECTORY", 0)
_DIAG_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIAG_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def _diag_base_dir(project=""):
    sd = _default_state_dir(project)
    return sd.parent if sd is not None else (Path.home() / "tmuxhub")


def terminal_diag_dir(project=""):
    """本机终端诊断目录（仅本人可读写）：位于应用数据目录下 diagnostics/terminal-garble。"""
    return _diag_base_dir(project) / "diagnostics" / "terminal-garble"


def _diag_uid():
    try:
        return os.geteuid()
    except (AttributeError, OSError):
        return None


def _diag_owned_dir_fd(fd):
    try:
        st = os.fstat(fd)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        return False
    uid = _diag_uid()
    return uid is None or st.st_uid == uid


def _diag_open_base(base):
    """打开项目目录（不跟随最后的软链，必须是当前用户的目录）；不存在时按原行为创建。"""
    try:
        st0 = os.lstat(base)
        if stat.S_ISLNK(st0.st_mode) or not stat.S_ISDIR(st0.st_mode):
            return None
    except FileNotFoundError:
        try:
            os.makedirs(base, mode=0o700, exist_ok=True)
        except OSError:
            return None
    except OSError:
        return None
    try:
        fd = os.open(str(base), os.O_RDONLY | _DIAG_O_DIR | _DIAG_O_NOFOLLOW | _DIAG_O_CLOEXEC)
    except OSError:
        return None
    if not _diag_owned_dir_fd(fd):
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    return fd


def _diag_open_dir_at(parent_fd, name, create=False):
    """相对 dir_fd 创建并打开子目录；软链、非目录、非当前用户都返回 None。"""
    if not _DIAG_O_NOFOLLOW:
        try:
            st0 = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if stat.S_ISLNK(st0.st_mode):
                return None
        except FileNotFoundError:
            pass
        except OSError:
            return None
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        except OSError:
            return None
    try:
        fd = os.open(name, os.O_RDONLY | _DIAG_O_DIR | _DIAG_O_NOFOLLOW | _DIAG_O_CLOEXEC, dir_fd=parent_fd)
    except OSError:
        return None
    if not _diag_owned_dir_fd(fd):
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    try:
        os.fchmod(fd, 0o700)
    except OSError:
        pass
    return fd


def save_terminal_diag(project, payload):
    """写入一份终端错行诊断（权限 600，目录 700，最多保留 5 份），不上传、不写日志。"""
    base_fd = diag_fd = None
    try:
        base = _diag_base_dir(project)
        base_fd = _diag_open_base(base)
        if base_fd is None:
            return ""
        diag_fd = _diag_open_dir_at(base_fd, "diagnostics", create=True)
        if diag_fd is None:
            return ""
        final_fd = _diag_open_dir_at(diag_fd, "terminal-garble", create=True)
        if final_fd is None:
            return ""
        try:
            name = "garble-%s-%s.json" % (time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))
            rec = dict(payload) if isinstance(payload, dict) else payload
            if isinstance(rec, dict):
                rec.setdefault("project", project)
                rec.setdefault("ts", time.time())
            raw = json.dumps(rec, ensure_ascii=False)
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _DIAG_O_NOFOLLOW | _DIAG_O_CLOEXEC,
                         0o600, dir_fd=final_fd)
            try:
                try:
                    os.fchmod(fd, 0o600)
                except OSError:
                    pass
                f = os.fdopen(fd, "w", encoding="utf-8")
                fd = -1
                with f:
                    f.write(raw)
            finally:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            uid = _diag_uid()
            files = []
            try:
                names = os.listdir(final_fd)
            except OSError:
                names = []
            for n in names:
                if not (n.startswith("garble-") and n.endswith(".json")):
                    continue
                try:
                    st = os.stat(n, dir_fd=final_fd, follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or (uid is not None and st.st_uid != uid):
                    continue
                files.append((st.st_mtime, n))
            files.sort()
            for _mt, old in files[:-5]:
                try:
                    st2 = os.stat(old, dir_fd=final_fd, follow_symlinks=False)
                    if not stat.S_ISREG(st2.st_mode) or (uid is not None and st2.st_uid != uid):
                        continue
                    os.unlink(old, dir_fd=final_fd)
                except OSError:
                    pass
            return str(base / "diagnostics" / "terminal-garble" / name)
        finally:
            try:
                os.close(final_fd)
            except OSError:
                pass
    except Exception:
        return ""
    finally:
        for fd in (diag_fd, base_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def _parse_typing_ts(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        v = float(s)
        if v != v:
            return None
        return v / 1000.0 if v > 1e11 else v
    except (TypeError, ValueError):
        pass
    try:
        obj = json.loads(s)
    except (TypeError, ValueError):
        return None
    if isinstance(obj, bool):
        return None
    if isinstance(obj, (int, float)):
        v = float(obj)
        if v != v:
            return None
        return v / 1000.0 if v > 1e11 else v
    if isinstance(obj, dict):
        for k in ("ts", "time", "timestamp", "typed_at"):
            if k in obj:
                try:
                    v = float(obj[k])
                except (TypeError, ValueError):
                    return None
                if v != v:
                    return None
                return v / 1000.0 if v > 1e11 else v
    return None


def mark_user_typing(state_dir, name, now=None, throttle_sec=TYPING_THROTTLE_SEC):
    """原子写入 state/typing-<name>.ts（unix 秒），按文件节流避免频繁写盘。"""
    path = typing_marker_path(state_dir, name)
    if path is None:
        return False
    now = time.time() if now is None else float(now)
    try:
        with _TYPING_LOCK:
            last = _TYPING_LAST.get(str(path))
            if last is not None and 0 <= now - last < float(throttle_sec):
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write("%.6f\n" % now)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            _TYPING_LAST[str(path)] = now
            return True
    except Exception:
        return False


def user_typing_recently(state_dir, name, within_sec=5.0, now=None):
    """投递器避让判断：文件里的 unix 时间在 within_sec 内返回 True；缺失/损坏/非法名 fail-open 返回 False。"""
    try:
        path = typing_marker_path(state_dir, name)
        if path is None:
            return False
        ts = _parse_typing_ts(path.read_text(encoding="utf-8"))
        if ts is None:
            return False
        now = time.time() if now is None else float(now)
        age = now - ts
        return 0.0 <= age <= float(within_sec)
    except Exception:
        return False


def clamp_cols(v, default=100):
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = default
    return max(MIN_COLS, min(MAX_COLS, n))


def clamp_rows(v, default=30):
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = default
    return max(MIN_ROWS, min(MAX_ROWS, n))


def set_winsize(fd, cols, rows):
    if not _HAVE_PTY:
        return False
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", int(rows), int(cols), 0, 0))
        return True
    except (OSError, ValueError, TypeError):
        return False


# ---------------------------------------------------------------- WebSocket 编解码

class WSProtocolError(Exception):
    pass


class WSFrame(tuple):
    """(fin, opcode, masked, payload, consumed)；用属性或元组解包都可以。"""
    __slots__ = ()

    def __new__(cls, fin, opcode, masked, payload, consumed):
        return tuple.__new__(cls, (fin, opcode, masked, payload, consumed))

    fin = property(lambda self: self[0])
    opcode = property(lambda self: self[1])
    masked = property(lambda self: self[2])
    payload = property(lambda self: self[3])
    consumed = property(lambda self: self[4])


def ws_accept_key(key):
    return base64.b64encode(hashlib.sha1((str(key).strip() + WS_GUID).encode("ascii")).digest()).decode("ascii")


def valid_ws_key(key):
    if not key:
        return False
    try:
        raw = base64.b64decode(str(key).strip(), validate=True)
    except (ValueError, binascii.Error):
        return False
    return len(raw) == 16


def _mask_payload(data, mask):
    return bytes(b ^ mask[i & 3] for i, b in enumerate(data))


def encode_frame(opcode, payload=b"", fin=True, mask=None):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    elif payload is None:
        payload = b""
    if not isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload)
    payload = bytes(payload)
    opcode = int(opcode) & 0xF
    b1 = (0x80 if fin else 0) | opcode
    n = len(payload)
    mbit = 0x80 if mask is not None else 0
    head = bytearray([b1])
    if n < 126:
        head.append(mbit | n)
    elif n < 65536:
        head.append(mbit | 126)
        head.extend(struct.pack("!H", n))
    else:
        head.append(mbit | 127)
        head.extend(struct.pack("!Q", n))
    if mask is not None:
        key = bytes(mask)[:4]
        if len(key) != 4:
            raise ValueError("mask must be 4 bytes")
        head.extend(key)
        payload = _mask_payload(payload, key)
    return bytes(head) + payload


def encode_text(text):
    return encode_frame(0x1, str(text).encode("utf-8"))


def encode_binary(data):
    return encode_frame(0x2, bytes(data))


def encode_close(code=CLOSE_NORMAL, reason=""):
    if isinstance(reason, str):
        reason = reason.encode("utf-8")
    return encode_frame(0x8, struct.pack("!H", int(code) & 0xFFFF) + bytes(reason))


def encode_ping(data=b""):
    return encode_frame(0x9, data)


def encode_pong(data=b""):
    return encode_frame(0xA, data)


def decode_frame(data):
    """解析一帧；数据不够返回 None；协议错误抛 WSProtocolError。payload 已去掩码。"""
    if data is None:
        return None
    data = bytes(data)
    if len(data) < 2:
        return None
    b1, b2 = data[0], data[1]
    if b1 & 0x70:
        raise WSProtocolError("rsv bits set")
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    n = b2 & 0x7F
    idx = 2
    if n == 126:
        if len(data) < 4:
            return None
        n = struct.unpack("!H", data[2:4])[0]
        idx = 4
    elif n == 127:
        if len(data) < 10:
            return None
        n = struct.unpack("!Q", data[2:10])[0]
        idx = 10
    if opcode >= 0x8:
        if not fin:
            raise WSProtocolError("fragmented control frame")
        if n > 125:
            raise WSProtocolError("control frame too large")
    if n > MAX_WS_PAYLOAD:
        raise WSProtocolError("payload too large")
    mask = None
    if masked:
        if len(data) < idx + 4:
            return None
        mask = data[idx:idx + 4]
        idx += 4
    if len(data) < idx + n:
        return None
    payload = data[idx:idx + n]
    if mask is not None:
        payload = _mask_payload(payload, mask)
    return WSFrame(fin, opcode, masked, payload, idx + n)


class WSConnection:
    """一个已经完成握手的 WebSocket 连接；只从一个线程读，发送有锁。"""

    def __init__(self, sock, initial=b"", max_payload=MAX_WS_PAYLOAD):
        self.sock = sock
        self.buf = bytearray(initial or b"")
        self.max_payload = max_payload
        self.eof = False
        self.close_received = False
        self._send_lock = threading.RLock()
        self._send_dead = False
        self._frag_opcode = None
        self._frag = []
        self._frag_size = 0
        self._close_sent = False
        try:
            self.sock.setblocking(False)
        except Exception:
            pass

    def fileno(self):
        try:
            return self.sock.fileno()
        except OSError:
            return -1

    def _send_all(self, data, timeout):
        if self._send_dead:
            raise OSError("websocket closed")
        timeout = WS_SEND_TIMEOUT if timeout is None else max(0.01, float(timeout))
        deadline = time.monotonic() + timeout
        view = memoryview(data)
        while view:
            try:
                n = self.sock.send(view)
            except BlockingIOError:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise OSError("websocket send timeout")
                try:
                    _, w, _ = select.select([], [self.sock.fileno()], [], rem)
                except (OSError, ValueError):
                    raise OSError("websocket send failed")
                if not w:
                    raise OSError("websocket send timeout")
                continue
            except InterruptedError:
                continue
            except OSError:
                raise
            if not n:
                raise OSError("websocket send failed")
            view = view[n:]

    def _lock(self, timeout):
        if timeout is None:
            ok = self._send_lock.acquire()
        else:
            ok = self._send_lock.acquire(timeout=max(0.0, float(timeout)))
        if not ok:
            raise OSError("websocket send busy")
        return self._send_lock

    def send_frame(self, opcode, payload=b"", fin=True, timeout=None):
        lock = self._lock(timeout)
        try:
            if self._send_dead:
                raise OSError("websocket closed")
            data = encode_frame(opcode, payload, fin=fin)
            try:
                self._send_all(data, timeout)
            except OSError:
                self._send_dead = True
                raise
            return len(data)
        finally:
            lock.release()

    def send_text(self, text, timeout=None):
        return self.send_frame(0x1, str(text).encode("utf-8"), timeout=timeout)

    def send_json(self, obj, timeout=None):
        return self.send_text(json.dumps(obj, ensure_ascii=False), timeout=timeout)

    def send_binary(self, data, timeout=None):
        return self.send_frame(0x2, bytes(data), timeout=timeout)

    def send_ping(self, data=b"", timeout=None):
        return self.send_frame(0x9, data, timeout=timeout)

    def send_pong(self, data=b"", timeout=None):
        return self.send_frame(0xA, data, timeout=timeout)

    def send_close(self, code=CLOSE_NORMAL, reason="", timeout=None):
        timeout = WS_CONTROL_TIMEOUT if timeout is None else timeout
        try:
            lock = self._lock(timeout)
        except OSError:
            return
        try:
            if self._close_sent or self._send_dead:
                return
            self._close_sent = True
            try:
                self._send_all(encode_close(code, reason), timeout)
            except OSError:
                self._send_dead = True
        finally:
            lock.release()

    def shutdown(self):
        # 不拿发送锁：慢客户端阻塞在 send/select 时，这里直接 shutdown 唤醒它
        self._send_dead = True
        self.eof = True
        try:
            self.sock.shutdown(2)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def recv_available(self):
        """socket 可读时调用：读一次到缓冲区，返回是否读到东西。"""
        if self.eof:
            return False
        try:
            chunk = self.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            self.eof = True
            return False
        if not chunk:
            self.eof = True
            return False
        self.buf.extend(chunk)
        if len(self.buf) > self.max_payload * 2 + 1024:
            raise WSProtocolError("buffer too large")
        return True

    def parse_frames(self):
        """解析缓冲区里完整帧，返回 [(opcode, payload)]；控制帧自动处理。"""
        out = []
        while True:
            frame = decode_frame(self.buf)
            if frame is None:
                break
            del self.buf[:frame.consumed]
            fin, opcode, masked, payload = frame.fin, frame.opcode, frame.masked, frame.payload
            if not masked:
                raise WSProtocolError("client frame not masked")
            if opcode == 0x9:  # ping
                self.send_pong(payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # close
                self.close_received = True
                out.append((0x8, payload))
                continue
            if opcode in (0x1, 0x2):
                if self._frag_opcode is not None:
                    raise WSProtocolError("unexpected data frame inside fragmented message")
                if fin:
                    out.append((opcode, payload))
                else:
                    self._frag_opcode = opcode
                    self._frag = [payload]
                    self._frag_size = len(payload)
                continue
            if opcode == 0x0:  # continuation
                if self._frag_opcode is None:
                    raise WSProtocolError("unexpected continuation frame")
                self._frag.append(payload)
                self._frag_size += len(payload)
                if self._frag_size > self.max_payload:
                    raise WSProtocolError("message too large")
                if fin:
                    out.append((self._frag_opcode, b"".join(self._frag)))
                    self._frag_opcode = None
                    self._frag = []
                    self._frag_size = 0
                continue
            raise WSProtocolError("unknown opcode")
        return out


def origin_allowed(origin, host_header="", server_port=None):
    """校验 WebSocket Origin：存在时必须是本机 127.0.0.1/localhost，且端口与请求 Host 一致。"""
    if origin is None:
        return True
    origin = str(origin).strip()
    if origin == "":
        return True
    if any(c.isspace() for c in origin):
        return False
    try:
        p = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    if p.scheme.lower() not in ("http", "https"):
        return False
    if p.username or p.password or p.query or p.fragment or p.path not in ("", "/"):
        return False
    host = (p.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost"):
        return False
    try:
        oport = p.port if p.port is not None else (443 if p.scheme.lower() == "https" else 80)
    except ValueError:
        return False
    hh = str(host_header or "").strip()
    hport = None
    if hh:
        # Host 头只接受 host[:port]；IPv6 不在这套本机面板支持范围
        if hh.startswith("["):
            return False
        if ":" in hh:
            hname, _, hport_s = hh.rpartition(":")
            try:
                hport = int(hport_s)
            except ValueError:
                return False
        else:
            hname = hh
        if hname.lower() not in ("127.0.0.1", "localhost"):
            return False
    if server_port is not None:
        try:
            sp = int(server_port)
        except (TypeError, ValueError):
            return False
        if hport is not None and hport != sp:
            return False
        return oport == sp
    if hport is not None:
        return oport == hport
    return oport == 80


def check_handshake_headers(headers):
    """headers 是映射（大小写不敏感访问由调用方保证）。返回 (ok, reason)。"""
    upgrade = str(headers.get("Upgrade", "") or "").strip().lower()
    conn = str(headers.get("Connection", "") or "").lower()
    key = str(headers.get("Sec-WebSocket-Key", "") or "")
    ver = str(headers.get("Sec-WebSocket-Version", "") or "").strip()
    if upgrade != "websocket" or (conn and "upgrade" not in conn):
        return False, "not websocket upgrade"
    if not valid_ws_key(key):
        return False, "invalid Sec-WebSocket-Key"
    if ver and ver != "13":
        return False, "unsupported Sec-WebSocket-Version"
    return True, ""


# ---------------------------------------------------------------- 票据

class TicketStore:
    def __init__(self, ttl=TICKET_TTL, clock=None):
        self.ttl = float(ttl)
        self.clock = clock or (lambda: time.time())
        self.lock = threading.RLock()
        self.tickets = {}

    def _prune(self, now):
        for k in [k for k, v in self.tickets.items() if v.get("expires_at", 0) <= now]:
            self.tickets.pop(k, None)

    def issue(self, project, name):
        now = self.clock()
        token = secrets.token_urlsafe(32)
        with self.lock:
            self._prune(now)
            self.tickets[token] = {"project": project or "", "name": name or "",
                                   "expires_at": now + self.ttl, "issued_at": now}
        return {"ticket": token, "project": project or "", "name": name or "",
                "expires_in": int(self.ttl)}

    def consume(self, token):
        if not token:
            return None
        now = self.clock()
        with self.lock:
            data = self.tickets.pop(str(token), None)
            self._prune(now)
        if not data or data.get("expires_at", 0) <= now:
            return None
        return {"project": data.get("project") or "", "name": data.get("name") or ""}

    def peek(self, token):
        if not token:
            return None
        now = self.clock()
        with self.lock:
            data = self.tickets.get(str(token))
            if not data or data.get("expires_at", 0) <= now:
                return None
            return dict(data)

    def clear(self):
        with self.lock:
            self.tickets.clear()


# ---------------------------------------------------------------- PTY / tmux grouped session

class TmuxGroupError(Exception):
    pass


def build_attach_argv(tmux_cmd, session, window=None):
    """只生成固定 tmux attach 命令，绝不经 shell；window 为空时直接附到独立 grouped session。"""
    base = list(tmux_cmd or ["tmux"])
    if window is None:
        return [*base, "attach-session", "-t", str(session)]
    return [*base, "attach-session", "-t", str(session),
            ";", "select-window", "-t", f"{session}:{window}"]


def _tmux_call(tmux_cmd, tmux_run, *args, timeout=TMUX_CMD_TIMEOUT):
    try:
        if tmux_run is not None:
            r = tmux_run(*args)
        else:
            r = subprocess.run([*list(tmux_cmd or ["tmux"]), *args],
                               capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        raise TmuxGroupError(str(e))
    if r is None:
        raise TmuxGroupError("tmux returned nothing")
    return r


def _tmux_stdout(r):
    return str(getattr(r, "stdout", "") or "")


def _tmux_ok(r):
    return getattr(r, "returncode", 1) == 0


def resolve_window_id(tmux_cmd, session, window, tmux_run=None):
    r = _tmux_call(tmux_cmd, tmux_run, "display-message", "-p", "-t",
                   f"{session}:{window}", "#{window_id}")
    if not _tmux_ok(r):
        raise TmuxGroupError("target window not found")
    lines = [x.strip() for x in _tmux_stdout(r).splitlines() if x.strip()]
    wid = lines[0].split()[0] if lines else ""
    if not wid.startswith("@"):
        raise TmuxGroupError("bad window id")
    return wid


def create_grouped_session(tmux_cmd, session, window, tmux_run=None):
    """为一条连接建独立 grouped session，并把当前窗口锁到目标窗口；绑定实际 window_id。"""
    target_id = resolve_window_id(tmux_cmd, session, window, tmux_run)
    group = GROUP_PREFIX + secrets.token_hex(8)
    r = _tmux_call(tmux_cmd, tmux_run, "new-session", "-d", "-t", str(session), "-s", group)
    if not _tmux_ok(r):
        raise TmuxGroupError("new grouped session failed")
    try:
        r2 = _tmux_call(tmux_cmd, tmux_run, "select-window", "-t", f"{group}:{window}")
        if not _tmux_ok(r2):
            raise TmuxGroupError("select target window failed")
        got = resolve_window_id(tmux_cmd, group, window, tmux_run)
        if got != target_id:
            raise TmuxGroupError("grouped window id mismatch")
        if resolve_window_id(tmux_cmd, session, window, tmux_run) != target_id:
            raise TmuxGroupError("target window changed")
        r3 = _tmux_call(tmux_cmd, tmux_run, "display-message", "-p", "-t", group, "#{window_id}")
        if not _tmux_ok(r3):
            raise TmuxGroupError("grouped session missing")
        cur = [x.strip() for x in _tmux_stdout(r3).splitlines() if x.strip()]
        if not cur or cur[0].split()[0] != target_id:
            raise TmuxGroupError("grouped current window mismatch")
        try:
            _tmux_call(tmux_cmd, tmux_run, "set-option", "-t", group, "status", "off")
            _tmux_call(tmux_cmd, tmux_run, "set-option", "-t", group, "window-size", "latest")
            _tmux_call(tmux_cmd, tmux_run, "set-window-option", "-t", f"{group}:{window}", "aggressive-resize", "on")
        except Exception:
            pass
        return {"group": group, "window_id": target_id, "session": str(session), "window": str(window)}
    except Exception:
        destroy_grouped_session(tmux_cmd, group, tmux_run, protect=session)
        raise


def destroy_grouped_session(tmux_cmd, group, tmux_run=None, protect=None):
    """只销毁本模块建的临时 grouped session，绝不杀原始 session。"""
    if not group or not str(group).startswith(GROUP_PREFIX):
        return False
    if protect and str(group) == str(protect):
        return False
    try:
        r = _tmux_call(tmux_cmd, tmux_run, "kill-session", "-t", group, timeout=2.0)
        return _tmux_ok(r)
    except Exception:
        return False


def window_binding_ok(tmux_cmd, session, window, window_id, group=None, tmux_run=None):
    """目标窗口仍在原 session 且还是绑定的 window_id；grouped session 还在且仍停在它上面。"""
    if not window_id:
        return False
    try:
        if resolve_window_id(tmux_cmd, session, window, tmux_run) != window_id:
            return False
        if group:
            if resolve_window_id(tmux_cmd, group, window, tmux_run) != window_id:
                return False
            r = _tmux_call(tmux_cmd, tmux_run, "display-message", "-p", "-t", group, "#{window_id}")
            if not _tmux_ok(r):
                return False
            lines = [x.strip() for x in _tmux_stdout(r).splitlines() if x.strip()]
            if not lines or lines[0].split()[0] != window_id:
                return False
        return True
    except Exception:
        return False


def build_env():
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    for k in ("TMUX", "TMUX_PANE"):
        env.pop(k, None)
    return env


def spawn_pty(argv, cols, rows, env=None):
    """在独立 PTY 里启动固定 argv，返回 (master_fd, Popen)。"""
    if not _HAVE_PTY:
        raise OSError("PTY unsupported on this platform")
    master_fd = slave_fd = None
    try:
        master_fd, slave_fd = pty.openpty()
        set_winsize(slave_fd, cols, rows)
        try:
            os.set_blocking(master_fd, False)
        except (AttributeError, OSError):
            pass
        # 多线程服务里不用 preexec_fn；start_new_session=True 即可（stdin 就是 PTY 从端）
        proc = subprocess.Popen(
            list(argv), stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
            close_fds=True, env=env if env is not None else build_env(),
            start_new_session=True,
        )
        try:
            os.close(slave_fd)
        except OSError:
            pass
        slave_fd = None
        set_winsize(master_fd, cols, rows)
        return master_fd, proc
    except Exception:
        for fd in (master_fd, slave_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        raise


def _close_fd(fd):
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def spawn_attach(session, window, cols=100, rows=30, tmux_cmd=None, spawn_fn=None, env=None):
    """计划稿里的便捷入口：只生成固定 tmux attach 命令并在 PTY 里启动。"""
    argv = build_attach_argv(tmux_cmd or ["tmux"], session, window)
    c, r = clamp_cols(cols), clamp_rows(rows)
    fn = spawn_fn or spawn_pty
    return fn(argv, c, r, env if env is not None else build_env())


def resize(fd, cols, rows):
    return set_winsize(fd, clamp_cols(cols), clamp_rows(rows))


def _terminate_proc(proc, wait=1.0):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=wait)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=wait)
                except Exception:
                    pass
        else:
            try:
                proc.wait(timeout=0.1)
            except Exception:
                pass
    except Exception:
        pass


class PtyConnection:
    """一条已经完成握手的终端连接；负责 PTY 子进程和 WebSocket 双工循环。"""

    def __init__(self, ws, project, name, session, window, argv, cols, rows,
                 manager=None, readonly_fn=None, spawn_fn=None,
                 idle_timeout=IDLE_TIMEOUT, ping_interval=PING_INTERVAL,
                 tmux_cmd=None, tmux_run=None, window_check_interval=None,
                 state_dir=None):
        self.ws = ws
        self.sock = ws.sock
        self.project = project or ""
        self.name = name or ""
        self.session = session or ""
        self.window = window or ""
        self.argv = list(argv) if argv else []
        self.tmux_cmd = list(tmux_cmd) if tmux_cmd is not None else None
        self.tmux_run = tmux_run
        self.group_session = None
        self.window_id = None
        self.binding_lost = False
        self.window_check_interval = (WINDOW_CHECK_INTERVAL if window_check_interval is None
                                      else float(window_check_interval))
        self.last_window_check = 0.0
        self.cols = clamp_cols(cols)
        self.rows = clamp_rows(rows)
        self.manager = manager
        self.readonly_fn = readonly_fn
        self.spawn_fn = spawn_fn
        self.idle_timeout = float(idle_timeout) if idle_timeout is not None else IDLE_TIMEOUT
        self.ping_interval = float(ping_interval) if ping_interval is not None else PING_INTERVAL
        self.master_fd = None
        self.proc = None
        self.readonly = False
        self.closed = False
        self.taken_over = False
        self.client_closed = False
        self.last_activity = time.time()
        self.last_ping = time.time()
        self._lock = threading.RLock()
        self._readonly_notified = False
        self.state_dir = state_dir

    @property
    def pid(self):
        try:
            return self.proc.pid if self.proc is not None else None
        except Exception:
            return None

    @property
    def key(self):
        return (self.project, self.name)

    def _is_readonly(self):
        if not self.readonly_fn:
            return False
        try:
            return bool(self.readonly_fn())
        except Exception:
            return True  # 查询异常按暂停处理，fail-closed 拒写

    def _send_json(self, obj, timeout=None):
        try:
            self.ws.send_json(obj, timeout=timeout)
            return True
        except OSError:
            return False

    def _send_readonly(self, readonly=True):
        self.readonly = bool(readonly)
        self._readonly_notified = bool(readonly)
        msg = READONLY_MESSAGE if readonly else ""
        self._send_json({"type": "readonly", "readonly": bool(readonly), "message": msg})

    def _binding_ok(self):
        if not self.tmux_cmd or not self.group_session:
            return True
        return window_binding_ok(self.tmux_cmd, self.session, self.window,
                                 self.window_id, self.group_session, self.tmux_run)

    def _spawn(self):
        fn = self.spawn_fn
        group = None
        window_id = None
        argv = self.argv
        if self.tmux_cmd is not None:
            info = create_grouped_session(self.tmux_cmd, self.session, self.window, self.tmux_run)
            group = info["group"]
            window_id = info["window_id"]
            argv = build_attach_argv(self.tmux_cmd, group)
            with self._lock:
                if self.closed or self.taken_over:
                    destroy_grouped_session(self.tmux_cmd, group, self.tmux_run, protect=self.session)
                    return False
        try:
            if fn is None:
                fd, proc = spawn_pty(argv, self.cols, self.rows, build_env())
            else:
                out = fn(argv, self.cols, self.rows, build_env())
                if isinstance(out, tuple) and len(out) == 2:
                    fd, proc = out
                else:
                    raise OSError("bad spawn result")
        except Exception:
            if group:
                destroy_grouped_session(self.tmux_cmd, group, self.tmux_run, protect=self.session)
            raise
        late = False
        with self._lock:
            if self.closed or self.taken_over:
                late = True
            else:
                self.master_fd = fd
                self.proc = proc
                self.group_session = group
                self.window_id = window_id
                self.argv = list(argv)
                self.last_window_check = time.time()
        if late:
            # 启动期间已被接管/关闭：迟到的 fd 和子进程必须立刻回收，不能挂到已关闭对象上
            _close_fd(fd)
            _terminate_proc(proc, wait=1.0)
            if group:
                destroy_grouped_session(self.tmux_cmd, group, self.tmux_run, protect=self.session)
            return False
        try:
            os.set_blocking(self.master_fd, False)
        except (AttributeError, OSError):
            pass
        return True

    def _read_master(self):
        if self.master_fd is None:
            return None
        try:
            return os.read(self.master_fd, 65536)
        except BlockingIOError:
            return None
        except OSError as e:
            if getattr(e, "errno", None) in (errno.EIO, errno.EBADF, errno.EINVAL):
                return b""
            return None

    def _write_pty(self, data):
        if not data or self.master_fd is None or self.closed:
            return False
        view = memoryview(data)
        total, pos = len(view), 0
        deadline = time.time() + 2.0
        while pos < total and not self.closed:
            # 每段写入前复核暂停状态，暂停发生在写大块输入途中也会立刻停下
            if self._is_readonly():
                self._send_readonly(True)
                return False
            if self.readonly:
                self._send_readonly(False)
            chunk = view[pos:pos + WRITE_CHUNK]
            while chunk and not self.closed:
                try:
                    n = os.write(self.master_fd, chunk)
                    pos += n
                    chunk = chunk[n:]
                    deadline = time.time() + 2.0
                except BlockingIOError:
                    if time.time() > deadline:
                        return False
                    try:
                        select.select([], [self.master_fd], [], 0.05)
                    except (OSError, ValueError):
                        return False
                except OSError:
                    return False
        return pos == total

    def _input_allowed(self, data):
        """只读时拒写并推 readonly；每段写入前复核；目标窗口/分组变化时不再写。"""
        ro = self._is_readonly()
        if ro:
            self._send_readonly(True)
            return False
        if self.readonly:
            self._send_readonly(False)
        if not data:
            return False
        if self.tmux_cmd and self.group_session:
            self.last_window_check = time.time()
            if not self._binding_ok():
                self.binding_lost = True
                return False
        ok = self._write_pty(data)
        if ok:
            self._mark_typing()
        return ok

    def _mark_typing(self):
        """真实键盘输入写入避让标记；任何异常都不能影响终端输入。"""
        try:
            sd = self.state_dir if self.state_dir is not None else _default_state_dir(self.project)
            if sd is not None:
                mark_user_typing(sd, self.name)
        except Exception:
            pass

    def _tmux_client_size(self, wait_ms=120, want=None):
        """返回 tmux group 客户端当前实际 (cols, rows)；等它处理完 resize/SIGWINCH，最多 wait_ms。"""
        if not (self.tmux_cmd and self.group_session):
            return None
        deadline = time.time() + max(0, wait_ms) / 1000.0
        last = None
        while True:
            try:
                r = _tmux_call(self.tmux_cmd, self.tmux_run, "list-clients", "-t", self.group_session,
                               "-F", "#{client_width} #{client_height}", timeout=1.0)
                if _tmux_ok(r):
                    for line in _tmux_stdout(r).splitlines():
                        parts = line.split()
                        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                            last = (int(parts[0]), int(parts[1]))
                            break
            except Exception:
                pass
            if last is not None and (want is None or last == tuple(want)):
                return last
            if time.time() >= deadline:
                return last
            time.sleep(0.01)

    def _tmux_capture_visible(self):
        """返回当前窗口可见屏纯文本、是否处于 tmux 翻看/复制模式及窗口宽高。"""
        if not self.tmux_cmd:
            return "", False, 0, 0
        targets = [t for t in (self.window_id, f"{self.session}:{self.window}" if self.session and self.window else "") if t]
        for target in targets:
            try:
                r = _tmux_call(self.tmux_cmd, self.tmux_run, "capture-pane", "-p", "-t", target, timeout=1.0)
                if not _tmux_ok(r):
                    continue
                text = _tmux_stdout(r)
                copy, ww, wh = False, 0, 0
                try:
                    r2 = _tmux_call(self.tmux_cmd, self.tmux_run, "display-message", "-p", "-t", target,
                                    "#{pane_in_mode} #{window_width} #{window_height}", timeout=1.0)
                    if _tmux_ok(r2):
                        parts = _tmux_stdout(r2).split()
                        copy = bool(parts and parts[0] == "1")
                        if len(parts) >= 3:
                            try:
                                ww, wh = int(parts[1]), int(parts[2])
                            except ValueError:
                                ww, wh = 0, 0
                except Exception:
                    pass
                return text, copy, ww, wh
            except Exception:
                continue
        return "", False, 0, 0

    def _send_tmux_size(self):
        sz = self._tmux_client_size(wait_ms=120, want=(self.cols, self.rows))
        if sz:
            self._send_json({"type": "size", "cols": sz[0], "rows": sz[1],
                             "client_cols": sz[0], "client_rows": sz[1]})

    def _tmux_refresh_client(self):
        """让 tmux 给本连接客户端完整重画一次；不清回滚、不抢焦点、不触发尺寸变化。"""
        if not (self.tmux_cmd and self.group_session):
            return
        try:
            r = _tmux_call(self.tmux_cmd, self.tmux_run, "list-clients", "-t", self.group_session,
                           "-F", "#{client_tty}", timeout=1.0)
            if not _tmux_ok(r):
                return
            for tty in _tmux_stdout(r).split():
                _tmux_call(self.tmux_cmd, self.tmux_run, "refresh-client", "-t", tty, timeout=1.0)
        except Exception:
            pass

    def _handle_client_frame(self, opcode, payload):
        if opcode == 0x2:
            self._input_allowed(payload)
            return
        if opcode != 0x1:
            return
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            self.ws.send_close(1007, "invalid json")
            raise WSProtocolError("invalid utf8")
        try:
            msg = json.loads(text)
        except ValueError:
            self.ws.send_close(1007, "invalid json")
            raise WSProtocolError("invalid json")
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "ping":
            self._send_json({"type": "pong"})
        elif kind == "redraw":
            self._tmux_refresh_client()
        elif kind == "capture":
            text, copy, ww, wh = self._tmux_capture_visible()
            self._send_json({"type": "capture", "id": msg.get("id"), "text": text, "copy_mode": copy,
                             "window_width": ww, "window_height": wh})
        elif kind == "diag":
            data = msg.get("data")
            if isinstance(data, dict):
                rec = dict(data)
                rec["project"] = self.project
                rec["name"] = self.name
                rec["ts"] = time.time()
                rec["cols"] = self.cols
                rec["rows"] = self.rows
                recent = rec.get("recent_b64")
                if isinstance(recent, str) and len(recent) > 100000:
                    rec["recent_b64"] = recent[:100000]
                save_terminal_diag(self.project, rec)
        elif kind == "resize":
            self.cols = clamp_cols(msg.get("cols"), self.cols)
            self.rows = clamp_rows(msg.get("rows"), self.rows)
            set_winsize(self.master_fd, self.cols, self.rows)
            try:
                if self.proc is not None and self.proc.poll() is None:
                    os.kill(self.proc.pid, signal.SIGWINCH)
            except Exception:
                pass
            self._send_tmux_size()
        elif kind == "input":
            data = msg.get("data")
            if isinstance(data, str):
                self._input_allowed(data.encode("utf-8"))

    def serve(self):
        try:
            spawned = self._spawn()
        except Exception:
            self._send_json({"type": "exit", "code": 1, "message": EXIT_MESSAGE})
            self.ws.send_close(CLOSE_NORMAL)
            self.close()
            return
        if not spawned:
            self.close()
            return
        with self._lock:
            if self.closed:
                return
        self.readonly = self._is_readonly()
        sz = self._tmux_client_size(wait_ms=120, want=(self.cols, self.rows)) or (self.cols, self.rows)
        if not self._send_json({"type": "ready", "readonly": self.readonly,
                                "cols": self.cols, "rows": self.rows,
                                "client_cols": sz[0], "client_rows": sz[1]}):
            self.close()
            return
        if self.readonly:
            self._send_readonly(True)
        self.last_activity = time.time()
        self.last_ping = self.last_activity
        self.last_window_check = self.last_activity
        code = 0
        try:
            code = self._loop()
        except WSProtocolError:
            self.client_closed = True  # 已发协议 close，不再在 close 后追加 exit 文本帧
            try:
                self.ws.send_close(CLOSE_PROTOCOL, "protocol error")
            except OSError:
                pass
        except (OSError, BrokenPipeError, EOFError):
            pass
        except Exception:
            pass
        finally:
            if not self.closed and not self.taken_over and not self.client_closed:
                self._send_json({"type": "exit", "code": int(code if code >= 0 else 1),
                                 "message": EXIT_MESSAGE})
                try:
                    self.ws.send_close(CLOSE_NORMAL)
                except OSError:
                    pass
            self.close()

    def _loop(self):
        exited_at = None
        while not self.closed and not self.ws.close_received:
            now = time.time()
            # 暂停/恢复同步推送给存活连接
            ro = self._is_readonly()
            if ro != self.readonly:
                self._send_readonly(ro)
            elif ro and not self._readonly_notified:
                self._send_readonly(True)
            # 目标窗口或临时 grouped session 没了/换了：立即停写并断开
            if (self.tmux_cmd and self.group_session and
                    now - self.last_window_check >= self.window_check_interval):
                self.last_window_check = now
                if not self._binding_ok():
                    self.binding_lost = True
                    break
            if self.idle_timeout > 0 and now - self.last_activity > self.idle_timeout:
                break
            if self.ping_interval > 0 and now - self.last_ping >= self.ping_interval:
                try:
                    self.ws.send_ping(b"", timeout=WS_CONTROL_TIMEOUT)
                    self.last_ping = now
                except OSError:
                    break
            # 已缓冲的帧先处理
            for opcode, payload in self.ws.parse_frames():
                if opcode == 0x8:
                    self.ws.close_received = True
                    self.client_closed = True
                    try:
                        self.ws.send_close(CLOSE_NORMAL)
                    except OSError:
                        pass
                    return 0
                self.last_activity = time.time()
                self._handle_client_frame(opcode, payload)
                if self.binding_lost:
                    break
            if self.binding_lost:
                break
            if self.closed or self.ws.close_received:
                break
            if self.ws.eof:
                break
            fds = []
            try:
                if self.ws.fileno() >= 0:
                    fds.append(self.ws.fileno())
                if self.master_fd is not None:
                    fds.append(self.master_fd)
            except Exception:
                fds = []
            if not fds:
                break
            timeout = 0.05
            if self.idle_timeout > 0:
                timeout = max(0.01, min(timeout, self.idle_timeout - (time.time() - self.last_activity)))
            try:
                r, _, _ = select.select(fds, [], [], timeout)
            except (OSError, ValueError):
                break
            if self.ws.fileno() in r:
                try:
                    self.ws.recv_available()
                except WSProtocolError:
                    raise
                except OSError:
                    break
                self.last_activity = time.time()
                for opcode, payload in self.ws.parse_frames():
                    if opcode == 0x8:
                        self.ws.close_received = True
                        self.client_closed = True
                        try:
                            self.ws.send_close(CLOSE_NORMAL)
                        except OSError:
                            pass
                        return 0
                    self._handle_client_frame(opcode, payload)
                    if self.binding_lost:
                        break
                if self.binding_lost:
                    break
                if self.ws.eof:
                    break
            if self.master_fd is not None and self.master_fd in r:
                data = self._read_master()
                if data == b"":
                    break
                if data:
                    self.last_activity = time.time()
                    try:
                        self.ws.send_binary(data, timeout=WS_SEND_TIMEOUT)
                    except OSError:
                        break
            # 子进程退出后把剩余输出读干净再结束
            poll = getattr(self.proc, "poll", None) if self.proc is not None else None
            exited = False
            if callable(poll):
                try:
                    exited = poll() is not None
                except Exception:
                    exited = False
            if exited:
                if exited_at is None:
                    exited_at = time.time()
                tail = self._read_master()
                if tail == b"":
                    break
                if tail:
                    try:
                        self.ws.send_binary(tail, timeout=WS_SEND_TIMEOUT)
                    except OSError:
                        break
                if time.time() - exited_at > 0.3:
                    break
        rc = None
        try:
            if self.proc is not None:
                rc = getattr(self.proc, "returncode", None)
                if rc is None:
                    poll = getattr(self.proc, "poll", None)
                    if callable(poll):
                        rc = poll()
        except Exception:
            rc = None
        return 0 if rc in (None, 0) else (rc if isinstance(rc, int) and rc > 0 else 1)

    def takeover_close(self):
        """被另一个面板窗口接管：短超时通知旧窗口，再关连接、子进程和临时 grouped session。"""
        with self._lock:
            if self.closed:
                return
            self.taken_over = True
        ok = self._send_json({"type": "taken_over", "message": TAKEN_OVER_MESSAGE},
                             timeout=WS_CONTROL_TIMEOUT)
        if ok:
            try:
                self.ws.send_close(CLOSE_NORMAL, timeout=WS_CONTROL_TIMEOUT)
            except OSError:
                pass
        self.close()

    def close(self, wait=1.0):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            ws = self.ws
            sock = self.sock
            proc = self.proc
            master = self.master_fd
            group = self.group_session
            self.master_fd = None
            self.group_session = None
        try:
            if ws is not None:
                ws.shutdown()  # 先 shutdown 唤醒可能卡在 send/select 的线程
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        finally:
            _close_fd(master)
            try:
                _terminate_proc(proc, wait=wait)
            finally:
                if group:
                    destroy_grouped_session(self.tmux_cmd, group, self.tmux_run, protect=self.session)

    def status(self):
        return {"project": self.project, "name": self.name, "pid": self.pid,
                "session": self.session, "window": self.window,
                "group": self.group_session, "window_id": self.window_id,
                "cols": self.cols, "rows": self.rows, "closed": self.closed}


class PtyManager:
    def __init__(self, max_sessions=MAX_SESSIONS, ticket_ttl=TICKET_TTL,
                 idle_timeout=IDLE_TIMEOUT, ping_interval=PING_INTERVAL,
                 clock=None, spawn_fn=None, window_check_interval=WINDOW_CHECK_INTERVAL,
                 tmux_run=None, state_dir=None):
        self.state_dir = state_dir
        self.max_sessions = int(max_sessions)
        self.tickets = TicketStore(ttl=ticket_ttl, clock=clock)
        self.idle_timeout = idle_timeout
        self.ping_interval = ping_interval
        self.clock = clock or (lambda: time.time())
        self.spawn_fn = spawn_fn
        self.window_check_interval = window_check_interval
        self.tmux_run = tmux_run
        self.lock = threading.RLock()
        self.connections = {}
        self.by_target = {}
        self._reservations = set()
        self._next_id = 0
        self._next_res = 0

    # ---- 票据 ----
    def issue_ticket(self, project, name):
        return self.tickets.issue(project or "", name or "")

    def consume_ticket(self, token):
        return self.tickets.consume(token)

    def peek_ticket(self, token):
        return self.tickets.peek(token)

    # ---- 冲突 / 容量 ----
    def has_panel(self, project, name):
        with self.lock:
            c = self.by_target.get((project or "", name or ""))
            return bool(c is not None and not getattr(c, "closed", False))

    def panel_pids(self):
        with self.lock:
            pids = set()
            for c in self.connections.values():
                pid = getattr(c, "pid", None)
                if pid:
                    pids.add(pid)
            return pids

    def panel_count(self):
        with self.lock:
            return len([c for c in self.connections.values() if not getattr(c, "closed", False)]) + len(self._reservations)

    def conflict_reason(self, project, name, external_fn=None):
        if self.has_panel(project, name):
            return "panel"
        if external_fn is not None:
            try:
                if external_fn():
                    return "external"
            except Exception:
                pass
        return ""

    def reserve(self):
        with self.lock:
            active = sum(1 for c in self.connections.values() if not getattr(c, "closed", False))
            if active + len(self._reservations) >= self.max_sessions:
                return None
            self._next_res += 1
            token = self._next_res
            self._reservations.add(token)
            return token

    def release_reservation(self, token):
        if token is None:
            return
        with self.lock:
            self._reservations.discard(token)

    def register(self, conn, reservation=None):
        with self.lock:
            self._next_id += 1
            if reservation is not None:
                self._reservations.discard(reservation)
            self.connections[self._next_id] = conn
            conn._manager_id = self._next_id
            self.by_target[conn.key] = conn

    def _claim(self, conn, reservation, takeover):
        """原子地占住 (project,name)：并发两个连接同时进来时只允许一个建 PTY。"""
        old = None
        with self.lock:
            prev = self.by_target.get(conn.key)
            if prev is not None and not getattr(prev, "closed", False):
                if not takeover:
                    return False, prev
                self.by_target.pop(conn.key, None)
                pid = getattr(prev, "_manager_id", None)
                if pid is not None and self.connections.get(pid) is prev:
                    self.connections.pop(pid, None)
                old = prev
            self._next_id += 1
            if reservation is not None:
                self._reservations.discard(reservation)
            self.connections[self._next_id] = conn
            conn._manager_id = self._next_id
            self.by_target[conn.key] = conn
            return True, old

    def unregister(self, conn):
        with self.lock:
            cid = getattr(conn, "_manager_id", None)
            if cid is not None and self.connections.get(cid) is conn:
                self.connections.pop(cid, None)
            if self.by_target.get(conn.key) is conn:
                self.by_target.pop(conn.key, None)

    def close_existing(self, project, name, notify=True):
        with self.lock:
            old = self.by_target.get((project or "", name or ""))
        if not old or getattr(old, "closed", False):
            return None
        if notify:
            old.takeover_close()
        else:
            old.close()
        self.unregister(old)
        return old

    def close_all(self):
        with self.lock:
            conns = list(self.connections.values())
            self.connections.clear()
            self.by_target.clear()
            self._reservations.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass

    def shutdown(self):
        self.close_all()
        self.tickets.clear()

    # ---- 打开一条 WS 连接（握手已经由调用方完成） ----
    def open(self, sock, project, name, session, window, argv, cols, rows,
             readonly_fn=None, external_fn=None, takeover=False, reservation=None,
             spawn_fn=None, idle_timeout=None, ping_interval=None, initial=b"",
             tmux_cmd=None, tmux_run=None, window_check_interval=None, state_dir=None):
        ws = WSConnection(sock, initial=initial)
        reason = self.conflict_reason(project, name, external_fn)
        if reason and not takeover:
            self.release_reservation(reservation)
            try:
                ws.send_json({"type": "conflict", "where": reason, "message": CONFLICT_MESSAGE})
                ws.send_close(CLOSE_CONFLICT, "conflict")
            except OSError:
                pass
            ws.shutdown()
            return None
        if takeover:
            self.close_existing(project, name, notify=True)
        if reservation is None:
            reservation = self.reserve()
        if reservation is None:
            try:
                ws.send_json({"type": "exit", "code": 1, "message": TOO_MANY_MESSAGE})
                ws.send_close(CLOSE_POLICY, "too many sessions")
            except OSError:
                pass
            ws.shutdown()
            return None
        conn = PtyConnection(
            ws, project, name, session, window, argv, cols, rows,
            manager=self, readonly_fn=readonly_fn,
            spawn_fn=spawn_fn if spawn_fn is not None else self.spawn_fn,
            idle_timeout=self.idle_timeout if idle_timeout is None else idle_timeout,
            ping_interval=self.ping_interval if ping_interval is None else ping_interval,
            tmux_cmd=tmux_cmd, tmux_run=tmux_run if tmux_run is not None else self.tmux_run,
            window_check_interval=(self.window_check_interval if window_check_interval is None
                                   else window_check_interval),
            state_dir=self.state_dir if state_dir is None else state_dir,
        )
        claimed, old = self._claim(conn, reservation, takeover)
        if not claimed:
            self.release_reservation(reservation)
            try:
                ws.send_json({"type": "conflict", "where": "panel", "message": CONFLICT_MESSAGE})
                ws.send_close(CLOSE_CONFLICT, "conflict")
            except OSError:
                pass
            ws.shutdown()
            return None
        if old is not None:
            try:
                old.takeover_close()
            except Exception:
                pass
        try:
            conn.serve()
        finally:
            self.unregister(conn)
        return conn


DEFAULT_MANAGER = PtyManager()


def close_all():
    DEFAULT_MANAGER.shutdown()


atexit.register(close_all)
