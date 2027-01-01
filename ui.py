#!/bin/sh
''':'
# 优先用安装根/App 自带的 Python（没有开发工具的 Mac 上 /usr/bin/python3 会弹安装窗口，不能碰）
_s="$0"
while [ -L "$_s" ]; do
  _d=${_s%/*}; [ "$_d" = "$_s" ] && _d=.
  _d=$(CDPATH= cd -- "$_d" && pwd -P) || break
  _t=$(readlink "$_s") || break
  case "$_t" in
    /*) _s="$_t" ;;
    *) _s="$_d/$_t" ;;
  esac
done
_d=${_s%/*}; [ "$_d" = "$_s" ] && _d=.
_d=$(CDPATH= cd -- "$_d" && pwd -P) || exit 1
_s="$_d/${_s##*/}"
for _p in "$_d/python/bin/python3" "$_d/../python/bin/python3" \
          "$(command -v python3 2>/dev/null || true)" \
          /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  [ -n "$_p" ] || continue
  [ -x "$_p" ] || continue
  if [ "$_p" = "/usr/bin/python3" ] && [ -x /usr/bin/xcode-select ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
    continue
  fi
  exec "$_p" "$_s" "$@"
done
echo "找不到可用的 Python 3：请重新安装完整的 THub 安装包（内置 Python），或安装 python3。" >&2
echo "No usable Python 3 found: reinstall the complete THub package (bundled Python), or install python3." >&2
exit 127
':'''
"""hub 图形界面：本机网页 http://127.0.0.1:8765
只监听本机；所有操作都转给 hub 命令或 tmux，和终端里用的是同一批会话。"""
import atexit, copy, errno, fcntl, hashlib, hmac, importlib.util, json, os, re, secrets, shutil, signal, stat, subprocess, sys, tempfile, threading, time, unicodedata, urllib.request
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

CODEDIR = Path(__file__).resolve().parent


def _load_module(filename, name):
    # 从脚本所在目录加载，而不是 HUB_HOME（数据目录可能与代码目录分离）
    spec = importlib.util.spec_from_file_location(name, CODEDIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hubi18n = sys.modules.get("hubi18n") or _load_module("hubi18n.py", "hubi18n")  # 双语文字：判断只看中文，英文只跟着送到前端
sys.modules["hubi18n"] = hubi18n
_t, _join = hubi18n.t, hubi18n.join
hubquota = _load_module("hubquota.py", "hubquota")  # 各 CLI 的额度报错识别（与 hub 共用同一份）
hubstate = _load_module("hubstate.py", "hubstate")  # 会话状态识别（hooks 优先，屏幕兜底）
projects = _load_module("hubprojects.py", "hubprojects")  # 多项目注册表
hubconfig = _load_module("hubconfig.py", "hubconfig")  # 全局设置
hubmodel = _load_module("hubmodel.py", "hubmodel")  # 模型不可用检测
hubusage = _load_module("hubusage.py", "hubusage")  # 状态条/余额
hubvendor = _load_module("hubvendor.py", "hubvendor")  # 厂商额度集中栏（只读快照）
hubplat = _load_module("hubplat.py", "hubplat")  # 跨平台：密钥库/通知/打开/大小写/系统目录
hubpty = _load_module("hubpty.py", "hubpty")  # v1.5.0 内嵌真终端：PTY + WebSocket（纯标准库）

MULTI = not bool(os.environ.get("HUB_HOME"))  # 设了 HUB_HOME = 旧单项目用法（测试/兼容）
if MULTI:
    _DEFAULT_PROJECT = os.environ.get("HUB_PROJECT") or "hq"
    _DEFAULT_HOME = projects.project_dir(_DEFAULT_PROJECT)
    _DEFAULT_SESSION = projects.project_session(_DEFAULT_PROJECT)
else:
    _DEFAULT_PROJECT = None
    _DEFAULT_HOME = Path(os.environ["HUB_HOME"])
    _DEFAULT_SESSION = os.environ.get("HUB_SESSION", "hub")
_DEFAULTS = {"HOME": _DEFAULT_HOME, "SESSION": _DEFAULT_SESSION, "PROJECT": _DEFAULT_PROJECT}
_CTX = threading.local()


def _ctx_get(name):
    if getattr(_CTX, "active", False):
        try:
            return getattr(_CTX, name)
        except AttributeError:
            pass
    # 兼容测试/旧调用直接设置 ui.HOME/ui.SESSION/ui.PROJECT
    if name in globals():
        return globals()[name]
    return _DEFAULTS[name]


def __getattr__(name):
    if name in _DEFAULTS:
        return _ctx_get(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _home():
    return _ctx_get("HOME")


def _session():
    return _ctx_get("SESSION")


def _project():
    return _ctx_get("PROJECT")


HUB = str(CODEDIR / "hub")  # 代码目录里的 hub（代码目录可能与 HUB_HOME 分离）
def _ensure_bundled_tmux_on_path():
    """系统里没有 tmux 时，把安装根自带的 bin 放到 PATH 末尾；系统已有 tmux 时优先用系统的。"""
    if shutil.which("tmux"):
        return
    b = CODEDIR / "bin"
    exe = b / "tmux"
    try:
        if exe.is_file() and os.access(str(exe), os.X_OK):
            cur = os.environ.get("PATH") or ""
            parts = [p for p in cur.split(os.pathsep) if p]
            if str(b) not in parts:
                parts.append(str(b))
            os.environ["PATH"] = os.pathsep.join(parts)
    except OSError:
        pass


_ensure_bundled_tmux_on_path()
TMUX = ["tmux"] + (["-L", os.environ["HUB_TMUX_SOCKET"]] if os.environ.get("HUB_TMUX_SOCKET") else [])


def _tmux_cmd_args(a):
    """send-keys 不受别的 read-only 客户端影响：显式加 -c '' 指定空客户端上下文。"""
    if a and a[0] == "send-keys" and "-c" not in a:
        return (a[0], "-c", "", *a[1:])
    return a


ITERM_APP = (os.environ.get("TMUXHUB_ITERM_APP") or os.environ.get("AGENTHUB_ITERM_APP")) or "/Applications/iTerm.app"
_CLIENTS_CACHE = {"ts": 0.0, "sessions": None}
_CLIENTS_LOCK = threading.Lock()
_CLIENTS_TTL = 3.0
def _ui_port():
    """环境变量 > 安装目录/.ui_port（install 写入）> 8765。"""
    raw = os.environ.get("HUB_UI_PORT")
    if not raw:
        try:
            raw = (projects.ROOT / ".ui_port").read_text().strip()
        except OSError:
            raw = ""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 8765


PORT = _ui_port()
UI_TIMING = os.environ.get("HUB_UI_TIMING") == "1"
_UI_TLS = threading.local()
_PENDING_LOCK = threading.RLock()
_PENDING_SCAN_LOCK = threading.Lock()
_KEY_CACHE_LOCK = threading.RLock()
_SLASH_LOCK = threading.RLock()
_ATTACH_LOCK = threading.RLock()
_MODELS_LOCK = threading.RLock()
_SESSION_LOCKS = {}
_SESSION_LOCKS_GUARD = threading.Lock()
_PROJECT_ACTION_LOCKS = {}
_PROJECT_ACTION_LOCKS_GUARD = threading.Lock()

# v1.5.0 内嵌真终端：票据/连接/子进程统一由 hubpty 管理，退出时回收全部 master fd 和 attach 子进程
PTY_MANAGER = hubpty.PtyManager()
atexit.register(PTY_MANAGER.close_all)
PTY_STATIC = {
    "/static/xterm/xterm.js": ("xterm.js", "application/javascript"),
    "/static/xterm/xterm.css": ("xterm.css", "text/css"),
    "/static/xterm/addon-fit.js": ("addon-fit.js", "application/javascript"),
    "/static/xterm/addon-web-links.js": ("addon-web-links.js", "application/javascript"),
    "/static/xterm/addon-search.js": ("addon-search.js", "application/javascript"),
    "/static/xterm/addon-webgl.js": ("addon-webgl.js", "application/javascript"),
    "/static/xterm/term-repair.js": ("term-repair.js", "application/javascript"),
}
MAX_TICKET_BODY = 16 * 1024


def _begin_request_cache():
    """每次 HTTP 请求独立的短缓存：只在本次请求内复用刚抓到的屏幕/进程信息。"""
    _UI_TLS.screens = {}
    _UI_TLS.ps_cmds = {}
    _UI_TLS.pane_pids = {}
    _UI_TLS.pane_pids_all = False
    _UI_TLS.window_meta = {}


def _projects_lock():
    """项目登记表读改写跨进程锁：项目新建/归档原来靠全局 _PLOCK 串行，现在自己拿文件锁。"""
    root = projects.ROOT
    root.mkdir(parents=True, exist_ok=True)
    f = open(root / ".projects.lock", "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


@contextmanager
def _projects_locked():
    f = _projects_lock()
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def _named_lock(table, guard, key):
    with guard:
        lk = table.get(key)
        if lk is None:
            lk = threading.RLock()
            table[key] = lk
        return lk


@contextmanager
def _session_locked(name):
    """同一个项目里同一个会话的允许/拒绝/按键排队，包住读屏幕到按完键。"""
    key = (str(_project() or ""), str(_home()), str(name or ""))
    with _named_lock(_SESSION_LOCKS, _SESSION_LOCKS_GUARD, key):
        yield


@contextmanager
def _project_action_locked(project=None):
    """按项目排队会开窗口/改登记表的动作；不同项目各用一把锁。不给 project 就是当前项目。"""
    key = (project, str(projects.project_dir(project))) if project else (str(_project() or ""), str(_home()))
    with _named_lock(_PROJECT_ACTION_LOCKS, _PROJECT_ACTION_LOCKS_GUARD, key):
        yield


def _timing_log(method, path, started):
    if not UI_TIMING:
        return
    ms = (time.perf_counter() - started) * 1000
    wait = float(getattr(_UI_TLS, "lock_wait", 0.0) or 0.0)
    # 只记接口名/耗时/锁等待，不记 query、路径参数或内容
    sys.stderr.write(f"[ui-timing] {method} {path.split('?', 1)[0]} {ms:.1f}ms lock {wait:.1f}ms\n")
    sys.stderr.flush()


@contextmanager
def use_project(name):
    """请求/线程内切到某个项目：只改本线程上下文，不阻塞其它项目请求。"""
    if not MULTI:
        yield
        return
    if name not in projects.load()["projects"]:
        raise KeyError(_t("没有项目 {}", name))
    saved = (bool(getattr(_CTX, "active", False)), getattr(_CTX, "HOME", None),
             getattr(_CTX, "SESSION", None), getattr(_CTX, "PROJECT", None))
    _CTX.active = True
    _CTX.PROJECT = name
    _CTX.HOME = projects.project_dir(name)
    _CTX.SESSION = projects.project_session(name)
    try:
        yield
    finally:
        if saved[0]:
            _CTX.active = True
            _CTX.HOME, _CTX.SESSION, _CTX.PROJECT = saved[1], saved[2], saved[3]
        else:
            _CTX.active = False
            for attr in ("HOME", "SESSION", "PROJECT"):
                try:
                    delattr(_CTX, attr)
                except AttributeError:
                    pass


def load_token():
    """本地面板 token：多项目放 ROOT/.ui_token，旧模式放 HUB_HOME/.ui_token（600）。"""
    base = projects.ROOT if MULTI else _home()
    base.mkdir(parents=True, exist_ok=True)
    return hubstate.panel_token(base, create=True)


TOKEN = None  # 延迟到真正启动服务时再生成/读取，import 本模块不写任何文件（隔离友好）
_TOKEN_LOCK = threading.Lock()


def token():
    global TOKEN
    if TOKEN is None:
        with _TOKEN_LOCK:
            if TOKEN is None:
                TOKEN = load_token()
    return TOKEN


def token_ok(given):
    return bool(given) and secrets.compare_digest(str(given), token())


NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def valid_name(name):
    return bool(NAME_RE.fullmatch(name or "")) and name not in (".", "..")


def hub_env(panel=False):
    e = dict(os.environ)
    # 面板是“人”在操作：清掉从启动环境继承的会话身份，hub 才能判定为人类确认
    e.pop("HUB_AGENT", None)
    e.pop("HUB_SESSION", None)
    e.pop("HUB_HELPER", None)
    e["HUB_HOME"] = str(_home())
    if panel:
        e["HUB_PANEL_ORIGIN"] = "1"  # 用户在面板上发起的；sh() 同时把口令从标准输入交给 hub 核对
    if _project():
        e["HUB_PROJECT"] = _project()
    if e.get("HUB_LANG") in hubi18n.available_langs():
        e["HUB_OUT_LANG"] = e["HUB_LANG"]  # 写给会话的仍按指定的语言
    e["HUB_LANG"] = "both"  # hub 每句话给中英两份
    td = hubconfig.tmp_dir()
    if td:
        e["TMPDIR"] = td
        e["HUB_TMP"] = td
    return e


def sh_rc(*a, inp=None, timeout=30, panel=False):
    """面板起 hub 的唯一入口：输出是双份的，在这里拆开，外面拿到的永远是中文（另带英文）。"""
    if panel:
        inp = token() + "\n"  # 走标准输入，不进命令行参数和环境变量
    r = subprocess.run(a, capture_output=True, text=True, input=inp, timeout=timeout, env=hub_env(panel))
    return r.returncode, hubi18n.unpack(((r.stdout or "") + (r.stderr or "")).strip())


def sh(*a, inp=None, timeout=30, panel=False):
    return sh_rc(*a, inp=inp, timeout=timeout, panel=panel)[1]


if MULTI:
    # 首次启动确保 hq 项目/config 已生成（hub 的 main 会做 ensure_hq）
    try:
        sh(HUB, "status", "--all", "--json", timeout=30)
    except Exception:
        pass


def _tmux_available():
    cmd = TMUX[0] if TMUX else "tmux"
    try:
        if os.path.sep in str(cmd):
            return os.path.isfile(str(cmd)) and os.access(str(cmd), os.X_OK)
        if shutil.which(str(cmd)):
            return True
        bundled = CODEDIR / "bin" / "tmux"
        return bundled.is_file() and os.access(str(bundled), os.X_OK)
    except OSError:
        return False


def _env_missing():
    missing = []
    if not _tmux_available():
        missing.append("tmux")
    return missing


def tmux(*a, inp=None):
    why = hubconfig.foreign_tmux("" if len(TMUX) == 1 else TMUX[-1])
    if why:
        return subprocess.CompletedProcess([*TMUX, *a], 1, "", why)
    args = _tmux_cmd_args(a)
    try:
        return subprocess.run([*TMUX, *args], capture_output=True, text=True, input=inp)
    except (FileNotFoundError, PermissionError, OSError) as e:
        return subprocess.CompletedProcess([*TMUX, *args], 127, "", "tmux unavailable: " + str(e))


def iterm_installed():
    try:
        return os.path.exists(ITERM_APP)
    except OSError:
        return False


def tmux_attached_sessions(max_age=None, now=None):
    """一次 tmux list-clients 列出所有已接入客户端的 session 名，几秒内复用同一结果。
    命令失败或结果不确定返回 None（调用方据此不显示提示）。"""
    ttl = _CLIENTS_TTL if max_age is None else float(max_age)
    now = time.time() if now is None else now
    with _CLIENTS_LOCK:
        ts = float(_CLIENTS_CACHE.get("ts") or 0)
        if ts and now - ts < ttl:
            cached = _CLIENTS_CACHE.get("sessions")
            return set(cached) if cached is not None else None
    sessions = None
    try:
        r = tmux("list-clients", "-F", "#{client_session}")
        if (r is not None and isinstance(getattr(r, "stdout", None), str)
                and getattr(r, "returncode", 1) == 0):
            sessions = {line.strip() for line in r.stdout.splitlines() if line.strip()}
    except Exception:
        sessions = None
    with _CLIENTS_LOCK:
        _CLIENTS_CACHE["ts"] = now
        _CLIENTS_CACHE["sessions"] = sessions
    return set(sessions) if sessions is not None else None


def _platform_text(mac_text, linux_text):
    """按系统选用给用户看的文字；判断 Mac 统一走 hubplat.is_mac()。"""
    return mac_text if hubplat.is_mac() else linux_text


def iterm_hint_info(has_session):
    """项目页顶部提示：装了 iTerm、项目 tmux 会话在、能确定没有客户端接入时才显示；非 Mac 不显示。"""
    info = {"available": hubplat.is_mac() and iterm_installed(), "session": bool(has_session),
            "attached": None, "show": False}
    if not info["available"] or not info["session"]:
        return info
    attached = tmux_attached_sessions()
    if attached is None:
        return info
    sess = _session()
    info["attached"] = sess in attached
    info["show"] = not info["attached"]
    return info


def load(p, d):
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return d


LABEL_MAX = 20
_CTRL_CATS = ("Cc", "Cf", "Cs")


def normalize_label(raw):
    """显示名：去首尾空白、≤20 字符、不含控制字符；空串表示清除。"""
    s = ("" if raw is None else str(raw)).strip()
    if len(s) > LABEL_MAX:
        return None, _t("显示名最多 20 个字符")
    if any(unicodedata.category(ch) in _CTRL_CATS for ch in s):
        return None, _t("显示名不能包含控制字符")
    return s, ""


def set_label(name, raw):
    """写 agents.json 的 label 字段（只动这一个项目文件），返回 (HTTP code, dict)。"""
    name = "" if name is None else str(name)
    value, err = normalize_label(raw)
    if err:
        return 400, {"ok": False, "error": err}
    p = _home() / "agents.json"
    _home().mkdir(parents=True, exist_ok=True)
    with open(_home() / ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            reg = load(p, {"boss": None, "agents": {}})
            agents = reg.get("agents") or {}
            if name not in agents:
                return 404, {"ok": False, "error": _t("没有这个会话")}
            warn = ""
            if value:
                for on, oa in agents.items():
                    if on == name:
                        continue
                    olab = str((oa or {}).get("label") or "").strip()
                    if value == on or (olab and value == olab):
                        warn = _t("和 {} 重名", olab or on)
                        break
            a = agents[name]
            if value:
                a["label"] = value
            else:
                a.pop("label", None)
            tmp = p.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(reg, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
            out = {"ok": True, "name": name, "label": value}
            if warn:
                out["warn"] = warn
            return 200, out
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def windows():
    cache = getattr(_UI_TLS, "pane_pids", None)
    if cache is not None:
        if not getattr(_UI_TLS, "pane_pids_all", False):
            pane_pids()
        return set(cache.get(_session(), {}).keys())
    r = tmux("list-windows", "-t", _session(), "-F", "#{window_name}")
    return set(r.stdout.split()) if r.returncode == 0 else set()


# CLI 退出后 launch() 会 `exec ${SHELL:-/bin/sh}`：窗口还在，但里面只剩 shell。
# 不能用 `#{pane_current_command}` 判断（CLI 与 zsh -c 包装 shell 同进程组，两种状态都显示 zsh）。
# 可靠判据：包装进程 cmdline 含 -c，或它还有子进程；CLI 退出后它 exec 成交互 shell，两者皆无。


RAW_WINDOW_FMT = "#{window_name} #{window_id} #{window_width} #{pane_width} " + hubstate.RAW_WATCH_COUNT_FMT


def _window_meta_dict(wid, ww, pw, count):
    try:
        ww_i, pw_i = int(ww), int(pw)
        cnt_i = int(count) if count is not None else None
    except (TypeError, ValueError):
        return {"window_id": wid, "window_width": None, "pane_width": None,
                "count": None, "hook_ok": False}
    return {"window_id": wid, "window_width": ww_i, "pane_width": pw_i,
            "count": cnt_i, "hook_ok": cnt_i is not None}


def _parse_batch_window_line(line):
    """解析批量 list-windows 行：pid 会话:窗口 [窗口编号 宽 窗格宽 计数]；兼容旧的只有两项输出。"""
    pid, _, rest = line.strip().partition(" ")
    if not pid.isdigit() or not rest:
        return None
    tokens = rest.split()
    meta = None
    if len(tokens) >= 5:
        try:
            ww_i, pw_i, cnt_i = int(tokens[-3]), int(tokens[-2]), int(tokens[-1])
        except ValueError:
            pass
        else:
            full = " ".join(tokens[:-4])
            wid = tokens[-4]
            meta = _window_meta_dict(wid, ww_i, pw_i, cnt_i)
    elif len(tokens) >= 4 and tokens[-3].startswith("@") and tokens[-2].isdigit() and tokens[-1].isdigit():
        full = " ".join(tokens[:-3])
        meta = _window_meta_dict(tokens[-3], tokens[-2], tokens[-1], None)
    else:
        full = " ".join(tokens)
    return pid, full, meta


def _parse_single_window_lines(stdout, want=None):
    out = {}
    for line in str(stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[0]
        if want is not None and name != want:
            continue
        if len(parts) >= 5:
            meta = _window_meta_dict(parts[1], parts[2], parts[3], parts[4])
        elif len(parts) >= 4:
            meta = _window_meta_dict(parts[1], parts[2], parts[3], None)
        else:
            meta = None
        out[name] = meta
    return out


def _raw_window_meta_for(name, fresh=True):
    """读一个窗口的元数据：fresh=True 立即重读（按键前复核用），否则用本次请求的批量读取。"""
    skey = _session()
    if not fresh:
        wm = getattr(_UI_TLS, "window_meta", None)
        if wm is not None and skey in wm:
            return wm[skey].get(name)
        pane_pids()
        wm = getattr(_UI_TLS, "window_meta", None)
        if wm is not None and skey in wm:
            return wm[skey].get(name)
    r = tmux("list-windows", "-t", skey, "-F", RAW_WINDOW_FMT)
    if getattr(r, "returncode", 1) != 0:
        return None
    return _parse_single_window_lines(getattr(r, "stdout", ""), name).get(name)


def pane_pids():
    cache = getattr(_UI_TLS, "pane_pids", None)
    skey = _session()
    if cache is not None:
        if getattr(_UI_TLS, "pane_pids_all", False):
            return dict(cache.get(skey, {}))
        r = tmux("list-windows", "-a", "-F",
                 "#{pane_pid} #{session_name}:#{window_name} #{window_id} #{window_width} #{pane_width} " + hubstate.RAW_WATCH_COUNT_FMT)
        if r.returncode == 0:
            wm = getattr(_UI_TLS, "window_meta", None)
            for line in r.stdout.splitlines():
                # 不用制表符：非 UTF-8 环境下 tmux 会把它换成下划线；会话名里不会有冒号
                parsed = _parse_batch_window_line(line)
                if not parsed:
                    continue
                pid, full, meta = parsed
                sess, colon, win = full.partition(":")
                if colon:
                    cache.setdefault(sess, {})[win] = int(pid)
                    if wm is not None:
                        wm.setdefault(sess, {})[win] = meta
            _UI_TLS.pane_pids_all = True
            return dict(cache.get(skey, {}))
    r = tmux("list-windows", "-t", skey, "-F",
             "#{window_name} #{pane_pid} #{window_id} #{window_width} #{pane_width} " + hubstate.RAW_WATCH_COUNT_FMT)
    out = {}
    meta_map = {}
    if r.returncode == 0:
        for line in r.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                out[parts[0]] = int(parts[1])
                if len(parts) >= 6:
                    meta_map[parts[0]] = _window_meta_dict(parts[2], parts[3], parts[4], parts[5])
                elif len(parts) >= 5:
                    meta_map[parts[0]] = _window_meta_dict(parts[2], parts[3], parts[4], None)
    if cache is not None:
        cache[skey] = dict(out)
        wm = getattr(_UI_TLS, "window_meta", None)
        if wm is not None:
            wm[skey] = meta_map
    else:
        # 没有请求缓存（例如脚本里直接调用）时，把刚读到的元数据留在当前线程供同一次调用查
        wm = getattr(_UI_TLS, "window_meta", None)
        if wm is not None:
            wm[skey] = meta_map
    return out


def _pane_cmdline_raw(pid):
    try:
        return subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                              capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def _batch_pane_cmdlines(pids):
    """同一请求内一次 ps 列出进程再挑出需要的 pid；失败回退逐个查。
    注意 macOS 的 ps 用逗号传多个 -p 会明显变慢，所以用 -axo 全表过滤。"""
    cache = getattr(_UI_TLS, "ps_cmds", None)
    if cache is None:
        return
    need = sorted({int(v) for v in (pids or {}).values()
                   if isinstance(v, int) and v not in cache})
    if not need:
        return
    r = None
    try:
        r = subprocess.run(["ps", "-ww", "-A", "-o", "pid=,command="], capture_output=True, text=True)
    except OSError:
        pass
    if r is not None and r.returncode == 0:
        want = set(need)
        found = {}
        for line in r.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) in want:
                found[int(parts[0])] = parts[1].strip()
        for pid in need:
            cache[pid] = found.get(pid, "")
    else:
        for pid in need:
            cache[pid] = _pane_cmdline_raw(pid)


def _pane_cmdline(pid):
    cache = getattr(_UI_TLS, "ps_cmds", None)
    if cache is not None and pid in cache:
        return cache[pid]
    cmd = _pane_cmdline_raw(pid)
    if cache is not None:
        cache[pid] = cmd
    return cmd


CLI_MARKERS = ("claude", "agy", "codex")


def _has_cli_child(pid):
    try:
        r = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    except OSError:
        return False
    if r.returncode != 0:
        return False
    for c in r.stdout.split():
        cmd = _pane_cmdline(int(c)).lower()
        toks = [os.path.basename(t) for t in cmd.split()]
        if any(any(m in t for m in CLI_MARKERS) for t in toks):
            return True
    return False


def cli_running(name, pids=None):
    pids = pane_pids() if pids is None else pids
    pid = pids.get(name)
    if pid is None:
        return False
    _batch_pane_cmdlines(pids)
    return " -c " in f" {_pane_cmdline(pid)} " or _has_cli_child(pid)


def agent_exited(name):
    """窗口没了或只剩 shell（命令行工具已退出）。没法判断进程时返回 False。"""
    try:
        pids = pane_pids()
        if name not in pids:
            return True
        return not cli_running(name, pids)
    except Exception:
        return False


_JSONL_CACHE = {}
_JSONL_CACHE_LOCK = threading.Lock()
_JSONL_CACHE_MAX = 128


def _copy_json_rows(rows):
    """每行复制一份：顶层 dict 必复制，嵌套可变值再深拷，顶层标量直接复用。"""
    return [{k: (v if isinstance(v, (str, int, float, bool, type(None))) else copy.deepcopy(v))
             for k, v in e.items()} for e in rows]


def _jsonl_file_cached(path):
    """按文件（路径 + inode + mtime_ns + 大小）缓存 JSONL 解析结果。

    返回 (dict 列表副本, 是否有坏 JSON 行, 读取错误文本)；返回副本，外部改动不会污染缓存。
    没变就不重读；文件被替换/改时间/改大小会自动重新解析。"""
    p = Path(path)
    key = str(p)
    try:
        st = p.stat()
    except OSError as e:
        with _JSONL_CACHE_LOCK:
            _JSONL_CACHE.pop(key, None)
        return [], False, str(e)
    mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))
    sig = (st.st_ino, mtime_ns, st.st_size)
    with _JSONL_CACHE_LOCK:
        ent = _JSONL_CACHE.get(key)
        if ent is not None and ent[0] == sig:
            rows, bad, err = ent[1], ent[2], ent[3]
            return _copy_json_rows(rows), bad, err
    rows, bad, err = [], False, ""
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    bad = True
                    continue
                if isinstance(e, dict):
                    rows.append(e)
    except (OSError, UnicodeDecodeError) as e:
        rows, bad, err = [], False, str(e)
    if err:
        with _JSONL_CACHE_LOCK:
            _JSONL_CACHE.pop(key, None)
        return [], False, err
    with _JSONL_CACHE_LOCK:
        if len(_JSONL_CACHE) >= _JSONL_CACHE_MAX and key not in _JSONL_CACHE:
            try:
                _JSONL_CACHE.pop(next(iter(_JSONL_CACHE)))
            except StopIteration:
                pass
        _JSONL_CACHE[key] = (sig, rows, bad, err)
    return _copy_json_rows(rows), bad, err


def queued_count(name):
    p = _home() / "inbox" / f"{name}.jsonl"
    if not p.exists():
        return 0
    rows, _bad, err = _jsonl_file_cached(p)
    if err:
        return 0
    return sum(1 for e in rows if e.get("status") in ("queued", "sending"))


# ---------- 排队消息只读/取消接口（给面板用；只读文件，不做抓屏/启动进程） ----------
def _inbox_read_ui(name):
    p = _home() / "inbox" / f"{name}.jsonl"
    if not p.exists():
        return []
    rows, _bad, err = _jsonl_file_cached(p)
    if err:
        return []
    return [hubstate.in_box(e, name) for e in rows]


def _inbox_write_ui(name, entries):
    p = _home() / "inbox" / f"{name}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w") as out:
        for e in entries:
            out.write(json.dumps(e, ensure_ascii=False) + "\n")
        out.flush(); os.fsync(out.fileno())
    os.replace(tmp, p)


def _inbox_lock_ui():
    d = _home() / "inbox"
    d.mkdir(parents=True, exist_ok=True)
    f = open(d / ".lock", "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def _plain_queue_reason(e):
    raw = str(e.get("last_error") or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if "翻看历史" in raw:
        return _t("会话正在翻看历史，回到底部后自动发出")
    if "留在输入框" in raw:
        return _t("有一条消息留在输入框里没发出，请看一下是发送还是删掉")
    if "已粘贴、等回车" in raw:
        return _t("已粘贴、等回车")
    if "输入框里有别的内容" in raw:
        return _t("输入框里有别的内容")
    if "菜单" in raw:
        return _t("会话停在菜单上，消息排着")
    if "占位符" in raw:
        return _t("输入框里有一条粘贴了但没发出的内容，暂时没有重发")
    if "确认框" in raw:
        return _t("屏幕上有一个确认框，暂时没有自动发送")
    if "首次使用设置" in raw:
        return _t("会话正在首次使用设置，暂不投递")
    if "需要登录" in raw:
        return _t("会话需要登录，暂不投递")
    if "用户的字" in raw or "输入框里有" in raw:
        return _t("输入框里有你没发完的字，暂时没有自动发送")
    if "不只有本条消息" in raw:
        return _t("输入框里还有别的内容，没敢自动发送")
    if "不是本条消息" in raw:
        return _t("输入框里的内容对不上，没敢自动发送")
    if "补按回车" in raw or "send-keys" in low:
        return _t("自动按回车没成功，稍后会自动再试")
    if "load-buffer" in low or "paste-buffer" in low or "粘贴失败" in raw:
        return _t("自动粘贴没成功，稍后会自动再试")
    s = re.sub(r"hubmsg-[A-Za-z0-9_-]+", "", raw)
    if e.get("id"):
        s = s.replace(str(e.get("id")), "")
    s = re.sub(r"#[0-9a-fA-F]{6,}", "", s)
    s = re.sub(r"(?i)\b(?:load-buffer|paste-buffer|send-keys|tmux|hub)\b", "", s)
    s = re.sub(r"\s+", " ", s).strip(" :：,，;；")
    if not s or re.search(r"(?i)load-buffer|paste-buffer|send-keys|tmux|hubmsg-", s):
        return _t("暂时没发出去，稍后会自动再试")
    return s


def _queue_status(e):
    st = str(e.get("status") or "")
    if st == "sending":
        return "sending", _t("正在发送")
    if st == "queued":
        if e.get("sent_ts"):
            if e.get("pasted_wait_enter"):
                return "sent_pending", _t("已粘贴、等回车")
            return "sent_pending", _t("已发出，等待送达")
        if e.get("pasted_wait_enter"):
            return "queued", _t("已粘贴、等回车")
        return "queued", _t("排队中")
    return "", ""


def _queue_block(e):
    """挡住投递的是什么：copy / leftover / menu / dialog / input / ""。"""
    raw = str(e.get("last_error") or "")
    if "翻看历史" in raw or e.get("copy_mode"):
        return "copy"
    if "留在输入框" in raw or e.get("input_left"):
        return "leftover"
    if "菜单" in raw:
        return "menu"
    if "确认框" in raw:
        return "dialog"
    if "首次使用设置" in raw or "需要登录" in raw:
        return "dialog"
    if any(k in raw for k in ("占位符", "用户的字", "输入框里有", "不只有本条消息", "不是本条消息", "仍在输入框")):
        return "input"
    if "补按回车" in raw:
        return "input"
    return ""


def undelivered(name, st):
    """排着送不出去、要人动手才解得开的消息：{"count", "why"}；没有返回 None。原因以会话当前状态为准，旧记录不算。"""
    entries = _inbox_read_ui(name)
    left_failed = [e for e in entries if e.get("status") == "failed" and e.get("input_left")]
    held = [e for e in entries if e.get("status") == "queued"
            and (not e.get("sent_ts") or e.get("input_pending") or e.get("enter_stuck") or e.get("pasted_wait_enter"))]
    if left_failed or any(_queue_block(e) == "leftover" for e in held):
        return {"count": len(held) or len(left_failed) or 1, "why": "leftover"}
    if any(_queue_block(e) == "copy" for e in held):
        return {"count": len(held), "why": "copy"}
    why = {"menu": "menu", "ask": "dialog"}.get(st, "")
    if st == "idle" and any(_queue_block(e) == "input" for e in held):
        why = "input"
    return {"count": len(held), "why": why} if held and why else None


def queued_payload(name):
    items = []
    no = 0
    for e in _inbox_read_ui(name):
        code, label = _queue_status(e)
        if not code:
            continue
        no += 1
        # 已粘贴但回车没按成（确认框等）也要说明原因；正常等确认的不带旧原因
        stuck = code == "sent_pending" and (e.get("input_pending") or e.get("enter_stuck"))
        if stuck:
            label = _t("已放进输入框，还没发出")
        reason = _plain_queue_reason(e) if (code == "queued" or stuck) else ""
        items.append({
            "id": str(e.get("id") or ""),
            "no": no,
            "from": _shown_from(e),
            "ts": str(e.get("ts") or ""),
            "text": str(e.get("text") or ""),
            "status": code,
            "status_label": label,
            "reason": reason,
        })
    return {"project": _project() or "", "name": name, "count": len(items), "items": items}


def inbox_cancel(name, mid):
    """取消一条还在排队的消息；复用 hub inbox 的同一把锁和原子写。"""
    mid = str(mid or "").strip()
    if not valid_name(name) or not known_agent(name):
        return False, _t("没有这个会话")
    if not mid:
        return False, _t("缺少消息编号")
    f = _inbox_lock_ui()
    try:
        es = _inbox_read_ui(name)
        targets = [e for e in es if str(e.get("id") or "") == mid]
        if not targets:
            pref = [e for e in es if str(e.get("id") or "").startswith(mid)]
            if len(pref) == 1:
                targets = pref
            elif len(pref) > 1:
                return False, _t("消息编号不唯一，请用完整编号")
        if not targets:
            return False, _t("没有这条排队消息")
        e = targets[0]
        st = str(e.get("status") or "")
        if st == "sending":
            return False, _t("消息正在发送，取消不了")
        if st == "delivered":
            return False, _t("消息已经送达，取消不了")
        if st == "cancelled":
            return False, _t("这条消息已经取消过了")
        if st == "failed":
            return False, _t("这条消息已经投递失败、不在排队里，取消不了")
        if st != "queued":
            return False, _t("这条消息不在排队里，取消不了")
        if e.get("sent_ts"):
            return False, _t("消息已经发出、正在等对方确认，取消不了")
        e["status"] = "cancelled"
        e["cancelled_ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _inbox_write_ui(name, es)
        return True, _t("已取消这条排队消息")
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0); return True
    except (OSError, ValueError):
        return False


def _pid_is_deliverd(pid):
    cmd = _pane_cmdline(pid)
    return bool(cmd) and "deliverd" in cmd and HUB in cmd


def deliverd_running():
    if "_deliverd" in windows() and cli_running("_deliverd"):
        return True
    try:
        pid = int((_home() / "state" / "deliverd.pid").read_text().strip())
        if _pid_alive(pid) and _pid_is_deliverd(pid):
            return True
    except (OSError, ValueError):
        pass
    if MULTI:
        try:
            d = json.loads((projects.ROOT / ".deliverd.pid").read_text())
            if (_pid_alive(d.get("pid", 0)) and _pid_is_deliverd(d.get("pid", 0))
                    and d.get("socket", "") == os.environ.get("HUB_TMUX_SOCKET", "")):
                return True
        except (OSError, ValueError):
            pass
    return False


DIM = re.compile(r"\x1b\[(?:2|90|38;5;(?:8|24[0-9]|25[0-3]))m")


def suggestion(name):
    """Claude Code 输入框里灰色显示的“建议回复”。只有当 ❯ 后面全是灰/暗色文字时才算（用户自己敲的字是正常颜色）。"""
    r = tmux("capture-pane", "-p", "-e", "-t", f"{_session()}:{name}")
    lines = r.stdout.splitlines() if r.returncode == 0 else []
    rule = max((i for i, l in enumerate(lines) if "────" in l), default=-1)
    at = max((i for i, l in enumerate(lines[:max(rule, 0)]) if "❯" in l), default=-1)  # 输入框在最后一条横线上方
    if at < 0:
        return ""
    after = lines[at].split("❯", 1)[1]
    m = re.match(r"\s*((?:\x1b\[[0-9;]*m)*)(.*)", after)
    lead, body = m.group(1), m.group(2)
    text = re.sub(r"\x1b\[[0-9;]*m", "", body).strip()
    if not text or not DIM.search(lead + body[:12]):
        return ""
    # 确认框里的“❯ 1. Yes”序号也是灰色的，不是建议回复；填进输入框会让用户的回车变成发消息
    if re.match(r"\d+\.\s", text) or any(re.search(r"esc to cancel", l, re.I) for l in lines[-8:]):
        return ""
    return _join_wrapped(text, lead + body, lines[at + 1:rule], lines[rule].count("─"))


def _join_wrapped(text, first, rest, width):
    """窗口窄时灰字会折行，要接成整句：只取第一行的话，用户点头的就是半句。后面有不是灰的字就整条不要。
    tmux 一行没占满时每行重写颜色，占满时颜色延续到下一行，变回普通字一定带重置码，所以 dim 要跨行记着。"""
    dim, last = True, text
    for n, line in enumerate([first, *rest]):
        got = ""
        for part in re.split(r"(\x1b\[[0-9;]*m)", line):
            if part.startswith("\x1b"):
                dim = bool(DIM.fullmatch(part))
            elif n and part.strip():
                if not dim:
                    return ""
                got += part
        got = got.strip()
        if got:  # 英文在空格处折行，补回空格；中文直接接上
            # 一行放不下的长路径是硬断开的，不补：交界处连着的英文段比一行长，而且上一行是满的。拿不准就补，
            # 多个空格比把两个词粘成一个好
            word = re.search(r"[!-~]*$", text).group() + re.match(r"[!-~]*", got).group()
            used = 2 + sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in last)
            hard = len(word) > width - 4 and used >= width - 4
            text += (" " if text[-1] < "\u2e80" and got[0] < "\u2e80" and not hard else "") + got
            last = got
    return text


def screen(name, history=3000, fresh=False):
    cache = getattr(_UI_TLS, "screens", None)
    key = (_project(), name, history)
    if not fresh and cache is not None and key in cache:
        return cache[key]
    r = tmux("capture-pane", "-p", "-J", "-t", f"{_session()}:{name}", "-S", f"-{history}")
    text = hubstate.flat_breaks(r.stdout).rstrip() if r.returncode == 0 else ""
    if cache is not None:
        cache[key] = text
    return text


# ---------- 状态识别（看屏幕最后几行） ----------
OPT, options = hubstate.OPT, hubstate.options


def _screen_tail(text, lines=40):
    """从一次抓到的历史屏幕里取可见尾部（状态/登录/确认框最多看末尾 40 行）。"""
    return "\n".join((text or "").splitlines()[-lines:])


def status(name, alive, running=True, kind=None, family=None, context=None, usage=None, capture=None):
    # 优先 hooks 写的 state 文件，过期/非 Claude 会话回退屏幕正则（与 hub 共用 hubstate）
    st, label, source = hubstate.detect(name, kind, alive, running,
                                   capture or (lambda h: screen(name, h)),
                                   lambda k, text: hubquota.quota_status(k, text, _home() / "state", name,
                                                                        family=family, context=context,
                                                                        usage=usage)["quota"],
                                   _home() / "state")
    if source == "hook" and st in ("idle", "busy"):
        # state 已持有可见屏。侧栏复用本次扫描或跨请求的待确认菜单缓存。
        visible = capture(0) if capture else (getattr(_UI_TLS, "screens", None) or {}).get((_project(), name, 0))
        if visible is None:
            with _PENDING_LOCK:
                menu = time.time() - _PENDING_CACHE["ts"] < 3 and any(
                    m["project"] == (_project() if MULTI else "") and m["name"] == name
                    for m in _PENDING_CACHE.get("menus", []))
        else:
            menu = hubstate.key_menu(visible)
        if menu:
            return "menu", hubstate.LABELS["menu"]
    return st, label


def quota_context_for_agent(a, prov, prov_id):
    pid = prov.get("id") or prov_id or a.get("provider") or a.get("kind") or ""
    return f"{pid}:{a.get('model') or ''}" if prov.get("quota_by_model") else str(pid)


# ---------- 模型列表（缓存 10 分钟） ----------
_models = {"t": 0, "v": {}}


def ollama_base():
    """ollama 地址以 providers.json 的 base_url 为准（默认 localhost:11434）。"""
    try:
        provs = json.loads((CODEDIR / "providers.json").read_text())
        b = (provs.get("ollama") or {}).get("base_url")
        if b:
            return b.rstrip("/")
    except (OSError, ValueError):
        pass
    return "http://localhost:11434"


def ollama_models():
    """只读 Ollama 本地/云端模型清单，供新建 Ollama 会话动态填充模型下拉。"""
    out = []
    try:
        with urllib.request.urlopen(ollama_base() + "/api/tags", timeout=3) as r:
            out += [m["name"] for m in json.load(r)["models"]]
    except Exception:
        pass
    try:
        with urllib.request.urlopen("https://ollama.com/api/tags", timeout=8) as r:
            for m in json.load(r)["models"]:
                n = m["name"]
                out.append(n + "-cloud" if ":" in n else n + ":cloud")
    except Exception:
        pass
    return out


def models():
    with _MODELS_LOCK:
        if time.time() - _models["t"] < 600 and _models["v"]:
            return _models["v"]
        try:
            claude_raw = (json.loads((CODEDIR / "providers.json").read_text()).get("claude") or {}).get("models") or []
        except Exception:
            claude_raw = []
        claude_ids = [(m.get("id") if isinstance(m, dict) else m) for m in claude_raw]
        v = {"claude": [x for x in claude_ids if x] or ["opus", "sonnet", "haiku"], "codex": [], "agy": [], "ollama": []}
        try:
            preset = list((json.loads((CODEDIR / "providers.json").read_text()).get("codex") or {}).get("models") or [])
        except Exception:
            preset = []
        v["codex"] = hubmodel.codex_models_cache() or preset
        try:
            out = sh("agy", "models", timeout=20)
            v["agy"] = [l.split("\t")[0] for l in out.splitlines() if "\t" in l]
        except Exception:
            pass
        try:
            with urllib.request.urlopen(ollama_base() + "/api/tags", timeout=3) as r:
                v["ollama"] += [m["name"] for m in json.load(r)["models"]]
        except Exception:
            pass
        try:
            with urllib.request.urlopen("https://ollama.com/api/tags", timeout=8) as r:
                for m in json.load(r)["models"]:
                    n = m["name"]
                    v["ollama"].append(n + "-cloud" if ":" in n else n + ":cloud")
        except Exception:
            pass
        _models.update(t=time.time(), v=v)
        return v


AGY_MODELS_TTL = 24 * 60 * 60


def parse_agy_models(output):
    """agy prints model id and display name separated by a tab; ignore progress lines."""
    rows, seen = [], set()
    for line in (output or "").splitlines():
        cols = line.strip().split("\t", 1)
        if len(cols) != 2:
            continue
        model_id, label = (x.strip() for x in cols)
        if not model_id or not label or model_id.casefold() in ("fetching", "loading"):
            continue
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,64}", model_id) or model_id in seen:
            continue
        seen.add(model_id)
        rows.append({"id": model_id, "name": label})
    return rows


def _agy_models_output():
    r = subprocess.run(["agy", "models"], capture_output=True, text=True, timeout=20, env=hub_env())
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout or f"agy models exited {r.returncode}").strip()[:200])
    return r.stdout


def agy_models(force=False, now=None):
    """Load agy choices only on demand and retain the last successful list for 24h."""
    now = time.time() if now is None else now
    path = _home() / "state" / "agy-models.json"
    try:
        cached = json.loads(path.read_text())
        if (not force and isinstance(cached, dict) and isinstance(cached.get("models"), list)
                and now - float(cached.get("updated_ts") or 0) < AGY_MODELS_TTL):
            return {"ok": True, "models": cached["models"], "updated_ts": cached["updated_ts"], "cached": True}
    except (OSError, ValueError, TypeError):
        cached = {}
    try:
        rows = parse_agy_models(_agy_models_output())
    except Exception as e:
        rows = []
        error = str(e)[:200]
    else:
        error = ""
    if rows:
        data = {"models": rows, "updated_ts": now}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=".agy-models-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False))
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, path)
        finally:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass
        return {"ok": True, **data, "cached": False}
    if isinstance(cached, dict) and cached.get("models"):
        return {"ok": False, "models": cached["models"], "updated_ts": cached.get("updated_ts"),
                "cached": True, "stale": True, "error": error or _t("agy 没有返回模型")}
    return {"ok": False, "models": [], "updated_ts": None, "cached": False,
            "error": error or _t("agy 没有返回模型，可手动输入模型名")}


# ---------- 新手向导辅助 ----------
def _bundled_python():
    for cand in (CODEDIR / "python" / "bin" / "python3", CODEDIR.parent / "python" / "bin" / "python3"):
        try:
            if cand.is_file() and os.access(str(cand), os.X_OK):
                return str(cand)
        except OSError:
            pass
    return None


def _mac_clt_ready():
    if not hubplat.is_mac():
        return True
    try:
        r = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def _safe_mac_git(path):
    """macOS 没装命令行工具时 /usr/bin/git 是占位程序；不执行它，直接当作没有 git。"""
    if not path:
        return False
    try:
        if not os.path.isfile(path) or not os.access(path, os.X_OK):
            return False
        if os.path.realpath(path) == "/usr/bin/git":
            return _mac_clt_ready()
    except OSError:
        return False
    return True


def _git_cli_available():
    """没有 git（含 macOS /usr/bin/git 占位）时备份视为未开启，设置页只需说明原因。"""
    try:
        path = shutil.which("git")
    except OSError:
        path = None
    if not path:
        return False
    if hubplat.is_mac():
        return _safe_mac_git(path)
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _version(cmd):
    path = _bundled_python() if cmd == "python3" else None
    if not path:
        path = shutil.which(cmd)
    if not path and cmd == "tmux":
        bundled = CODEDIR / "bin" / "tmux"
        if bundled.is_file() and os.access(str(bundled), os.X_OK):
            path = str(bundled)
    if not path:
        return {"found": False, "path": None, "version": ""}
    if cmd == "git" and hubplat.is_mac():
        ok = _safe_mac_git(path)
        return {"found": ok, "path": path, "version": ""}
    if cmd == "python3" and hubplat.is_mac():
        try:
            if os.path.realpath(path) == "/usr/bin/python3" and not _mac_clt_ready():
                return {"found": False, "path": path, "version": ""}
        except OSError:
            return {"found": False, "path": path, "version": ""}
    attempts = [[path, "-V"], [path, "--version"]] if (cmd == "tmux" and not hubplat.is_mac()) else [[path, "--version"]]
    ver = ""
    for args in attempts:
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=5)
        except Exception:
            continue
        out = str(getattr(p, "stdout", "") or "").strip()
        if not out:
            continue
        line = out.splitlines()[0]
        if cmd == "tmux" and not re.search(r"\d+\.\d+", line):
            continue
        ver = line
        break
    return {"found": True, "path": path, "version": ver[:80]}


def _parse_version(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return None
    return tuple(int(x or 0) for x in m.groups())


def _linux_pkg_install(pkg):
    if shutil.which("dnf") and not shutil.which("apt-get") and not shutil.which("apt"):
        return f"sudo dnf install -y {pkg}"
    return f"sudo apt-get install -y {pkg}"


def check_env():
    mac = hubplat.is_mac()
    if mac:
        # Mac 保持原样：不判版本、不增加字段
        items = []
        for cid, name, cmd, install in [
            ("tmux", "tmux", "tmux", "brew install tmux"),
            ("claude", "Claude Code", "claude", "curl -fsSL https://claude.ai/install.sh | bash"),
            ("python3", "Python 3", "python3", "brew install python3"),
            ("git", "git", "git", "xcode-select --install"),
        ]:
            info = _version(cmd)
            info.update(id=cid, name=name, install=install, optional=(cid == "git"))
            items.append(info)
        iterm = os.path.exists("/Applications/iTerm.app")
        items.append({"id": "iterm", "name": _t("iTerm2（可选）"), "found": iterm,
                      "path": "/Applications/iTerm.app" if iterm else None, "version": "",
                      "install": "brew install --cask iterm2", "optional": True})
        return {"ok": all(i["found"] for i in items if not i["optional"]), "items": items}
    installs = {
        "tmux": _linux_pkg_install("tmux"),
        "claude": "curl -fsSL https://claude.ai/install.sh | bash",
        "python3": _linux_pkg_install("python3"),
        "git": _linux_pkg_install("git"),
    }
    mins = {"python3": ((3, 10), "3.10"), "tmux": ((3, 0), "3.0")}
    items = []
    for cid, name, cmd in [
        ("tmux", "tmux", "tmux"),
        ("claude", "Claude Code", "claude"),
        ("python3", "Python 3", "python3"),
        ("git", "git", "git"),
    ]:
        info = _version(cmd)
        info.update(id=cid, name=name, install=installs[cid], optional=(cid == "git"))
        if cid in mins:
            minimum, minimum_text = mins[cid]
            parsed = _parse_version(info.get("version", ""))
            info["min_version"] = minimum_text
            info["version_ok"] = parsed is None or parsed >= minimum
            info["too_old"] = parsed is not None and parsed < minimum
        else:
            info["version_ok"] = True
            info["too_old"] = False
        items.append(info)
    items.append({"id": "iterm", "name": _t("iTerm2（可选）"), "found": False,
                  "path": None, "version": "",
                  "install": _t("Linux 不支持 iTerm2，可直接用 tmux attach"), "optional": True,
                  "version_ok": True, "too_old": False})
    ok = all(i["found"] and i.get("version_ok", True)
             for i in items if not i["optional"])
    return {"ok": ok, "items": items}


def load_teams():
    try:
        return json.loads((CODEDIR / "templates" / "teams.json").read_text())
    except (OSError, ValueError):
        return []


def _agent_cwd(name):
    reg = load(_home() / "agents.json", {"agents": {}})
    a = reg["agents"].get(name) if name else None
    return Path(os.path.expanduser((a or {}).get("cwd") or "~")).resolve()


SYSTEM_DIRS = hubplat.system_dirs()
SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".kube"}
SENSITIVE_NAMES = {"credentials", "credentials.json", ".credentials.json", ".env", ".ui_token",
                   "id_rsa", "id_ed25519", "id_dsa", "token", "tokens", "key_request.json", "key_result.json"}


def _ci_path(p):
    return hubplat.ci_path(p)


def _same_ci(a, b):
    return hubplat.same_ci(a, b)


def _under_ci(p, base):
    return hubplat.under_ci(p, base)


def _in_system_dirs(p):
    return hubplat.in_system_dirs(p)


def _safe_cwd(p):
    try:
        p = Path(p).resolve()
    except OSError:
        return None
    if not p.is_dir() or _in_system_dirs(p):
        return None
    return p


def _resolve_link(path, name):
    """会话里点到的路径 → (绝对路径, 解析软链后的真实路径, 出错文字)。"""
    if not isinstance(path, str) or not path.strip():
        return None, None, _t("缺少路径")
    if "\0" in path or len(path) > 4096:
        return None, None, _t("路径无效")
    reg = load(_home() / "agents.json", {"agents": {}})
    a = reg["agents"].get(name or "")
    if not a:
        return None, None, _t("没有会话 {}", name)
    cwd = str(a.get("cwd") or "")
    if not cwd:
        return None, None, _t("这个会话没有登记工作目录，无法解析相对路径")
    p = Path(os.path.expanduser(path))
    if not p.is_absolute():
        p = Path(os.path.expanduser(cwd)) / p
    try:
        rp = p.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return p, None, _t("文件不存在或已移动")
    return p, rp, ""


def _path_allowed(rp):
    """显示和打开共用：只允许家目录/Volumes 下非敏感位置。"""
    check = rp if rp.is_dir() else rp.parent
    return not (_sensitive(rp) or _safe_cwd(check) is None
                or not (_under_ci(check, Path.home()) or _under_ci(check, Path("/Volumes")))
                or _under_ci(rp, _home() / "state")
                or (MULTI and _under_ci(rp, projects.ROOT / "state")))


def reveal_path(path, name):
    """在访达中显示一个已存在路径；只允许家目录/Volumes 下非敏感位置。"""
    _, rp, err = _resolve_link(path, name)
    if err:
        return err
    if not _path_allowed(rp):
        return _platform_text(_t("这个路径不允许在访达中显示"), _t("这个路径不允许在文件管理器中显示"))
    if not hubplat.reveal_path(rp):
        return _platform_text(_t("打开访达失败"), _t("打开文件管理器失败"))
    return _platform_text(_t("已在访达显示"), _t("已在文件管理器显示"))


# 能从面板“打开”的只有这些扩展名（名单之外一律不行）。不放：svg 和网页（能带脚本）、旧版和带宏的 Office、代码。
OPEN_EXTS = frozenset("""
pdf png jpg jpeg gif webp bmp tif tiff heic heif
mp3 m4a wav aac flac aif aiff ogg opus mp4 m4v mov avi mkv webm
txt md markdown csv tsv json log
docx xlsx pptx pages numbers
""".split())
_IWORK_EXTS = (".pages", ".numbers")  # Mac 上可能是一个文件夹（.key 显示的规则就不许，这里也不列）


def _other_project_state(rp):
    """任何项目的 state 目录都不打开（显示的规则只管当前项目的，不改它）。"""
    if not MULTI:
        return False
    base = projects.ROOT / "projects"
    if not _under_ci(rp, base):
        return False
    return "state" in [x.casefold() for x in rp.parts[len(base.resolve().parts):]]


def _openable(rp):
    """rp 是解析过软链的真实路径。能打开返回它此刻的特征（用来发现被换掉），否则返回 None。"""
    try:
        st = os.lstat(rp)
        ext = rp.suffix.lower()
        if ext[1:] not in OPEN_EXTS or not _path_allowed(rp) or _other_project_state(rp):
            return None
        if stat.S_ISDIR(st.st_mode):
            # 只认 iWork 的文件夹形式；带 Contents 的是程序包
            if not (hubplat.is_mac() and ext in _IWORK_EXTS and not (rp / "Contents").exists()
                    and not (rp / "Index.zip").is_symlink() and not (rp / "Index").is_symlink()
                    and ((rp / "Index.zip").is_file() or (rp / "Index").is_dir())):
                return None
        elif not stat.S_ISREG(st.st_mode) or st.st_mode & 0o111:
            return None
        if hubplat.redirects_open(rp):
            return None
        if any(ord(c) < 32 or ord(c) == 127 for c in str(rp)):  # 换行这类控制字符：各系统的打开程序处理不一
            return None
        if hubplat.is_wsl() and "," in str(rp):  # explorer.exe 把逗号当参数分隔
            return None
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns)


def judge_path(path, name):
    """查询和打开共用的唯一判断。"""
    p, rp, err = _resolve_link(path, name)
    out = {"error": err, "exists": rp is not None, "path": "", "real": rp, "reveal": False, "sig": None}
    if rp is None:
        if p is not None:  # 文件不在了：还能拷贝路径
            out["path"] = os.path.abspath(str(p))
        return out
    out["reveal"] = _path_allowed(rp)
    out["path"] = str(rp) if out["reveal"] else os.path.abspath(str(p))  # 不许显示的，不说软链指到哪
    out["sig"] = _openable(rp)
    return out


def path_info(path, name):
    """面板弹菜单前问：这个路径能显示哪几项。"""
    j = judge_path(path, name)
    return {"ok": not j["error"], "error": j["error"], "exists": j["exists"], "path": j["path"],
            "can_reveal": j["reveal"], "can_open": j["sig"] is not None}


def open_file(path, name):
    """用系统默认应用打开。不信面板的结论，这里重新判断；交给系统之前再判断一次，变了就不开。"""
    j = judge_path(path, name)
    if j["error"]:
        return j["error"]
    refused = _platform_text(_t("这个文件不能从面板打开，可以在访达中显示"), _t("这个文件不能从面板打开，可以在文件管理器中显示"))
    if j["sig"] is None:
        return refused
    again = judge_path(path, name)
    if again["sig"] != j["sig"] or again["real"] != j["real"]:
        return _t("文件刚刚变了，没有打开")
    if not hubplat.open_path(again["real"]):
        return _t("打开文件失败")
    return _t("已打开文件")


# ---------- 拖进来的文件找回真实路径（1.4.2） ----------
FIND_TIMEOUT = 2.0       # mdfind 和核对结果一共最多这么久
FIND_COOLDOWN = 600      # mdfind 超时一次，这么久内不再查
_FIND_LOCK = threading.Lock()  # 同一时间最多一个 mdfind
_FIND_PAUSE = {"until": 0.0}
FIND_MAX_TERM = 32       # 查询词最长这么多字
FIND_MAX_WIDE = 12       # 其中汉字这类非 ASCII 的最多这么多：多了 Spotlight 明显变慢
FIND_MAX_REPEAT = 3      # 同一个字最多连着交这么多个：一长串重复的字会把 Spotlight 卡住一阵
FIND_MIN_SCORE = 3       # 查询词至少这么多分（见 _search_term）
FIND_MAX_NAMED = 2000    # 同名的超过这个数就不核对了：核对不完，说不出“只有一个”
_DATA_VOLUME = "/System/Volumes/Data"  # 同一个文件在系统卷上的另一种写法


def _nfc(s):
    return unicodedata.normalize("NFC", s)


def _has_control(s):
    return any(unicodedata.category(c) == "Cc" for c in s)


def _term_score(chars):
    """这些字能把文件认出来几分：汉字 2，别的字母和数字 1，空格和符号不算。"""
    return sum(2 if unicodedata.name(c, "").startswith("CJK ") else 1
               for c in chars if unicodedata.category(c)[0] in "LN")


def _clip_term(run):
    """截到长度上限：总长和非 ASCII 的个数，先到哪个就在哪里断。"""
    wide = 0
    for n, c in enumerate(run[:FIND_MAX_TERM]):
        wide += c > "\x7f"
        if wide > FIND_MAX_WIDE:
            return run[:n]
    return run[:FIND_MAX_TERM]


def _search_term(name, is_dir=False):
    """文件名里交给 mdfind 的那一段；没有够用的就返回空串（不查）。只留字母、数字、空格和 _ - .：
    引号、星号、反斜杠、括号、等号、换行一个也不带过去。带声调、浊点这类能拆开写的字也不带（实测整个
    查过去两种写法都是 0 条），所以剩下的这段在 NFC、NFD 两种文件名里一模一样。“空格减号”处断开（怕被
    当成排除语法）。同一个字连着第 4 个起断开。
    限长（见 _clip_term）。完整文件名只在找回结果后逐字核对。

    哪一段：只给主文件名里的字打分（扩展名不算，只有扩展名的段是 0 分），取分最高的。不到 FIND_MIN_SCORE
    分的太泛，mdfind 会返回一大堆然后超时；但一段连着扩展名到末尾（1.txt）的，有 1 分就查。
    文件夹没有扩展名，整个名字都算主名。"""
    s = unicodedata.normalize("NFD", name)
    ext = None if is_dir else re.search(r"(?<=.)\.[A-Za-z0-9]{1,10}$", s, re.S)
    stem_end = ext.start() if ext else len(s)
    best, best_key, run = "", (), ""
    for i, c in enumerate(s):
        plain = ((c in " _-." or unicodedata.category(c)[0] in "LN")
                 and not "\u1100" <= c <= "\u11ff"  # 拆开的韩文字母
                 and not (i + 1 < len(s) and unicodedata.category(s[i + 1])[0] == "M")
                 and not (i >= FIND_MAX_REPEAT and s[i - FIND_MAX_REPEAT:i] == c * FIND_MAX_REPEAT))
        if c == "-" and run.endswith(" "):
            run = ""
        run = (run + c).lstrip(" -") if plain else ""
        term = _clip_term(run)
        start = i + 1 - len(run)
        score = _term_score(term[:max(0, stem_end - start)])
        whole = bool(ext) and i == len(s) - 1 and len(term) == len(run)  # 带着完整扩展名
        if score >= (1 if whole else FIND_MIN_SCORE) and (score, whole, len(term)) > (best_key or (0,)):
            best, best_key = term, (score, whole, len(term))
    return best


def _spotlight_once(term, deadline):
    """最多一个 mdfind：有在跑的就回 busy，超时过就停一阵。返回 (结果, 路径列表)。"""
    if not _FIND_LOCK.acquire(blocking=False):
        return "busy", []
    try:
        if time.monotonic() < _FIND_PAUSE["until"]:
            return "paused", []
        status, found = hubplat.spotlight_names(term, deadline - time.monotonic())
        if status == "timeout":
            _FIND_PAUSE["until"] = time.monotonic() + FIND_COOLDOWN
        return status, found
    finally:
        _FIND_LOCK.release()


def _find_result(reason, path=""):
    texts = {
        "found": _t("找到了原文件"),
        "bad_request": _t("查找参数不对"),
        "bad_name": _t("这个文件名没法查找"),
        "not_mac": _t("这个系统没有 Spotlight，找不到原文件"),
        "none": _t("没有找到原文件（没建索引的盘和目录查不到）。在访达里选中它按 Option+Command+C 拷贝路径，再粘贴"),
        "multiple": _t("有多个一样的文件，分不清是哪一个"),
        "paused": _t("Spotlight 暂时没有响应"),
        "busy": _t("正在查另一个文件，这个没有查"),
        "too_many": _t("同名文件太多，分不清是哪一个"),
        "timeout": _t("查找原文件超时"),
        "unavailable": _t("Spotlight 用不了，找不到原文件"),
        "not_allowed": _t("这个文件所在位置不允许返回路径"),
    }
    return {"ok": reason != "bad_request", "found": reason == "found", "reason": reason,
            "message": texts[reason], "path": path}


def _same_mtime(ns, mtime_ms):
    """浏览器给毫秒，磁盘更细：取整后允许差 1 毫秒。Safari 把毫秒截掉了，毫秒正好是 000 时比到秒。"""
    if mtime_ms % 1000 == 0:
        return ns // 1000000000 == mtime_ms // 1000
    return abs(ns // 1000000 - mtime_ms) <= 1


def find_dropped_file(name, size, mtime_ms, is_dir=False):
    """按文件名、大小、修改时间找唯一的那个文件；文件夹不比大小。只看文件信息，不读内容。"""
    try:
        size, mtime_ms = 0 if is_dir else int(size), int(float(mtime_ms))
    except (TypeError, ValueError, OverflowError):
        return _find_result("bad_request")
    if size < 0 or not isinstance(name, str):
        return _find_result("bad_request")
    if (not name or name in (".", "..") or "/" in name or len(name) > 255 or _has_control(name)
            or any(unicodedata.category(c) == "Cs" for c in name)):
        return _find_result("bad_name")
    if not hubplat.is_mac():
        return _find_result("not_mac")
    term = _search_term(name, is_dir)
    if not term:  # 名字里没有够用的一段：不查，也不算超时
        return _find_result("none")
    deadline = time.monotonic() + FIND_TIMEOUT
    status, found = _spotlight_once(term, deadline)
    if status != "ok":
        return _find_result(status)
    want = _nfc(name)
    named = {p for p in found if _nfc(os.path.basename(p)) == want}
    if len(named) > FIND_MAX_NAMED:
        return _find_result("too_many")
    hits = {}
    for p in named:
        if time.monotonic() > deadline:
            return _find_result("timeout")
        try:
            st = os.lstat(p)
        except (OSError, ValueError):
            continue
        # lstat：软链两种都不算
        if not (stat.S_ISDIR(st.st_mode) if is_dir else stat.S_ISREG(st.st_mode) and st.st_size == size):
            continue
        if not _same_mtime(st.st_mtime_ns, mtime_ms):
            continue
        if p.startswith(_DATA_VOLUME + "/"):
            short = p[len(_DATA_VOLUME):]
            try:
                if os.path.samestat(os.lstat(short), st):
                    p = short
            except OSError:
                pass
        hits[p] = st
    # 先定“只有一个”，再查能不能给：不能给的那个也要算数，否则会把另一个当成它
    if not hits:
        return _find_result("none")
    if len(hits) > 1:
        return _find_result("multiple")
    try:
        rp = Path(next(iter(hits))).resolve(strict=True)
        if not _path_allowed(rp) or _other_project_state(rp):
            return _find_result("not_allowed")
    except (OSError, RuntimeError, ValueError):
        return _find_result("none")
    if _has_control(str(rp)):  # 路径要插进终端输入框，换行会直接发出去
        return _find_result("not_allowed")
    return _find_result("found", str(rp))


def _sensitive(p):
    parts = {str(x).casefold() for x in p.parts}
    if parts & {x.casefold() for x in SENSITIVE_DIRS}:
        return True
    n = p.name.lower()
    try:
        if _same_ci(p, _home() / "state") or _under_ci(p, _home() / "state"):
            return True
    except (NameError, OSError):
        pass
    if n.startswith("env-") and n.endswith(".sh"):
        return True
    if ".claude" in parts and n in (".credentials.json", "credentials.json"):
        return True
    if "library" in parts and "keychains" in parts:
        return True
    return n in SENSITIVE_NAMES or n.startswith(".env") or n.endswith((".pem", ".key"))


def _task(task_id):
    for t in load(_home() / "tasks.json", {"items": []})["items"]:
        if str(t.get("id")) == str(task_id):
            return t
    return None


def read_file(path, agent=None, task_id=None, project=None):
    """只读查看文件；允许 HUB_HOME、负责人 cwd、项目工作目录、该任务的 start_cwd/产出目录，拒绝敏感文件。"""
    if not (path or "").strip():
        return {"error": _t("缺少路径参数")}
    base = _safe_cwd(_agent_cwd(agent)) or _home().resolve()
    p = Path(os.path.expanduser(path))
    if not p.is_absolute():
        p = base / p
    try:
        p = p.resolve()
    except OSError:
        return {"error": _t("路径无效")}
    roots = [_home().resolve(), base]  # HUB_HOME + 负责人 cwd
    if project:
        try:
            pwd = _project_workdir_for_tree(project)
            if pwd:
                roots.append(pwd)
        except KeyError:
            pass
    t = _task(task_id) if task_id else None
    if task_id and not t:
        return {"error": _t("没有任务 #{}", task_id)}
    if t and agent and t.get("owner") and t.get("owner") != agent:
        return {"error": _t("只能查看当前任务卡片对应任务的文件")}
    if t:
        for d in [t.get("start_cwd")] + list(t.get("output_dirs") or []):
            sd = _safe_cwd(d) if d else None
            if sd:
                roots.append(sd)
    if _sensitive(p):
        return {"error": _t("该文件属于敏感路径，面板不提供查看")}
    if not any(p == r or r in p.parents for r in roots):
        return {"error": _t("不允许查看该路径（只允许 HUB_HOME、负责人工作目录或该任务登记的产出目录）。"
                         "可在终端运行：cat {}",
                           p)}
    if not p.exists():
        return {"error": _t("文件不存在")}
    if p.is_dir():
        return {"error": _t("这是一个目录，请点具体文件")}
    try:
        data = p.read_bytes()
    except OSError as e:
        return {"error": _t("读取失败：{}", e)}
    return {"path": str(p), "text": data[:512 * 1024].decode("utf-8", "replace"),
            "truncated": len(data) > 512 * 1024}


_TREE_SKIP = {".git", "node_modules", "target", "__pycache__", ".DS_Store", ".pytest_cache", ".mypy_cache"}


def _project_workdir_for_tree(project=None):
    """解析项目目录用于只读文件树；多项目先取 workdir，缺失时回退到总管/首个会话 cwd。"""
    if MULTI:
        reg = projects.load()
        projs = reg.get("projects") or {}
        if not project or project not in projs:
            raise KeyError(project or "missing project")
        meta = projs.get(project) or {}
        wd = str(meta.get("workdir") or "").strip()
        if wd:
            return Path(os.path.expanduser(wd)).resolve()
        pdir = str(meta.get("dir") or "").strip()
        if pdir:
            af = Path(os.path.expanduser(pdir)) / "agents.json"
            if af.is_file():
                try:
                    ad = json.loads(af.read_text(encoding="utf-8"))
                    agents = ad.get("agents") or {}
                    boss = ad.get("boss") or ""
                    order = ([boss] if boss in agents else []) + [k for k in agents if k != boss]
                    for k in order:
                        cw = str((agents.get(k) or {}).get("cwd") or "").strip()
                        if cw:
                            return Path(os.path.expanduser(cw)).resolve()
                except (OSError, ValueError, TypeError):
                    pass
        return None
    cfg = hubconfig.load() if "hubconfig" in globals() else {}
    wd = str((cfg or {}).get("workdir") or "").strip()
    return Path(os.path.expanduser(wd)).resolve() if wd else Path.cwd().resolve()


def _tree_entry(full, base):
    rel = os.path.relpath(str(full), str(base)).replace("\\", "/")
    try:
        is_dir = full.is_dir()
        size = 0 if is_dir else int(full.stat().st_size)
    except OSError:
        return None
    item = {"name": full.name, "path": rel, "abs": str(full), "dir": is_dir}
    if not is_dir:
        item["size"] = size
    return item


def project_tree(project=None, rel_path="", query="", limit=200):
    """只读项目目录树：严格限定在 project workdir 内，拒绝对路径/.. /符号链接逃逸。"""
    base = _project_workdir_for_tree(project)
    if base is None or not base.is_dir():
        return {"ok": True, "root": "", "root_name": "", "path": "", "entries": [], "truncated": False, "empty_workdir": True}
    rel = str(rel_path or "").strip().replace("\\", "/")
    if rel.startswith("/") or "\x00" in rel:
        return {"ok": False, "error": _t("路径无效")}
    parts = [p for p in rel.split("/") if p]
    if any(p in (".", "..") for p in parts):
        return {"ok": False, "error": _t("路径无效")}
    target = (base.joinpath(*parts) if parts else base)
    try:
        resolved = target.resolve()
    except OSError:
        return {"ok": False, "error": _t("路径无效")}
    if not (_same_ci(resolved, base) or _under_ci(resolved, base)):
        return {"ok": False, "error": _t("路径超出项目目录")}
    if not resolved.is_dir():
        return {"ok": False, "error": _t("目录不存在")}
    q = str(query or "").strip().lower()
    cap = max(1, min(300, int(limit or 200)))
    entries, truncated = [], False
    if q:
        stack = [(resolved, 0)]
        while stack and len(entries) < cap:
            cur, depth = stack.pop(0)
            try:
                children = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                continue
            for child in children:
                if child.name in _TREE_SKIP:
                    continue
                try:
                    rp = child.resolve()
                except OSError:
                    continue
                if not _under_ci(rp, base) or child.is_symlink():
                    continue
                if q in child.name.lower():
                    item = _tree_entry(rp, base)
                    if item:
                        entries.append(item)
                        if len(entries) >= cap:
                            truncated = True
                            break
                if depth < 4 and rp.is_dir():
                    stack.append((rp, depth + 1))
    else:
        try:
            children = sorted(resolved.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return {"ok": False, "error": _t("读取目录失败")}
        for child in children:
            if child.name in _TREE_SKIP:
                continue
            try:
                rp = child.resolve()
            except OSError:
                continue
            if not _under_ci(rp, base) or child.is_symlink():
                continue
            item = _tree_entry(rp, base)
            if item:
                entries.append(item)
                if len(entries) >= cap:
                    truncated = True
                    break
    return {
        "ok": True,
        "root": str(base),
        "root_name": base.name or str(base),
        "path": "/".join(parts),
        "entries": entries,
        "truncated": truncated,
    }


def browse_dirs(path=None):
    """目录浏览器：只看文件夹名；范围限家目录与 /Volumes（token 门槛由 API 保证）。"""
    home = Path.home().resolve()
    roots = [home, Path("/Volumes")]
    root = projects.ROOT.resolve()
    try:
        p = Path(os.path.expanduser(path)).resolve() if path else home
    except OSError:
        return {"error": _t("路径无效")}
    if not any(_same_ci(p, r) or _under_ci(p, r) for r in roots):
        return {"error": _t("只能浏览家目录或 /Volumes 下的文件夹")}
    if _sensitive(p) or _same_ci(p, root) or _under_ci(p, root):
        return {"error": _t("该目录属于敏感路径或 tmuxhub 数据目录，不提供浏览")}
    if not p.is_dir():
        return {"error": _t("不是文件夹")}

    def ok(d):
        try:
            rp = d.resolve()
        except OSError:
            return False
        if not any(_same_ci(rp, r) or _under_ci(rp, r) for r in roots):
            return False
        return not _sensitive(rp) and not _same_ci(rp, root) and not _under_ci(rp, root)

    try:
        dirs = sorted([d.name for d in p.iterdir()
                       if d.is_dir() and not d.name.startswith(".") and ok(d)])[:500]
    except OSError as e:
        return {"error": _t("读取失败：{}", e)}
    parent = str(p.parent) if not any(_same_ci(p, r) for r in roots) else ""
    return {"path": str(p), "parent": parent, "dirs": dirs}


def task_diff(tid, offset=0, limit=None, gen=None, snapshot_only=False):
    gen_i = None
    if gen not in (None, ""):
        try:
            gen_i = int(gen)
            if gen_i <= 0:
                gen_i = None
        except (TypeError, ValueError):
            gen_i = None

    def missing(err):
        return {"cwd": "", "start_head": "", "done_head": "", "summary": "", "diff": "",
                "files": [], "untracked": [], "snapshot": True, "source": "snapshot",
                "snapshot_missing": True, "error": err, "notice": "",
                "has_more": False, "next_offset": None, "diff_total_chars": 0,
                "diff_offset": 0, "diff_truncated": False, "truncated": False,
                "snapshot_gen": gen_i}

    if snapshot_only:
        if gen_i is None:
            return missing(_t("缺少快照代次"))
        t = _task(str(tid).lstrip("#"))
        if not t:
            return missing(_t("出错：没有任务 #{}", tid))
        meta = t.get("delivery_snapshot")
        if not isinstance(meta, dict):
            return missing(_t("本轮没有保存交付快照，不能显示当前目录代替"))
        try:
            meta_gen = int(meta.get("gen") or 0)
        except (TypeError, ValueError):
            meta_gen = 0
        if meta_gen != gen_i:
            return missing(_t("快照文件已更新，请重新加载差异"))
        if meta.get("mode") == "error":
            return missing(str(meta.get("error") or _t("任务交付快照文件缺失或损坏，无法读取固定差异")))

    args = [HUB, "task", "diff", str(tid)]
    try:
        off_i = int(offset or 0)
        if off_i > 0:
            args += ["--offset", str(off_i)]
        if limit not in (None, ""):
            lim_i = int(limit)
            if lim_i > 0:
                args += ["--limit", str(lim_i)]
        if gen_i is not None:
            args += ["--gen", str(gen_i)]
    except (TypeError, ValueError):
        pass
    out = sh(*args, timeout=30).strip()
    try:
        d = json.loads(out)
    except ValueError:
        return {"error": out or _t("无法计算 diff")}
    if snapshot_only and isinstance(d, dict) and (
            d.get("snapshot_missing") or d.get("snapshot") is False
            or d.get("source") == "current" or d.get("live")):
        if not d.get("error"):
            d["error"] = _t("本轮没有保存交付快照，不能显示当前目录代替")
        d.update({"diff": "", "files": [], "untracked": [], "summary": "",
                  "has_more": False, "next_offset": None, "diff_total_chars": 0,
                  "diff_offset": 0, "diff_truncated": False, "truncated": False,
                  "snapshot_missing": True, "snapshot": True, "source": "snapshot",
                  "notice": ""})
    return d


# ---------- v2.1.0 B2 可视化验收：行内批注（只读/写入 state/review_comments/<id>.json） ----------
_REVIEW_COMMENTS_LOCK = threading.RLock()


def _review_positive_int(value):
    if isinstance(value, bool) or value is None:
        raise ValueError(_t("必须是正整数"))
    if isinstance(value, int):
        n = value
    elif isinstance(value, str):
        s = value.strip().lstrip("#")
        if not re.fullmatch(r"[0-9]+", s):
            raise ValueError(_t("必须是正整数"))
        n = int(s)
    else:
        raise ValueError(_t("必须是正整数"))
    if n <= 0:
        raise ValueError(_t("必须是正整数"))
    return n


_REVIEW_O_DIR = getattr(os, "O_DIRECTORY", 0)
_REVIEW_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_REVIEW_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def _review_open_state(create=False):
    """以 O_NOFOLLOW|O_DIRECTORY 打开项目 state 目录；不存在且不创建时返回 None。"""
    state = _home() / "state"
    if create:
        try:
            st0 = os.lstat(state)
            if stat.S_ISLNK(st0.st_mode):
                raise ValueError(_t("批注路径不能是符号链接"))
        except FileNotFoundError:
            pass
        except ValueError:
            raise
        try:
            os.makedirs(state, mode=0o700, exist_ok=True)
        except OSError as e:
            raise ValueError(_t("批注路径无效：{}", e))
    try:
        return os.open(str(state), os.O_RDONLY | _REVIEW_O_DIR | _REVIEW_O_NOFOLLOW | _REVIEW_O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as e:
        try:
            st = os.lstat(state)
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(_t("批注路径不能是符号链接"))
        except FileNotFoundError:
            return None
        except ValueError:
            raise
        except OSError:
            pass
        if e.errno == errno.ELOOP:
            raise ValueError(_t("批注路径不能是符号链接"))
        raise ValueError(_t("批注路径无效：{}", e))


def _review_open_dir_at(parent_fd, name, create=False):
    """相对 dir_fd 创建/打开子目录，拒绝最终路径是符号链接。"""
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        except OSError as e:
            raise ValueError(_t("批注路径无效：{}", e))
    try:
        return os.open(name, os.O_RDONLY | _REVIEW_O_DIR | _REVIEW_O_NOFOLLOW | _REVIEW_O_CLOEXEC,
                       dir_fd=parent_fd)
    except FileNotFoundError:
        return None
    except OSError as e:
        try:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(_t("批注路径不能是符号链接"))
        except FileNotFoundError:
            return None
        except ValueError:
            raise
        except OSError:
            pass
        if e.errno == errno.ELOOP:
            raise ValueError(_t("批注路径不能是符号链接"))
        raise ValueError(_t("批注路径无效：{}", e))


@contextmanager
def _review_comments_guard(task_id, create=False):
    """批注读写都在 dir_fd 内完成：state/review_comments/.lock + O_NOFOLLOW 逐级打开。"""
    n = _review_positive_int(task_id)
    with _REVIEW_COMMENTS_LOCK:
        state_fd = _review_open_state(create=create)
        if state_fd is None:
            yield None
            return
        base_fd = None
        lock_f = None
        try:
            base_fd = _review_open_dir_at(state_fd, "review_comments", create=create)
            if base_fd is None:
                yield None
                return
            try:
                lock_fd = os.open(".lock", os.O_RDWR | os.O_CREAT | _REVIEW_O_NOFOLLOW | _REVIEW_O_CLOEXEC,
                                  0o600, dir_fd=base_fd)
            except OSError as e:
                try:
                    st = os.stat(".lock", dir_fd=base_fd, follow_symlinks=False)
                    if stat.S_ISLNK(st.st_mode):
                        raise ValueError(_t("批注路径不能是符号链接"))
                except FileNotFoundError:
                    pass
                except ValueError:
                    raise
                except OSError:
                    pass
                if e.errno == errno.ELOOP:
                    raise ValueError(_t("批注路径不能是符号链接"))
                raise ValueError(_t("批注路径无效：{}", e))
            try:
                lock_f = os.fdopen(lock_fd, "a+")
            except Exception:
                os.close(lock_fd)
                raise
            fcntl.flock(lock_f, fcntl.LOCK_EX)
            yield (base_fd, f"{n}.json")
        finally:
            if lock_f is not None:
                try:
                    fcntl.flock(lock_f, fcntl.LOCK_UN)
                finally:
                    lock_f.close()
            if base_fd is not None:
                try:
                    os.close(base_fd)
                except OSError:
                    pass
            try:
                os.close(state_fd)
            except OSError:
                pass


def _review_comments_read_unlocked(handle):
    if handle is None:
        return []
    base_fd, fname = handle
    try:
        fd = os.open(fname, os.O_RDONLY | _REVIEW_O_NOFOLLOW | _REVIEW_O_CLOEXEC, dir_fd=base_fd)
    except FileNotFoundError:
        return []
    except OSError as e:
        try:
            st = os.stat(fname, dir_fd=base_fd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                raise RuntimeError(_t("批注路径不能是符号链接"))
        except FileNotFoundError:
            return []
        except RuntimeError:
            raise
        except OSError:
            pass
        if e.errno == errno.ELOOP:
            raise RuntimeError(_t("批注路径不能是符号链接"))
        raise RuntimeError(_t("读取批注失败：{}", e))
    try:
        f = os.fdopen(fd, "r", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise
    try:
        text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise RuntimeError(_t("读取批注失败：{}", e))
    finally:
        f.close()
    try:
        data = json.loads(text)
    except (ValueError, UnicodeDecodeError) as e:
        raise RuntimeError(_t("读取批注失败：{}", e))
    if isinstance(data, dict):
        rows = data.get("comments")
        if rows is None:
            rows = []
    elif isinstance(data, list):
        rows = data
    else:
        raise RuntimeError(_t("读取批注失败：{}", "bad format"))
    if not isinstance(rows, list):
        raise RuntimeError(_t("读取批注失败：{}", "bad format"))
    return [dict(x) for x in rows if isinstance(x, dict)]


def _review_comments_write_unlocked(handle, task_id, comments):
    if handle is None:
        raise ValueError(_t("批注路径无效"))
    base_fd, fname = handle

    def dest_is_symlink():
        try:
            st = os.stat(fname, dir_fd=base_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return stat.S_ISLNK(st.st_mode)

    if dest_is_symlink():
        raise ValueError(_t("批注路径不能是符号链接"))
    tmp = f".{fname}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _REVIEW_O_NOFOLLOW | _REVIEW_O_CLOEXEC,
                     0o600, dir_fd=base_fd)
    except OSError as e:
        raise OSError(_t("写入批注失败：{}", e))
    replaced = False
    try:
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
        except Exception:
            os.close(fd)
            raise
        with f:
            json.dump({"task_id": int(task_id), "comments": comments, "items": comments},
                      f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if dest_is_symlink():
            raise ValueError(_t("批注路径不能是符号链接"))
        os.replace(tmp, fname, src_dir_fd=base_fd, dst_dir_fd=base_fd)
        replaced = True
    finally:
        if not replaced:
            try:
                os.unlink(tmp, dir_fd=base_fd)
            except FileNotFoundError:
                pass
            except OSError:
                pass


def _review_current_gen(task):
    try:
        n = _pc_delivered_round(task)
    except Exception:
        n = 0
    if n > 0:
        return n
    snap = (task or {}).get("delivery_snapshot")
    if isinstance(snap, dict):
        try:
            g = int(snap.get("gen") or 0)
            if g > 0:
                return g
        except (TypeError, ValueError):
            pass
    return 0


def _review_clean_file(value):
    s = str(value if value is not None else "").strip().replace("\\", "/")
    if not s or len(s) > 500 or any(ord(ch) < 32 for ch in s):
        raise ValueError(_t("文件名无效"))
    if s.startswith("/"):
        raise ValueError(_t("文件名无效"))
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(_t("文件名无效"))
    return "/".join(parts)


def _review_clean_line(value):
    if isinstance(value, bool) or value is None:
        raise ValueError(_t("行号必须是正整数"))
    s = str(value).strip()
    if not re.fullmatch(r"[0-9]+", s):
        raise ValueError(_t("行号必须是正整数"))
    n = int(s)
    if n <= 0:
        raise ValueError(_t("行号必须是正整数"))
    return n


def _review_clean_text(value):
    s = str(value if value is not None else "").strip()
    if not s:
        raise ValueError(_t("批注内容不能为空"))
    if len(s) > 4000:
        raise ValueError(_t("批注内容太长"))
    return s


def _review_http_status(out, task_value):
    if out.get("ok"):
        return 200
    try:
        n = _review_positive_int(task_value)
        return 404 if not _task(str(n)) else 400
    except Exception:
        return 400


def review_comments_payload(task_id):
    """读取某个任务的全部轮次批注；旧 gen 的评论标 stale/outdated，仍保留在 history。"""
    try:
        n = _review_positive_int(task_id)
    except ValueError as e:
        return {"ok": False, "error": str(e), "comments": [], "items": []}
    t = _task(str(n))
    if not t:
        return {"ok": False, "error": _t("没有任务 #{}", n), "comments": [], "items": []}
    cur = _review_current_gen(t)
    try:
        with _review_comments_guard(n, create=False) as handle:
            comments = _review_comments_read_unlocked(handle)
            changed = False
            clean = []
            for c in comments:
                cc = dict(c)
                try:
                    cgen = _review_positive_int(cc.get("gen"))
                except ValueError:
                    cgen = 0
                stale = bool(cc.get("stale") or cc.get("outdated"))
                if cur > 0 and cgen != cur:
                    stale = True
                if cc.get("stale") is not stale or cc.get("outdated") is not stale:
                    cc["stale"] = stale
                    cc["outdated"] = stale
                    changed = True
                clean.append(cc)
            if changed and clean:
                try:
                    _review_comments_write_unlocked(handle, n, clean)
                except (OSError, ValueError):
                    pass
    except (ValueError, RuntimeError, OSError) as e:
        return {"ok": False, "error": str(e), "comments": [], "items": []}
    active_rows = [c for c in clean if not c.get("stale")]
    stale_rows = [c for c in clean if c.get("stale")]
    return {"ok": True, "task_id": n, "current_gen": cur, "gen": cur,
            "comments": clean, "items": clean,
            "active": active_rows, "history": stale_rows,
            "active_count": len(active_rows), "stale_count": len(stale_rows)}


def review_comment_add(task_id, file, line, gen=None, text="", side="", author="我"):
    try:
        n = _review_positive_int(task_id)
        t = _task(str(n))
        if not t:
            return {"ok": False, "error": _t("没有任务 #{}", n)}
        fname = _review_clean_file(file)
        line_no = _review_clean_line(line)
        body = _review_clean_text(text)
        cur = _review_current_gen(t)
        if gen in (None, ""):
            if cur <= 0:
                return {"ok": False, "error": _t("缺少快照代次")}
            gen_i = cur
        else:
            gen_i = _review_positive_int(gen)
        if gen_i > cur:
            return {"ok": False, "error": _t("批注代次超过当前交付，请刷新")}
        side_s = str(side or "new").strip().lower()
        if side_s not in ("new", "old"):
            side_s = "new"
        with _review_comments_guard(n, create=True) as handle:
            comments = _review_comments_read_unlocked(handle)
            cid = "c" + secrets.token_hex(6)
            now_iso = _pc_iso(time.time())
            rec = {"id": cid, "task_id": n, "file": fname, "line": line_no,
                   "side": side_s, "gen": gen_i, "text": body,
                   "author": str(author or "我"), "created_at": now_iso,
                   "created_ts": time.time()}
            for old in comments:
                try:
                    ogen = _review_positive_int(old.get("gen"))
                except ValueError:
                    ogen = 0
                was_stale = bool(old.get("stale") or old.get("outdated"))
                stale = was_stale or bool(cur > 0 and ogen != cur)
                old["stale"] = stale
                old["outdated"] = stale
            rec["stale"] = bool(gen_i != cur)
            rec["outdated"] = rec["stale"]
            comments.append(rec)
            _review_comments_write_unlocked(handle, n, comments)
    except (ValueError, RuntimeError, OSError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "comment": rec, "task_id": n, "current_gen": cur, "comments": comments}


def review_comment_delete(task_id, comment_id):
    try:
        n = _review_positive_int(task_id)
        t = _task(str(n))
        if not t:
            return {"ok": False, "error": _t("没有任务 #{}", n)}
        cid = str(comment_id or "").strip()
        if not cid:
            return {"ok": False, "error": _t("没有这条批注")}
        with _review_comments_guard(n, create=False) as handle:
            comments = _review_comments_read_unlocked(handle)
            kept = [c for c in comments if str(c.get("id") or "") != cid]
            if len(kept) == len(comments):
                return {"ok": False, "error": _t("没有这条批注")}
            _review_comments_write_unlocked(handle, n, kept)
    except (ValueError, RuntimeError, OSError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "task_id": n, "deleted": cid, "comments": kept}


def review_comments(task_id):
    return review_comments_payload(task_id)


def add_review_comment(task_id, file, line, gen=None, text="", side="", author="我"):
    return review_comment_add(task_id, file, line, gen, text, side, author)


def delete_review_comment(task_id, comment_id):
    return review_comment_delete(task_id, comment_id)


_key_cache = {}


def provider_key(pid):
    now = time.time()
    with _KEY_CACHE_LOCK:
        ent = _key_cache.get(pid)
        if ent and now - ent[0] < 60:
            return ent[1]
    key = hubplat.secret_get(pid, "agenthub")
    with _KEY_CACHE_LOCK:
        _key_cache[pid] = (now, key)
    return key


def provider_config(pid):
    try:
        return json.loads((CODEDIR / "providers.json").read_text()).get(pid) or {}
    except (OSError, ValueError):
        return {}


def _images_support(kind, prov):
    """会话能否读本地图片路径：true / false / unknown。未知时前端允许发送并提示未验证。"""
    v = (prov or {}).get("images")
    if v in (True, False, "unknown"):
        return v
    try:
        cfg = json.loads((CODEDIR / "providers.json").read_text())
    except (OSError, ValueError):
        cfg = {}
    return (cfg.get("kind_images") or {}).get(kind, "unknown")


def claude_config_dir_for_agent(a):
    a = a or {}
    pid = a.get("provider") or {"claude": "claude", "ollama": "ollama", "agy": "agy", "codex": "codex"}.get(a.get("kind"), "")
    if pid and pid != "claude":
        prov = provider_config(pid)
        if (prov and prov.get("kind") == "claude-shell") or (not prov and a.get("kind") == "ollama"):
            safe = re.sub(r"[^A-Za-z0-9_.-]", "", str(pid))
            if safe:
                return Path.home() / f".claude-agenthub-{safe}"
    return Path.home() / ".claude"


def _find_transcript(sid, agent=None):
    if not sid:
        return None
    # 厂商独立目录里可能只是迁移时的旧副本，还没重启的会话仍往 ~/.claude 写：两边都有就用最近更新的
    own = claude_config_dir_for_agent(agent)
    best, best_mtime = None, -1
    for base in dict.fromkeys((own, Path.home() / ".claude")):
        for p in (base / "projects").glob(f"*/{sid}.jsonl"):
            try:
                mt = p.stat().st_mtime_ns
            except OSError:
                continue
            if mt > best_mtime:
                best, best_mtime = p, mt
    return best


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [it.get("text") or "" for it in content if isinstance(it, dict) and it.get("type") == "text"]
        return "\n".join(parts)
    return ""


SYSTEM_SENDERS = {"hub", "bootstrap", "系统", "看门狗", "投递器",
                  *(hubi18n.SENDERS_EN[k] for k in ("系统", "看门狗", "投递器"))}


def _shown_from(e, project=None):
    """收件箱记录里的发件人，和送进会话时一致：签名对得上才写“我”或会话名。"""
    p = project or _project()
    return hubstate.sender_shown(e, hubstate.from_panel(token(), p, e), hubstate.from_hub(token(), p, e))


class _Unsigned(str):
    """没签名的收件箱记录里写的发件人。"""


def _short_sender_map(name):
    """收件箱里的短码 -> 实际发件人；用于校正 [来自 X] 的文本前缀。"""
    out = {}
    p = _home() / "inbox" / f"{name}.jsonl"
    rows, _bad, err = _jsonl_file_cached(p)
    if err:
        return out
    for raw in rows:
        e = hubstate.in_box(raw, name)
        if not isinstance(e, dict):
            continue
        eid, frm = str(e.get("id") or ""), _shown_from(e)
        if not e.get("sig"):  # 老记录，或有人写进来的：照原样取，只能用来把“我”改低
            frm = str(e.get("from") or "")
            frm = _Unsigned(frm if hubstate.SENDER_OK.fullmatch(frm) else hubstate.UNVERIFIED)
        if len(eid) >= 6 and frm:
            out[eid[:6]] = frm
    return out


def _kind_of_sender(sender, name):
    base = (sender or "").split("/")[-1]
    if base in ("我", hubi18n.SENDERS_EN["我"]):
        return "me"
    if sender == "hub" or base in SYSTEM_SENDERS or base.startswith("local-command"):
        return "system"
    return "other"


CONV_MAX = 5000            # 面板“加载更早的消息”最多往前取这么多条
_CONV_CHUNK = 4_000_000
_CONV_CACHE = {}           # 路径 -> 已解析的一段 {ino, lo, hi, sig, msgs}；msgs 按时间先后
_CONV_CACHE_MAX = 8
_CONV_LOCK = threading.Lock()


def _conv_parse(line):
    """transcript 一行 -> 有文字的对话消息；工具输出等返回 None。发件人在输出时再按收件箱校正。"""
    if b'"user"' not in line and b'"assistant"' not in line:
        return None
    try:
        obj = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("type") not in ("user", "assistant"):
        return None
    message = obj.get("message")
    text = _text_of(message.get("content")) if isinstance(message, dict) else ""
    if not text.strip():
        return None
    typ = obj["type"]
    system = bool(obj.get("isMeta"))
    sender, codes = "", []
    if typ == "user":
        system = system or bool(re.search(r"<local-command", text, re.I)
                                or re.match(r"^(?:你在 hub 调度台中的名字是|Your name in the hub console is )", text.strip())
                                # 打断提示是系统消息，不能显示成“我”说的话
                                or re.match(r"^\[?Request interrupted\b", text.strip(), re.I))
        m = re.match(r"^\s*\[(?:来自|from) ([^\]]+)\]", text)
        if m:
            sender = m.group(1)
            codes = re.findall(r"#([0-9a-f]{6,12})\b", text, re.I)
    return {"role": typ, "system": system, "sender": sender, "codes": codes,
            "text": text[:4000], "ts": obj.get("timestamp")}


def _conv_parse_all(data):
    return [m for m in map(_conv_parse, data.split(b"\n")) if m]


def _conv_sig(f, hi):
    n = min(64, hi)
    f.seek(hi - n)
    return f.read(n)


def _conv_tail(path, want):
    """从文件末尾往前读，直到凑够 want 条消息或读到开头。返回 (消息, 前面是否可能还有)。

    transcript 只追加，且绝大部分是工具输出，不能只看末尾固定大小。解析过的部分留在缓存里，
    之后只读新增的内容；文件被换掉或改写时整段重来。"""
    with _CONV_LOCK, open(path, "rb") as f:
        st = os.fstat(f.fileno())
        c = _CONV_CACHE.pop(str(path), None)
        if c and (c["ino"] != st.st_ino or st.st_size < c["hi"] or _conv_sig(f, c["hi"]) != c["sig"]):
            c = None
        if c is None:
            # hi 停在最后一个换行之后；没写完的最后一行每次单独解析，不进缓存
            hi, pos, buf = 0, st.st_size, b""
            while pos > 0:
                k = min(_CONV_CHUNK, pos)
                pos -= k
                f.seek(pos)
                i = f.read(k).rfind(b"\n")
                if i >= 0:
                    hi = pos + i + 1
                    break
            c = {"ino": st.st_ino, "lo": hi, "hi": hi, "msgs": []}
        f.seek(c["hi"])
        new = f.read(st.st_size - c["hi"])
        i = new.rfind(b"\n") + 1
        c["msgs"].extend(_conv_parse_all(new[:i]))
        c["hi"] += i
        c["sig"] = _conv_sig(f, c["hi"])
        partial = _conv_parse_all(new[i:])
        # 往前补：每次读一块，块首不完整的行留给下一块
        older, count, pos, parts = [], len(c["msgs"]) + len(partial), c["lo"], []
        while pos > 0 and count < want:
            k = min(_CONV_CHUNK, pos)
            pos -= k
            f.seek(pos)
            parts.insert(0, f.read(k))
            if pos > 0:
                i = parts[0].find(b"\n") + 1
                if not i:
                    continue
                head, parts[0] = parts[0][:i], parts[0][i:]
            else:
                head = b""
            got = _conv_parse_all(b"".join(parts))
            older.insert(0, got)
            count += len(got)
            c["lo"] = pos + len(head)
            parts = [head] if head else []
        if older:
            c["msgs"] = [m for g in older for m in g] + c["msgs"]
        _CONV_CACHE[str(path)] = c
        while len(_CONV_CACHE) > _CONV_CACHE_MAX:
            _CONV_CACHE.pop(next(iter(_CONV_CACHE)))
        msgs = c["msgs"] + partial
        return msgs[-want:], c["lo"] > 0 or len(msgs) > want


def parse_limit(raw, default=40, cap=200):
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    return max(1, min(cap, n))


def _agent_started(name, a, has_transcript=None):
    """保守判断会话是否曾经启动过：没标记、没 hook 状态、没 transcript 的才算从没启动。"""
    if not isinstance(a, dict):
        return False
    try:
        if a.get("launched_at"):
            return True
        if (_home() / "state" / f"{name}.launch.json").exists():
            return True
        if (_home() / "state" / f"{name}.json").exists():
            return True
    except OSError:
        pass
    if a.get("kind") not in ("claude", "ollama") and a.get("session_id"):
        return True
    if has_transcript is None:
        has_transcript = bool(_find_transcript(a.get("session_id"), a))
    return bool(has_transcript)


def conversation(name, limit=40):
    limit = parse_limit(limit, cap=CONV_MAX)
    reg = load(_home() / "agents.json", {"agents": {}})
    a = reg["agents"].get(name)
    if not a:
        return {"available": False, "reason": _t("没有会话 {}", name), "started": False}
    p = _find_transcript(a.get("session_id"), a)
    if not p:
        return {"available": False, "reason": _t("没有找到该会话的 transcript（agy/codex 或尚未产生记录）"),
                "started": _agent_started(name, a, has_transcript=False)}
    try:
        found, more = _conv_tail(p, limit + 1)   # 多取一条，用来判断前面还有没有
    except OSError as e:
        return {"available": False, "reason": _t("读取会话记录失败：{}", e), "started": True}
    more = (more or len(found) > limit) and limit < CONV_MAX
    shortmap = _short_sender_map(name)
    msgs = []
    for m in found[-limit:]:
        kind, sender = ("me" if m["role"] == "user" else "ai"), m["sender"]
        if m["system"]:
            kind = "system"
        if sender:
            codes = m["codes"]
            for code in reversed(codes):
                real = shortmap.get(code[:6])
                if real:
                    # 会话里的标记是 hub 送达时写的；收件箱文件会话改得了，只许改低：不许把别人升成“我”，也不许把没核实的升成会话
                    if sender in (hubstate.UNVERIFIED, hubi18n.SENDERS_EN[hubstate.UNVERIFIED]) or (
                            isinstance(real, _Unsigned) and _kind_of_sender(sender, name) != "me"):
                        pass
                    elif hubstate.is_user(sender) or not hubstate.is_user(real):
                        sender = real
                    break
            kind = _kind_of_sender(sender, name)
        msgs.append({"kind": kind, "role": m["role"], "from": sender, "text": m["text"], "ts": m["ts"]})
    return {"available": True, "messages": msgs, "more": more, "started": True}


def _screen_has_ask_ui(name):
    text = screen(name, 0)
    return bool(hubstate.has_active_dialog(text) or hubstate.question_dialog(text)
                or hubstate.unread_dialog(text))


def _ask_choice(text, name):
    """面板用：选项认得、但没认出框顶横线和标题的，不给“允许”按钮（上面可能还有没看到的命令）。
    codex、agy 的框没有顶线，命令里可以伪造，一律不给。"""
    choice = hubstate.dialog_choice(text)
    kind = ((load(_home() / "agents.json", {}).get("agents") or {}).get(name) or {}).get("kind")
    known = kind not in ("codex", "agy") and hubstate.dialog_top_known(text)
    return "unknown_top" if choice == "ok" and not known else choice


def ask_full_payload(name):
    """确认框看全：可见屏幕完整时直接用；看不到开头时从 tmux 滚动历史里取完整框（拿不到就说原因）。"""
    vis = screen(name, 0)
    txt = hubstate.dialog_text(vis)
    vis_choice = _ask_choice(vis, name)
    if vis_choice != "partial":
        ok = vis_choice in ("ok", "no_yes", "unknown_top")
        return {"ok": ok, "text": txt, "choice": vis_choice, "sig": hubstate.dialog_id(txt),
                "reason": "" if ok else _t("屏幕上没有可看全的确认框")}
    disp, raw = hubstate.dialog_history(vis, screen(name, 3000))
    if not disp or not raw:
        return {"ok": False, "text": "", "choice": "partial", "sig": hubstate.dialog_id(txt),
                "reason": _t("滚动历史里拿不到确认框的开头，看不了全（可能历史已超过上限）；请在终端放大窗口查看，或用 ⌨ 按键操作")}
    choice = _ask_choice(raw, name)
    if choice not in ("ok", "no_yes", "unknown_top"):
        return {"ok": False, "text": "", "choice": "partial", "sig": hubstate.dialog_id(txt),
                "reason": _t("从滚动历史取到的完整内容里认不出选项，请用 ⌨ 按键操作")}
    return {"ok": True, "text": disp, "choice": choice, "sig": hubstate.dialog_id(txt), "reason": ""}


RAW_HISTORY_LINES = 10000
RAW_MAX_LINES = 3000
RAW_DISPLAY_MIN = 300
RAW_NARROW_COLS = 40
RAW_ABOVE_TITLE = 20  # 标题上面也带几行：万一认到的是命令里写的假标题，用户能看出上面还有命令


def _raw_capture_fail(reason):
    return {"capture_ok": False, "text": "", "lines": 0, "earlier_missing": True,
            "sig": "", "can_allow": False, "reason": reason, "title_start": None,
            "from_title_lines": 0}


def _raw_history_stats(name):
    """读 tmux 当前 pane 的 (滚动历史行数, 上限, 是否全屏备用画面)；读不到返回 None（按拿不准处理）。"""
    try:
        r = tmux("display-message", "-p", "-t", f"{_session()}:{name}",
                 "#{history_size}\t#{history_limit}\t#{alternate_on}")
    except Exception:
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    parts = str(getattr(r, "stdout", "") or "").strip().split()
    if len(parts) != 3:
        return None
    try:
        size, limit, alt = (int(x) for x in parts)
    except (TypeError, ValueError):
        return None
    if size < 0 or limit <= 0:
        return None
    return size, limit, bool(alt)


def _raw_rows_narrow(lines):
    """按 40 列重新折行要占几行（中文算两格）。窗口窄的时候写满、丢了开头，再拉宽，折行合并，
    history_size 会变小，看起来像没满；按最窄的常见宽度估，宁可多拒绝。"""
    return sum(max(1, -(-(len(l) + sum(c > "\u2e7f" for c in l)) // RAW_NARROW_COLS)) for l in (x.rstrip() for x in lines))


def _raw_history_risk(name, lines):
    """历史是否可能已经丢过开头：返回 (是否, 原因, 历史行数)；拿不准就算丢过。tmux 满了会一次丢一批，留 20% 余量。"""
    stats = _raw_history_stats(name)
    if not stats:
        return True, _t("读不到终端滚动历史状态，拿不准有没有丢开头，不能在这里允许；请到终端查看"), 0
    size, limit, alt = stats
    if alt:
        # 真 codex 默认就是这样：历史里没有它的内容，框比屏幕高时开头会被裁掉，命令里又能写假标题，证明不了看全了
        return True, _t("这个会话用的是全屏画面，面板拿不到完整的滚动内容，确认不了开头有没有显示全，不能在这里允许；请到终端查看"), size
    if limit > RAW_HISTORY_LINES:
        return True, (_t("终端滚动历史上限（{} 行）超过 {} 行，"
                      "可能丢了确认框开头，不能在这里允许；请到终端查看",
                        limit, RAW_HISTORY_LINES)), size
    margin = max(1, limit // 5)
    if max(size, _raw_rows_narrow(lines)) >= limit - margin:
        return True, _t("终端滚动历史已经满过（可能丢了确认框开头），不能在这里允许；请到终端查看"), size
    return False, "", size


def _raw_window_risk(name, box_id, fresh=True):
    """#262 规则：框显示期间窗口大小变过、窗格最窄不到 40 列、或说不清有没有变过，都不给允许。
    每次调用都重新读 tmux（fresh=True 时绕过本次请求缓存），并把观察到的最小宽度/变过状态记到状态文件。"""
    snap = _raw_window_meta_for(name, fresh=fresh)
    state = hubstate.raw_watch_observe(_home() / "state", name, snap, True, box_id)
    return hubstate.raw_watch_reason(state)


def _raw_screen_capture(name, kind=None, fresh_window=True):
    """原始屏幕：取全部滚动历史，按会话类型找最早标题，从标题显示到末尾；同时算显示内容的签名。"""
    # 只抓一次，历史和当前屏幕在同一份里：分两次抓再对比，长行跨过屏幕顶或有转圈动画时会永远对不上
    try:
        hist = screen(name, RAW_HISTORY_LINES, fresh=True)
    except Exception as ex:
        return _raw_capture_fail(_t("读取原始屏幕失败：{}", ex))
    if not isinstance(hist, str) or not hist.strip():
        return _raw_capture_fail(_t("读取原始屏幕失败：抓屏没有返回内容；请到终端查看"))
    hist_lines = hist.splitlines()
    title_start = hubstate.raw_dialog_start(hist, kind) if kind in ("codex", "agy") else None
    if title_start is not None:
        from_n = len(hist_lines) - title_start
        shown = hist_lines[-max(from_n + RAW_ABOVE_TITLE, RAW_DISPLAY_MIN):]
    else:
        from_n = 0
        shown = hist_lines[-RAW_DISPLAY_MIN:]
    text = "\n".join(shown)
    lost, lost_reason, history_size = _raw_history_risk(name, hist_lines)
    earlier_missing = bool(len(shown) < len(hist_lines) or not history_size or lost)
    size_reason = ""
    if kind in ("codex", "agy") and title_start is not None:
        box_id = hubstate.dialog_id(hubstate.dialog_text(text))
        size_reason = _raw_window_risk(name, box_id, fresh=fresh_window)
    reason = ""
    can_allow = False
    if kind not in ("codex", "agy"):
        reason = _t("只有 codex、agy 的确认框可以看完原始屏幕后允许；请到终端查看")
    elif title_start is None:
        reason = _t("找不到确认框的开头标题，拿不准命令是否完整，不能在这里允许；请到终端查看")
    elif from_n > RAW_MAX_LINES:
        reason = _t("从确认框标题到末尾超过 {} 行，太长了，不能在这里允许；请到终端查看", RAW_MAX_LINES)
    elif lost:
        reason = lost_reason
    elif size_reason:
        reason = size_reason
    elif _ask_choice(text, name) != "unknown_top":
        if hubstate.dialog_choice(text) == "no_yes":
            reason = _t("确认框里没有“只允许这一次”的选项，不能允许；请到终端查看")
        else:
            reason = _t("当前屏幕不是能看完原始屏幕后允许的确认框，不能允许；请到终端查看")
    elif hubstate.dialog_choice(text) != "ok":
        reason = _t("确认框的选项没看全或认不出来，不能在这里允许；请到终端查看")
    else:
        can_allow = True
    return {"capture_ok": True, "text": text, "lines": len(shown), "earlier_missing": earlier_missing,
            "sig": hubstate.raw_sig(text), "can_allow": can_allow, "reason": reason,
            "title_start": title_start, "from_title_lines": from_n}


def _ask_raw_sig_for(name, kind, choice):
    if kind not in ("codex", "agy") or choice not in ("unknown_top", "partial"):
        return ""
    try:
        data = _raw_screen_capture(name, kind, fresh_window=False)
        return data["sig"] if data.get("capture_ok") else ""
    except Exception:
        return ""


def raw_ask_payload(name):
    """codex/agy 的 unknown_top 确认框：返回整段原始屏幕 + 全屏签名 + 能否给“我看过了，允许”。"""
    agents = load(_home() / "agents.json", {"agents": {}}).get("agents") or {}
    a = agents.get(name)
    empty = {"ok": False, "text": "", "lines": 0, "earlier_missing": False,
             "sig": "", "can_allow": False, "reason": ""}
    if not a:
        return dict(empty, reason=_t("没有会话 {}", name))
    data = _raw_screen_capture(name, a.get("kind"))
    if not data.get("capture_ok"):
        return dict(empty, reason=data.get("reason") or _t("读取原始屏幕失败"))
    return dict(empty, ok=True, text=data["text"], lines=data["lines"],
                earlier_missing=data["earlier_missing"], sig=data["sig"],
                can_allow=bool(data["can_allow"]), reason=data["reason"])


_PENDING_CACHE = {"ts": 0.0, "items": [], "menus": [], "ver": 0}
_LAST_MENUS = []  # 上一次扫描时停在菜单上的会话：不算待确认，只给大总管页那一行用
_PENDING_SCAN_ERRORS = []  # 本次 ask-info 扫描里的超时/失败；聚合层据此标明来源过期


def invalidate_pending_cache():
    # 只碰缓存字段的小锁，不等正在跑的扫描；扫描完发现版本变了就不回填。
    with _PENDING_LOCK:
        _PENDING_CACHE["ts"] = 0.0
        _PENDING_CACHE["ver"] = int(_PENDING_CACHE.get("ver") or 0) + 1
    try:
        invalidate_pending_center_cache()
    except NameError:
        pass


def pending_cached(ttl=2.0):
    """面板首页和侧栏共用同一份待确认结果，避免两边各自跑 ask-info。"""
    with _PENDING_LOCK:
        now = time.time()
        if now - float(_PENDING_CACHE.get("ts") or 0) < ttl:
            return _PENDING_CACHE.get("items") or []
        ver = int(_PENDING_CACHE.get("ver") or 0)
    with _PENDING_SCAN_LOCK:
        with _PENDING_LOCK:
            now = time.time()
            if now - float(_PENDING_CACHE.get("ts") or 0) < ttl:
                return _PENDING_CACHE.get("items") or []
            ver = int(_PENDING_CACHE.get("ver") or 0)
        items = pending_items()
        menus = list(_LAST_MENUS)
        with _PENDING_LOCK:
            if int(_PENDING_CACHE.get("ver") or 0) == ver:
                _PENDING_CACHE["ts"] = time.time()
                _PENDING_CACHE["items"] = items
                _PENDING_CACHE["menus"] = menus
        return items


def pending_items():
    """所有项目的待确认项（以屏幕为准）；risk 复用 ask-info 规则判断。
    认不出选项的确认框（只有“回车确认”页脚、没有识别的选项）也要列出来，但不给允许只给拒绝。"""
    global _PENDING_SCAN_ERRORS
    _PENDING_SCAN_ERRORS = []
    out = []
    menus = []
    names = list(projects.active().keys()) if MULTI else [None]
    cfg = hubconfig.load()
    auto_low = bool(cfg.get("auto_approve_low_risk", False))
    for pname in names:
        ctx = use_project(pname) if pname else nullcontext()
        with ctx:
            r = load(_home() / "agents.json", {"agents": {}})
            for n, a in r["agents"].items():
                text = screen(n, 0)
                if hubstate.onboard_screen(text, a.get("kind")):
                    # 首次使用主题/安全说明屏走 onboard_continue；不是确认框，不进待处理、不给允许/拒绝
                    continue
                if hubstate.key_menu(text):
                    # 菜单/设置页不是确认框：不进待确认、不标风险、不给拒绝按钮；只单独列给大总管页那一行
                    if not agent_exited(n):
                        menus.append({"project": pname or "", "name": n, "label": a.get("label") or "", "menu": True})
                    continue
                has_dlg = hubstate.has_active_dialog(text)
                is_question = hubstate.question_dialog(text)
                unread = hubstate.unread_dialog(text)
                if not has_dlg and not is_question and not unread:
                    continue
                if agent_exited(n):
                    continue  # 进程已退出：残留的确认框不算待确认（有框才查进程，省得每个会话都查）
                seen = hubstate.dialog_text(text)  # 规则判断的和随后要批的必须是同一个框
                kind = a.get("kind")
                choice = _ask_choice(text, n)
                if choice == "question":
                    act, risk, reason = "question", "medium", hubstate.ASK_QUESTION_TIP
                    auto_low_skip = True
                elif not has_dlg:
                    # 认不出选项：保守标高风险，不给允许按钮；点进会话处理
                    act, risk, reason = "ask_user", "high", _t("屏幕上有确认框，但面板认不出它的选项")
                    auto_low_skip = True
                else:
                    try:
                        info = hubi18n.loads(sh(HUB, "ask-info", n, timeout=15))
                    except Exception as e:
                        _PENDING_SCAN_ERRORS.append(f"{n}: {str(e)[:120]}")
                        continue
                    if info.get("action") == "none":
                        continue
                    act = info.get("action") or "ask_user"
                    risk = "high" if act == "deny" else ("medium" if act == "ask_user" else "low")
                    reason = info.get("reason") or ""
                    auto_low_skip = False
                if choice == "unknown_top" and kind in ("codex", "agy"):
                    if act != "deny":
                        act, risk, reason = "ask_user", "medium", reason or _t("没认出确认框的标题，请先看原始屏幕再决定")
                    auto_low_skip = True
                if auto_low and not auto_low_skip and risk == "low" and hubstate.approved(_panel_approve(n, seen=seen, trust=False)):
                    # 只批规则判低风险；每次记日志。没按成的留在待确认里给用户看
                    try:
                        lf = _home() / "log" / "messages.log"
                        lf.parent.mkdir(parents=True, exist_ok=True)
                        with open(lf, "a") as f:
                            f.write(_t("[{}] 面板自动代批 -> {}: 低风险"
                                    "（{}）\n",
                                      time.strftime('%Y-%m-%d %H:%M:%S'), n, reason[:120]))
                    except OSError:
                        pass
                    continue
                item = {"project": pname or "", "name": n, "ask_text": seen,
                        "ask_choice": choice, "ask_sig": hubstate.dialog_id(seen),
                        "ask_raw_sig": _ask_raw_sig_for(n, kind, choice),
                        "kind": kind or "",
                        "action": act, "reason": reason, "risk": risk}
                if a.get("label"):
                    item["label"] = a["label"]
                out.append(item)
    _LAST_MENUS[:] = menus
    return out


# ---------- v2.0.0 B5 统一待处理中心（只读聚合读取层） ----------
_PENDING_CENTER_LOCK = threading.RLock()
_PENDING_CENTER_SCAN_LOCK = threading.Lock()
_PENDING_CENTER_CACHE = {"ts": 0.0, "data": None, "ver": 0}
_PENDING_CENTER_STATE = {
    "ask": {},          # (project, session_instance, ask_sig) -> {first_seen, occ, seen_ts}
    "ask_occ": 0,
    "blocked": {},      # (project, task_id) -> first_seen (本次进入阻塞)
    "history": [],      # 已解决的失败历史（内存；人工结案另存 state/pending_center.json）
}


def _pc_parse_ts(value):
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        if not v:
            return 0.0
        if v > 1e12:
            v /= 1000.0
        return v
    s = str(value or "").strip()
    if not s:
        return 0.0
    try:
        v = float(s)
        if v > 1e12:
            v /= 1000.0
        return v if v else 0.0
    except ValueError:
        pass
    try:
        t = s[:19].replace("T", " ")
        return time.mktime(time.strptime(t, "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return 0.0


def _pc_iso(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts or 0)))
    except (ValueError, OverflowError, OSError):
        return ""


def _pc_hash(*parts):
    raw = "\x1f".join(str(x if x is not None else "") for x in parts)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _pc_status_is(value, zh):
    if value == zh:
        return True
    return value in {"完成": ("Done",), "受阻": ("Blocked",)}.get(zh, ())


def _pc_read_json(path, default):
    """读一个 JSON 文件：缺失算正常空数据；读不了/坏 JSON 明确报错（用于标明数据过期）。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return default, True, ""
    except (OSError, UnicodeDecodeError) as e:
        return default, False, _t("读取失败：{}", e)
    try:
        data = json.loads(text)
    except (ValueError, UnicodeDecodeError) as e:
        return default, False, _t("读取失败：{}", e)
    return data, True, ""


def _pc_project_refs():
    if not MULTI:
        return [{"name": _project() or "", "title": _project() or "", "dir": _home(), "meta": {}}]
    try:
        active = projects.active()
    except Exception:
        return []
    out = []
    for name, meta in active.items():
        try:
            pdir = projects.project_dir(name)
        except Exception:
            continue
        out.append({"name": name, "title": (meta or {}).get("title") or name,
                    "dir": pdir, "meta": meta or {}})
    return out


def _pc_instance(agent, name):
    a = agent if isinstance(agent, dict) else {}
    sid = a.get("session_id")
    if sid:
        return str(sid)
    launched = a.get("launched_at")
    if launched:
        return f"{name}@{launched}"
    return str(name or "")


def _pc_first_line(text, limit=160):
    s = str(text or "").strip()
    if not s:
        return ""
    line = next((x.strip() for x in s.splitlines() if x.strip()), "")
    return line[:limit]


_PC_REDACT = (
    (re.compile(r"(?i)(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{6,}"), "***"),
    (re.compile(r"(?i)(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|xox[baprs]-[A-Za-z0-9-]{8,})"), "***"),
    (re.compile(r"(?i)(?<![A-Za-z0-9_])(bearer\s+)[A-Za-z0-9._~+/=-]{6,}"), r"\1***"),
    (re.compile(r"(?i)((?:api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd|authorization)\s*[:=]\s*)[^\s,;\"']{3,}"), r"\1***"),
    (re.compile(r"(?i)((?:--?(?:token|api-key|password|secret))\s+)\S+"), r"\1***"),
)


def _pc_redact_secrets(value):
    s = str(value or "")
    for rx, repl in _PC_REDACT:
        s = rx.sub(repl, s)
    return s


def _pc_sanitize_text(value, limit=160):
    """列表只下发脱敏后的单行摘要：去控制符/ANSI、遮常见密钥、限长。"""
    s = str(value or "")
    s = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", s)
    s = _pc_redact_secrets(s)
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    limit = max(16, int(limit or 160))
    return (s[: limit - 1] + "…") if len(s) > limit else s


def _pc_clip_text(value, limit=4000):
    s = _pc_redact_secrets(value)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _pc_note_parts(note):
    s = str(note or "")
    m = re.match(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)\s+([^:：]+?)\s*[:：]\s*(.*)$", s)
    if m:
        return m.group(1).replace("T", " "), m.group(2), m.group(3)
    return "", "", s


def _pc_task_round(t):
    for key in ("delivery_round", "snapshot_gen", "round"):
        try:
            n = int((t or {}).get(key))
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    vals = []
    for r in (t or {}).get("reviews") or []:
        if not isinstance(r, dict):
            continue
        for key in ("round", "gen"):
            try:
                n = int(r.get(key))
                if n > 0:
                    vals.append(n)
            except (TypeError, ValueError):
                pass
    return max(vals) if vals else 1


def _pc_delivered_round(t):
    for key in ("delivery_round", "snapshot_gen"):
        try:
            n = int((t or {}).get(key))
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    return 1 if (t or {}).get("done_ts") else 0


def _pc_review_round(r):
    for key in ("round", "gen"):
        try:
            n = int((r or {}).get(key))
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    return 1


def _pc_review_authorized(t, r, project, project_boss="", chief_boss=""):
    if not isinstance(r, dict):
        return False
    reviewer = str(r.get("reviewer") or "").strip()
    owner = str((t or {}).get("owner") or "").strip()
    if not reviewer:
        return False
    rp = str(r.get("reviewer_project") or "")
    if owner and (rp, reviewer) == (project, owner):
        return False
    role = str(r.get("reviewer_role") or "").strip().lower()
    if role:
        if role == "user":
            return True
        if role == "boss":
            return rp == project if rp else reviewer == project_boss
        if role == "chief":
            return rp == "hq" if rp else reviewer == chief_boss
        return False
    if reviewer in ("我", "终端"):
        return True
    if owner and reviewer == owner and (not rp or rp == project):
        return False
    if project_boss and reviewer == project_boss and rp in ("", project):
        return True
    if chief_boss and reviewer == chief_boss and rp in ("", "hq"):
        return True
    return False


def _pc_snapshot_info(t, state_dir, rnd):
    meta = (t or {}).get("delivery_snapshot")
    info = {"present": False, "missing": False, "mode": "", "gen": rnd, "ts": "",
            "error": "", "notice": "", "file": "", "diff_chars": 0, "truncated": False}
    if not isinstance(meta, dict):
        info["missing"] = True
        info["error"] = _t("本轮没有保存交付快照，不能显示当前目录代替")
        return info
    try:
        gen = int(meta.get("gen") or rnd)
        if gen <= 0:
            gen = rnd
    except (TypeError, ValueError):
        gen = rnd
    info["gen"] = gen
    info["mode"] = str(meta.get("mode") or "")
    info["ts"] = str(meta.get("ts") or "")
    info["diff_chars"] = int(meta.get("diff_chars") or 0)
    info["truncated"] = bool(meta.get("snapshot_truncated"))
    if meta.get("mode") == "error":
        info["missing"] = True
        info["error"] = str(meta.get("error") or _t("任务交付快照文件缺失或损坏，无法读取固定差异"))
        return info
    path = state_dir / "task_snapshots" / f"{(t or {}).get('id')}-r{gen}.json"
    try:
        if not path.is_file():
            info["missing"] = True
            info["error"] = _t("任务交付快照文件缺失或损坏，无法读取固定差异")
            return info
    except OSError:
        info["missing"] = True
        info["error"] = _t("任务交付快照文件缺失或损坏，无法读取固定差异")
        return info
    info["present"] = True
    info["file"] = f"state/task_snapshots/{path.name}"
    if meta.get("notice"):
        info["notice"] = str(meta.get("notice") or "")
    return info


def _pc_item_id(category, project, *parts):
    return _pc_hash(category, project, *parts)


def _pc_mark_stale(item, err, now):
    x = dict(item)
    x["stale"] = True
    x["actions_disabled"] = True
    x["can_act"] = False
    x["source_error"] = str(err or "")
    if x.get("first_seen"):
        x["waiting_sec"] = max(0, int(now - float(x.get("first_seen") or now)))
    return x


def _pc_prev_items(prev, category, project=None, failure_kind=None):
    if not isinstance(prev, dict):
        return []
    rows = prev.get("pending")
    if not isinstance(rows, list):
        rows = prev.get("items") if isinstance(prev.get("items"), list) else []
    out = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        if it.get("category") != category:
            continue
        if project is not None and str(it.get("project") or "") != str(project):
            continue
        if failure_kind is not None and str(it.get("failure_kind") or "") != str(failure_kind):
            continue
        out.append(dict(it))
    return out


def _pc_delivery_scan():
    """一次只读扫描活动项目的 inbox：
    返回 (failed, known_mids, verified_projects)。只有目录、全部 *.jsonl 文件和每一行都读取解析成功的项目
    才进入 verified；坏字节/无权限/坏行/目录读失败的项目不进入，其结案登记清理时原样保留。"""
    failed, known_mids, verified = {}, set(), set()
    for ref in _pc_project_refs():
        pname = ref["name"]
        inbox_dir = ref["dir"] / "inbox"
        ok = True
        try:
            names = sorted(n for n in os.listdir(inbox_dir) if n.endswith(".jsonl"))
        except FileNotFoundError:
            names = []
        except OSError:
            ok, names = False, []
        pfailed, pknown = {}, set()
        if ok:
            for fn in names:
                p = inbox_dir / fn
                rows, bad, err = _jsonl_file_cached(p)
                if err:
                    ok = False
                    break
                if bad:
                    ok = False
                    break
                for e in rows:
                    mid = str(e.get("id") or "").strip()
                    if mid:
                        pknown.add((pname, mid))
                    if e.get("status") != "failed" or not mid:
                        continue
                    iid = _pc_item_id("failed", pname, "delivery", mid)
                    to = str(e.get("to") or p.stem)
                    first_seen = (_pc_parse_ts(e.get("last_error_ts")) or _pc_parse_ts(e.get("ts"))
                                  or _pc_parse_ts(e.get("delivered_ts")) or time.time())
                    reason = str(e.get("last_error") or "").strip() or _t("失败")
                    pfailed[(pname, iid)] = {
                        "project": pname, "id": iid, "message_id": mid,
                        "dedupe_key": f"failed|{pname}|delivery|{mid}", "failure_kind": "delivery",
                        "reason": _pc_sanitize_text(reason, 240),
                        "summary": _pc_sanitize_text(e.get("text") or reason, 160) or _t("失败"),
                        "title": to, "first_seen": first_seen, "to": to,
                    }
        if ok:
            failed.update(pfailed)
            known_mids.update(pknown)
            verified.add(pname)
    return failed, known_mids, verified


def _pc_delivery_failed_index():
    """兼容入口：仍 failed 的投递消息索引（内部复用一次扫描）。"""
    return _pc_delivery_scan()[0]


def _pc_register_closed_failure(ledger, rec):
    """公用结案登记：同项目+id 已有登记不重复写；返回是否新增。"""
    closed = ledger.get("closed_failures") if isinstance(ledger.get("closed_failures"), list) else []
    closed = [dict(x) for x in closed if isinstance(x, dict)]
    proj = str(rec.get("project") or "")
    eid = str(rec.get("id") or "")
    if any(str(x.get("project") or "") == proj and str(x.get("id") or "") == eid for x in closed):
        ledger["closed_failures"] = closed
        return False
    closed.append(dict(rec))
    ledger["closed_failures"] = closed
    return True


def _pc_trim_closed_failures(closed):
    """保留原消息仍在且仍是 failed 的登记；只清理已验证可读项目里原消息已不存在的，其余按 200 条截断。
    项目不在活动列表，或收件箱目录/文件/行读不成功时，该项目的登记原样保留且不参与截断。"""
    rows = [x for x in (closed or []) if isinstance(x, dict)]
    if not rows:
        return []
    active, known_mids, verified = _pc_delivery_scan()
    active_keys = set(active.keys())
    active_mids = {(str(v.get("project") or ""), str(v.get("message_id") or "")) for v in active.values()}
    active_idx, protected_idx, other_idx = [], [], []
    for i, x in enumerate(rows):
        proj = str(x.get("project") or "")
        eid = str(x.get("id") or "")
        dk = str(x.get("dedupe_key") or "")
        mid = dk.split("|", 3)[3] if dk.startswith(f"failed|{proj}|delivery|") else ""
        is_delivery = (str(x.get("failure_kind") or "") == "delivery"
                       or dk.startswith(f"failed|{proj}|delivery|"))
        if (proj, eid) in active_keys or (mid and (proj, mid) in active_mids):
            active_idx.append(i)
        elif proj not in verified:
            protected_idx.append(i)
        elif is_delivery:
            if (mid and (proj, mid) in known_mids) or ((proj, eid) in known_mids):
                other_idx.append(i)
            continue
        else:
            other_idx.append(i)
    room = max(0, 200 - len(active_idx))
    keep = set(active_idx) | set(protected_idx)
    if room and other_idx:
        keep.update(other_idx[-room:])
    return [x for i, x in enumerate(rows) if i in keep]


def _pc_ledger_path():
    return _ui_state_base() / "state" / "pending_center.json"


def _pc_ledger_load():
    data, ok, _err = _pc_read_json(_pc_ledger_path(), {})
    return data if isinstance(data, dict) else {}


def _pc_save_ledger(data):
    p = _pc_ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, p)


def invalidate_pending_center_cache():
    with _PENDING_CENTER_LOCK:
        _PENDING_CENTER_CACHE["ts"] = 0.0
        _PENDING_CENTER_CACHE["ver"] = int(_PENDING_CENTER_CACHE.get("ver") or 0) + 1


def pending_center_cached(ttl=2.0):
    with _PENDING_CENTER_LOCK:
        now = time.time()
        if now - float(_PENDING_CENTER_CACHE.get("ts") or 0) < ttl and isinstance(_PENDING_CENTER_CACHE.get("data"), dict):
            return _PENDING_CENTER_CACHE["data"]
    with _PENDING_CENTER_SCAN_LOCK:
        with _PENDING_CENTER_LOCK:
            now = time.time()
            if now - float(_PENDING_CENTER_CACHE.get("ts") or 0) < ttl and isinstance(_PENDING_CENTER_CACHE.get("data"), dict):
                return _PENDING_CENTER_CACHE["data"]
            ver = int(_PENDING_CENTER_CACHE.get("ver") or 0)
        data = pending_center_items()
        with _PENDING_CENTER_LOCK:
            if int(_PENDING_CENTER_CACHE.get("ver") or 0) == ver:
                _PENDING_CENTER_CACHE["ts"] = time.time()
                _PENDING_CENTER_CACHE["data"] = data
        return data


def _pc_source_status(ok, errors):
    errs = [str(x) for x in errors if x]
    return {"ok": bool(ok), "stale": not bool(ok), "error": "；".join(errs)}


def pending_center_items(now=None):
    """聚合五类待处理事项：授权/验收/阻塞/额度/失败；全部只读，不写业务状态。
    合并键以项目 + 类型 + 业务轮次/实例为前缀；来源读失败时保留上次结果并标 stale。"""
    now = time.time() if now is None else float(now)
    with _PENDING_CENTER_LOCK:
        prev = _PENDING_CENTER_CACHE.get("data")
    refs = _pc_project_refs()
    ctx_by = {}
    tasks_errors, agents_errors = {}, {}
    chief_boss = ""
    for ref in refs:
        pname, pdir = ref["name"], ref["dir"]
        ad, aok, aerr = _pc_read_json(pdir / "agents.json", {"boss": "", "agents": {}})
        agents = ad.get("agents") if isinstance(ad, dict) and isinstance(ad.get("agents"), dict) else {}
        boss = str(ad.get("boss") or "") if isinstance(ad, dict) else ""
        boss_since = _pc_parse_ts(ad.get("boss_since")) if isinstance(ad, dict) else 0.0
        ctx_by[pname] = {"ref": ref, "agents": agents, "boss": boss, "boss_since": boss_since,
                         "agents_ok": aok, "agents_err": aerr}
        if not aok:
            agents_errors[pname] = aerr
        if MULTI and pname == "hq" and boss:
            chief_boss = boss
        td, tok, terr = _pc_read_json(pdir / "tasks.json", {"items": []})
        tasks = td.get("items") if isinstance(td, dict) and isinstance(td.get("items"), list) else []
        ctx_by[pname]["tasks"] = tasks
        ctx_by[pname]["tasks_ok"] = tok
        ctx_by[pname]["tasks_err"] = terr
        if not tok:
            tasks_errors[pname] = terr
    if not MULTI:
        for c in ctx_by.values():
            if c.get("boss"):
                chief_boss = ""

    # 1) 授权：复用现有扫描与缓存
    ask_err = ""
    try:
        raw_asks = pending_cached()
        if raw_asks is None:
            raise RuntimeError(_t("读取失败：{}", "pending"))
        if not isinstance(raw_asks, list):
            raw_asks = list(raw_asks)
        scan_errs = list(_PENDING_SCAN_ERRORS or [])
        if scan_errs:
            ask_err = "；".join(scan_errs)
    except Exception as e:
        ask_err = str(e)
        raw_asks = []
    ask_items = []
    active_ask_keys = set()
    if not ask_err:
        new_seen = {}
        with _PENDING_CENTER_LOCK:
            seen_snapshot = dict(_PENDING_CENTER_STATE.get("ask") or {})
            occ_counter = int(_PENDING_CENTER_STATE.get("ask_occ") or 0)
        for raw in raw_asks:
            if not isinstance(raw, dict) or raw.get("menu"):
                continue
            project = str(raw.get("project") or "")
            name = str(raw.get("name") or "")
            if not name:
                continue
            ctx = ctx_by.get(project) or {}
            a = (ctx.get("agents") or {}).get(name) or {}
            instance = _pc_instance(a, name)
            ask_sig = str(raw.get("ask_sig") or "") or hubstate.dialog_id(str(raw.get("ask_text") or ""))
            key = (project, instance, ask_sig)
            active_ask_keys.add(key)
            rec = seen_snapshot.get(key)
            if not isinstance(rec, dict):
                occ_counter += 1
                rec = {"first_seen": now, "occ": occ_counter}
            rec = {"first_seen": float(rec.get("first_seen") or now),
                   "occ": int(rec.get("occ") or occ_counter), "seen_ts": now}
            new_seen[key] = rec
            first_seen = rec["first_seen"]
            reason = str(raw.get("reason") or raw.get("ask_text") or "")
            label = str(raw.get("label") or "")
            title = label or name
            item = {
                "id": _pc_item_id("ask", project, instance, ask_sig, rec["occ"]),
                "category": "ask", "kind": raw.get("kind") or a.get("kind") or "", "type": "ask",
                "project": project,
                "project_title": str((ctx.get("ref") or {}).get("title") or project),
                "object_type": "session", "object_id": instance,
                "name": name, "label": _pc_redact_secrets(label), "title": _pc_redact_secrets(title),
                "session_instance": instance,
                "reason": _pc_sanitize_text(reason, 240), "summary": _pc_sanitize_text(reason, 160) or _t("等你确认"),
                "ask_text": _pc_clip_text(raw.get("ask_text") or ""),
                "ask_choice": raw.get("ask_choice") or "",
                "ask_sig": ask_sig,
                "ask_raw_sig": str(raw.get("ask_raw_sig") or ""),
                "session_kind": raw.get("kind") or a.get("kind") or "",
                "kind_name": raw.get("kind") or a.get("kind") or "",
                "action": raw.get("action") or "ask_user",
                "risk": raw.get("risk") or "medium",
                "first_seen": first_seen,
                "waiting_since": _pc_iso(first_seen),
                "waiting_sec": max(0, int(now - first_seen)),
                "next_step": _t("等你确认"),
                "dedupe_key": f"ask|{project}|{instance}|{ask_sig}|{rec['occ']}",
                "occurrence": rec["occ"],
                "menu": False,
                "stale": False, "actions_disabled": False, "can_act": True,
                "locate": {"project": project, "type": "session", "name": name,
                           "session_instance": instance},
            }
            ask_items.append(item)
        with _PENDING_CENTER_LOCK:
            _PENDING_CENTER_STATE["ask"] = new_seen
            _PENDING_CENTER_STATE["ask_occ"] = occ_counter
    else:
        ask_items = [_pc_mark_stale(x, ask_err, now)
                     for x in _pc_prev_items(prev, "ask")]

    # 2) 任务类：验收 / 阻塞
    review_items, blocked_items = [], []
    review_failed, blocked_failed = {}, {}
    blocked_track = {}
    for ref in refs:
        pname = ref["name"]
        ctx = ctx_by.get(pname) or {}
        if not ctx.get("tasks_ok", True):
            err = ctx.get("tasks_err") or _tasks_err_text()
            review_failed[pname] = err
            blocked_failed[pname] = err
            continue
        agents = ctx.get("agents") or {}
        boss = ctx.get("boss") or ""
        boss_since = ctx.get("boss_since") or 0.0
        for t in ctx.get("tasks") or []:
            if not isinstance(t, dict):
                continue
            tid = t.get("id")
            if tid is None:
                continue
            owner = str(t.get("owner") or "")
            owner_agent = agents.get(owner) or {}
            owner_label = str(owner_agent.get("label") or owner)
            title = str(t.get("title") or f"#{tid}")
            notes = [str(x) for x in (t.get("notes") or []) if isinstance(x, (str, int, float))]
            # --- 验收 ---
            if _pc_status_is(t.get("status"), "完成"):
                rnd = _pc_delivered_round(t)
                if rnd > 0:
                    reviews = t.get("reviews") if isinstance(t.get("reviews"), list) else []
                    cur = [r for r in reviews if isinstance(r, dict) and _pc_review_round(r) == rnd]
                    latest = cur[-1] if cur else None
                    done_ts = _pc_parse_ts(t.get("done_ts"))
                    if not done_ts:
                        note_ts = [_pc_parse_ts(_pc_note_parts(n)[0]) for n in notes]
                        done_ts = max([x for x in note_ts if x] or [0.0])
                    accepted = bool(latest and str(latest.get("verdict") or "").lower() == "accept"
                                    and _pc_review_authorized(t, latest, pname, boss, chief_boss))
                    reworked = bool(latest and str(latest.get("verdict") or "").lower() == "rework"
                                    and _pc_review_authorized(t, latest, pname, boss, chief_boss))
                    # A4 历史兼容：冻结的 legacy 结论；旧任务没有 reviews 字段时才看备注文字
                    if not accepted and not reworked and not latest:
                        legacy = t.get("legacy")
                        if isinstance(legacy, dict) and int(legacy.get("round") or 1) == rnd:
                            if legacy.get("accepted") or legacy.get("needs_accept") is False:
                                accepted = True
                    if "reviews" not in t and not accepted and not reworked:
                        for n in reversed(notes):
                            _ts_s, who, body = _pc_note_parts(n)
                            if re.search(r"验收通过", body) or re.search(
                                    r"\bACCEPTED\b(?!\s*\?)", body):
                                if who != owner or (boss and who == boss):
                                    accepted = True
                                    break
                            if re.search(r"返工[：:]|(?:\bREWORK\b)\s*[:：]", body):
                                if (who != owner or (boss and who == boss)) and (
                                        not done_ts or _pc_parse_ts(_ts_s) >= done_ts):
                                    reworked = True
                                    break
                    if accepted or reworked:
                        continue
                    if boss_since and done_ts and done_ts < boss_since:
                        continue
                    first_seen = done_ts or _pc_parse_ts(t.get("created")) or now
                    snap = _pc_snapshot_info(t, ref["dir"] / "state", rnd)
                    delivery_note = ""
                    for n in reversed(notes):
                        ts_s, who, body = _pc_note_parts(n)
                        if body.strip():
                            delivery_note = body.strip()
                            break
                    safe_reviews = []
                    for r in cur:
                        safe_reviews.append({
                            "round": _pc_review_round(r),
                            "gen": r.get("gen") if r.get("gen") is not None else _pc_review_round(r),
                            "reviewer": str(r.get("reviewer") or ""),
                            "reviewer_project": str(r.get("reviewer_project") or ""),
                            "reviewer_role": str(r.get("reviewer_role") or ""),
                            "verdict": str(r.get("verdict") or ""),
                            "reason": _pc_sanitize_text(r.get("reason") or "", 200),
                            "ts": str(r.get("ts") or ""),
                            "authorized": _pc_review_authorized(t, r, pname, boss, chief_boss),
                        })
                    item = {
                        "id": _pc_item_id("review", pname, str(tid), str(rnd)),
                        "category": "review", "kind": "review", "type": "review",
                        "project": pname, "project_title": ref["title"],
                        "object_type": "task", "object_id": str(tid),
                        "task_id": tid, "round": rnd,
                        "title": _pc_redact_secrets(title), "owner": owner, "owner_label": owner_label,
                        "reason": _t("待验收"),
                        "summary": _pc_sanitize_text(delivery_note, 160) or _t("待验收"),
                        "first_seen": first_seen, "waiting_since": _pc_iso(first_seen),
                        "waiting_sec": max(0, int(now - first_seen)),
                        "next_step": _t("验收"),
                        "done_ts": str(t.get("done_ts") or ""),
                        "snapshot": snap, "snapshot_missing": bool(snap.get("missing")),
                        "reviews": safe_reviews, "review_record": safe_reviews[-1] if safe_reviews else None,
                        "notes": [_pc_sanitize_text(n, 160) for n in notes[-5:]],
                        "dedupe_key": f"review|{pname}|{tid}|{rnd}",
                        "stale": False, "actions_disabled": False, "can_act": True,
                        "locate": {"project": pname, "type": "task", "task_id": tid,
                                   "round": rnd, "category": "review"},
                    }
                    if not snap.get("present"):
                        item["snapshot_error"] = snap.get("error") or ""
                    review_items.append(item)
            # --- 阻塞 ---
            if _pc_status_is(t.get("status"), "受阻"):
                explicit_raw = ""
                explicit_ts = 0.0
                for key in ("blocked_since", "blocked_at", "blocked_ts", "blocked_on"):
                    if t.get(key):
                        explicit_raw = str(t.get(key))
                        explicit_ts = _pc_parse_ts(t.get(key))
                        break
                if not explicit_ts and isinstance(t.get("blocked"), dict):
                    b = t.get("blocked") or {}
                    raw_b = b.get("since") or b.get("ts") or b.get("at") or ""
                    explicit_raw, explicit_ts = str(raw_b), _pc_parse_ts(raw_b)
                elif not explicit_ts and isinstance(t.get("blocked"), str):
                    explicit_raw, explicit_ts = str(t.get("blocked")), _pc_parse_ts(t.get("blocked"))
                tkey = (pname, str(tid))
                tracked = _PENDING_CENTER_STATE.get("blocked", {}).get(tkey)
                note_ts = [_pc_parse_ts(_pc_note_parts(n)[0]) for n in notes]
                last_note_ts = max([x for x in note_ts if x] or [0.0])
                entry_ts = float(tracked or explicit_ts or last_note_ts or now)
                blocked_track[tkey] = entry_ts
                entry_token = explicit_raw or str(entry_ts)
                last_note_body = ""
                for n in reversed(notes):
                    _ts, _who, body = _pc_note_parts(n)
                    if body.strip():
                        last_note_body = body.strip()
                        break
                reason = str(t.get("blocked_reason") or t.get("block_reason") or "").strip() or last_note_body or title
                item = {
                    "id": _pc_item_id("blocked", pname, str(tid), entry_token),
                    "category": "blocked", "kind": "blocked", "type": "blocked",
                    "project": pname, "project_title": ref["title"],
                    "object_type": "task", "object_id": str(tid),
                    "task_id": tid, "round": _pc_task_round(t),
                    "title": _pc_redact_secrets(title), "owner": owner, "owner_label": owner_label,
                    "reason": _pc_sanitize_text(reason, 240), "summary": _pc_sanitize_text(reason, 160),
                    "first_seen": entry_ts, "waiting_since": _pc_iso(entry_ts),
                    "waiting_sec": max(0, int(now - entry_ts)),
                    "next_step": _t("受阻"),
                    "notes": [_pc_sanitize_text(n, 160) for n in notes[-5:]],
                    "blocked_at": _pc_iso(entry_ts),
                    "dedupe_key": f"blocked|{pname}|{tid}|{entry_token}",
                    "stale": False, "actions_disabled": False, "can_act": True,
                    "locate": {"project": pname, "type": "task", "task_id": tid,
                               "round": _pc_task_round(t), "category": "blocked"},
                }
                blocked_items.append(item)
    # 清理不再阻塞的任务跟踪；只在任务读取成功的项目上清理
    with _PENDING_CENTER_LOCK:
        old_track = dict(_PENDING_CENTER_STATE.get("blocked") or {})
        merged_track = dict(old_track)
        for key, ts in blocked_track.items():
            merged_track[key] = ts
        ok_projects = {p for p, c in ctx_by.items() if c.get("tasks_ok", True)}
        for (p, _tid) in list(merged_track):
            if p in ok_projects and (p, _tid) not in blocked_track:
                merged_track.pop((p, _tid), None)
        _PENDING_CENTER_STATE["blocked"] = merged_track
    if review_failed:
        for pname, err in review_failed.items():
            review_items.extend(_pc_mark_stale(x, err, now)
                                for x in _pc_prev_items(prev, "review", pname))
    if blocked_failed:
        for pname, err in blocked_failed.items():
            blocked_items.extend(_pc_mark_stale(x, err, now)
                                 for x in _pc_prev_items(prev, "blocked", pname))

    # 3) 额度
    quota_items = []
    quota_failed = {}
    for ref in refs:
        pname = ref["name"]
        ctx = ctx_by.get(pname) or {}
        if not ctx.get("agents_ok", True):
            quota_failed[pname] = ctx.get("agents_err") or _t("读取失败")
            continue
        state_dir = ref["dir"] / "state"
        for n, a in (ctx.get("agents") or {}).items():
            if not isinstance(a, dict):
                continue
            try:
                prov_id = a.get("provider") or {"claude": "claude", "ollama": "ollama", "agy": "agy", "codex": "codex"}.get(a.get("kind"), "")
                prov = provider_config(prov_id) if prov_id else {}
                family = (hubquota.model_family(a.get("model"), prov.get("model_families") or {})
                          if prov.get("quota_by_model") else None)
                context = quota_context_for_agent(a, prov, prov_id)
                qi = hubquota.quota_info(state_dir, n, family=family, context=context) or {}
                raw_q_path = state_dir / f"{n}.quota.json"
                raw_q, raw_ok, raw_err = _pc_read_json(raw_q_path, {})
                if not raw_ok:
                    raise RuntimeError(raw_err)
                if not isinstance(raw_q, dict):
                    raw_q = {}
            except Exception as e:
                quota_failed[pname] = str(e)
                continue
            if qi.get("maybe_recovered") or raw_q.get("usage_recovered"):
                continue
            # 家族/上下文不匹配的旧周期不算当前限制
            raw_family = raw_q.get("family")
            if family and raw_family and raw_family != family:
                continue
            if family and raw_q.get("family_ignored_for") == family:
                continue
            raw_context = raw_q.get("context")
            if context and raw_context and raw_context != context:
                continue
            if context and raw_q.get("context_ignored_for") == context:
                continue
            hook_q = None
            if not qi and not raw_q:
                try:
                    st_data = hubstate.read_state_file(state_dir, n)
                    if isinstance(st_data, dict):
                        st_name = str(st_data.get("state") or "").lower()
                        detail = str(st_data.get("detail") or st_data.get("error") or "").lower()
                        if (st_name in ("quota", "rate_limit")
                                or (st_name == "off" and ("rate_limit" in detail or "quota" in detail))):
                            hook_q = st_data
                except Exception:
                    hook_q = None
            if not qi and not raw_q and not hook_q:
                continue
            instance = _pc_instance(a, n)
            first_seen = (_pc_parse_ts(qi.get("first_seen")) or _pc_parse_ts(raw_q.get("first_seen"))
                          or _pc_parse_ts((hook_q or {}).get("since")))
            if not first_seen:
                try:
                    first_seen = raw_q_path.stat().st_mtime if raw_q_path.exists() else now
                except OSError:
                    first_seen = now
            fam_label = str(family or qi.get("family") or raw_q.get("family") or prov_id or "")
            cycle_raw = raw_q.get("first_seen") or qi.get("first_seen") or (hook_q or {}).get("since") or first_seen
            try:
                cycle = f"{float(cycle_raw):.3f}"
            except (TypeError, ValueError):
                cycle = str(cycle_raw)
            reset_at = qi.get("reset_at") if qi.get("reset_at") is not None else raw_q.get("reset_at")
            try:
                reset_at = float(reset_at) if reset_at not in (None, "") else None
            except (TypeError, ValueError):
                reset_at = None
            needs_recheck = bool(qi.get("recovering")) or bool(reset_at and now >= reset_at)
            try:
                auto_resume = hubquota.auto_resume_enabled(state_dir, n)
            except Exception:
                auto_resume = qi.get("auto_resume", raw_q.get("auto_resume", True))
            if isinstance(qi.get("auto_resume"), bool):
                auto_resume = qi["auto_resume"]
            reason = _t("额度预计已恢复，等待复核") if needs_recheck else _t("额度用完")
            label = str(a.get("label") or "")
            corr = (raw_q.get("correlation_id") or raw_q.get("quota_correlation_id")
                    or raw_q.get("quota_id") or "")
            item = {
                "id": _pc_item_id("quota", pname, instance, fam_label, cycle),
                "category": "quota", "kind": "quota", "type": "quota",
                "project": pname, "project_title": ref["title"],
                "object_type": "session", "object_id": instance,
                "name": n, "label": label, "title": label or n,
                "session_instance": instance,
                "reason": reason, "summary": reason,
                "first_seen": first_seen, "waiting_since": _pc_iso(first_seen),
                "waiting_sec": max(0, int(now - first_seen)),
                "next_step": _t("额度"),
                "quota_family": fam_label, "family": fam_label, "cycle": cycle,
                "reset_at": reset_at,
                "needs_recheck": needs_recheck, "recovering": bool(qi.get("recovering")),
                "auto_resume": bool(auto_resume),
                "resume_skipped": qi.get("resume_skipped") or raw_q.get("resume_skipped"),
                "resume_failed": qi.get("resume_failed") or raw_q.get("resume_failed"),
                "resume_exhausted": bool(qi.get("resume_exhausted") or raw_q.get("resume_exhausted")),
                "resume_task_id": qi.get("resume_task_id") or raw_q.get("resume_task_id"),
                "correlation_id": str(corr or ""),
                "dedupe_key": f"quota|{pname}|{instance}|{fam_label}|{cycle}",
                "stale": False, "actions_disabled": False, "can_act": True,
                "locate": {"project": pname, "type": "session", "name": n,
                           "session_instance": instance, "quota_family": fam_label},
            }
            quota_items.append(item)
    if quota_failed:
        for pname, err in quota_failed.items():
            quota_items = [x for x in quota_items if str(x.get("project") or "") != pname]
            quota_items.extend(_pc_mark_stale(x, err, now)
                               for x in _pc_prev_items(prev, "quota", pname))

    # 4) 失败：投递消息 / 启动尝试组 / 备份批次
    ledger = _pc_ledger_load()
    closed_raw = ledger.get("closed_failures") if isinstance(ledger.get("closed_failures"), list) else []
    closed_pairs = set()
    closed_history = []
    for x in closed_raw:
        if not isinstance(x, dict):
            continue
        closed_pairs.add((str(x.get("project") or ""), str(x.get("id") or "")))
        if x.get("dedupe_key"):
            closed_pairs.add((str(x.get("project") or ""), str(x.get("dedupe_key"))))
        closed_history.append(dict(x))
    failed_items = []
    fail_failed = {"delivery": {}, "start": {}, "backup": {}}
    for ref in refs:
        pname = ref["name"]
        ctx = ctx_by.get(pname) or {}
        state_dir = ref["dir"] / "state"
        # 投递失败
        try:
            inbox_dir = ref["dir"] / "inbox"
            if inbox_dir.is_dir():
                for p in sorted(inbox_dir.glob("*.jsonl")):
                    rows, bad, err = _jsonl_file_cached(p)
                    if err:
                        raise RuntimeError(_t("读取失败：{}", err))
                    if bad:
                        raise RuntimeError(_t("读取失败：{}", p.name))
                    for e in rows:
                        if e.get("status") != "failed":
                            continue
                        mid = str(e.get("id") or "").strip()
                        if not mid:
                            continue
                        key = f"failed|{pname}|delivery|{mid}"
                        iid = _pc_item_id("failed", pname, "delivery", mid)
                        if ((pname, mid) in closed_pairs or (pname, key) in closed_pairs
                                or (pname, iid) in closed_pairs):
                            continue
                        to = str(e.get("to") or p.stem)
                        first_seen = (_pc_parse_ts(e.get("last_error_ts")) or _pc_parse_ts(e.get("ts"))
                                      or _pc_parse_ts(e.get("delivered_ts")) or now)
                        reason = str(e.get("last_error") or "").strip() or _t("失败")
                        item = {
                            "id": _pc_item_id("failed", pname, "delivery", mid),
                            "category": "failed", "kind": "failed", "type": "failed",
                            "failure_kind": "delivery",
                            "project": pname, "project_title": ref["title"],
                            "object_type": "queue", "object_id": mid,
                            "name": to, "title": to,
                            "message_id": mid, "from": str(e.get("from") or ""),
                            "to": to,
                            "tries": int(e.get("tries") or 0),
                            "reason": _pc_sanitize_text(reason, 240),
                            "summary": _pc_sanitize_text(e.get("text") or reason, 160) or _t("失败"),
                            "first_seen": first_seen, "waiting_since": _pc_iso(first_seen),
                            "waiting_sec": max(0, int(now - first_seen)),
                            "next_step": _t("失败"),
                            "correlation_id": str(e.get("quota_correlation_id") or e.get("quota_id")
                                                  or e.get("correlation_id") or ""),
                            "dedupe_key": key,
                            "stale": False, "actions_disabled": False, "can_act": True,
                            "locate": {"project": pname, "type": "queue", "name": to,
                                       "message_id": mid},
                        }
                        failed_items.append(item)
        except Exception as exc:
            fail_failed["delivery"][pname] = str(exc)
        # 启动尝试组失败
        try:
            if state_dir.is_dir():
                for p in sorted(state_dir.glob("auto-start-*.json")):
                    d, ok, err = _pc_read_json(p, {})
                    if not ok:
                        raise RuntimeError(err)
                    if not isinstance(d, dict) or not d.get("failed") or d.get("running_seen"):
                        continue
                    name = p.name[len("auto-start-"):-len(".json")]
                    attempt = _pc_parse_ts(d.get("last_attempt")) or _pc_parse_ts(d.get("ts"))
                    if not attempt:
                        try:
                            attempt = p.stat().st_mtime
                        except OSError:
                            attempt = now
                    key = f"failed|{pname}|start|{name}|{attempt:.3f}"
                    iid = _pc_item_id("failed", pname, "start", name, f"{attempt:.3f}")
                    if ((pname, key) in closed_pairs or (pname, iid) in closed_pairs
                            or (pname, f"start-{name}") in closed_pairs):
                        continue
                    reason = str(d.get("last_error") or "").strip() or _t("启动失败")
                    item = {
                        "id": _pc_item_id("failed", pname, "start", name, f"{attempt:.3f}"),
                        "category": "failed", "kind": "failed", "type": "failed",
                        "failure_kind": "start",
                        "project": pname, "project_title": ref["title"],
                        "object_type": "session", "object_id": f"{name}@{attempt:.3f}",
                        "name": name, "title": name,
                        "attempt": attempt, "attempt_group": f"{attempt:.3f}",
                        "reason": _pc_sanitize_text(reason, 240), "summary": _pc_sanitize_text(reason, 160),
                        "first_seen": attempt, "waiting_since": _pc_iso(attempt),
                        "waiting_sec": max(0, int(now - attempt)),
                        "next_step": _t("失败"),
                        "correlation_id": str(d.get("quota_correlation_id") or d.get("quota_id")
                                              or d.get("correlation_id") or ""),
                        "dedupe_key": key,
                        "stale": False, "actions_disabled": False, "can_act": True,
                        "locate": {"project": pname, "type": "session", "name": name,
                                   "attempt": attempt},
                    }
                    failed_items.append(item)
        except Exception as exc:
            fail_failed["start"][pname] = str(exc)
        # 备份批次失败
        try:
            bpath = state_dir / "backup.json"
            bd, bok, berr = _pc_read_json(bpath, {})
            if not bok:
                raise RuntimeError(berr)
            if isinstance(bd, dict) and bd.get("since"):
                since = _pc_parse_ts(bd.get("since")) or _pc_parse_ts(bd.get("ts")) or now
                batch = bd.get("batch") or bd.get("batch_id") or bd.get("since") or f"{since:.3f}"
                key = f"failed|{pname}|backup|{batch}"
                iid = _pc_item_id("failed", pname, "backup", batch)
                if ((pname, key) not in closed_pairs and (pname, batch) not in closed_pairs
                        and (pname, iid) not in closed_pairs):
                    try:
                        interval = max(1, int(hubconfig.load().get("backup_interval_min") or 5)) * 60
                    except (TypeError, ValueError):
                        interval = 300
                    overdue = (now - since) >= 2 * interval
                    reason = str(bd.get("reason") or "").strip() or _t("备份失败：")
                    item = {
                        "id": _pc_item_id("failed", pname, "backup", batch),
                        "category": "failed", "kind": "failed", "type": "failed",
                        "failure_kind": "backup",
                        "project": pname, "project_title": ref["title"],
                        "object_type": "backup", "object_id": str(batch),
                        "name": pname, "title": pname,
                        "batch": str(batch), "count": int(bd.get("count") or 0),
                        "backup_kind": str(bd.get("kind") or ""),
                        "last_success": str(bd.get("last_success") or ""),
                        "overdue": bool(overdue),
                        "reason": _pc_sanitize_text(reason, 240), "summary": _pc_sanitize_text(reason, 160),
                        "first_seen": since, "waiting_since": _pc_iso(since),
                        "waiting_sec": max(0, int(now - since)),
                        "next_step": _t("失败"),
                        "correlation_id": str(bd.get("quota_correlation_id") or bd.get("quota_id")
                                              or bd.get("correlation_id") or ""),
                        "dedupe_key": key,
                        "stale": False, "actions_disabled": False, "can_act": True,
                        "locate": {"project": pname, "type": "backup", "batch": str(batch)},
                    }
                    failed_items.append(item)
        except Exception as exc:
            fail_failed["backup"][pname] = str(exc)
    # 分来源替换失败来源：读取失败时保留上次结果并标 stale
    for fkind in ("delivery", "start", "backup"):
        if not fail_failed[fkind]:
            continue
        keep = [x for x in failed_items if x.get("failure_kind") != fkind]
        for pname, err in fail_failed[fkind].items():
            prev_rows = _pc_prev_items(prev, "failed", pname, failure_kind=fkind)
            stale_rows = [_pc_mark_stale(x, err, now) for x in prev_rows]
            # 同一项目同一子来源只保留去重后的上次结果
            keep = [x for x in keep if not (str(x.get("project") or "") == pname and x.get("failure_kind") == fkind)]
            keep.extend(stale_rows)
        failed_items = keep

    # 明确关联编号：失败挂在对应额度项下，不单独计数
    quota_by_corr = {}
    for q in quota_items:
        for val in (q.get("correlation_id"), q.get("dedupe_key"), q.get("id")):
            if val:
                quota_by_corr[str(val)] = q
    final_failed = []
    attached_ids = set()
    for f in failed_items:
        cid = str(f.get("correlation_id") or "").strip()
        q = quota_by_corr.get(cid) if cid else None
        if q is not None and str(q.get("project") or "") == str(f.get("project") or ""):
            q.setdefault("related_failures", []).append({
                "id": f.get("id"), "failure_kind": f.get("failure_kind"),
                "reason": f.get("reason"), "first_seen": f.get("first_seen"),
                "object_type": f.get("object_type"), "message_id": f.get("message_id"),
                "name": f.get("name"), "stale": bool(f.get("stale")),
            })
            attached_ids.add(f.get("id"))
            continue
        final_failed.append(f)
    failed_items = final_failed

    # 5) 汇报：按任务与轮次归并任务备注，不增加待办数字
    report_items = []
    report_failed = {}
    for ref in refs:
        pname = ref["name"]
        ctx = ctx_by.get(pname) or {}
        if not ctx.get("tasks_ok", True):
            report_failed[pname] = ctx.get("tasks_err") or _t("读取失败")
            continue
        agents = ctx.get("agents") or {}
        for t in ctx.get("tasks") or []:
            if not isinstance(t, dict) or t.get("id") is None:
                continue
            notes = t.get("notes") or []
            entries = []
            for idx, raw_note in enumerate(notes):
                ts_s, who, body = _pc_note_parts(raw_note)
                if not body.strip():
                    continue
                if who in ("系统",):
                    continue
                entries.append({
                    "index": idx, "ts": ts_s or "", "who": who or "",
                    "text": _pc_sanitize_text(body, 200),
                    "link": f"#task-{t.get('id')}-note-{idx}",
                })
            if not entries:
                continue
            rnd = _pc_task_round(t)
            last_ts = max([_pc_parse_ts(x["ts"]) for x in entries] or [0.0])
            owner = str(t.get("owner") or "")
            owner_label = str((agents.get(owner) or {}).get("label") or owner)
            report_items.append({
                "id": _pc_hash("report", pname, str(t.get("id")), str(rnd)),
                "project": pname, "project_title": ref["title"],
                "task_id": t.get("id"), "round": rnd,
                "title": _pc_redact_secrets(t.get("title") or f"#{t.get('id')}"),
                "owner": owner, "owner_label": owner_label,
                "status": str(t.get("status") or ""),
                "entries": entries,
                "updates": len(entries),
                "latest_ts": last_ts, "latest": _pc_sanitize_text(entries[-1]["text"], 160),
                "link": entries[-1]["link"],
                "dedupe_key": f"report|{pname}|{t.get('id')}|{rnd}",
                "stale": False,
            })
    if report_failed:
        prev_reports = (prev or {}).get("reports") if isinstance(prev, dict) else []
        for pname, err in report_failed.items():
            report_items = [r for r in report_items if str(r.get("project") or "") != pname]
            for r in prev_reports or []:
                if isinstance(r, dict) and str(r.get("project") or "") == pname:
                    x = dict(r)
                    x["stale"] = True
                    x["source_error"] = str(err)
                    report_items.append(x)

    # 同一事件重复出现（重复上报/补录/重复队列行）只保留一项：更新次数和最近时间，不重排首次等待
    merged_items = {}
    for it in ask_items + review_items + blocked_items + quota_items + failed_items:
        key = it.get("dedupe_key") or it.get("id")
        if key in merged_items:
            keep = merged_items[key]
            keep["occurrences"] = int(keep.get("occurrences") or 1) + 1
            keep["last_seen"] = max(float(keep.get("last_seen") or keep.get("first_seen") or 0),
                                    float(it.get("first_seen") or keep.get("first_seen") or now))
            if it.get("stale"):
                keep["stale"] = True
                keep["actions_disabled"] = True
                keep["can_act"] = False
            continue
        it["occurrences"] = int(it.get("occurrences") or 1)
        it["last_seen"] = float(it.get("last_seen") or it.get("first_seen") or now)
        merged_items[key] = it
    # 分类排序：授权置顶，同类等待最久在前
    cat_order = {"ask": 0, "review": 1, "blocked": 2, "quota": 3, "failed": 4}
    all_items = list(merged_items.values())
    all_items.sort(key=lambda x: (cat_order.get(x.get("category"), 9),
                                  float(x.get("first_seen") or now),
                                  str(x.get("dedupe_key") or x.get("id") or "")))
    for it in all_items:
        it.setdefault("key", it.get("dedupe_key") or it.get("id"))

    counts = {"ask": 0, "review": 0, "blocked": 0, "quota": 0, "failed": 0}
    for it in all_items:
        c = it.get("category")
        if c in counts:
            counts[c] += 1
    counts["all"] = len(all_items)
    counts["total"] = len(all_items)

    proj_rows = []
    by_proj = {r["name"]: {"name": r["name"], "title": r["title"],
                           "count": 0, "counts": {"ask": 0, "review": 0, "blocked": 0, "quota": 0, "failed": 0}}
               for r in refs}
    for it in all_items:
        pname = str(it.get("project") or "")
        row = by_proj.get(pname)
        if row is None:
            row = {"name": pname, "title": it.get("project_title") or pname,
                   "count": 0, "counts": {"ask": 0, "review": 0, "blocked": 0, "quota": 0, "failed": 0}}
            by_proj[pname] = row
        c = it.get("category")
        if c in row["counts"]:
            row["counts"][c] += 1
            row["count"] += 1
    for r in refs:
        proj_rows.append(by_proj[r["name"]])
    # 项目列表保持 active 顺序
    proj_rows.sort(key=lambda r: [x["name"] for x in refs].index(r["name"]) if r["name"] in [x["name"] for x in refs] else 999)

    sources = {
        "ask": _pc_source_status(not ask_err, [ask_err] if ask_err else []),
        "review": _pc_source_status(not review_failed, list(review_failed.values())),
        "blocked": _pc_source_status(not blocked_failed, list(blocked_failed.values())),
        "quota": _pc_source_status(not quota_failed, list(quota_failed.values())),
        "failed": _pc_source_status(not any(fail_failed.values()),
                                    [e for d in fail_failed.values() for e in d.values()]),
        "reports": _pc_source_status(not report_failed, list(report_failed.values())),
    }
    stale = any(not s["ok"] for s in sources.values())

    # 失败历史：人工结案 + 本次自然消失的失败项（只读聚合不改业务文件）
    history = list(closed_history)
    with _PENDING_CENTER_LOCK:
        mem_hist = list(_PENDING_CENTER_STATE.get("history") or [])
        prev_failed = _pc_prev_items(prev, "failed")
        current_keys = {(str(x.get("project") or ""), str(x.get("id") or "")) for x in failed_items}
        failed_source_ok = {r["name"]: all(r["name"] not in d for d in fail_failed.values()) for r in refs}
        existing_hist_keys = {(str(x.get("project") or ""), str(x.get("id") or ""))
                              for x in history + mem_hist if isinstance(x, dict)}
        for old in prev_failed:
            pname = str(old.get("project") or "")
            oid = str(old.get("id") or "")
            if (pname, oid) in current_keys or not failed_source_ok.get(pname, True):
                continue
            if (pname, oid) in existing_hist_keys:
                continue
            rec = {
                "project": pname, "project_title": old.get("project_title") or pname,
                "id": oid, "dedupe_key": old.get("dedupe_key") or "",
                "category": "failed", "failure_kind": old.get("failure_kind") or "",
                "reason": old.get("reason") or "", "summary": old.get("summary") or "",
                "title": old.get("title") or old.get("name") or "",
                "first_seen": old.get("first_seen"),
                "resolved_at": now, "resolved_iso": _pc_iso(now),
                "resolution": "resolved",
            }
            mem_hist.append(rec)
            existing_hist_keys.add((pname, oid))
        mem_hist = mem_hist[-100:]
        _PENDING_CENTER_STATE["history"] = mem_hist
    seen_hist = set()
    merged_history = []
    for x in history + mem_hist:
        if not isinstance(x, dict):
            continue
        hk = (str(x.get("project") or ""), str(x.get("id") or x.get("dedupe_key") or x.get("reason") or ""), str(x.get("resolution") or "closed"))
        if hk in seen_hist:
            continue
        seen_hist.add(hk)
        merged_history.append(x)
    merged_history.sort(key=lambda x: float(x.get("resolved_at") or x.get("closed_at") or 0), reverse=True)
    merged_history = merged_history[:100]

    data = {
        "items": all_items,
        "pending": all_items,
        "asks": ask_items,
        "counts": counts,
        "categories": dict(counts),
        "total": counts["total"],
        "projects": proj_rows,
        "reports": report_items,
        "report_count": len(report_items),
        "history": merged_history,
        "sources": sources,
        "stale": stale,
        "stale_sources": [k for k, v in sources.items() if not v.get("ok")],
        "generated_at": now,
        "generated_iso": _pc_iso(now),
    }
    with _PENDING_CENTER_LOCK:
        _PENDING_CENTER_CACHE["data"] = data
    return data


def _tasks_err_text():
    return _t("读取失败")


# ---------- 数据接口 ----------
def backup_failure():
    """当前项目最近一次备份失败标记；由 _saver 在实际备份失败时写入。

    面板进程不用自己的写盘测试判断备份盘（launchd/隐私权限会误报）。
    """
    try:
        d = json.loads((_home() / "state" / "backup.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not d.get("since"):
        return None
    try:
        interval = max(1, int(hubconfig.load().get("backup_interval_min") or 5)) * 60
    except (TypeError, ValueError):
        interval = 300
    d["overdue"] = (time.time() - float(d.get("since") or 0)) >= 2 * interval
    return d


# ---------- 可暂停大总管 / 用户收件箱（与 hub 共用 state 路径与锁） ----------
def _ui_state_base():
    return projects.ROOT if MULTI else _home()


def _ui_user_inbox_lock():
    p = _ui_state_base() / "state" / ".user_inbox.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def _ui_prune_user_inbox(items, keep_read=200):
    """保留全部未读；已读只留最近 keep_read 条。"""
    items = list(items or [])
    read_idx = [i for i, e in enumerate(items) if e.get("read")]
    if len(read_idx) <= keep_read:
        return items
    keep = set(read_idx[-keep_read:])
    keep.update(i for i, e in enumerate(items) if not e.get("read"))
    return [e for i, e in enumerate(items) if i in keep]


def _ui_user_inbox_items():
    p = _ui_state_base() / "state" / "user_inbox.json"
    d = load(p, {"items": []})
    if isinstance(d, list):
        return d
    if isinstance(d, dict) and isinstance(d.get("items"), list):
        return d["items"]
    return []


def _ui_user_inbox_save_locked(items):
    p = _ui_state_base() / "state" / "user_inbox.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    data = {"items": _ui_prune_user_inbox(items)}
    with open(tmp, "w") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush(); os.fsync(out.fileno())
    os.replace(tmp, p)
    return data["items"]


def _user_inbox_shown(x):
    """项目和会话名跟着核实过的发件人走：文件里另存的那两项会话也改得了，不能信。"""
    who = _shown_from(x, "hq")
    proj, slash, name = who.rpartition("/")
    if slash or who == hubstate.UNVERIFIED:
        return dict(x, **{"from": who, "project": proj, "session": name if slash else ""})
    return dict(x, **{"from": who})


def user_inbox_payload():
    f = _ui_user_inbox_lock()
    try:
        raw = _ui_user_inbox_items()
        items = _ui_prune_user_inbox(raw)
        if len(items) != len(raw):
            items = _ui_user_inbox_save_locked(raw)
    finally:
        fcntl.flock(f, fcntl.LOCK_UN); f.close()
    items = [_user_inbox_shown(x) for x in items]
    return {"items": items, "unread": sum(1 for x in items if not x.get("read"))}


def user_inbox_unread():
    try:
        return user_inbox_payload()["unread"]
    except Exception:
        return 0


def user_inbox_mark_read(eid=None, all_items=False):
    f = _ui_user_inbox_lock()
    try:
        p = _ui_state_base() / "state" / "user_inbox.json"
        items = _ui_user_inbox_items()
        hit = 0
        for e in items:
            if all_items or (eid and e.get("id") == eid):
                if not e.get("read"):
                    e["read"] = True
                    e["read_ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    hit += 1
        if hit:
            _ui_user_inbox_save_locked(items)
        return hit
    finally:
        fcntl.flock(f, fcntl.LOCK_UN); f.close()


def _chief_ui_info_current():
    r = load(_home() / "agents.json", {"boss": None, "agents": {}})
    boss = r.get("boss") or ""
    a = ((r.get("agents") or {}).get(boss) or {}) if boss else {}
    pids = pane_pids()
    running = bool(boss and boss in pids and cli_running(boss, pids))
    return {"project": "hq" if MULTI else (_project() or ""), "boss": boss,
            "label": a.get("label") or "", "paused": bool(a.get("stopped")),
            "running": running, "default_paused": bool(a.get("default_paused")),
            "manual_paused": bool(a.get("paused_by_user"))}


def chief_ui_info():
    if MULTI:
        try:
            with use_project("hq"):
                return _chief_ui_info_current()
        except KeyError:
            return {"project": "hq", "boss": "", "label": "", "paused": False,
                    "running": False, "default_paused": False, "manual_paused": False}
    return _chief_ui_info_current()


def chief_hint_ui(info=None):
    try:
        dismissed = bool(hubconfig.load().get("chief_hint_dismissed", False))
        if not MULTI:
            return {"show": False, "dismissed": dismissed}
        info = info or chief_ui_info()
        eligible = (info.get("paused") and info.get("default_paused")
                    and not info.get("manual_paused"))
        show = False
        if eligible and not dismissed:
            with_sessions = 0
            for pname in projects.active():
                if pname == "hq":
                    continue
                r = load(projects.project_dir(pname) / "agents.json", {"agents": {}})
                if (r.get("agents") or {}):
                    with_sessions += 1
            show = with_sessions >= 2
        return {"show": bool(show), "dismissed": dismissed}
    except Exception:
        return {"show": False, "dismissed": False}


def _read_app_version():
    try:
        return (Path(__file__).resolve().parent / "VERSION").read_text().strip() or "dev"
    except OSError:
        return "dev"


APP_VERSION = _read_app_version()  # 进程启动时读一次并固定，握手返回进程真实版本


def app_version():
    """面板进程启动时读到的版本号，不再每次请求重读磁盘（防旧进程升级后冒充新版本）。"""
    return APP_VERSION


def _task_worktree_path(t):
    """任务的目标 worktree 路径：仅当明确属于 worktree 工作区、路径存在且安全时透传。"""
    if not isinstance(t, dict):
        return ""
    ws = t.get("workspace") if isinstance(t.get("workspace"), dict) else None
    mode = ""
    raw = None
    if ws is not None:
        mode = str(ws.get("mode") or "").strip()
        if not mode:
            mode = str(t.get("workspace_mode") or "").strip()
        raw = ws.get("path")
    else:
        mode = str(t.get("workspace_mode") or "").strip()
        raw = t.get("worktree_path")
    if mode != "worktree":
        return ""
    if not isinstance(raw, str):
        return ""
    raw = raw.strip()
    if not raw or len(raw) > 4096 or "\0" in raw or any(ord(c) < 32 for c in raw):
        return ""
    if not os.path.isabs(raw):
        return ""
    if any(part == ".." for part in Path(raw).parts):
        return ""
    try:
        st = os.lstat(raw)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return ""
        real = os.path.realpath(raw)
        # 路径自身及任何祖先目录都不允许是软链接（防越界/替换）
        if os.path.normpath(os.path.abspath(raw)) != real:
            return ""
        if _in_system_dirs(Path(real)) or _sensitive(Path(real)):
            return ""
        root = ws.get("workspace_root") if ws is not None else None
        if isinstance(root, str) and root.strip():
            if "\0" in root or not os.path.isabs(root):
                return ""
            rst = os.lstat(root)
            if stat.S_ISLNK(rst.st_mode) or not stat.S_ISDIR(rst.st_mode):
                return ""
            rreal = os.path.realpath(root)
            if os.path.normpath(os.path.abspath(root)) != rreal:
                return ""
            if real != rreal and not real.startswith(rreal + os.sep):
                return ""
    except (OSError, ValueError):
        return ""
    return raw


def _task_review_verdict(t):
    """当前交付轮次的最新验收结论：accept/rework/''（含旧任务 legacy 与备注兼容）。"""
    if not isinstance(t, dict):
        return ""
    disp = str(t.get("dispatch_state") or "").strip().lower()
    reviews = t.get("reviews")
    rnd = _pc_task_round(t)
    latest = None
    if isinstance(reviews, list):
        for r in reviews:
            if isinstance(r, dict) and _pc_review_round(r) == rnd:
                latest = r
    if latest is not None:
        v = str(latest.get("verdict") or "").strip().lower()
        if v in ("accept", "accepted"):
            return "accept"
        if v in ("rework", "rejected"):
            return "rework"
        return ""
    legacy = t.get("legacy")
    if isinstance(legacy, dict):
        try:
            lr = int(legacy.get("round") or 1)
        except (TypeError, ValueError):
            lr = 1
        if lr == rnd:
            if legacy.get("accepted") or legacy.get("needs_accept") is False:
                return "accept"
            if legacy.get("reworked") or legacy.get("needs_accept") is True and legacy.get("rework"):
                return "rework"
    if disp == "accepted":
        return "accept"
    if disp == "rework" or t.get("rework_reason") or t.get("rework_ts"):
        return "rework"
    if isinstance(reviews, list) and reviews and latest is None:
        # 只有旧轮次 review：不把旧结论套到当前轮；看旧任务备注兼容
        pass
    owner = str(t.get("owner") or "").strip()
    done_ts = _pc_parse_ts(t.get("done_ts"))
    notes = t.get("notes") if isinstance(t.get("notes"), list) else []
    for n in reversed(notes):
        if not isinstance(n, (str, int, float)):
            continue
        ts_s, who, body = _pc_note_parts(str(n))
        body = str(body or "")
        if re.search(r"验收通过|\bACCEPTED\b(?!\s*\?)", body):
            if who != owner or who == "boss":
                return "accept"
        if re.search(r"返工[：:]|返工批注|(?:\bREWORK\b)\s*[:：]", body):
            if (who != owner or who == "boss") and (not done_ts or _pc_parse_ts(ts_s) >= done_ts):
                return "rework"
    return ""


def _task_has_diff(t):
    """任务是否已有可查看的交付差异（新任务 delivery_snapshot / 显式 diff 字段；旧任务保守为否）。"""
    if not isinstance(t, dict):
        return False
    snap = t.get("delivery_snapshot")
    if isinstance(snap, dict) and snap:
        return True
    if t.get("snapshot_ts"):
        return True
    d = t.get("diff")
    if isinstance(d, str) and d.strip():
        return True
    if isinstance(d, (list, dict)) and d:
        return True
    try:
        if int(t.get("diff_chars") or 0) > 0:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _task_stage_fields(t):
    """只读派生任务阶段/下一步/目标 worktree 路径；旧任务缺字段照常工作，绝不写回存储。"""
    wt_path = _task_worktree_path(t)
    if not isinstance(t, dict):
        return "todo", "start", wt_path
    status = str(t.get("status") or "").strip()
    low = status.lower()
    ws = t.get("workspace") if isinstance(t.get("workspace"), dict) else None
    ws_mode = str((ws or {}).get("mode") or t.get("workspace_mode") or "").strip()
    ws_state = str((ws or {}).get("state") or "").strip().lower()
    disp = str(t.get("dispatch_state") or "").strip().lower()
    verdict = _task_review_verdict(t)
    done = _pc_status_is(status, "完成") or low in ("done", "completed", "已完成")
    blocked = _pc_status_is(status, "受阻") or low in ("blocked", "受阻")
    todo = status in ("待办", "待处理", "待分配", "已分配") or low in (
        "todo", "pending", "assigned", "new", "")
    isolated = bool(ws and ws_mode in ("worktree", "shared", "readonly")
                    and ws_state not in ("archived", "cleaned", "merged"))
    if done or disp == "accepted":
        if verdict == "accept":
            active_wt = (ws_mode == "worktree"
                         and ws_state not in ("merged", "archived", "cleaned")
                         and not (ws or {}).get("merged_ts") and not (ws or {}).get("cleaned_ts"))
            return "done", ("merge_or_keep" if active_wt else "none"), wt_path
        if verdict == "rework":
            return "rework", "rework", wt_path
        if _task_has_diff(t):
            return "diff", "view_diff", wt_path
        return "review", "review", wt_path
    if verdict == "rework":
        return "rework", "rework", wt_path
    if disp == "review":
        return "review", "review", wt_path
    if disp in ("running", "dispatched"):
        return "running", "none", wt_path
    if todo:
        if isolated:
            return "isolated", "start", wt_path
        return "todo", "isolate", wt_path
    if blocked or status in ("进行中",) or low in ("running", "in_progress", "in-progress", "working"):
        return "running", "none", wt_path
    if status in ("待验收", "验收中") or low in ("review", "reviewing"):
        return "review", "review", wt_path
    if isolated:
        return "isolated", "start", wt_path
    return "todo", "isolate", wt_path


def state(refresh_agy_usage=False, poll_agy_usage=False):
    reg = load(_home() / "agents.json", {"boss": None, "agents": {}})
    tasks = load(_home() / "tasks.json", {"items": []})["items"]
    labels = {n: a.get("label") for n, a in reg["agents"].items() if a.get("label")}
    if labels:
        for t in tasks:
            if t.get("owner") in labels:
                t["owner_label"] = labels[t["owner"]]
    for t in tasks:
        if not isinstance(t, dict):
            continue
        # v2.6.0：任务视图透传可选 workspace_mode/depends_on；旧任务缺少这些字段照常工作
        if "workspace_mode" not in t:
            ws = t.get("workspace")
            if isinstance(ws, dict) and isinstance(ws.get("mode"), str) and ws.get("mode"):
                t["workspace_mode"] = ws["mode"]
        # v2.11.0 Wave 1 T1：只读派生阶段/下一步/worktree 路径（不改 tasks.json 存储）
        stage, next_action, wt_path = _task_stage_fields(t)
        t["stage"] = stage
        t["next_action"] = next_action
        t["worktree_path"] = wt_path
    pids = pane_pids()
    agents = []
    for n, a in reg["agents"].items():
        prov_id = a.get("provider") or {"claude": "claude", "ollama": "ollama", "agy": "agy", "codex": "codex"}.get(a["kind"], "")
        prov = provider_config(prov_id) if prov_id else {}
        family = (hubquota.model_family(a.get("model"), prov.get("model_families") or {})
                  if prov.get("quota_by_model") else None)
        context = quota_context_for_agent(a, prov, prov_id)
        running = n in pids and cli_running(n, pids)
        scr_vis = screen(n, 0) if running else ""
        scr500 = screen(n, 500) if running else ""
        agy_cached = hubusage.agy_cached(cwd=hubconfig.tmp_dir()) if prov_id == "agy" else None
        st, label = status(n, n in pids, running, a["kind"], family, context, agy_cached,
                           capture=lambda h, _v=scr_vis, _s=scr500: _v if not h or h <= 0 else _s)
        onboard = hubstate.onboard_screen(scr_vis, a["kind"]) if running else ""
        model_err = ""
        if (running
                and time.time() >= float(a.get("model_error_mute_until") or 0)):
            model_err = hubmodel.detect(scr500, n)
        bal = hubusage.query_balance(prov_id, provider_key(prov_id) if prov.get("needs_key") else None,
                                     prov.get("base_url")) if prov_id else {"available": False, "reason": _t("未知厂商")}
        usage = {"status": hubusage.status_usage(_home() / "state", n), "balance": bal}
        if prov_id == "agy":
            if poll_agy_usage and running and st not in ("off", "quota"):
                usage["subscription"] = hubusage.agy_usage(cwd=hubconfig.tmp_dir(), force=refresh_agy_usage)
            else:
                usage["subscription"] = agy_cached
        if prov_id == "codex" and running:
            wins = hubvendor.parse_codex_footer(scr_vis)
            if wins:
                usage["codex"] = {"windows": wins, "updated_ts": time.time()}
        qi = hubquota.quota_info(_home() / "state", n, family=family, context=context)
        if not qi and st == "quota":
            tail = hubquota.latest_error_text(a["kind"], scr500)
            hubquota.quota_status(a["kind"], tail, _home() / "state", n, family=family, context=context,
                                  usage=agy_cached)
            prov_id = a.get("provider") or {"claude": "claude", "ollama": "ollama", "agy": "agy", "codex": "codex"}.get(a["kind"], "")
            prov = provider_config(prov_id) if prov_id else {}
            family = (hubquota.model_family(a.get("model"), prov.get("model_families") or {})
                      if prov.get("quota_by_model") else None)
            qi = hubquota.quota_info(_home() / "state", n, family=family, context=context)
        if qi.get("maybe_recovered"):
            rec = qi.get("usage_recovered") or {}
            label = _t("额度可能已恢复（来自 {}）", rec.get('source') or _t('额度信息'))
            if st == "quota":
                st = "idle"
        menu_sig = hubstate.key_menu(scr_vis) if running and st not in ("off", "needs_login") else ""
        if menu_sig and st in ("idle", "busy"):  # 钩子刚报过状态时 status() 不看屏幕，这里屏幕已经在手
            st, label = "menu", hubstate.LABELS["menu"]
        if st != "ask" and running and hubstate.question_dialog(scr_vis):
            st, label = "ask", hubstate.LABELS["ask"]  # 问卷可能没触发 ask hook，屏幕认出来仍是等你回答
        ask_text = ask_choice = ask_sig = ask_raw_sig = ""
        if st == "ask":
            ask_screen = scr_vis if running else screen(n, 0)
            ask_text, ask_choice = hubstate.dialog_text(ask_screen), _ask_choice(ask_screen, n)
            ask_sig = hubstate.dialog_id(ask_text)
            ask_raw_sig = _ask_raw_sig_for(n, a.get("kind"), ask_choice)
        started = bool(running) or _agent_started(n, a)
        row = {"name": n, "kind": a["kind"], "provider": a.get("provider"),
               "model": a.get("model") or _t("默认"), "effort": a.get("effort") or "",
               "role": a.get("role", ""),
               "cwd": a.get("cwd"), "session": (a.get("session_id") or "")[:8],
               "session_instance": _pc_instance(a, n), "st": st, "status_label": label,
               "started": started,
               "menu": bool(menu_sig) and st != "ask", "menu_sig": menu_sig if st != "ask" else "",
               "ask_text": ask_text, "ask_choice": ask_choice, "ask_sig": ask_sig, "ask_raw_sig": ask_raw_sig,
               "boss": n == reg["boss"],
               "pending": a.get("pending_provider"), "summary_resumed": bool(a.get("summary_resumed")),
               "helper": bool(a.get("helper")), "model_error": model_err, "queued": queued_count(n),
               "switch_unconfirmed": bool(a.get("switch_unconfirmed")),
               "switch_suspect": a.get("switch_suspect") or "",
               "stopped": bool(a.get("stopped")), "running": running,
               "quota_recovering": qi.get("recovering", False),
               "quota_reset_at": qi.get("reset_at"),
               "quota_maybe_recovered": bool(qi.get("maybe_recovered")),
               "quota_usage_recovered": qi.get("usage_recovered") if qi.get("maybe_recovered") else None,
               "quota_family": family,
               "quota_auto_resume": hubquota.auto_resume_enabled(_home() / "state", n),
               "quota_resume_skipped": qi.get("resume_skipped"),
               "onboard": onboard,
               "provider": prov_id, "images": _images_support(a["kind"], prov), "usage": usage}
        if a.get("label"):
            row["label"] = a["label"]
        row["undelivered"] = undelivered(n, st)
        agents.append(row)
    # 消息日志是行级追加写，极小概率读到半行；用于展示可忽略（L7）
    logf = _home() / "log" / "messages.log"
    log = logf.read_text().splitlines()[-80:] if logf.exists() else []
    rec = {}
    try:
        rec = json.loads((_home() / "state" / "reconcile.json").read_text())
    except (OSError, ValueError):
        pass
    wd = {}
    try:
        wd = json.loads((_home() / "state" / "watchdog.json").read_text())
    except (OSError, ValueError):
        pass
    rec_ = wd.get("recover") or {}
    cfg = hubconfig.load()
    chief = chief_ui_info()
    return {"agents": agents, "tasks": tasks, "log": log, "running": bool(pids), "version": app_version(),
            "env_missing": _env_missing(),
            "platform": hubplat.platform_kind(), "tmux_session": _session(),
            "iterm_hint": iterm_hint_info(bool(pids)),
            "vendors": hubvendor.vendor_snapshot({"agents": agents}),
            "deliverd": deliverd_running(), "project": _project(), "multi": MULTI,
            "storage_warning": hubconfig.panel_warning(),
            "usage_thresholds": cfg.get("usage_thresholds") or {"ok": 60, "warn": 20},
            "backup_ok": not bool(backup_failure()),
            "backup_dir": cfg.get("backup_dir") or "",
            "reconcile": rec,
            "chief": chief, "chief_hint": chief_hint_ui(chief),
            "user_unread": user_inbox_unread(),
            "watchdog": {"enabled": bool(hubconfig.load().get("watchdog", True)),
                         "stopped": bool(rec_.get("stopped")), "fails": int(rec_.get("fails") or 0)}}


def should_poll_agy_usage(query):
    return query.get("poll_agy_usage") == ["1"]


def _project_row_from_sidebar(p):
    """把侧栏项目行映射成原 /api/projects 的 project_summary 字段，保持字段等价。"""
    return {
        "name": p.get("name") or "",
        "title": p.get("title") or p.get("name") or "",
        "dir": p.get("dir") or "",
        "workdir": p.get("workdir") or "",
        "status": p.get("status", "active"),
        "boss": p.get("boss") or None,
        "boss_label": p.get("boss_label") or "",
        "boss_stopped": bool(p.get("boss_stopped")),
        "boss_running": bool(p.get("boss_running")),
        "boss_status": ("running" if p.get("boss_running")
                        else ("stopped" if p.get("boss_stopped") else "off")),
        "default_paused": bool(p.get("default_paused")),
        "manual_paused": bool(p.get("manual_paused")),
        "online": int(p.get("online_cli", 0) if "online_cli" in p else p.get("online", 0)),
        "agents": int(p.get("agents_count", len(p.get("agents") or []))),
        "tasks": p.get("tasks") or {},
        "quota": int(p.get("quota") or 0),
        "last": p.get("last") or "",
        "backup_fail": p.get("backup_fail"),
    }


def projects_payload(use_cache=False):
    """首页项目列表 + 备份标记；与 /api/sidebar 同源共享一次扫描，不再起 hub status 子进程。"""
    rows = []
    snap = sidebar_payload(use_cache=use_cache) if MULTI else None
    if snap is not None:
        by_name = {}
        if snap.get("hq"):
            by_name[snap["hq"].get("name")] = snap["hq"]
        for p in (snap.get("projects") or []):
            by_name[p.get("name")] = p
        rows = [_project_row_from_sidebar(by_name[nm]) for nm in projects.active() if nm in by_name]
    cfg = hubconfig.load()
    chief = (snap.get("chief") if snap is not None else None) or chief_ui_info()
    hint = (snap.get("chief_hint") if snap is not None else None) or chief_hint_ui(chief)
    unread = snap.get("user_unread") if snap is not None else user_inbox_unread()
    return {"multi": MULTI, "project": _project(), "projects": rows, "version": app_version(),
            "platform": hubplat.platform_kind(), "tmux_session": _session(),
            "backup_ok": not any(isinstance(p, dict) and p.get("backup_fail") for p in rows),
            "backup_dir": cfg.get("backup_dir") or "",
            "storage_warning": hubconfig.panel_warning(),
            "chief": chief, "chief_hint": hint,
            "user_unread": unread,
            "config": cfg}


KEY_WAIT_DEFAULT_UI = 180


def _key_wait_max_age():
    """对齐 hub.key_request_pending 的 HUB_KEYWAIT 默认/解析；非法值显式当无请求。"""
    try:
        return float(os.environ.get("HUB_KEYWAIT", KEY_WAIT_DEFAULT_UI))
    except (TypeError, ValueError):
        return None


def _key_request_pending_at(base, max_age, now=None):
    """直读一个项目的 state/key_request.json；只读文件，不启动子进程。

    与 hub.key_request_pending 同一有效期口径，并保留旧 /api/key_request 的 nonce 过滤：
    文件缺失/坏 JSON/根不是对象/ts 非数字/缺 nonce/超过 max_age 都当无请求。
    """
    try:
        req = json.loads((Path(base) / "state" / "key_request.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(req, dict) or not req.get("nonce"):
        return None
    try:
        ts = float(req.get("ts", 0))
    except (TypeError, ValueError):
        return None
    if (time.time() if now is None else now) - ts > max_age:
        return None
    return req


def key_request_pending_ui(project=None, max_age=None, now=None):
    """读取单个项目的待输入 key 请求；project 为空时读当前 HOME。"""
    age = _key_wait_max_age() if max_age is None else max_age
    if age is None:
        return None
    base = projects.project_dir(project) if (MULTI and project) else _home()
    return _key_request_pending_at(base, age, now)


def key_request_poll_ui():
    """对齐旧 /api/key_request：按 active 项目顺序返回第一个有待输入 key 的请求，跳过归档项目。"""
    max_age = _key_wait_max_age()
    if max_age is None:
        return {}
    now = time.time()
    if MULTI:
        entries = [(nm, projects.project_dir(nm)) for nm in projects.active()]
    else:
        entries = [(None, _home())]
    for _nm, base in entries:
        req = _key_request_pending_at(base, max_age, now)
        if req is not None:
            return req
    return {}


def _sidebar_project(pname, meta, pending, deliverd, with_agents=False):
    """一个项目的侧栏数据：会话状态给圆点用，当前项目才展开会话名。"""
    with use_project(pname) if MULTI else nullcontext():
        pdir = str(_home())
        reg = load(_home() / "agents.json", {"boss": None, "agents": {}})
        pids = pane_pids()
        agents = []
        online_cli = 0
        quota_sessions = []   # 额度用完的会话（含恢复时间），给侧栏项目行的小标签用
        boss = reg.get("boss") or ""
        boss_meta = (reg["agents"].get(boss) or {}) if boss else {}
        boss_running = False
        boss_status = ""
        boss_status_label = ""
        for n, a in reg["agents"].items():
            running = cli_running(n, pids)
            if running:
                online_cli += 1
            prov_id = a.get("provider") or {"claude": "claude", "ollama": "ollama", "agy": "agy", "codex": "codex"}.get(a["kind"], "")
            prov = provider_config(prov_id) if prov_id else {}
            family = (hubquota.model_family(a.get("model"), prov.get("model_families") or {})
                      if prov.get("quota_by_model") else None)
            context = quota_context_for_agent(a, prov, prov_id)
            agy_cached = hubusage.agy_cached(cwd=hubconfig.tmp_dir()) if prov_id == "agy" else None
            st, label = status(n, n in pids, running, a["kind"], family, context, agy_cached)
            if n == boss:
                boss_running = bool(running)
                boss_status = st
                boss_status_label = label
            row = {"name": n, "st": st, "status_label": label, "boss": n == reg.get("boss"),
                   "session_instance": _pc_instance(a, n),
                   "kind": a.get("kind") or "", "model": a.get("model") or _t("默认"),
                   "effort": a.get("effort") or "",
                   "switch_suspect": a.get("switch_suspect") or "",
                   "switch_unconfirmed": bool(a.get("switch_unconfirmed")), "undelivered": undelivered(n, st)}
            if a.get("label"):
                row["label"] = a["label"]
            qi = hubquota.quota_info(_home() / "state", n, family=family, context=context)
            if qi.get("maybe_recovered"):
                rec = qi.get("usage_recovered") or {}
                label = _t("额度可能已恢复（来自 {}）", rec.get('source') or _t('额度信息'))
                row["status_label"] = label
                if st == "quota":
                    row["st"] = st = "idle"
                row["quota_maybe_recovered"] = True
                row["quota_usage_recovered"] = qi.get("usage_recovered")
            row["quota_reset_at"] = qi.get("reset_at")
            row["quota_auto_resume"] = hubquota.auto_resume_enabled(_home() / "state", n)
            row["quota_resume_skipped"] = qi.get("resume_skipped")
            if st == "quota":
                qs = {"name": n, "reset_at": qi.get("reset_at")}
                if a.get("label"):
                    qs["label"] = a["label"]
                quota_sessions.append(qs)
            # 模型不可用只给当前项目展开的会话算，避免所有项目每 2.5 秒多抓一遍屏幕
            if (with_agents and n in pids and running
                    and time.time() >= float(a.get("model_error_mute_until") or 0)):
                row["model_error"] = hubmodel.detect(screen(n, 500), n)
            else:
                row["model_error"] = ""
            agents.append(row)
        tasks = load(_home() / "tasks.json", {"items": []})["items"]
        counts = {s: 0 for s in (_t("待办"), _t("已分配"), _t("进行中"), _t("受阻"), _t("待验收"), _t("完成"))}
        for t in tasks:
            st = t.get("status", "待办")
            counts[st] = counts.get(st, 0) + 1
        last = ""
        lf = _home() / "log" / "messages.log"
        if lf.exists():
            lines = lf.read_text().splitlines()
            if lines:
                last = lines[-1]
        bf = backup_failure()
        online = sum(1 for a in agents if a["st"] != "off")
        quota = sum(1 for a in agents if a["st"] == "quota")
    return {"name": pname, "title": meta.get("title") or pname,
            "dir": pdir, "workdir": meta.get("workdir") or "",
            "status": meta.get("status", "active"),
            "pending": int(pending or 0), "deliverd": bool(deliverd),
            "statuses": [a["st"] for a in agents],
            "agents": agents if with_agents else [],
            "names": [{"name": a["name"], "label": a.get("label") or ""} for a in agents],  # 首页新建会话查重、起英文名用
            "boss": boss, "boss_label": boss_meta.get("label") or "",
            "boss_stopped": bool(boss_meta.get("stopped")),
            "boss_running": boss_running, "boss_status": boss_status,
            "boss_status_label": boss_status_label,
            "default_paused": bool(boss_meta.get("default_paused")),
            "manual_paused": bool(boss_meta.get("paused_by_user")),
            "online": online, "online_cli": online_cli, "agents_count": len(agents),
            "quota": quota, "quota_sessions": quota_sessions, "tasks": counts, "last": last, "backup_fail": bf}


_SIDEBAR_SCAN_CACHE = {"items": {}, "ver": 0}
_SIDEBAR_SCAN_LOCK = threading.Lock()  # 只串行化扫描，不挡作废
_SIDEBAR_CACHE_LOCK = threading.Lock()  # 只保护缓存字典和版本号，瞬间释放


def invalidate_sidebar_cache():
    with _SIDEBAR_CACHE_LOCK:
        _SIDEBAR_SCAN_CACHE["ver"] = int(_SIDEBAR_SCAN_CACHE.get("ver") or 0) + 1
        _SIDEBAR_SCAN_CACHE["items"].clear()


def _sidebar_payload_fresh():
    """左侧项目栏一次取完：项目状态圆点数据、待确认数、当前项目会话、归档。"""
    names = list(projects.active().keys()) if MULTI else []
    try:
        center = pending_center_cached(ttl=2.0)
        pending = center.get("pending") if isinstance(center, dict) else pending_cached(ttl=3.0)
    except Exception:
        pending = pending_cached(ttl=3.0)
    counts = {}
    for it in pending or []:
        if not isinstance(it, dict) or it.get("menu"):
            continue
        counts[it.get("project") or ""] = counts.get(it.get("project") or "", 0) + 1
    deliverd = deliverd_running()
    current = _project() or ""
    hq_meta = (projects.get("hq") or {}) if MULTI else {}
    hq = (_sidebar_project("hq", hq_meta, counts.get("hq", 0), deliverd)
          if MULTI and "hq" in projects.load()["projects"] else None)
    rows = []
    for pname in names:
        if pname == "hq":
            continue
        rows.append(_sidebar_project(pname, projects.get(pname) or {}, counts.get(pname, 0),
                                     deliverd, with_agents=(pname == current)))
    archived = []
    if MULTI:
        for pname, meta in projects.load()["projects"].items():
            if pname == "hq" or meta.get("status", "active") != "archived":
                continue
            archived.append({"name": pname, "title": meta.get("title") or pname,
                             "workdir": meta.get("workdir") or "", "current": pname == current})
    chief = chief_ui_info()
    return {"multi": MULTI, "project": current, "deliverd": deliverd,
            "platform": hubplat.platform_kind(), "tmux_session": _session(),
            "hq": hq, "projects": rows, "archived": archived,
            "pending_total": sum(counts.values()),
            "chief": chief, "chief_hint": chief_hint_ui(chief),
            "user_unread": user_inbox_unread()}


def sidebar_payload(use_cache=False):
    if not use_cache:
        return _sidebar_payload_fresh()
    key = (_project() or "", bool(MULTI))
    with _SIDEBAR_CACHE_LOCK:
        now = time.time()
        ver = int(_SIDEBAR_SCAN_CACHE.get("ver") or 0)
        ent = _SIDEBAR_SCAN_CACHE["items"].get(key)
        if ent is not None and ent[0] == ver and now - float(ent[1]) < 1.0:
            return ent[2]
    with _SIDEBAR_SCAN_LOCK:
        with _SIDEBAR_CACHE_LOCK:
            now = time.time()
            ver = int(_SIDEBAR_SCAN_CACHE.get("ver") or 0)
            ent = _SIDEBAR_SCAN_CACHE["items"].get(key)
            if ent is not None and ent[0] == ver and now - float(ent[1]) < 1.0:
                return ent[2]
        data = _sidebar_payload_fresh()
        with _SIDEBAR_CACHE_LOCK:
            if int(_SIDEBAR_SCAN_CACHE.get("ver") or 0) == ver:
                _SIDEBAR_SCAN_CACHE["items"][key] = (ver, time.time(), data)
        return data


_SLASH_CACHE = {"ts": 0.0, "key": None, "items": [], "verified": {}}
_SLASH_NAME = re.compile(r"[A-Za-z0-9:_.-]{1,64}")


def _slash_custom(name, cwd, agent=None):
    """只读自定义命令/技能文件名（不读文件内容）。"""
    out = []

    def add(cmd, tag):
        if cmd and _SLASH_NAME.fullmatch(cmd[1:]) and cmd not in {x["cmd"] for x in out}:
            out.append({"cmd": cmd, "desc": _t("Claude 技能") if tag == "技能" else _t("自定义斜杠命令"),
                        "danger": None, "tag": tag})

    cfgdir = claude_config_dir_for_agent(agent)
    for base in (cfgdir / "commands", Path(cwd) / ".claude" / "commands"):
        try:
            for p in sorted(base.rglob("*.md")):
                rel = p.relative_to(base).with_suffix("")
                add("/" + ":".join(rel.parts), _t("自定义"))
        except (OSError, ValueError):
            pass
    for base in (cfgdir / "skills", Path(cwd) / ".claude" / "skills"):
        try:
            for p in sorted(base.iterdir()):
                if p.is_dir():
                    add("/" + p.name, _t("技能"))
        except OSError:
            pass
    return out


def slash_commands(name):
    """按会话厂商合并内置命令、自定义命令与技能；结果缓存 30 秒。"""
    reg = load(_home() / "agents.json", {"boss": None, "agents": {}})
    a = reg["agents"].get(name or "") or {}
    kind = a.get("kind") or ""
    cwd = str(_agent_cwd(name)) if name else ""
    key = (str(_project() or ""), str(name or ""), kind, cwd)
    now = time.time()
    with _SLASH_LOCK:
        if _SLASH_CACHE["key"] == key and now - float(_SLASH_CACHE["ts"] or 0) < 30:
            return _SLASH_CACHE["items"], _SLASH_CACHE["verified"]
    try:
        cfg = json.loads((CODEDIR / "providers.json").read_text())
    except (OSError, ValueError):
        cfg = {}
    table = cfg.get("slash_commands") or {}
    skey = "claude-shell" if kind in ("claude", "ollama") else kind
    items = [dict(x) for x in (table.get(skey) or []) if isinstance(x, dict) and x.get("cmd")]
    seen = {x["cmd"] for x in items}
    if kind in ("claude", "ollama"):
        for x in _slash_custom(name, cwd, a):
            if x["cmd"] not in seen:
                items.append(x); seen.add(x["cmd"])
    items = items[:300]
    verified = cfg.get("verified") or {}
    with _SLASH_LOCK:
        _SLASH_CACHE.update({"ts": now, "key": key, "items": items, "verified": verified})
    return items, verified


# ---------- 面板图片附件（1.1.9） ----------
MAX_IMAGE_BYTES = 10 * 1024 * 1024
_ATTACH_FILE_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{8}\.(?:png|jpg|gif|webp)$")
_COPY_FILE_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{8}-f(?:\.[a-z0-9]{1,10})?$")  # 文件副本带 -f
_ATTACH_PROJECT_RE = re.compile(r"[A-Za-z0-9_.-]{1,32}")
_ATTACH_CLEAN = {"ts": 0.0, "root": ""}


def _image_ext(data):
    """只按文件头魔数判断类型；不看扩展名与 Content-Type。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def attachments_root():
    return Path(hubconfig.tmp_dir()).resolve() / "attachments"


def _attachment_project():
    name = (_project() if MULTI else "") or "hq"
    if not _ATTACH_PROJECT_RE.fullmatch(name or "") or name in (".", ".."):
        return "hq"
    return name


def _ensure_attach_dir(path):
    """创建/校验附件目录：拒绝符号链接和非目录，并收紧为 0700。"""
    try:
        st = path.lstat()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ValueError(_t("附件目录不能是符号链接或非目录"))
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def save_attachment(data, root=None, project=None, now=None):
    """保存图片附件，返回绝对路径；文件名/目录名完全由服务端生成，拒绝 symlink 逃逸。"""
    ext = _image_ext(data)
    if not ext:
        raise ValueError(_t("只支持 png/jpg/gif/webp 图片"))
    return _write_attachment(data, "." + ext, root, project, now)


# 找不到原文件时退回复制（1.4.2）。浏览器不给执行权限，所以扩展名和文件头两样都看：
# 文件头认得出改了名或没扩展名的程序和脚本；扩展名认得出没有文件头、双击就运行的那些。
MAX_COPY_BYTES = 20 * 1024 * 1024
RUNNABLE_EXTS = frozenset("""
app command tool terminal sh bash zsh csh fish workflow action scpt scptd applescript pkg mpkg dmg
exe msi msp bat cmd com scr pif cpl ps1 vbs vbe wsf wsh hta lnk reg msc appimage deb rpm run bin
jar desktop webloc inetloc fileloc url so dylib dll mobileconfig shortcut jnlp prefpane
""".split())
_RUNNABLE_MAGIC = (
    b"#!", b"MZ", b"\x7fELF",
    b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",  # Mach-O
    b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",  # Mach-O 通用二进制（Java class 同头，一并拒绝）
    b"xar!",                      # 安装包
    b"FasdUAS",                   # 编译过的 AppleScript
    b"L\x00\x00\x00\x01\x14\x02\x00",  # Windows 快捷方式
    b"book\x00\x00\x00\x00mark",  # 访达替身
)


# 看不见、但类别不是空白/控制/格式/组合符号的填充字符
_BLANK_FILLERS = "\u115f\u1160\u3164\uffa0\u2800"


def _trailing_junk(c):
    """扩展名后面看不出来的东西：点、空白、控制字符、零宽字符。"""
    return (c == "." or c.isspace() or c in _BLANK_FILLERS
            or unicodedata.category(c) in ("Cc", "Cf", "Mn", "Me", "Zs", "Zl", "Zp"))


def _copy_ext(name):
    """原文件名的扩展名（小写）；尾部的点和看不见的字符去掉再看。"""
    base = str(name or "")
    end = len(base)
    while end and _trailing_junk(base[end - 1]):
        end -= 1
    base = base[:end]
    return base.rsplit(".", 1)[1].lower() if "." in base else ""


def is_runnable(name, data):
    return _copy_ext(name) in RUNNABLE_EXTS or data.startswith(_RUNNABLE_MAGIC)


def save_copy(data, name, root=None, project=None, now=None):
    """保存拖进来的文件副本（600，不带执行位）。只从原名取扩展名，副本名由服务端生成。"""
    ext = _copy_ext(name)
    suffix = "-f" + ("." + ext if re.fullmatch(r"[a-z0-9]{1,10}", ext) else "")
    return _write_attachment(data, suffix, root, project, now)


def _write_attachment(data, suffix, root, project, now):
    base = Path(root) if root is not None else attachments_root()
    pname = project if project is not None else _attachment_project()
    if not _ATTACH_PROJECT_RE.fullmatch(pname or "") or pname in (".", ".."):
        pname = "hq"
    _ensure_attach_dir(base)
    base_real = base.resolve()
    proj = base / pname
    _ensure_attach_dir(proj)
    proj_real = proj.resolve()
    if proj_real.parent != base_real:
        raise ValueError(_t("附件目录越界"))
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    for _ in range(20):
        path = proj / f"{stamp}-{secrets.token_hex(4)}{suffix}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(str(path), flags, 0o600)
        except FileExistsError:
            continue
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            rp = path.resolve()
            if rp.parent != proj_real or base_real not in rp.parents:
                raise ValueError(_t("附件路径越界"))
            os.chmod(rp, 0o600)
        except Exception:
            try:
                if path.resolve().parent == proj_real:
                    path.unlink()
            except OSError:
                pass
            raise
        return rp
    raise OSError(_t("生成附件文件名失败"))


def cleanup_attachments(root=None, max_age=7 * 86400, now=None):
    """只删除 attachments/<项目>/ 下符合自己命名格式且超过 max_age 的文件。"""
    base = Path(root) if root is not None else attachments_root()
    if not base.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - max_age
    removed = 0
    try:
        projects_dirs = list(base.iterdir())
    except OSError:
        return 0
    for d in projects_dirs:
        try:
            if d.is_symlink() or not d.is_dir() or not _ATTACH_PROJECT_RE.fullmatch(d.name):
                continue
            files = list(d.iterdir())
        except OSError:
            continue
        for f in files:
            try:
                if (f.is_symlink() or not f.is_file()
                        or not (_ATTACH_FILE_RE.fullmatch(f.name) or _COPY_FILE_RE.fullmatch(f.name))):
                    continue
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def maybe_cleanup_attachments(now=None, force=False):
    """面板启动/每日一次顺手清理；只清自己生成的附件。"""
    root = str(attachments_root())
    now = time.time() if now is None else now
    with _ATTACH_LOCK:
        if not force and _ATTACH_CLEAN["root"] == root and now - float(_ATTACH_CLEAN["ts"] or 0) < 86400:
            return 0
        _ATTACH_CLEAN.update({"ts": now, "root": root})
        try:
            return cleanup_attachments(root, now=now)
        except OSError:
            return 0


def pick_project(q=None, d=None):
    """请求的项目名：?project= / POST body.project / 当前项目 / hq；旧模式返回 None。"""
    if not MULTI:
        return None
    name = (q.get("project") or [None])[0] if q else None
    if not name and d:
        name = d.get("project")
    return name or _project() or "hq"


PANE_MODE_FMT = "#{pane_id}\t#{pane_in_mode}\t#{pane_dead}"


def _pane_copy_mode(target):
    """目标窗格是否正在翻看历史（pane_in_mode=1）；读不到/旧 mock 返回空时按未翻看处理。"""
    try:
        r = tmux("display-message", "-p", "-t", target, PANE_MODE_FMT)
    except Exception:
        return False
    if getattr(r, "returncode", 1) != 0:
        return False
    out = str(getattr(r, "stdout", "") or "").strip()
    if not out:
        return False
    parts = out.split("\t")
    if len(parts) < 2:
        parts = out.split()
    if len(parts) < 2:
        return False
    if not re.fullmatch(r"%\d+", parts[0].strip()):
        return False
    if len(parts) >= 3 and parts[2].strip() == "1":
        return False
    return parts[1].strip() == "1"


def _copy_mode_msg():
    return _t("会话正在翻看历史，请先回到底部")


def send_raw(name, text):
    # 网页发送也走收件箱队列：目标忙/等确认时排队，空闲时由投递器送达
    if _pane_copy_mode(f"{_session()}:{name}"):
        return hubstate.Msg(_copy_mode_msg(), "copy_mode")
    return sh(HUB, "send", name, text, panel=True)


KEYS = {"enter": "Enter", "esc": "Escape", "up": "Up", "down": "Down",
        "left": "Left", "right": "Right", "ctrlc": "C-c", "tab": "BTab",
        "space": "Space", "tabkey": "Tab",
        "1": "1", "2": "2", "4": "4"}  # tab 照旧是 Shift+Tab（切换模式）；1/2/4 必须带 ask_sig 核验
ASK_SIG_REQUIRED_KEYS = ("1", "2", "4")


def known_agent(name):
    return valid_name(name) and name in load(_home() / "agents.json", {"agents": {}})["agents"]


_panel_pure_yes = hubstate.pure_yes


def _approval_screen(name):
    """给 press_pure_yes 的抓屏：可见屏幕完整时就是当前屏幕；看不到开头时用滚动历史拼出的完整框（每次都重读）。"""
    vis = screen(name, 0, fresh=True)
    if hubstate.dialog_choice(vis) != "partial":
        return vis
    disp, raw = hubstate.dialog_history(vis, screen(name, 3000, fresh=True))
    return raw or vis


def _panel_approve(name, seen=None, trust=True, ask_sig=None):
    """同会话的允许/自动代批排队，包住从读屏幕到按完键。"""
    with _session_locked(name):
        return _panel_approve_locked(name, seen=seen, trust=trust, ask_sig=ask_sig)


def _panel_approve_locked(name, seen=None, trust=True, ask_sig=None):
    """面板“允许”：在 ui 进程内（token 已校验）选纯 Yes 并发键，绕过 CLI 旁路。
    看不到开头时必须用户先“点一下看全”并把看到的完整内容作为 seen 传来；回车前重读屏幕，
    还是同一个完整框才按。ask_sig 在同一把会话锁内核对，对不上/没签名绝不发键。"""
    if agent_exited(name):
        return _t("会话 {} 已退出，屏幕上的确认框是残留，没有替你按。", name)
    if _pane_copy_mode(f"{_session()}:{name}"):
        return hubstate.Msg(_copy_mode_msg(), "copy_mode")
    vis = screen(name, 0, fresh=True)
    if hubstate.dialog_choice(vis) == "partial":
        disp, raw = hubstate.dialog_history(vis, screen(name, 3000, fresh=True))
        if not raw:
            return _t("确认框的内容太长，屏幕上看不到开头，滚动历史里也拿不到完整命令，没有替你按。请放大窗口看全，或请在 ⌨ 按键里用上下键加回车")
        if not seen:
            return _t("确认框的内容太长，屏幕上看不到开头，没有替你按。请先点“点一下看全”看清完整命令，或请在 ⌨ 按键里用上下键加回车")
        if hubstate.dialog_id(seen) != hubstate.dialog_id(disp):
            return _t("确认框刚才变了，没有替你按回车。请看清现在的内容再点；还不行就请在 ⌨ 按键里用上下键加回车")
    now = _approval_screen(name)
    reg = load(_home() / "agents.json", {"agents": {}})
    agent_kind = ((reg.get("agents") or {}).get(name) or {}).get("kind")
    if hubstate.onboard_screen(now, agent_kind):
        return _t("首次使用设置画面，不代为确认，请在面板上点“继续”")
    if hubstate.question_dialog(now):
        return hubstate.ASK_QUESTION_TIP
    if ask_sig is not None:
        active = (hubstate.has_active_dialog(now) or hubstate.question_dialog(now)
                  or hubstate.unread_dialog(now))
        sig_now = hubstate.dialog_id(hubstate.dialog_text(now)) if active and not hubstate.key_menu(now) else ""
        if not sig_now or sig_now != str(ask_sig or ""):
            return hubstate.Msg(_t("确认框已经变了，这次没按"), "ask_gone")
    if _ask_choice(now, name) == "unknown_top":  # 普通路径永远不放行没认出标题/codex/agy 的框
        changed = seen and hubstate.dialog_choice(now) == "ok" and hubstate.dialog_id(seen) != hubstate.dialog_id(hubstate.dialog_text(now))
        if changed:
            return _t("确认框刚才变了，没有替你按回车。请看清现在的内容再点；还不行就请在 ⌨ 按键里用上下键加回车")
        return _t("没认出这个确认框的标题，上面可能还有没显示的命令，没有替你按。请到终端看完整内容，再在 ⌨ 按键里用上下键加回车")
    seen = seen or hubstate.dialog_text(now)  # 按键前还是刚才核对过标题的这个框才按
    got = hubstate.press_pure_yes(
        lambda: _approval_screen(name), lambda k: tmux("send-keys", "-t", f"{_session()}:{name}", k),
        seen=seen, trust=trust)
    if got == "ok":
        return hubstate.Msg(_t("已代为确认 {}", name), "approved")
    if got == "no_yes":
        return _t("确认框里没有“只允许这一次”的选项，没有替你按。请在 ⌨ 按键里用上下键加回车")
    if got == "partial":
        return _t("确认框的内容太长，屏幕上看不到开头，没有替你按。请放大窗口看全，或请在 ⌨ 按键里用上下键加回车")
    if got == "moved":
        return _t("确认框刚才变了，没有替你按回车。请看清现在的内容再点；还不行就请在 ⌨ 按键里用上下键加回车")
    if got == "question":
        return hubstate.ASK_QUESTION_TIP
    text = screen(name, 0, fresh=True)
    hook = hubstate.read_state_file(_home() / "state", name) or {}
    if hubstate.unread_dialog(text) or (
            hook.get("state") == "ask" and not hubstate.idle_evidence(text) and not hubstate.running_without_dialog(text)):
        return _t("屏幕上有确认框，但面板认不出它的选项。请在 ⌨ 按键里用上下键加回车")
    return _t("屏幕上已没有确认框，状态已刷新")


def _panel_approve_raw(name, sig):
    """codex/agy 的 unknown_top 确认框：用户看过原始屏幕后手动允许；同会话串行。"""
    with _session_locked(name):
        return _panel_approve_raw_locked(name, sig)


def _raw_check_current(name, kind, sig):
    """原始屏幕允许前/每次复核共用的一套判断：能允许、签名对得上才返回文本。"""
    data = _raw_screen_capture(name, kind)
    if not data.get("capture_ok"):
        return None, data.get("reason") or _t("读取原始屏幕失败，没有替你按")
    if not data.get("can_allow"):
        return None, data.get("reason") or _t("当前屏幕拿不准，不能在这里允许；请到终端查看")
    if data.get("sig") != sig:
        return None, _t("屏幕刚才变了，请重新看")
    return data, ""


def _panel_approve_raw_locked(name, sig):
    reg = load(_home() / "agents.json", {"agents": {}})
    a = (reg.get("agents") or {}).get(name)
    if not a:
        return _t("没有会话 {}", name)
    kind = a.get("kind")
    if kind not in ("codex", "agy"):
        return _t("只有 codex、agy 的确认框可以看完原始屏幕后手动允许，没有替你按")
    sig = str(sig or "").strip()
    if not sig:
        return _t("没带屏幕签名，请重新看原始屏幕后再允许")
    if agent_exited(name):
        return _t("会话 {} 已退出，屏幕上的确认框是残留，没有替你按。", name)
    if _pane_copy_mode(f"{_session()}:{name}"):
        return hubstate.Msg(_copy_mode_msg(), "copy_mode")
    data, err = _raw_check_current(name, kind, sig)
    if data is None:
        return err
    text = data["text"]
    last_reason = [""]

    def _raw_checked():
        # 每次复核（移动光标后、按回车前）都用同一套判断重取原始屏幕；不通过返回空文本
        now, why = _raw_check_current(name, kind, sig)
        if now is None:
            last_reason[0] = why
            return ""
        last_reason[0] = ""
        return now["text"]

    got = hubstate.press_pure_yes(
        _raw_checked, lambda k: tmux("send-keys", "-t", f"{_session()}:{name}", k),
        seen=hubstate.dialog_text(text))
    if got == "ok":
        return hubstate.Msg(_t("已代为确认 {}", name), "approved")
    if got == "no_yes":
        return _t("确认框里没有“只允许这一次”的选项，没有替你按。请在 ⌨ 按键里用上下键加回车")
    return last_reason[0] or _t("屏幕刚才变了，请重新看")


def _screen_sig(text):
    return hashlib.sha256(hubstate.blank_composer(text or "").encode("utf-8", "replace")).hexdigest()


ONBOARD_PANE_FMT = "#{pane_id}\t#{pane_dead}\t#{pane_pid}"


def _onboard_pane_info(target):
    """按 tmux 目标或 pane ID 取窗格身份；读不到、格式不对都返回 None（拿不准不发键）。"""
    try:
        r = tmux("display-message", "-p", "-t", target, ONBOARD_PANE_FMT)
    except Exception:
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    out = str(getattr(r, "stdout", "") or "").strip()
    parts = out.split("\t")
    if len(parts) < 3:
        parts = out.split()
    if not parts:
        return None
    if len(parts) == 1:
        if not re.fullmatch(r"%\d+", parts[0]):
            return None
        return {"pane_id": parts[0], "dead": False, "pane_pid": 0}
    pane_id, dead, pid = (x.strip() for x in parts[:3])
    if not re.fullmatch(r"%\d+", pane_id):
        return None
    if dead == "1":
        return {"pane_id": pane_id, "dead": True, "pane_pid": int(pid) if pid.isdigit() else 0}
    if dead != "0" or not pid.isdigit() or int(pid) <= 0:
        return None
    return {"pane_id": pane_id, "dead": False, "pane_pid": int(pid)}


def _onboard_capture(pane_id):
    """用已核对的 pane ID 抓屏，避免窗口名被重用后看到/按到别的窗格。失败返回 None。"""
    try:
        r = tmux("capture-pane", "-p", "-J", "-t", pane_id, "-S", "-0")
    except Exception:
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    return hubstate.flat_breaks(str(getattr(r, "stdout", "") or "")).rstrip()


def onboard_continue(d):
    """首次使用主题/安全说明屏：用户点按钮后重读屏幕和窗口，确认没变才按一次回车。
    取得并核对 pane ID（%数字）后，抓屏、核对和发回车都只用这个 pane ID，不按会话名重查。
    不碰信任目录、不写 ~/.claude.json，也不替用户选任何更宽的授权。"""
    name = str(d.get("name") or "")
    kind = str(d.get("kind") or "").strip()
    project = d.get("project")
    if kind not in ("theme", "security_notes"):
        return hubstate.Msg(_t("这个画面不能用继续按钮，请按页面提示操作"), "onboard_bad_kind")
    if not valid_name(name) or not known_agent(name):
        return _t("出错：没有会话 {}", name)
    if MULTI and project not in (None, "") and str(project) != str(_project() or ""):
        return _t("出错：{}", _t("项目归属不一致"))
    reg = load(_home() / "agents.json", {"agents": {}})
    a = (reg.get("agents") or {}).get(name) or {}
    agent_kind = str(a.get("kind") or "")
    if agent_kind.lower() not in ("claude", "ollama"):
        return hubstate.Msg(_t("这个会话没有首次使用设置需要继续"), "onboard_bad_kind")
    with _session_locked(name):
        info1 = _onboard_pane_info(f"{_session()}:{name}")
        if not info1 or info1.get("dead"):
            return hubstate.Msg(_t("会话窗口不存在或已退出，没有按回车"), "onboard_gone")
        pane_id = info1["pane_id"]
        if _pane_copy_mode(pane_id):
            return hubstate.Msg(_copy_mode_msg(), "copy_mode")
        before = _onboard_capture(pane_id)
        if before is None:
            return hubstate.Msg(_t("会话窗口不存在或已退出，没有按回车"), "onboard_gone")
        if hubstate.onboard_screen(before, agent_kind) != kind:
            return hubstate.Msg(_t("画面已经变了，没有按回车，请重新查看"), "onboard_gone")
        before_sig = _screen_sig(before)
        info2 = _onboard_pane_info(pane_id)
        pid1, pid2 = info1.get("pane_pid", 0), (info2 or {}).get("pane_pid", 0)
        if (not info2 or info2.get("dead") or info2.get("pane_id") != pane_id
                or (pid1 and pid2 and pid1 != pid2)):
            return hubstate.Msg(_t("会话窗口刚才变了，没有按回车，请重新查看"), "onboard_gone")
        after = _onboard_capture(pane_id)
        if (after is None or hubstate.onboard_screen(after, agent_kind) != kind
                or _screen_sig(after) != before_sig):
            return hubstate.Msg(_t("画面刚才变了，没有按回车，请重新查看"), "onboard_gone")
        r = tmux("send-keys", "-t", pane_id, "Enter")
        if getattr(r, "returncode", 1) != 0:
            return hubstate.Msg(_t("按回车失败，请在终端里按回车"), "onboard_failed")
        return hubstate.Msg(_t("已继续"), "onboard_continued")


def _action_unlocked(d):
    invalidate_pending_cache()
    act, n = d.get("act"), d.get("name", "")
    agent_acts = {"send", "key", "approve", "deny", "boss", "stop", "role",
                  "ignore_switch", "model_switch", "model", "quota-auto-resume", "onboard_continue"}
    if ((act in agent_acts or (act == "up" and n)) and not known_agent(n)):
        return _t("没有会话 {}（可能已改名/删除）", n)
    if act == "send":
        return send_raw(n, d["text"])
    if act == "key":
        key_name = d.get("key")
        if key_name not in KEYS:
            return hubstate.Msg(_t("按键没发出去"), "bad_key")
        with _session_locked(n):
            if _pane_copy_mode(f"{_session()}:{n}"):
                return hubstate.Msg(_copy_mode_msg(), "copy_mode")
            # 键盘自动转发来的带菜单指纹：按之前重看屏幕，菜单关了或换了就不按（按键栏的按钮不带，照旧直接按）
            # 1/2/4 是确认框快捷选项：必须带有效 ask_sig，并在锁内重抓屏幕核验仍是同一个确认框才按
            ask_sig = str(d.get("ask_sig") or "")
            if key_name in ASK_SIG_REQUIRED_KEYS or "ask_sig" in d:
                if key_name in ASK_SIG_REQUIRED_KEYS and not ask_sig:
                    return hubstate.Msg(_t("确认框已经变了，这次没按"), "ask_gone")
                visible = screen(n, 0, fresh=True)
                active = hubstate.has_active_dialog(visible) or hubstate.question_dialog(visible) or hubstate.unread_dialog(visible)
                sig = hubstate.dialog_id(hubstate.dialog_text(visible)) if active and not hubstate.key_menu(visible) else ""
                if not ask_sig or not sig or sig != ask_sig:
                    return hubstate.Msg(_t("确认框已经变了，这次没按"), "ask_gone")
            elif "menu_sig" in d:
                now = hubstate.key_menu(screen(n, 0, fresh=True))
                if not now or now != d["menu_sig"]:
                    return hubstate.Msg(_t("菜单已经关了，这次没按"), "menu_gone")
            elif key_name == "esc" and not d.get("manual"):
                visible = screen(n, 0, fresh=True)
                if (visible.strip() and not hubstate.question_dialog(visible)
                        and not hubstate.key_menu(visible)):
                    return hubstate.Msg(_t("确认框已经变了，这次没按"), "ask_gone")
            tmux("send-keys", "-t", f"{_session()}:{n}", KEYS[key_name])
        return {"esc": _t("已按 Esc"), "enter": _t("已按回车"), "up": _t("已按 ↑"), "down": _t("已按 ↓"),
                "left": _t("已按 ←"), "right": _t("已按 →"),
                "ctrlc": _t("已中断"), "tab": _t("已切换模式"), "space": _t("已按空格"),
                "tabkey": _t("已按 Tab")}.get(d.get("key"), "已发送按键")
    if act == "approve_raw":
        return _panel_approve_raw(n, d.get("raw_sig"))
    if act == "approve":
        strict_sig = bool(MULTI or d.get("force") or "ask_sig" in d
                          or d.get("project") or getattr(_UI_TLS, "http_action", False))
        return _panel_approve(n, seen=str(d.get("seen") or ""),
                              ask_sig=(str(d.get("ask_sig") or "") if strict_sig else None))
    if act == "deny":
        with _session_locked(n):
            if agent_exited(n):
                return _t("会话 {} 已退出，屏幕上的确认框是残留，没有代为拒绝。", n)
            if _pane_copy_mode(f"{_session()}:{n}"):
                return hubstate.Msg(_copy_mode_msg(), "copy_mode")
            visible = screen(n, 0, fresh=True)
            reg = load(_home() / "agents.json", {"agents": {}})
            agent_kind = ((reg.get("agents") or {}).get(n) or {}).get("kind")
            if hubstate.onboard_screen(visible, agent_kind):
                return hubstate.Msg(_t("首次使用设置画面，不代为确认，请在面板上点“继续”"), "onboard_bad_kind")
            ask_sig = str(d.get("ask_sig") or "")
            active = (hubstate.has_active_dialog(visible) or hubstate.question_dialog(visible)
                      or hubstate.unread_dialog(visible))
            cur_sig = hubstate.dialog_id(hubstate.dialog_text(visible)) if active and not hubstate.key_menu(visible) else ""
            if not ask_sig or not cur_sig or cur_sig != ask_sig:
                return hubstate.Msg(_t("确认框已经变了，这次没按"), "ask_gone")
            tmux("send-keys", "-t", f"{_session()}:{n}", "Escape")
        return hubstate.Msg(_t("已拒绝"), "denied")
    if act == "up":
        if not _tmux_available():
            return _t("找不到 tmux，无法启动会话。请安装 tmux（macOS 可运行 brew install tmux），或重新安装 THub 使用内置 tmux。")
        # 单个会话“恢复”是用户显式启用；全部恢复不带 --force，不会拉起手动停用会话
        return sh(HUB, "up", *([n, "--force"] if n else ["--manual"]), timeout=60, panel=True)
    if act == "ensure-deliverd":
        return sh(HUB, "ensure-deliverd", timeout=30)
    if act == "iterm":
        if not hubplat.is_mac():
            return f"tmux attach -t {_session()}"
        out = sh(HUB, "attach", "--tabs")
        with _CLIENTS_LOCK:
            _CLIENTS_CACHE["ts"] = 0.0
            _CLIENTS_CACHE["sessions"] = None
        return out
    if act == "boss":
        return sh(HUB, "boss", n, panel=True)
    if act == "session_delete":
        return session_delete(d)
    if act == "stop":
        return sh(HUB, "stop", n, timeout=20, panel=True)
    if act == "quota-auto-resume":
        enabled = bool(d.get("enabled"))
        if not hubquota.set_auto_resume(_home() / "state", n, enabled):
            return _t("当前会话没有额度恢复记录")
        return _t("已开启到点自动继续") if enabled else _t("已关闭到点自动继续")
    if act == "add":
        if str(_project() or "") == "hq":
            return _t("出错：大总管项目不能新建普通会话；请先选择或新建一个项目")
        name = d.get("name", "")
        if not valid_name(name):
            return _t("出错：名字只能用字母、数字、下划线、点、横线，1–32 个字符")
        if known_agent(name):
            return _t("出错：已有同名会话 {}", name)
        label = None
        if d.get("label") is not None and str(d.get("label")).strip() != "":
            label, err = normalize_label(d.get("label"))
            if err:
                return _t("出错：{}", err)
        if d.get("provider"):
            args = [HUB, "add", name, "--provider", d["provider"]]
        else:
            args = [HUB, "add", name, d["kind"]]
        for k in ("model", "cwd", "role"):
            if d.get(k):
                args += [f"--{k}", d[k]]
        if d.get("boss"):
            args.append("--boss")
        if d.get("mkdir"):
            args.append("--mkdir")
        out = sh(*args)
        if "已登记" not in out:
            return _t("出错：") + (out.strip() or _t("创建会话失败"))
        if label is not None:
            code, payload = set_label(name, label)
            if code != 200:
                return _t("出错：") + (payload.get("error") or _t("设置显示名失败"))
        try:
            up_out = sh(HUB, "up", name, timeout=60)
        except Exception as e:
            up_out = _t("启动失败：{}", e)
        up_text = str(up_out or "").strip()
        # 会话名本身可能含 fail/error：先去掉完整的名字再判断，不动别的词
        probe = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_.-])", "", up_text)
        if (not up_text) or re.search(
                r"启动失败|跳过启动|需要登录|需要重新登录|无法启动|未启动|没有启动|失败|error|fail|timeout",
                probe, re.I):
            reason = up_text or _t("没有返回启动结果")
            return out + _t("\n会话已创建，但没启动起来：") + reason
        return _t("已创建 {}，已启动", label or name)
    if act == "setkey":
        # key 通过 stdin 传给 hub，落在钥匙串；网页前端不保存
        out = sh(HUB, "provider", "set-key", d["id"], "--stdin", inp=str(d.get("key", "")) + "\n")
        with _KEY_CACHE_LOCK:
            _key_cache.pop(str(d.get("id")), None)
        hubusage.clear_balance_cache()
        return out
    if act == "ptest":
        return sh(HUB, "provider", "test", d["id"], timeout=40)
    if act == "login":
        return sh(HUB, "login", str(d.get("id", "")), timeout=20)
    if act == "login_input":
        return login_input(d)
    if act == "onboard_continue":
        return onboard_continue(d)
    if act == "role":
        return sh(HUB, "role", n, *([str(d.get("role", ""))] if d.get("role") else []))
    if act == "connect_helper":
        pid = str(d.get("provider", ""))
        if provider_config(pid).get("kind") not in ("claude-shell",):
            return _t("该厂商暂不支持安全配置助手（请选 Claude/DeepSeek/Kimi/GLM/Qwen 等 Claude 外壳）")
        role = (_t("配置助手：用大白话帮用户接入厂商/选模型；需要 key 时运行 "
                "hub provider request-key <id>，等面板安全输入，绝不索要或打印 key。"))
        # 助手落在干净空目录：不加载项目 .claude/settings，也读不到工作区文件
        hd = (projects.ROOT if MULTI else _home()) / "helper-cwd"
        try:
            hd.mkdir(parents=True, exist_ok=True)
            os.chmod(hd, 0o700)
        except OSError:
            pass
        out = sh(HUB, "add", "setup-helper", "--provider", pid, "--role", role,
                 "--cwd", str(hd), timeout=60)
        out += "\n" + sh(HUB, "role", "setup-helper", role, "--helper")
        out += "\n" + sh(HUB, "up", "setup-helper", timeout=120)
        return out
    if act == "key_submit":
        nonce = str(d.get("nonce", "")); key_in = str(d.get("key", "")) + "\n"
        if MULTI:
            for nm in projects.active():
                with use_project(nm):
                    out = sh(HUB, "provider", "key-pending", timeout=10)
                    try:
                        pending = json.loads(out)
                    except ValueError:
                        pending = {}
                    if nonce and pending.get("nonce") == nonce:
                        out = sh(HUB, "provider", "key-submit", nonce, "--stdin", inp=key_in, timeout=30)
                        with _KEY_CACHE_LOCK:
                            _key_cache.clear()
                        hubusage.clear_balance_cache()
                        return out
            return _t("请求已过期")
        out = sh(HUB, "provider", "key-submit", nonce, "--stdin", inp=key_in, timeout=30)
        with _KEY_CACHE_LOCK:
            _key_cache.clear()
        hubusage.clear_balance_cache()
        return out
    if act == "ignore_switch":
        return sh(HUB, "model", n, "--ignore", timeout=20)
    if act in ("model_switch", "model"):
        args = [HUB, "model", n]
        if d.get("provider"):
            args += ["--provider", str(d["provider"])]
        if d.get("model"):
            args += ["--model", str(d["model"])]
        if "effort" in d and d.get("effort") is not None:
            args += ["--effort", str(d.get("effort") or "")]
        return sh(*args, timeout=60)
    if act == "task_add":
        return _task_add_action(d)
    if act == "task_update":
        return _task_update_action(d)
    if act == "timeline_read":
        return _timeline_read_action(d)
    if act == "inbox_cancel":
        nm = str(d.get("name") or "")
        if not valid_name(nm) or not known_agent(nm):
            return _t("出错：没有会话 {}", nm)
        ok, msg = inbox_cancel(nm, str(d.get("id") or ""))
        return msg if ok else _t("出错：") + msg
    if act == "user_inbox_read":
        eid = d.get("id")
        all_items = bool(d.get("all"))
        if not eid and not all_items:
            return _t("缺少消息 id")
        hit = user_inbox_mark_read(str(eid) if eid else None, all_items=all_items)
        if all_items:
            return _t("已标记已读 {} 条", hit)
        if not hit:
            return _t("没有这条未读消息")
        return _t("已标记已读")
    if act == "chief_pause":
        return sh(HUB, "chief", "pause", timeout=60, panel=True)
    if act == "chief_resume":
        return sh(HUB, "chief", "resume", timeout=120, panel=True)
    if act == "chief_hint_dismiss":
        try:
            with hubconfig.locked():
                cfg = hubconfig.load()
                cfg["chief_hint_dismissed"] = True
                hubconfig.save(cfg)
        except OSError:
            return _t("出错：保存设置失败：无法写入全局配置目录（可能没有权限，或当前沙箱只读）；设置没有保存。")
        return _t("已暂不提示")
    if act == "task_output":
        return sh(HUB, "task", "output", str(d["id"]), str(d.get("dir", "")), panel=True)
    if act in ("review_comment_add", "review_comment_create", "review_comments_add", "add_review_comment"):
        out = review_comment_add(d.get("task_id", d.get("id")), d.get("file"), d.get("line"),
                                 d.get("gen"), d.get("text"), d.get("side"))
        if not out.get("ok"):
            return _t("出错：{}", out.get("error") or _t("操作失败"))
        return _t("批注已保存")
    if act in ("review_comment_delete", "review_comments_delete", "delete_review_comment"):
        out = review_comment_delete(d.get("task_id", d.get("id")), d.get("comment_id"))
        if not out.get("ok"):
            return _t("出错：{}", out.get("error") or _t("操作失败"))
        return _t("批注已删除")
    if act == "task_review":
        tid = str(d.get("id") or d.get("task_id") or "").lstrip("#")
        verdict = str(d.get("verdict") or "").strip().lower()
        if verdict not in ("accept", "rework"):
            return _t("用法: hub task review <任务id> --verdict accept|rework [--reason 原因] [--round N]")
        t = _task(tid)
        if not t:
            return _t("出错：没有任务 #{}", tid)
        rnd = d.get("round")
        if rnd not in (None, ""):
            try:
                rnd_i = int(rnd)
            except (TypeError, ValueError):
                return _t("操作失败")
            if rnd_i != _pc_delivered_round(t):
                return _t("验收轮次已变化，请刷新")
            args = [HUB, "task", "review", tid, "--verdict", verdict, "--round", str(rnd_i)]
        else:
            args = [HUB, "task", "review", tid, "--verdict", verdict]
        if "comment_ids" in d:
            refresh_err = _t("批注已变更或被删除，请刷新")
            comment_ids = d.get("comment_ids")
            if (not isinstance(comment_ids, list) or not comment_ids
                    or any(not isinstance(x, str) or not x.strip() for x in comment_ids)):
                return _t("出错：{}", refresh_err)
            payload = review_comments_payload(tid)
            if not payload.get("ok"):
                return _t("出错：{}", payload.get("error") or refresh_err)
            cur_gen = _review_current_gen(t)
            eff_round = rnd_i if rnd not in (None, "") else _pc_delivered_round(t)
            if cur_gen <= 0 or eff_round != cur_gen:
                return _t("出错：{}", refresh_err)
            active_ids = {str(c.get("id") or "") for c in payload.get("comments", [])
                          if isinstance(c, dict) and not c.get("stale") and not c.get("outdated")
                          and str(c.get("gen")) == str(cur_gen)}
            req_ids = [x.strip() for x in comment_ids]
            if len(req_ids) != len(set(req_ids)) or set(req_ids) != active_ids:
                return _t("出错：{}", refresh_err)
        reason = str(d.get("reason") or "").strip()
        if reason:
            args += ["--reason", reason]
        return sh(*args, panel=True)
    if act == "pending_failure_close":
        eid = str(d.get("id") or "").strip()
        if not eid:
            return _t("缺少消息 id")
        p = _pc_ledger_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        lf = open(p.parent / ".pending_center.lock", "w")
        try:
            fcntl.flock(lf, fcntl.LOCK_EX)
            ledger = _pc_ledger_load()
            proj = str(d.get("project") if d.get("project") is not None else (_project() or ""))
            key = str(d.get("key") or "")
            now = time.time()
            rec = {
                "project": proj, "id": eid, "dedupe_key": key,
                "category": "failed", "failure_kind": str(d.get("failure_kind") or ""),
                "reason": _pc_sanitize_text(d.get("reason") or "", 240),
                "summary": _pc_sanitize_text(d.get("summary") or "", 160),
                "title": str(d.get("title") or d.get("name") or ""),
                "first_seen": d.get("first_seen"),
                "closed_at": now, "closed_iso": _pc_iso(now),
                "resolution": "closed",
            }
            _pc_register_closed_failure(ledger, rec)
            ledger["closed_failures"] = _pc_trim_closed_failures(ledger.get("closed_failures") or [])
            _pc_save_ledger(ledger)
        finally:
            try:
                fcntl.flock(lf, fcntl.LOCK_UN)
            finally:
                lf.close()
        return _t("已结案")
    if act == "pending_failure_close_batch":
        items = d.get("items") if isinstance(d, dict) else None
        if not isinstance(items, list):
            return _t("出错：{}", _t("编号格式不对"))
        if len(items) > 500:
            return _t("出错：{}", _t("一次最多结案 {} 条", 500))
        pairs = []
        for it in items:
            if not isinstance(it, dict):
                return _t("出错：{}", _t("编号格式不对"))
            proj, eid = it.get("project"), it.get("id")
            if not isinstance(proj, str) or not isinstance(eid, str):
                return _t("出错：{}", _t("编号格式不对"))
            proj, eid = proj.strip(), eid.strip()
            if (not eid or (proj and not valid_name(proj)) or (not proj and MULTI)
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", eid)):
                return _t("出错：{}", _t("编号格式不对"))
            pairs.append((proj, eid))
        if not pairs:
            return _t("已结案 {} 条，跳过 {} 条", 0, 0)
        p = _pc_ledger_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        lf = open(p.parent / ".pending_center.lock", "w")
        closed_n = skipped_n = 0
        try:
            fcntl.flock(lf, fcntl.LOCK_EX)
            ledger = _pc_ledger_load()
            closed = ledger.get("closed_failures") if isinstance(ledger.get("closed_failures"), list) else []
            closed = [dict(x) for x in closed if isinstance(x, dict)]
            active = _pc_delivery_failed_index()
            closed_ids = {(str(x.get("project") or ""), str(x.get("id") or "")) for x in closed}
            closed_keys = {(str(x.get("project") or ""), str(x.get("dedupe_key") or ""))
                           for x in closed if x.get("dedupe_key")}
            closed_mids = set()
            for x in closed:
                p0 = str(x.get("project") or "")
                dk = str(x.get("dedupe_key") or "")
                if dk.startswith(f"failed|{p0}|delivery|"):
                    closed_mids.add((p0, dk.split("|", 3)[3]))
            now = time.time()
            added_any = False
            for proj, eid in pairs:
                rec = active.get((proj, eid))
                if not rec:
                    skipped_n += 1
                    continue
                mid, key = rec["message_id"], rec["dedupe_key"]
                if ((proj, eid) in closed_ids or (proj, key) in closed_keys
                        or (proj, key) in closed_ids or (proj, mid) in closed_ids
                        or (proj, mid) in closed_mids):
                    skipped_n += 1
                    continue
                newrec = {
                    "project": proj, "id": eid, "dedupe_key": key,
                    "category": "failed", "failure_kind": "delivery",
                    "reason": rec["reason"], "summary": rec["summary"], "title": rec["title"],
                    "first_seen": rec["first_seen"],
                    "closed_at": now, "closed_iso": _pc_iso(now),
                    "resolution": "closed",
                }
                if _pc_register_closed_failure(ledger, newrec):
                    closed_n += 1
                    added_any = True
                    closed_ids.add((proj, eid))
                    closed_keys.add((proj, key))
                    closed_mids.add((proj, mid))
                else:
                    skipped_n += 1
            if added_any:
                ledger["closed_failures"] = _pc_trim_closed_failures(ledger.get("closed_failures") or [])
                _pc_save_ledger(ledger)
        finally:
            try:
                fcntl.flock(lf, fcntl.LOCK_UN)
            finally:
                lf.close()
        return _t("已结案 {} 条，跳过 {} 条", closed_n, skipped_n)
    if act in ("assign", "done", "block", "note"):
        if act == "assign" and not known_agent(d.get("to")):
            return _t("没有会话 {}（可能已改名/删除）", d.get('to'))
        extra = [d["to"]] if act == "assign" else [d.get("text", "")]
        return sh(HUB, "task", act, str(d["id"]), *extra, panel=True)
    if act == "handoff":
        # 把 from 名下所有未完成任务转给 to（额度用完一键转交）
        src, tgt = d.get("from", ""), d.get("to", "")
        if not known_agent(src) or not known_agent(tgt):
            return _t("没有会话 {}（可能已改名/删除）", src if not known_agent(src) else tgt)
        tasks = load(_home() / "tasks.json", {"items": []})["items"]
        ids = [t["id"] for t in tasks if t.get("owner") == src and t.get("status") != "完成"]
        if not ids:
            return _t("{} 名下没有未完成任务", src)
        outs = [sh(HUB, "task", "handoff", str(i), tgt, panel=True) for i in ids]
        bad = [o for o in outs if "出错" in o or "用法" in o or "无法" in o]
        return _t("已把 {} 个任务转给 {}", len(ids), tgt) + ("\n" + _join("\n", bad) if bad else "")
    if act == "setup":
        # 首次向导：按每个成员的真实结果返回成功/失败（看退出码，不靠猜成功文字）
        def _run_setup(args, inp=None, timeout=30, panel=False):
            try:
                return sh_rc(*args, inp=inp, timeout=timeout, panel=panel)
            except Exception as e:
                return 1, str(e)

        def _clean_reason(text, key=""):
            s = text or ""
            if key:
                s = s.replace(str(key), "***")
            keep = []
            for ln in s.splitlines():
                t = ln.strip()
                if not t or t.startswith("hub ") or "hub attach --tabs" in t:
                    continue
                keep.append(t)
            return (keep[0] if keep else (s.strip()[:200] or _t("操作失败")))

        results, created, failed = [], [], []
        for m in d.get("members") or []:
            if not isinstance(m, dict) or m.get("skip"):
                continue
            name = str(m.get("name") or "").strip()
            pid = str(m.get("provider") or "").strip()
            if not name or not pid:
                reason = _t("缺少名字或厂商")
                results.append({"name": name, "ok": False, "created": False, "reason": reason})
                failed.append({"name": name or _t("（未命名）"), "reason": reason})
                continue
            if not valid_name(name):
                reason = _t("名字不合法：{}（只能用字母、数字、下划线、点、横线，1–32 个字符）", name)
                results.append({"name": name, "ok": False, "created": False, "reason": reason})
                failed.append({"name": name, "reason": reason})
                continue
            key = str(m.get("key") or "")
            if key.strip():
                krc, kout = _run_setup([HUB, "provider", "set-key", pid, "--stdin"], inp=key + "\n", timeout=30)
                kfail = (krc != 0 or "保存失败" in kout or "没有读到 key" in kout or "没有 provider" in kout)
                if kfail:
                    reason = _clean_reason(kout, key)
                    results.append({"name": name, "ok": False, "created": False, "reason": reason})
                    failed.append({"name": name, "reason": reason})
                    continue
            args = [HUB, "add", name, "--provider", pid]
            for k in ("model", "role"):
                if m.get(k):
                    args += [f"--{k}", str(m[k])]
            if m.get("boss"):
                args.append("--boss")
            rc, out = _run_setup(args, timeout=30, panel=True)
            if rc != 0:
                reason = _clean_reason(out, key)
                results.append({"name": name, "ok": False, "created": False, "reason": reason})
                failed.append({"name": name, "reason": reason})
                continue
            created.append(name)
            results.append({"name": name, "ok": True, "created": True, "reason": ""})
        # hub up 对单个会话启动失败也返回 0，要逐行看每个会话的结果
        not_started = []
        if created:
            _urc, uout = _run_setup([HUB, "up", *created], timeout=180)
            for name in created:
                said = [ln.strip()[len(name) + 1:].strip() for ln in uout.splitlines()
                        if ln.strip().startswith(name + ":")]
                if any(x in ("新建会话", "恢复会话", "已在运行") for x in said):
                    continue
                reason = said[0] if said else _clean_reason(uout)
                not_started.append({"name": name, "reason": re.sub(r"^启动失败——", "", reason)})
        if not created and not failed:
            reason = _t("没有可创建的会话（可能都勾了跳过）")
            return {"ok": False, "created": [], "failed": [{"name": "", "reason": reason}],
                    "results": [], "not_started": [], "started": False}
        return {"ok": not failed and not not_started, "created": created, "failed": failed,
                "results": results, "not_started": not_started,
                "started": bool(created) and not not_started}
    if act == "project_new":
        args = [HUB, "project", "new", str(d.get("name", ""))]
        for k, flag in (("title", "title"), ("goal", "goal"), ("team", "team"),
                        ("boss_provider", "boss-provider"), ("boss_model", "boss-model"),
                        ("workdir", "workdir")):
            if d.get(k):
                args += [f"--{flag}", str(d[k])]
        if d.get("team_members"):
            args += ["--members-json", json.dumps(d["team_members"], ensure_ascii=False)]
        if d.get("mkdir"):
            args.append("--mkdir")
        with _projects_locked():
            return sh(*args, timeout=60)
    if act == "open_workdir":
        wd = (projects.get(str(d.get("name", ""))) or {}).get("workdir") or ""
        if not wd:
            return _t("这个项目没有登记工作目录")
        pth = Path(os.path.expanduser(wd))
        try:
            pth = pth.resolve()
        except OSError:
            return _t("工作目录无效：{}", pth)
        if not pth.is_dir():
            return _t("工作目录不存在：{}", pth)
        if _safe_cwd(str(pth)) is None or _sensitive(pth):
            return _platform_text(_t("该目录是系统/敏感目录，不在 Finder 打开"),
                                  _t("该目录是系统/敏感目录，不在文件管理器中打开"))
        if not hubplat.open_path(pth):
            return _t("出错：打不开文件夹，请自己打开：{}", pth)
        return _platform_text(_t("已在 Finder 打开 {}", pth), _t("已在文件管理器打开 {}", pth))
    if act == "reveal_path":
        return reveal_path(d.get("path", ""), n)
    if act == "open_file":
        return open_file(d.get("path", ""), n)
    if act == "project_archive":
        target = str(d.get("name", ""))
        if not valid_name(target):
            return _t("出错：项目名不对")
        with _project_action_locked(target), _projects_locked():  # 等这个项目正在启动的会话先完成
            return sh(HUB, "project", "archive", target)
    if act == "project_delete":
        target = str(d.get("name", ""))
        if not valid_name(target) or target == "hq":
            return _t("出错：该项目不能移除")
        with _project_action_locked(target), _projects_locked():
            reg = projects.load()
            projs = reg.get("projects") or {}
            meta = projs.get(target)
            if not meta:
                return _t("出错：项目不存在")
            sess = str(meta.get("session") or f"hub-{target}").strip()
            if sess and valid_name(sess):
                try:
                    tmux("kill-session", "-t", sess)
                except Exception:
                    pass
            projs.pop(target, None)
            reg["projects"] = projs
            projects.save(reg)
            return _t("已移除项目「{}」（代码目录已保留）", target)
    if act == "sched_toggle":
        return _sched_toggle_action(d)
    if act == "config_set":
        return sh(HUB, "config", "set", str(d.get("key", "")), str(d.get("value", "")), panel=True)
    return _t("未知操作")


# ---------- v2.6.0 引擎按需惰性 API ----------
# hubworktree / hubdeps / hubci / hubsched 只在对应接口/动作被调用时加载；
# 不新增后台轮询、不抓屏、不自动联网，仅显式请求才触发只读查询或持久化开关。
_ENGINE_SPECS = {
    "worktree": {
        "file": "hubworktree.py", "name": "hubworktree",
        "summary": "任务工作区隔离：独立 worktree / 共享目录 / 只读审查",
        "capabilities": ["worktree", "shared", "readonly", "archive", "merge_preflight"],
    },
    "deps": {
        "file": "hubdeps.py", "name": "hubdeps",
        "summary": "任务依赖 DAG、环检测与自动派单策略",
        "capabilities": ["dag", "cycle_detection", "ready_tasks", "retry_limit", "dispatch_generation"],
    },
    "ci": {
        "file": "hubci.py", "name": "hubci",
        "summary": "GitHub PR/CI 只读关联查询",
        "capabilities": ["pr_view", "pr_list", "pr_checks", "feedback"],
        "network": "explicit_only",
    },
    "sched": {
        "file": "hubsched.py", "name": "hubsched",
        "summary": "定时与事件自动化（日报/夜间回归/失败提醒/任务完成）",
        "capabilities": ["daily_digest", "nightly_regression", "failure_alert", "task_done",
                         "pause_resume", "dedup"],
    },
}
_ENGINE_CACHE = {}
_ENGINE_LOCK = threading.RLock()


def _engine_module(key):
    """按需惰性加载引擎模块；未调用对应 API 前不加载任何引擎。"""
    spec = _ENGINE_SPECS.get(key)
    if not spec:
        raise ValueError(f"unknown engine: {key}")
    with _ENGINE_LOCK:
        mod = _ENGINE_CACHE.get(key)
        if mod is None:
            path = CODEDIR / spec["file"]
            if not path.is_file():
                raise RuntimeError(_t("引擎模块缺失：{}", spec["file"]))
            mod = _load_module(spec["file"], spec["name"])
            _ENGINE_CACHE[key] = mod
        return mod


def _engine_file_available(filename):
    """只读检查模块文件可用性（存在/普通文件/可解码/语法可编译），不执行导入。"""
    p = CODEDIR / filename
    try:
        st = os.lstat(str(p))
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False, _t("不是普通文件")
        src = p.read_text(encoding="utf-8")
        compile(src, filename, "exec")
        return True, ""
    except (OSError, UnicodeError, SyntaxError, ValueError) as e:
        return False, _pc_sanitize_text(str(e), 120)


def _engines_status_payload(proj):
    engines = {}
    avail_n = 0
    loaded_n = 0
    for key, spec in _ENGINE_SPECS.items():
        ok, err = _engine_file_available(spec["file"])
        loaded = key in _ENGINE_CACHE
        item = {
            "available": bool(ok),
            "loaded": bool(loaded),
            "module": spec["file"],
            "summary": spec["summary"],
            "capabilities": list(spec.get("capabilities") or []),
        }
        if spec.get("network"):
            item["network"] = spec["network"]
        if err:
            item["error"] = err
        engines[key] = item
        if ok:
            avail_n += 1
        if loaded:
            loaded_n += 1
    return {
        "ok": True,
        "project": proj or "",
        "engines": engines,
        "summary": {"total": len(engines), "available": avail_n, "loaded": loaded_n},
    }


def _api_project(q=None, d=None):
    """严格校验 API 的项目参数；旧单项目模式保持兼容（project 可省略）。"""
    raw = (q.get("project") or [None])[0] if q else None
    if raw in (None, ""):
        raw = d.get("project") if isinstance(d, dict) else None
    if raw is not None and not isinstance(raw, str):
        raise KeyError("bad project")
    if raw not in (None, ""):
        if not valid_name(raw):
            raise KeyError(raw)
        if MULTI:
            reg = projects.load()
            if raw not in (reg.get("projects") or {}):
                raise KeyError(raw)
        else:
            cur = _project() or ""
            if cur and raw != cur:
                raise KeyError(raw)
    proj = pick_project(q, d)
    if proj is not None:
        if not valid_name(proj):
            raise KeyError(proj)
        if MULTI and proj not in (projects.load().get("projects") or {}):
            raise KeyError(proj)
    return proj


def _parse_pr_query(q):
    vals = q.get("pr") or []
    if len(vals) != 1:
        raise ValueError(_t("pr 必须是正整数"))
    raw = vals[0]
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,12}", raw):
        raise ValueError(_t("pr 必须是正整数"))
    n = int(raw)
    if n <= 0:
        raise ValueError(_t("pr 必须是正整数"))
    return n


def _read_tasks_strict(home):
    p = home / "tasks.json"
    try:
        if not p.exists():
            return []
        text = p.read_text(encoding="utf-8")
    except OSError:
        raise RuntimeError(_t("任务数据不可读"))
    try:
        data = json.loads(text)
    except ValueError:
        raise RuntimeError(_t("任务数据损坏，无法解析依赖"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise RuntimeError(_t("任务数据损坏，无法解析依赖"))
    items = data["items"]
    if not all(isinstance(t, dict) for t in items):
        raise RuntimeError(_t("任务数据损坏，无法解析依赖"))
    return items


def _raw_dep_list(t):
    raw = t.get("depends_on")
    if raw is None:
        raw = t.get("deps")
    if raw is None:
        raw = t.get("dependencies")
    if raw is None:
        return []
    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return []
    out = []
    for dep in raw:
        if isinstance(dep, bool) or dep is None:
            continue
        key = str(dep).strip()
        if key and key not in out:
            out.append(key)
    return out


def _task_deps_payload(proj):
    """只读任务 DAG：调用 hubdeps 校验并返回节点/前置依赖/环状态；损坏 fail-closed。"""
    try:
        tasks = _read_tasks_strict(_home())
    except Exception as e:
        return 500, {
            "ok": False, "project": proj or "", "nodes": [], "dependencies": {},
            "cycle": None, "has_cycle": False, "corrupt": True,
            "error": _pc_sanitize_text(str(e), 200),
        }
    try:
        hd = _engine_module("deps")
    except Exception as e:
        return 500, {
            "ok": False, "project": proj or "", "nodes": [], "dependencies": {},
            "cycle": None, "has_cycle": False, "corrupt": False,
            "error": _t("依赖引擎不可用：{}", _pc_sanitize_text(str(e), 160)),
        }
    try:
        deps_map = hd.validate_dependencies(tasks)
        order = hd.topological_order(tasks)
    except hd.DependencyCycleError as e:
        cycle = list(getattr(e, "path", None) or getattr(e, "cycle", None) or [])
        raw_map = {}
        nodes = []
        for t in tasks:
            tid = str(t.get("id"))
            deps = _raw_dep_list(t)
            raw_map[tid] = deps
            nodes.append({
                "id": tid,
                "title": _pc_sanitize_text(t.get("title") or "", 120),
                "depends_on": deps,
                "dependencies": deps,
                "status": _pc_sanitize_text(t.get("status") or "", 40),
            })
        return 200, {
            "ok": False, "project": proj or "", "nodes": nodes, "dependencies": raw_map,
            "cycle": cycle, "has_cycle": True,
            "error": _t("依赖环：{}", _pc_sanitize_text(str(e), 240)),
        }
    except Exception as e:
        # DepsError 等配置/数据错误 fail-closed，不返回猜测的 DAG
        return 400, {
            "ok": False, "project": proj or "", "nodes": [], "dependencies": {},
            "cycle": None, "has_cycle": False,
            "error": _pc_sanitize_text(str(e), 240),
        }
    nodes = []
    for t in tasks:
        tid = str(t.get("id"))
        deps = list(deps_map.get(tid, []))
        node = {
            "id": tid,
            "title": _pc_sanitize_text(t.get("title") or "", 120),
            "depends_on": deps,
            "dependencies": deps,
            "status": _pc_sanitize_text(t.get("status") or "", 40),
        }
        wm = t.get("workspace_mode")
        if isinstance(wm, str):
            node["workspace_mode"] = wm
        nodes.append(node)
    return 200, {
        "ok": True, "project": proj or "", "nodes": nodes, "dependencies": deps_map,
        "cycle": None, "has_cycle": False, "order": order,
    }


_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_GITHUB_URL_RE = re.compile(
    r"^(?:https?://(?:www\.)?github\.com/|ssh://git@github\.com/|git://github\.com/|github\.com/)",
    re.I)


def _normalize_github_repo(value):
    if not isinstance(value, str):
        return ""
    s = value.strip()
    if not s or "\n" in s or "\x00" in s or len(s) > 500:
        return ""
    if s.startswith("git@github.com:"):
        s = s[len("git@github.com:"):]
    else:
        m = _GITHUB_URL_RE.match(s)
        if m:
            s = s[m.end():]
        elif "://" in s or "@" in s:
            return ""
    s = s.strip("/")
    if s.endswith(".git"):
        s = s[:-4]
    if not _GITHUB_REPO_RE.fullmatch(s):
        return ""
    owner, name = s.split("/", 1)
    if owner in (".", "..") or name in (".", "..") or ".." in owner or ".." in name:
        return ""
    return f"{owner}/{name}"


def _git_origin_url(path):
    """只读解析本地 repo 的 .git/config 中 origin url（不启动 git/网络）。"""
    try:
        root = Path(str(path))
        gitp = root / ".git"
        if gitp.is_dir():
            cfg = gitp / "config"
        elif gitp.is_file():
            txt = gitp.read_text(encoding="utf-8", errors="ignore")[:4096]
            m = re.match(r"\s*gitdir:\s*(.+)", txt)
            if not m:
                return ""
            gd = Path(m.group(1).strip())
            if not gd.is_absolute():
                gd = root / gd
            cfg = gd / "config"
        else:
            return ""
        if not cfg.is_file() or cfg.is_symlink():
            return ""
        text = cfg.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    in_origin = False
    url = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_origin = bool(re.match(r'^\[remote\s+"origin"\]$', line, re.I))
            continue
        if in_origin:
            m = re.match(r"^url\s*=\s*(.+)$", line, re.I)
            if m:
                url = m.group(1).strip().strip('"').strip("'")
    return url


def _resolve_project_github_repo(proj):
    """从项目配置/工作目录/task workspace 解析唯一 GitHub 仓库；歧义或缺失 fail-closed。"""
    meta = {}
    home = _home()
    if MULTI and proj:
        try:
            meta = (projects.load().get("projects") or {}).get(proj) or {}
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
    for key in ("repo", "github_repo", "github", "repository"):
        val = meta.get(key) if isinstance(meta, dict) else None
        if val not in (None, ""):
            repo = _normalize_github_repo(str(val))
            if not repo:
                raise ValueError(_t("项目配置的 GitHub 仓库格式不合法"))
            return repo
    repos = []
    dirs = []
    for k in ("workdir", "dir"):
        val = meta.get(k) if isinstance(meta, dict) else None
        if isinstance(val, str) and val.strip():
            dirs.append(val.strip())
    if MULTI and proj:
        try:
            dirs.append(str(projects.project_dir(proj)))
        except Exception:
            pass
    dirs.append(str(home))
    seen = set()
    for d in dirs:
        if d in seen:
            continue
        seen.add(d)
        repo = _normalize_github_repo(_git_origin_url(d))
        if repo and repo not in repos:
            repos.append(repo)
    try:
        tasks = _read_tasks_strict(home)
    except Exception:
        tasks = []
    for t in tasks:
        if not isinstance(t, dict):
            continue
        roots = []
        ws = t.get("workspace")
        if isinstance(ws, dict) and isinstance(ws.get("repo_root"), str):
            roots.append(ws["repo_root"])
        if isinstance(t.get("repo_root"), str):
            roots.append(t["repo_root"])
        for d in roots:
            if d in seen:
                continue
            seen.add(d)
            repo = _normalize_github_repo(_git_origin_url(d))
            if repo and repo not in repos:
                repos.append(repo)
    if len(repos) == 1:
        return repos[0]
    if len(repos) > 1:
        raise ValueError(_t("项目关联多个 GitHub 仓库，请明确配置项目仓库"))
    try:
        reg = load(home / "agents.json", {"agents": {}})
        for a in (reg.get("agents") or {}).values():
            if isinstance(a, dict) and isinstance(a.get("cwd"), str):
                d = a["cwd"]
                if d in seen:
                    continue
                seen.add(d)
                repo = _normalize_github_repo(_git_origin_url(d))
                if repo and repo not in repos:
                    repos.append(repo)
    except Exception:
        pass
    if len(repos) == 1:
        return repos[0]
    if len(repos) > 1:
        raise ValueError(_t("项目关联多个 GitHub 仓库，请明确配置项目仓库"))
    raise ValueError(_t("项目未配置可用的 GitHub 仓库"))


def _task_ci_payload(proj, pr):
    """显式用户请求的只读 PR/CI 查询；失败只返回脱敏提示。"""
    try:
        repo = _resolve_project_github_repo(proj)
    except Exception as e:
        return 400, {"ok": False, "project": proj or "", "pr": pr,
                     "error": _pc_sanitize_text(str(e), 160)}
    try:
        ci = _engine_module("ci")
    except Exception as e:
        return 500, {"ok": False, "project": proj or "", "pr": pr,
                     "error": _t("CI 引擎不可用：{}", _pc_sanitize_text(str(e), 160))}
    try:
        info = ci.fetch_pr_info(repo, pr)
        if not isinstance(info, dict):
            raise RuntimeError("invalid CI response")
    except Exception as e:
        detail = _pc_sanitize_text(str(e), 200)
        return 502, {"ok": False, "project": proj or "", "repo": repo, "pr": pr,
                     "error": _t("CI 查询失败：{}", detail) if detail else _t("CI 查询失败")}
    out = {"ok": True, "project": proj or "", "repo": repo, "pr": pr, "pr_info": info}
    for k in ("number", "title", "state", "is_draft", "url", "head_ref", "head_sha",
              "base_ref", "ci_status", "checks", "failure_summary"):
        if k in info:
            out[k] = info[k]
    return 200, out


def _sched_paths():
    state = _home() / "state"
    return state / "scheduler.json", state / "scheduler-state.json"


def _sched_toggle_action(d):
    """POST /api/act sched_toggle：strict bool 暂停/恢复 hubsched 全局或单条规则。"""
    if not isinstance(d, dict):
        return {"ok": False, "error": _t("请求格式不对")}
    vals = []
    if "paused" in d:
        vals.append(d.get("paused"))
    if "pause" in d:
        vals.append(d.get("pause"))
    if "enabled" in d:
        en = d.get("enabled")
        vals.append((not en) if isinstance(en, bool) else en)
    if not vals:
        return {"ok": False, "error": _t("paused 必须是布尔值")}
    for v in vals:
        if not isinstance(v, bool):
            return {"ok": False, "error": _t("paused 必须是布尔值")}
    if len(set(vals)) > 1:
        return {"ok": False, "error": _t("paused 参数冲突")}
    paused = vals[0]
    rule = d.get("rule_id", d.get("rule"))
    if "global" in d:
        g = d.get("global")
        if not isinstance(g, bool):
            return {"ok": False, "error": _t("global 必须是布尔值")}
        if g:
            if rule not in (None, ""):
                return {"ok": False, "error": _t("全局开关不能同时指定规则")}
            rule = None
        elif rule in (None, ""):
            return {"ok": False, "error": _t("单条规则切换需要 rule_id")}
    if rule in (None, ""):
        rule = None
    else:
        if not isinstance(rule, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", rule)                 or rule in (".", "..") or ".." in rule:
            return {"ok": False, "error": _t("规则 ID 不合法")}
    try:
        hs = _engine_module("sched")
    except Exception as e:
        return {"ok": False, "error": _t("调度引擎不可用：{}", _pc_sanitize_text(str(e), 160))}
    cfg_path, state_path = _sched_paths()
    try:
        if os.path.lexists(str(cfg_path)):
            sc = hs.Scheduler(config_path=str(cfg_path), state_path=str(state_path))
        else:
            sc = hs.Scheduler({"rules": []}, str(state_path))
        ps = sc.pause(rule) if paused else sc.resume(rule)
        msg = _t("已暂停定时与事件自动化") if paused else _t("已恢复定时与事件自动化")
        return {"ok": True, "paused": ps, "rule_id": rule or "", "message": msg}
    except Exception as e:
        return {"ok": False, "error": _t("调度状态切换失败：{}", _pc_sanitize_text(str(e), 160))}


_TIMELINE_CACHE = {"mod": None}
_TIMELINE_LOCK = threading.RLock()


def _timeline_module():
    """按需惰性加载时间线模块；状态/轮询接口不加载它。"""
    with _TIMELINE_LOCK:
        mod = _TIMELINE_CACHE.get("mod")
        if mod is None:
            path = CODEDIR / "hubtimeline.py"
            if not path.is_file():
                raise RuntimeError(_t("时间线模块缺失：hubtimeline.py"))
            mod = _load_module("hubtimeline.py", "hubtimeline")
            _TIMELINE_CACHE["mod"] = mod
        return mod


def _timeline_get_payload(proj, q):
    """只读时间线：支持 kind（单个或逗号分隔）与 unread=1 过滤，不写任何文件。"""
    raw_kind = (q.get("kind") or [""])[0] if q else ""
    kind_raw = str(raw_kind or "").strip().lower()
    if kind_raw in ("all", "全部", "*"):
        kind_raw = ""
    try:
        tl = _timeline_module()
    except Exception as e:
        return 500, {"ok": False, "project": proj or "", "items": [], "events": [],
                     "error": _t("时间线模块不可用：{}", _pc_sanitize_text(str(e), 160))}
    allowed = tuple(getattr(tl, "KINDS", ()))
    kind_arg = None
    if kind_raw:
        parts = [x.strip() for x in re.split(r"[,\s]+", kind_raw) if x.strip()]
        if not parts or any(x not in allowed for x in parts):
            return 400, {"ok": False, "project": proj or "", "items": [], "events": [],
                         "error": _t("未知的时间线类型：{}", _pc_sanitize_text(kind_raw, 40))}
        kind_arg = parts[0] if len(parts) == 1 else parts
    unread_vals = [str(x).strip().lower() for x in ((q.get("unread") or []) if q else [])]
    unread = any(x in ("1", "true", "yes", "on") for x in unread_vals)
    state_dir = _home() / "state"
    try:
        all_items = tl.read_events(state_dir)
        items = all_items if (kind_arg is None and not unread) else tl.read_events(
            state_dir, kind=kind_arg, unread=unread)
    except Exception as e:
        return 500, {"ok": False, "project": proj or "", "items": [], "events": [],
                     "error": _t("读取时间线失败：{}", _pc_sanitize_text(str(e), 160))}
    payload = {
        "ok": True,
        "project": proj or "",
        "items": items,
        "events": items,
        "total": len(items),
        "unread": sum(1 for x in all_items if not x.get("read")),
    }
    return 200, payload


_WORKTREE_ROOT_NAMES = ("worktrees", "workspaces", "worktree", "workspace", "ws")


def _trusted_project_worktree_roots(proj):
    """由当前 project 推导可信 worktree 工作目录根，不信任任务里自报的任意路径。"""
    roots, seen = [], set()

    def add(p, shared=False):
        try:
            raw = str(p)
            if not raw or "\x00" in raw:
                return
            pa = os.path.normpath(os.path.abspath(os.path.expanduser(raw)))
            pr = os.path.realpath(pa)
        except (OSError, ValueError):
            return
        key = (pa, pr)
        if key in seen:
            # 同一个根既是本地又是共享：按更严格的本地/项目归属规则处理
            for i, (a, r, sh) in enumerate(roots):
                if a == pa or r == pr:
                    roots[i] = (a, r, bool(sh and shared))
            return
        seen.add(key)
        roots.append((pa, pr, bool(shared)))

    home = Path(os.path.abspath(str(_home())))
    for base in (home, home / "state"):
        for nm in _WORKTREE_ROOT_NAMES:
            add(base / nm)
    if MULTI:
        try:
            meta = projects.get(proj) if proj else {}
        except Exception:
            meta = {}
        if isinstance(meta, dict):
            for key in ("workspace_root", "worktree_root", "worktrees_dir", "worktree_dir"):
                val = meta.get(key)
                if isinstance(val, str) and val.strip():
                    add(val)
            wd = meta.get("workdir")
            if isinstance(wd, str) and wd.strip():
                try:
                    wd_abs = Path(os.path.abspath(os.path.expanduser(wd)))
                    for nm in (".thub-worktrees", ".worktrees", "worktrees", "workspaces"):
                        add(wd_abs / nm)
                except (OSError, ValueError):
                    pass
        try:
            base = Path(os.path.abspath(str(projects.ROOT)))
        except Exception:
            base = None
        if base is not None:
            for nm in _WORKTREE_ROOT_NAMES:
                add(base / nm, shared=True)
    return roots


def _trusted_recipes_worktree(proj, task):
    """返回 (可信 worktree 路径, 错误信息)。错误信息非空时 fail-closed。"""
    if not isinstance(task, dict):
        return "", _t("任务数据不合法")
    ws = task.get("workspace") if isinstance(task.get("workspace"), dict) else None
    mode = str((ws or {}).get("mode") or task.get("workspace_mode") or "").strip()
    if mode != "worktree":
        return "", ""
    if ws is None:
        raw_path = task.get("worktree_path")
        if isinstance(raw_path, str) and raw_path.strip():
            return "", _t("缺少可信的 workspace_root")
        return "", ""
    raw_root = ws.get("workspace_root")
    raw_path = ws.get("path")
    if not isinstance(raw_root, str) or not raw_root.strip():
        return "", _t("缺少可信的 workspace_root")
    try:
        if ("\x00" in raw_root or len(raw_root) > 4096
                or any(ord(ch) < 32 for ch in raw_root) or not os.path.isabs(raw_root)):
            raise ValueError
        if any(part == ".." for part in Path(raw_root).parts):
            raise ValueError
        st = os.lstat(raw_root)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError
        root_abs = os.path.normpath(os.path.abspath(raw_root))
        root_real = os.path.realpath(root_abs)
        if root_abs != root_real:
            raise ValueError
    except (OSError, ValueError):
        return "", _t("workspace_root 不安全或不属于当前项目")
    matched = None
    for c_abs, c_real, shared in _trusted_project_worktree_roots(proj):
        if root_abs == c_abs or root_real == c_real:
            matched = (root_real, shared)
            break
    if matched is None:
        return "", _t("workspace_root 不受当前项目信任")
    root_real, shared = matched
    wt = _task_worktree_path(task)
    if not wt:
        if isinstance(raw_path, str) and raw_path.strip():
            return "", _t("worktree 路径不安全或不可用")
        return "", ""
    try:
        real_wt = os.path.realpath(wt)
        rel = os.path.relpath(real_wt, root_real)
        if rel in ("", ".") or rel == ".." or rel.startswith(".." + os.sep):
            return "", _t("worktree 不属于当前项目的可信工作目录根")
        parts = [p for p in rel.split(os.sep) if p]
    except (OSError, ValueError):
        return "", _t("worktree 路径不安全或不可用")
    if not parts:
        return "", _t("worktree 不属于当前项目的可信工作目录根")
    proj_name = str(proj or "")
    if shared:
        if not proj_name or parts[0] != proj_name:
            return "", _t("worktree 指向其他项目或不属于当前项目")
    else:
        if len(parts) >= 2 and parts[0] != proj_name:
            return "", _t("worktree 指向其他项目或不属于当前项目")
    return wt, ""


def _worktree_recipes_payload(proj, q):
    """GET /api/worktree/recipes：只读预览任务 worktree 的声明式启动配方，绝不执行。"""
    raw_task = ""
    if q:
        for key in ("task", "task_id", "id"):
            vals = q.get(key)
            if vals and str(vals[0] if vals[0] is not None else "").strip():
                raw_task = vals[0]
                break
    tid = str(raw_task if raw_task is not None else "").strip().lstrip("#")
    base = {"ok": True, "project": proj or "", "task_id": tid,
            "worktree_path": "", "recipes": [], "preview_only": True}
    if not tid or len(tid) > 64 or any(ord(ch) < 32 for ch in tid):
        return 400, dict(base, ok=False, error=_t("缺少任务 id"))
    try:
        tasks = _read_tasks_strict(_home())
    except Exception as e:
        return 500, dict(base, ok=False, corrupt=True,
                         error=_t("任务数据损坏或不可读：{}", _pc_sanitize_text(str(e), 160)))
    task = next((t for t in tasks if str(t.get("id")).strip().lstrip("#") == tid), None)
    if task is None:
        return 404, dict(base, ok=False, error=_t("没有任务 #{}", tid))
    wt, werr = _trusted_recipes_worktree(proj, task)
    if werr:
        return 400, dict(base, ok=False, error=werr)
    if not wt:
        return 200, base
    try:
        wm = _engine_module("worktree")
    except Exception as e:
        return 500, dict(base, ok=False,
                         error=_t("worktree 引擎不可用：{}", _pc_sanitize_text(str(e), 160)))
    recipe_name = getattr(wm, "RECIPES_FILENAME", ".thub-recipes.json")
    local_file = Path(wt) / recipe_name
    state_file = _home() / "state" / "worktree-recipes.json"
    recipe_file = None
    try:
        if os.path.lexists(str(local_file)):
            recipe_file = local_file
        elif os.path.lexists(str(state_file)):
            recipe_file = state_file
    except OSError:
        recipe_file = None
    try:
        preview = (wm.load_recipes_preview(wt, recipe_file=recipe_file)
                   if recipe_file is not None else wm.load_recipes_preview(wt))
    except Exception as e:
        code = 400 if isinstance(e, getattr(wm, "WorkspaceError", RuntimeError)) else 500
        return code, dict(base, ok=False,
                          error=_t("读取启动配方失败：{}", _pc_sanitize_text(str(e), 200)))
    recipes = preview.get("recipes") if isinstance(preview, dict) else []
    if not isinstance(recipes, list):
        recipes = []
    base["worktree_path"] = wt
    base["recipes"] = recipes
    return 200, base


def _timeline_read_action(d):
    if not isinstance(d, dict):
        return _t("出错：请求格式不对")
    all_items = any(bool(d.get(k)) for k in ("all", "all_items", "all_read"))
    eid = d.get("id", d.get("event_id", d.get("timeline_id")))
    if isinstance(eid, bool):
        return _t("出错：事件 id 不合法")
    if isinstance(eid, (int, float)):
        eid = str(eid)
    if eid is not None and not isinstance(eid, str):
        return _t("出错：事件 id 不合法")
    if isinstance(eid, str) and eid.strip().lower() in ("all", "*"):
        all_items = True
        eid = None
    if not all_items and (eid is None or not str(eid).strip()):
        return _t("缺少事件 id")
    try:
        tl = _timeline_module()
    except Exception as e:
        return _t("出错：时间线模块不可用：{}", _pc_sanitize_text(str(e), 160))
    try:
        hit = tl.mark_read(_home() / "state", None if all_items else str(eid).strip(), all=all_items)
    except Exception as e:
        return _t("出错：标记已读失败：{}", _pc_sanitize_text(str(e), 160))
    if all_items:
        return _t("已标记已读 {} 条", hit)
    if not hit:
        return _t("没有这条未读事件")
    return _t("已标记已读")


_TASK_WORKSPACE_MODES = ("default", "worktree", "shared", "readonly")


def _task_project_home(d):
    """严格校验任务写入的项目归属：只能写当前上下文对应的项目目录。"""
    if not isinstance(d, dict):
        return None, _t("请求格式不对")
    cur_proj = str(_project() or "")
    req = d.get("project")
    if MULTI:
        proj = str(req if req not in (None, "") else cur_proj)
        if not proj or not valid_name(proj):
            return None, _t("没有项目 {}", proj)
        try:
            reg_projects = projects.load().get("projects") or {}
        except Exception:
            return None, _t("项目归属不一致")
        if proj not in reg_projects or cur_proj != proj:
            return None, _t("项目归属不一致")
        try:
            if Path(projects.project_dir(proj)).resolve() != Path(_home()).resolve():
                return None, _t("项目归属不一致")
        except OSError:
            return None, _t("项目归属不一致")
    else:
        if req not in (None, "") and cur_proj and str(req) != cur_proj:
            return None, _t("项目归属不一致")
    return _home(), ""


def _task_data_read_for_write(home, allow_missing=False):
    p = Path(home) / "tasks.json"
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        if allow_missing:
            return {"next": 1, "items": []}
        raise RuntimeError(_t("任务数据不存在"))
    except OSError:
        raise RuntimeError(_t("任务数据不可读"))
    try:
        data = json.loads(text)
    except ValueError:
        raise RuntimeError(_t("任务数据损坏，无法解析依赖"))
    if (not isinstance(data, dict) or not isinstance(data.get("items"), list)
            or not all(isinstance(t, dict) for t in data["items"])):
        raise RuntimeError(_t("任务数据损坏，无法解析依赖"))
    return data


def _task_data_save(home, data):
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    p = home / "tasks.json"
    tmp = home / f".tasks.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = None
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(p))
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
        raise


@contextmanager
def _task_file_lock(home):
    """任务文件锁：O_NOFOLLOW + fstat 普通文件校验，绝不截断符号链接或非普通文件。"""
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    fd = None
    try:
        fd = os.open(str(home / ".lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError(_t("任务锁文件不是普通文件"))
        try:
            os.fchmod(fd, 0o600)
        except OSError as e:
            raise RuntimeError(_t("任务锁文件权限设置失败：{}", e.strerror or e))
        lf = os.fdopen(fd, "r+", encoding="utf-8")
        fd = -1
    except BaseException as e:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if isinstance(e, OSError):
            raise RuntimeError(_t("任务锁文件不可用（可能是符号链接或权限不足）：{}", e.strerror or e))
        raise
    try:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(lf, fcntl.LOCK_UN)
        finally:
            lf.close()


def _task_next_id(data):
    raw = data.get("next") if isinstance(data, dict) else None
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    ids = []
    for t in (data.get("items") or []):
        try:
            s = str(t.get("id")).lstrip("#")
            if s.isdigit():
                ids.append(int(s))
        except Exception:
            pass
    return (max(ids) if ids else 0) + 1


def _task_norm_workspace_mode(value):
    if value is None or value == "":
        return "default"
    if not isinstance(value, str):
        raise ValueError(_t("workspace_mode 不合法"))
    s = value.strip().lower()
    if s in ("", "default", "none"):
        return "default"
    if s not in ("worktree", "shared", "readonly"):
        raise ValueError(_t("workspace_mode 不合法：{}", value))
    return s


def _task_norm_depends(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(_t("depends_on 必须是列表"))
    out, seen = [], set()
    for dep in value:
        if isinstance(dep, bool) or dep is None:
            raise ValueError(_t("依赖 ID 不合法"))
        if isinstance(dep, int):
            if dep <= 0:
                raise ValueError(_t("依赖 ID 不合法"))
            key, val = str(dep), dep
        elif isinstance(dep, str):
            s = dep.strip()
            if not s or len(s) > 64 or any(ord(ch) < 32 for ch in s):
                raise ValueError(_t("依赖 ID 不合法"))
            key, val = s, s
        else:
            raise ValueError(_t("依赖 ID 不合法"))
        if key in seen:
            continue
        seen.add(key)
        out.append(val)
    return out


def _task_validate_graph(tasks):
    try:
        hd = _engine_module("deps")
    except Exception as e:
        raise ValueError(_t("依赖引擎不可用：{}", _pc_sanitize_text(str(e), 120)))
    try:
        hd.validate_dependencies(tasks)
    except Exception as e:
        if str(getattr(e, "self_dependency", "")).lower() == "true" or getattr(e, "self_dependency", False):
            raise ValueError(_t("依赖校验失败：任务不能自依赖（依赖自身）：{}", str(e)))
        if isinstance(e, getattr(hd, "DependencyCycleError", ())):
            raise ValueError(_t("依赖校验失败：存在依赖环：{}", str(e)))
        raise ValueError(_t("依赖校验失败（未知依赖或格式错误）：{}", str(e)))


def _task_add_apply_fields(home, tid, d, wm_present, wm, deps_present, deps):
    with _task_file_lock(home):
        data = _task_data_read_for_write(home, allow_missing=True)
        items = list(data.get("items") or [])
        prospective = [dict(t) for t in items]
        idx = next((i for i, t in enumerate(prospective) if str(t.get("id")) == str(tid)), None)
        if idx is None:
            target = {
                "id": int(tid) if str(tid).isdigit() else tid,
                "title": str(d.get("title") or ""),
                "owner": d.get("to") or None,
                "status": _t("已分配") if d.get("to") else _t("待办"),
                "by": "我",
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "notes": [],
                "reviews": [],
            }
            if d.get("suggest_model"):
                target["suggest_model"] = str(d.get("suggest_model"))
            prospective.append(target)
        else:
            target = prospective[idx]
        if wm_present:
            if wm in (None, "", "default"):
                target.pop("workspace_mode", None)
            else:
                target["workspace_mode"] = wm
        if deps_present:
            if deps:
                target["depends_on"] = deps
                target.pop("deps", None)
                target.pop("dependencies", None)
            else:
                target.pop("depends_on", None)
        # 在锁内对最新完整任务图重新校验，防止与并发 task_update 形成依赖环
        try:
            _task_validate_graph(prospective)
        except ValueError as e:
            raise RuntimeError(_t("任务 #{} 已创建，但属性未保存（部分创建）：{}", tid, e))
        data["items"] = prospective
        if idx is None and str(tid).isdigit() and _task_next_id(data) <= int(tid):
            data["next"] = int(tid) + 1
        _task_data_save(home, data)


def _task_add_action(d):
    if not isinstance(d, dict):
        return _t("出错：请求格式不对")
    home, err = _task_project_home(d)
    if err:
        return _t("出错：{}", err)
    try:
        with _task_file_lock(home):
            pass
    except Exception as e:
        return _t("出错：{}", _pc_sanitize_text(str(e), 200))
    wm_present = "workspace_mode" in d
    deps_present = "depends_on" in d
    try:
        wm = _task_norm_workspace_mode(d.get("workspace_mode")) if wm_present else None
        deps = _task_norm_depends(d.get("depends_on")) if deps_present else None
    except ValueError as e:
        return _t("出错：{}", e)
    title = str(d.get("title") or "")
    try:
        data = _task_data_read_for_write(home, allow_missing=True)
        new_id = _task_next_id(data)
        owner = d.get("to") or None
        prosp = {"id": new_id, "title": title, "owner": owner,
                 "status": _t("已分配") if owner else _t("待办")}
        if deps:
            prosp["depends_on"] = deps
        _task_validate_graph(list(data.get("items") or []) + [prosp])
    except Exception as e:
        return _t("出错：{}", _pc_sanitize_text(str(e), 240))
    out = sh(HUB, "task", "add", d.get("title", ""), *(["--to", d["to"]] if d.get("to") else []),
             *(["--model", d["suggest_model"]] if d.get("suggest_model") else []), panel=True)
    m = re.search(r"#(\d+)", str(out or ""))
    if not m:
        return out
    tid = m.group(1)
    if wm_present or deps_present:
        try:
            _task_add_apply_fields(home, tid, d, wm_present, wm, deps_present, deps)
        except Exception as e:
            detail = _pc_sanitize_text(str(e), 240)
            if "部分创建" in detail or "已创建" in detail:
                return _t("出错：{}", detail)
            return _t("出错：任务 #{} 已创建，但属性未保存（部分创建）：{}", tid, detail)
    out_dir = (d.get("output_dir") or "").strip()
    if out_dir:
        out += "\n" + sh(HUB, "task", "output", tid, out_dir, panel=True)
    return out


def _task_update_action(d):
    if not isinstance(d, dict):
        return _t("出错：请求格式不对")
    home, err = _task_project_home(d)
    if err:
        return _t("出错：{}", err)
    raw_id = d.get("id", d.get("task_id"))
    if isinstance(raw_id, bool) or raw_id is None:
        return _t("出错：缺少任务 id")
    tid = str(raw_id).strip().lstrip("#")
    if not tid or len(tid) > 64 or any(ord(ch) < 32 for ch in tid):
        return _t("出错：任务 id 不合法")
    wm_present = "workspace_mode" in d
    deps_present = "depends_on" in d
    if not wm_present and not deps_present:
        return _t("出错：没有可更新的字段")
    try:
        wm = _task_norm_workspace_mode(d.get("workspace_mode")) if wm_present else None
        deps = _task_norm_depends(d.get("depends_on")) if deps_present else None
    except ValueError as e:
        return _t("出错：{}", e)
    try:
        with _task_file_lock(home):
            try:
                data = _task_data_read_for_write(home, allow_missing=False)
            except Exception as e:
                return _t("出错：{}", _pc_sanitize_text(str(e), 200))
            items = data.get("items") or []
            idx = next((i for i, t in enumerate(items) if str(t.get("id")) == tid), None)
            if idx is None:
                return _t("出错：没有任务 #{}", tid)
            prospective = []
            for i, t in enumerate(items):
                nt = dict(t) if i == idx else t
                if i == idx:
                    if wm_present:
                        if wm in (None, "", "default"):
                            nt.pop("workspace_mode", None)
                        else:
                            nt["workspace_mode"] = wm
                    if deps_present:
                        if deps:
                            nt["depends_on"] = deps
                            nt.pop("deps", None)
                            nt.pop("dependencies", None)
                        else:
                            nt.pop("depends_on", None)
                            nt.pop("deps", None)
                            nt.pop("dependencies", None)
                prospective.append(nt)
            try:
                _task_validate_graph(prospective)
            except ValueError as e:
                return _t("出错：{}", _pc_sanitize_text(str(e), 240))
            data["items"] = prospective
            try:
                _task_data_save(home, data)
            except Exception as e:
                return _t("出错：任务保存失败：{}", _pc_sanitize_text(str(e), 200))
    except Exception as e:
        return _t("出错：{}", _pc_sanitize_text(str(e), 200))
    return _t("任务 #{} 属性已保存", tid)



# 不走项目动作锁的 POST 动作：
# - send/key/approve/deny：发消息或同会话按键，走会话锁/不写项目文件；
# - project_archive：要锁的是被归档的那个项目，不是当前项目，在动作里自己拿锁；
# - inbox_cancel/user_inbox_read/chief_hint_dismiss/config_set/quota-auto-resume/project_new：
#   各自已有文件锁（inbox、user_inbox、config、quota、projects）；
# - open_workdir/reveal_path/open_file：只读打开，不写项目状态。
_PROJECT_ACTION_EXEMPT = {
    "send", "key", "approve", "deny",
    "inbox_cancel", "user_inbox_read", "timeline_read", "chief_hint_dismiss", "config_set",
    "quota-auto-resume", "project_new", "project_archive", "sched_toggle",
    "open_workdir", "reveal_path", "open_file",
}


def session_delete(d):
    """删除当前项目里的会话：严格校验项目归属，先 stop 关 tmux 窗口，再 rm 移除登记并归档。"""
    if not isinstance(d, dict):
        return _t("出错：{}", _t("请求格式不对"))
    name = str(d.get("name") or d.get("agent") or "").strip()
    if not valid_name(name):
        return _t("出错：{}", _t("会话名不合法"))
    cur_proj = str(_project() or "")
    req_proj = d.get("project")
    if MULTI:
        proj = str(req_proj if req_proj not in (None, "") else cur_proj)
        if not proj or not valid_name(proj):
            return _t("出错：{}", _t("没有项目 {}", proj))
        try:
            reg_projects = projects.load().get("projects") or {}
        except Exception:
            return _t("出错：{}", _t("项目归属不一致"))
        if proj not in reg_projects or str(cur_proj) != proj:
            return _t("出错：{}", _t("项目归属不一致"))
        try:
            if Path(projects.project_dir(proj)).resolve() != Path(_home()).resolve():
                return _t("出错：{}", _t("项目归属不一致"))
        except OSError:
            return _t("出错：{}", _t("项目归属不一致"))
    try:
        reg = load(_home() / "agents.json", {"boss": None, "agents": {}})
    except Exception:
        reg = {}
    agents = reg.get("agents") if isinstance(reg, dict) else None
    if not isinstance(agents, dict) or name not in agents:
        return _t("出错：没有会话 {}", name)
    stop_out = sh(HUB, "stop", name, timeout=20, panel=True)
    if re.match(r"^(?:出错：|Error:)", str(stop_out or "").strip()):
        return stop_out
    rm_out = sh(HUB, "rm", name, timeout=30, panel=True)
    parts = [str(x or "").strip() for x in (stop_out, rm_out) if str(x or "").strip()]
    return "\n".join(parts) or _t("已删除会话 {}", name)


LOGIN_INPUT_IDS = ("claude", "ollama", "agy")
LOGIN_INPUT_MAX = 2048
LOGIN_PROGRAMS = {"claude": ("claude", "node"), "ollama": ("ollama",), "agy": ("agy",)}


def _login_pane_info(pid):
    """一次性取得 _login-<id> 的 pane ID 和状态；之后检查/发送都只用这个 pane ID。"""
    target = f"{_session()}:_login-{pid}"
    r = tmux("display-message", "-p", "-t", target, "#{pane_id}\t#{pane_dead}\t#{pane_pid}")
    if getattr(r, "returncode", 1) != 0:
        return None
    parts = str(getattr(r, "stdout", "") or "").strip("\r\n").split("\t")
    if len(parts) < 2:
        return None
    pane_id, dead = parts[0].strip(), parts[1].strip()
    pane_pid_s = parts[2].strip() if len(parts) >= 3 else ""
    if not re.fullmatch(r"%\d+", pane_id):
        return None
    if dead == "1":
        return {"pane_id": pane_id, "dead": True, "pane_pid": int(pane_pid_s) if pane_pid_s.isdigit() else 0}
    if not pane_pid_s.isdigit():
        return None
    return {"pane_id": pane_id, "dead": False, "pane_pid": int(pane_pid_s)}


LOGIN_SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "ash")


def _tokens_look_like_claude_cli(tokens):
    for tok in tokens:
        low = str(tok).lower()
        base = os.path.basename(low)
        if "claude" in base or "claude-code" in low or "@anthropic-ai/claude-code" in low:
            return True
    return False


def _login_process_matches(cmdline, allowed, pid=None):
    """进程本身是登录程序，或是 shell 启动的登录脚本（如 /bin/sh /path/claude auth login）。
    node 必须确实在跑 Claude CLI（命令行带 claude/claude-code），普通 node 进程不算。"""
    tokens = str(cmdline or "").split()
    if not tokens:
        return False

    def matches(name, rest):
        if name not in allowed:
            return False
        if name == "node":
            return pid == "claude" and _tokens_look_like_claude_cli(rest)
        return True

    first = os.path.basename(tokens[0]).lower()
    if first == "env" and len(tokens) >= 2:
        return _login_process_matches(" ".join(tokens[1:]), allowed, pid)
    if matches(first, tokens[1:]):
        return True
    if first in LOGIN_SHELLS and len(tokens) >= 2 and not tokens[1].startswith("-"):
        second = os.path.basename(tokens[1]).lower()
        if second == "env" and len(tokens) >= 3:
            return _login_process_matches(" ".join(tokens[2:]), allowed, pid)
        if matches(second, tokens[2:]):
            return True
    return False


def _login_process_tree(root_pid):
    """返回 pane_pid 及其全部后代进程的命令行；拿不到进程表时返回空（fail-closed）。"""
    try:
        r = subprocess.run(["ps", "-ww", "-A", "-o", "pid=,ppid=,command="],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if getattr(r, "returncode", 1) != 0:
        return []
    children = {}
    cmds = {}
    for line in str(getattr(r, "stdout", "") or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid_n, ppid_n = int(parts[0]), int(parts[1])
        cmds[pid_n] = parts[2]
        children.setdefault(ppid_n, []).append(pid_n)
    out = []
    stack = [root_pid]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if cur in cmds:
            out.append(cmds[cur])
        stack.extend(children.get(cur, ()))
    return out


def _login_program_running(pid, pane_pid=None):
    """窗口已死就拒绝；否则从 pane_pid 往下找，确有对应登录程序在运行才放行。
    登录命外面可能包着 shell -c，所以不能只看 pane_current_command。"""
    if pane_pid is None:
        info = _login_pane_info(pid)
        if not info or info["dead"]:
            return False
        pane_pid = info["pane_pid"]
    allowed = LOGIN_PROGRAMS.get(pid, ())
    for cmdline in _login_process_tree(pane_pid):
        if _login_process_matches(cmdline, allowed, pid):
            return True
    return False


def login_input(d):
    """把用户粘贴的登录授权码送进对应的 _login-<id> 窗口并回车。
    只认 claude/ollama/agy 三个固定窗口；授权码只走 tmux 标准输入，不进命令行/日志/错误信息。"""
    pid = d.get("id") if isinstance(d, dict) else None
    if pid not in LOGIN_INPUT_IDS:
        return _t("出错：只能向 claude、ollama 或 agy 的登录窗口发送授权码")
    text = d.get("text") if isinstance(d, dict) else None
    if not isinstance(text, str) or not text:
        return _t("出错：请粘贴登录授权码")
    if len(text) > LOGIN_INPUT_MAX:
        return _t("出错：授权码太长（最多 {} 个字符）", LOGIN_INPUT_MAX)
    if "\n" in text or "\r" in text or not all(ch.isprintable() for ch in text):
        return _t("出错：授权码只能包含单行可打印字符")
    info = _login_pane_info(pid)
    if info is None:
        return _t("出错：登录窗口不存在或已关闭，请先点“登录”")
    if info["dead"] or not _login_program_running(pid, info["pane_pid"]):
        return _t("出错：登录程序已结束或窗口已变成普通终端，请重新点“登录”")
    # 验证和发送始终用同一个 pane ID，避免窗口名被替换/重用后送到别的进程
    target = info["pane_id"]
    if _pane_copy_mode(target):
        return _t("出错：{}", _copy_mode_msg())
    buf = f"thub-login-{pid}-{secrets.token_hex(8)}"
    try:
        r = tmux("load-buffer", "-b", buf, "-", inp=text)
        if getattr(r, "returncode", 1) != 0:
            return _t("出错：发送授权码失败，请重试")
        r = tmux("paste-buffer", "-b", buf, "-t", target)
        if getattr(r, "returncode", 1) != 0:
            return _t("出错：发送授权码到登录窗口失败，请重试")
    finally:
        tmux("delete-buffer", "-b", buf)
    r = tmux("send-keys", "-t", target, "Enter")
    if getattr(r, "returncode", 1) != 0:
        return _t("出错：提交授权码失败，请重试")
    return _t("已提交授权码")


def action(d):
    act = d.get("act") if isinstance(d, dict) else None
    try:
        if act in _PROJECT_ACTION_EXEMPT:
            return _action_unlocked(d)
        with _project_action_locked():
            return _action_unlocked(d)
    finally:
        invalidate_pending_cache()  # 动作期间的轮询可能又把旧的确认框存了回去


def _dumps(obj):
    """给前端的 JSON：双语的项旁边多一份 键_en。前端判断只用原来的键（中文）。"""
    return json.dumps(hubi18n.pairs(obj), ensure_ascii=False)


def panel_page():
    """首页带上英文回退表、当前语言表、可用语言列表和设置里的语言（都不是秘密；口令仍然不进页面）。"""
    avail = hubi18n.available_langs()
    choices = hubi18n.lang_choices()
    en = json.dumps(hubi18n.catalog("en"), ensure_ascii=False).replace("<", "\\u003c")  # 对照表里的 < 不能截断脚本
    cfg = str(os.environ.get("HUB_LANG") or hubconfig.load().get("lang") or "").strip().lower()
    if cfg not in avail:
        cfg = ""
    cat_code = cfg if cfg and cfg not in ("zh", "en") else ""
    cat = json.dumps(hubi18n.catalog(cat_code) if cat_code else {}, ensure_ascii=False).replace("<", "\\u003c")
    page = (CODEDIR / "ui.html").read_text()
    return (page.replace("/*EN*/{}/*EN*/", en, 1)
                .replace("/*CAT*/{}/*CAT*/", cat, 1)
                .replace('/*LANG*/""/*LANG*/', json.dumps(cfg), 1)
                .replace("/*LANGS*/[]/*LANGS*/", json.dumps(choices, ensure_ascii=False).replace("<", "\\u003c"), 1))


def _pty_external_attached(session, panel_pids=None):
    """是否有外部 tmux client 正在 attach 到这个 session；本面板自己起的 attach 不算外部。"""
    try:
        r = tmux("list-clients", "-t", session, "-F", "#{client_pid}")
    except Exception:
        return False
    if getattr(r, "returncode", 1) != 0:
        return False
    lines = [x.strip() for x in str(getattr(r, "stdout", "") or "").splitlines() if x.strip()]
    if not lines:
        return False
    own = set(panel_pids if panel_pids is not None else PTY_MANAGER.panel_pids())
    pids = []
    for line in lines:
        tok = line.split()[0]
        if not tok.isdigit():
            return len(lines) > PTY_MANAGER.panel_count()
        pids.append(int(tok))
    return any(p not in own for p in pids)


def _pty_readonly(project, name):
    """大总管/项目总管暂停时，真终端只读拒写；身份或状态不确定时 fail-closed 拒写。"""
    try:
        if not valid_name(name):
            return True
        ctx = use_project(project) if (MULTI and project) else nullcontext()
        with ctx:
            reg = load(_home() / "agents.json", {"boss": None, "agents": {}})
            if not isinstance(reg, dict):
                return True
            agents = reg.get("agents") or {}
            boss = reg.get("boss")
            a = agents.get(name) if isinstance(agents, dict) else None
            if not boss or not isinstance(a, dict):
                return True
            if name != boss:
                return False
            if a.get("stopped"):
                return True
            if project == "hq" or not MULTI:
                try:
                    return bool(chief_ui_info().get("paused"))
                except Exception:
                    return True
            return False
    except Exception:
        return True


def _pty_window_names():
    """当前项目 tmux session 里的窗口名；兼容测试直接替换 windows/pane_pids/tmux 的写法。"""
    try:
        w = windows()
        if w:
            return set(w)
    except Exception:
        pass
    try:
        r = tmux("list-windows", "-t", _session(), "-F", "#{window_name}")
        if getattr(r, "returncode", 1) == 0:
            got = set(str(getattr(r, "stdout", "") or "").split())
            if got:
                return got
    except Exception:
        pass
    try:
        return set(pane_pids().keys())
    except Exception:
        return set()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, body, ctype="application/json", code=200):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(b)

    def reply_json(self, obj, code=200):
        self.reply(_dumps(obj), code=code)

    def local_only(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self.send_error(403); return False
        return True

    def do_GET(self):
        started = time.perf_counter()
        _begin_request_cache()
        _UI_TLS.lock_wait = 0.0
        try:
            return self._do_GET()
        finally:
            _timing_log("GET", self.path, started)
            _UI_TLS.screens = None
            _UI_TLS.ps_cmds = None
            _UI_TLS.pane_pids = None
            _UI_TLS.pane_pids_all = False
            _UI_TLS.window_meta = None

    def _do_GET(self):
        if not self.local_only():
            return
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/":
            # 首页不嵌 token；应由 `hub web` 带 #token=… 打开，前端存入 sessionStorage
            self.reply(panel_page(), "text/html")
            return
        if u.path in PTY_STATIC:
            # xterm 资源给 <link>/<script> 用，不带自定义 header；只允许固定三项且仅本机访问
            fname, ctype = PTY_STATIC[u.path]
            try:
                data = (CODEDIR / "static" / "xterm" / fname).read_bytes()
            except OSError:
                self.send_error(404); return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path == "/static/xterm" or u.path.startswith("/static/xterm/"):
            # 白名单外（含 ../ 穿越、不存在的文件名）一律 404，不落到 token 校验
            self.send_error(404); return
        if u.path == "/api/pty":
            self._handle_pty_ws(q)
            return
        if u.path == "/api/handshake":
            nonce = (q.get("nonce") or [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", nonce):
                self.send_error(400); return
            tok = token()
            if not tok:
                self.send_error(503); return
            mac = hmac.new(tok.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
            self.reply_json({"hmac": mac, "version": app_version()})
            return
        if not token_ok(self.headers.get("X-UI-Token")):
            self.send_error(403); return
        if u.path in ("/api/engines/status", "/api/task_deps", "/api/task_ci", "/api/timeline",
                      "/api/worktree/recipes"):
            self._handle_engine_get(u, q)
            return
        if u.path == "/api/pty/info":
            self.reply_json(hubpty.capabilities()); return
        if u.path == "/api/queued":
            try:
                proj = pick_project(q)
                ctx = use_project(proj) if proj else nullcontext()
                with ctx:
                    agents = load(_home() / "agents.json", {"boss": None, "agents": {}})
                    name = (q.get("name") or [""])[0] or agents.get("boss") or ""
                    if not valid_name(name) or name not in (agents.get("agents") or {}):
                        self.reply_json({"error": _t("没有会话 {}", name), "project": proj or "",
                                         "name": name, "count": 0, "items": []}, 404)
                        return
                    self.reply(_dumps(queued_payload(name)))
            except KeyError:
                self.reply_json({"error": _t("没有项目"), "count": 0, "items": []}, 404)
            return
        maybe_cleanup_attachments()
        proj = pick_project(q)
        try:
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                if u.path == "/api/state":
                    self.reply(_dumps(state(
                        refresh_agy_usage=q.get("refresh_agy_usage") == ["1"],
                        poll_agy_usage=should_poll_agy_usage(q))))
                elif u.path == "/api/pending":
                    center = (pending_center_items() if (q.get("fresh") or [""])[0] == "1"
                              else pending_center_cached())
                    with _PENDING_LOCK:
                        menus = list(_PENDING_CACHE.get("menus") or [])
                    out = dict(center)
                    out["menus"] = menus
                    self.reply(_dumps(out))
                elif u.path == "/api/screen":
                    nm = q["name"][0]
                    if q.get("only") == ["suggest"]:  # 总管页只要灰字，不抓整屏
                        self.reply(_dumps({"suggest": suggestion(nm)}))
                    else:
                        self.reply(_dumps({"text": screen(nm), "suggest": suggestion(nm)}))
                elif u.path == "/api/ask_full":
                    nm = (q.get("name") or [""])[0]
                    if not valid_name(nm) or not known_agent(nm):
                        self.reply_json({"ok": False, "text": "", "choice": "", "sig": "",
                                         "reason": _t("没有会话 {}", nm)}, 404)
                    else:
                        self.reply(_dumps(ask_full_payload(nm)))
                elif u.path == "/api/raw_ask":
                    nm = (q.get("name") or [""])[0]
                    if not valid_name(nm) or not known_agent(nm):
                        self.reply_json(dict(raw_ask_payload(nm), ok=False, reason=_t("没有会话 {}", nm)), 404)
                    else:
                        self.reply(_dumps(raw_ask_payload(nm)))
                elif u.path == "/api/models":
                    self.reply(_dumps(models()))
                elif u.path == "/api/ollama-models":
                    self.reply(_dumps({"ok": True, "models": ollama_models()}))
                elif u.path == "/api/agy-models":
                    self.reply(_dumps(agy_models(force=q.get("refresh") == ["1"])))
                elif u.path == "/api/providers":
                    out = sh(HUB, "provider", "ls", "--json", timeout=20).strip()
                    self.reply(out if out.startswith("[") else _dumps({"error": out or _t("无法读取 providers")}))
                elif u.path == "/api/env":
                    self.reply(_dumps(check_env()))
                elif u.path == "/api/teams":
                    self.reply(_dumps(load_teams()))
                elif u.path == "/api/conversation":
                    self.reply(_dumps(conversation((q.get("name") or [""])[0],
                                                    parse_limit((q.get("limit") or ["40"])[0], cap=CONV_MAX))))
                elif u.path == "/api/browse":
                    self.reply(_dumps(browse_dirs((q.get("path") or [None])[0])))
                elif u.path == "/api/tree":
                    proj = _api_project(q)
                    res = project_tree(
                        proj,
                        (q.get("path") or [""])[0],
                        (q.get("q") or [""])[0],
                    )
                    self.reply_json(res, 200 if res.get("ok") else 400)
                elif u.path == "/api/quickconnect":
                    out = sh(HUB, "detect", timeout=20).strip()
                    self.reply(out if out.startswith("{") else _dumps({"items": [], "error": out}))
                elif u.path == "/api/key_request":
                    self.reply(_dumps(key_request_poll_ui()))
                elif u.path == "/api/user_inbox":
                    self.reply(_dumps(user_inbox_payload()))
                elif u.path == "/api/config":
                    cfg = hubconfig.load()
                    self.reply(_dumps({"config": cfg, "version": app_version(),
                                           "backup_ok": not bool(backup_failure()),
                                           "backup_git_missing": not _git_cli_available(),
                                           "backup_dir": cfg.get("backup_dir") or "",
                                           "browsers": hubplat.installed_browsers(),
                                           "supported_browsers": list(hubplat.SUPPORTED_BROWSERS)}))
                elif u.path == "/api/projects":
                    self.reply(_dumps(projects_payload(use_cache=True)))
                elif u.path == "/api/sidebar":
                    self.reply(_dumps(sidebar_payload(use_cache=True)))
                elif u.path == "/api/slash":
                    nm = (q.get("name") or [""])[0]
                    items, verified = slash_commands(nm)
                    self.reply(_dumps({"items": items, "verified": verified}))
                elif u.path == "/api/task_diff":
                    self.reply(_dumps(task_diff((q.get("id") or [""])[0],
                                                (q.get("offset") or ["0"])[0],
                                                (q.get("limit") or [""])[0] or None,
                                                (q.get("gen") or [""])[0] or None,
                                                snapshot_only=(q.get("snapshot_only") or [""])[0] == "1")))
                elif u.path in ("/api/review_comments", "/api/review_comment"):
                    tid = (q.get("id") or q.get("task_id") or [""])[0]
                    payload = review_comments_payload(tid)
                    self.reply_json(payload, _review_http_status(payload, tid))
                elif u.path == "/api/path_info":
                    self.reply(_dumps(path_info((q.get("path") or [""])[0], (q.get("name") or [""])[0])))
                elif u.path == "/api/find_file":
                    self.reply(_dumps(find_dropped_file((q.get("name") or [""])[0], (q.get("size") or [""])[0],
                                                        (q.get("mtime") or [""])[0],
                                                        (q.get("dir") or [""])[0] == "1")))
                elif u.path == "/api/file":
                    self.reply(_dumps(read_file((q.get("path") or [""])[0], (q.get("as") or [None])[0],
                                                    (q.get("task") or [None])[0], (q.get("project") or [None])[0])))
                else:
                    self.send_error(404)
        except KeyError:
            self.send_error(404)

    def _handle_engine_get(self, u, q):
        if u.path == "/api/engines/status":
            try:
                proj = _api_project(q)
            except KeyError:
                self.reply_json({"ok": False, "error": _t("项目不存在或名称非法")}, 404)
                return
            self.reply_json(_engines_status_payload(proj))
            return
        if u.path == "/api/task_deps":
            try:
                proj = _api_project(q)
            except KeyError:
                self.reply_json({"ok": False, "error": _t("项目不存在或名称非法")}, 404)
                return
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                code, payload = _task_deps_payload(proj)
            self.reply_json(payload, code)
            return
        if u.path == "/api/timeline":
            try:
                proj = _api_project(q)
            except KeyError:
                self.reply_json({"ok": False, "error": _t("项目不存在或名称非法")}, 404)
                return
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                code, payload = _timeline_get_payload(proj, q)
            self.reply_json(payload, code)
            return
        if u.path == "/api/worktree/recipes":
            try:
                proj = _api_project(q)
            except KeyError:
                self.reply_json({"ok": False, "error": _t("项目不存在或名称非法")}, 404)
                return
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                code, payload = _worktree_recipes_payload(proj, q)
            self.reply_json(payload, code)
            return
        if u.path == "/api/task_ci":
            try:
                proj = _api_project(q)
            except KeyError:
                self.reply_json({"ok": False, "error": _t("项目不存在或名称非法")}, 404)
                return
            try:
                pr = _parse_pr_query(q)
            except ValueError as e:
                self.reply_json({"ok": False, "project": proj or "", "pr": "",
                                 "error": _pc_sanitize_text(str(e), 120)}, 400)
                return
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                code, payload = _task_ci_payload(proj, pr)
            self.reply_json(payload, code)
            return

    def do_POST(self):
        started = time.perf_counter()
        _begin_request_cache()
        _UI_TLS.lock_wait = 0.0
        try:
            return self._do_POST()
        finally:
            _timing_log("POST", self.path, started)
            _UI_TLS.screens = None
            _UI_TLS.ps_cmds = None
            _UI_TLS.pane_pids = None
            _UI_TLS.pane_pids_all = False
            _UI_TLS.window_meta = None

    def _do_POST(self):
        if not self.local_only():
            return
        u = urlparse(self.path)
        if u.path not in ("/api/act", "/api/upload", "/api/upload_file", "/api/label", "/api/pty/ticket",
                          "/api/review_comments", "/api/review_comment"):
            self.send_error(404); return
        if not token_ok(self.headers.get("X-UI-Token")):
            self.send_error(403); return
        origin = self.headers.get("Origin", "")
        # 必须是本站 Origin（缺失一律拒绝），防跨站/本机其它页面借浏览器发起；pty ticket 按契约只强制 token + local_only，若带 Origin 仍须同源且端口是实际监听端口
        if u.path == "/api/pty/ticket":
            sp = None
            try:
                sp = self.server.server_address[1]
            except Exception:
                pass
            if origin and not hubpty.origin_allowed(origin, self.headers.get("Host", ""), sp):
                self.send_error(403); return
        elif not origin or not re.match(r"https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin):
            self.send_error(403); return
        if u.path == "/api/pty/ticket":
            return self._handle_pty_ticket(parse_qs(u.query))
        if u.path == "/api/upload":
            return self._handle_upload(parse_qs(u.query))
        if u.path == "/api/upload_file":
            return self._handle_upload_file(parse_qs(u.query))
        try:
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"
            d = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            self.send_error(400); return
        if u.path == "/api/label":
            try:
                if not isinstance(d, dict):
                    raise ValueError("body must be object")
                proj = pick_project(parse_qs(u.query), d)
                ctx = use_project(proj) if proj else nullcontext()
                with ctx:
                    code, payload = set_label(d.get("name", ""), d.get("label", ""))
            except ValueError:
                code, payload = 400, {"ok": False, "error": _t("请求格式不对")}
            except KeyError:
                code, payload = 404, {"ok": False, "error": _t("没有项目 {}", d.get('project'))}
            except Exception as e:
                code, payload = 500, {"ok": False, "error": _t("改名失败：{}", e)}
            invalidate_sidebar_cache()
            return self.reply_json(payload, code)
        if u.path in ("/api/review_comments", "/api/review_comment"):
            status_code = 400
            try:
                if not isinstance(d, dict):
                    raise ValueError(_t("请求格式不对"))
                proj = pick_project(parse_qs(u.query), d)
                with use_project(proj) if proj else nullcontext():
                    op = str(d.get("op") or d.get("action") or "add").strip().lower()
                    if op in ("delete", "del", "remove"):
                        out = review_comment_delete(d.get("task_id", d.get("id")), d.get("comment_id"))
                    elif op in ("add", "create", "save", "post"):
                        out = review_comment_add(d.get("task_id", d.get("id")), d.get("file"),
                                                 d.get("line"), d.get("gen"), d.get("text"), d.get("side"))
                    else:
                        out = {"ok": False, "error": _t("未知操作")}
                    status_code = _review_http_status(out, d.get("task_id", d.get("id")))
            except KeyError:
                out = {"ok": False, "error": _t("没有项目")}
                status_code = 404
            except Exception as e:
                out = {"ok": False, "error": str(e)}
                status_code = 400
            return self.reply_json(out, status_code)
        ok = True
        try:
            proj = pick_project(None, d)
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                _UI_TLS.http_action = True
                try:
                    msg = action(d)
                finally:
                    _UI_TLS.http_action = False
            if isinstance(msg, dict) and "ok" in msg:
                ok = bool(msg.get("ok"))
            elif (isinstance(d, dict) and isinstance(msg, str)
                    and ((d.get("act") in ("add", "inbox_cancel", "task_review", "session_delete", "review_comment_add",
                                             "review_comment_create", "review_comments_add",
                                             "add_review_comment", "review_comment_delete",
                                             "review_comments_delete", "delete_review_comment",
                                             "timeline_read", "task_add", "task_update", "pending_failure_close_batch")
                          and msg.startswith("出错："))
                         or (d.get("act") in ("config_set", "chief_hint_dismiss")
                             and (msg.startswith("出错：") or "保存设置失败" in msg)))):
                ok = False
        except KeyError:
            msg = _t("没有项目 {}", d.get('project'))
            ok = False
        except Exception as e:
            msg = _t("出错：{}", e)
            ok = False
        invalidate_sidebar_cache()
        # code 是不随语言变的结果代号；没有代号的动作是空串，前端不能当成功
        self.reply(_dumps({"msg": msg, "ok": ok, "code": getattr(msg, "code", "")}))

    def _handle_pty_ticket(self, q):
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except (TypeError, ValueError):
            self.reply_json({"error": _t("请求格式不对")}, 400); return
        if length < 0:
            self.reply_json({"error": _t("请求格式不对")}, 400); return
        if length > MAX_TICKET_BODY:
            # 先把请求体读掉再回 413，否则客户端还在写时服务器关闭连接会收到 RST
            try:
                if length <= 1024 * 1024:
                    self.rfile.read(length)
                else:
                    self.close_connection = True
            except OSError:
                pass
            self.reply_json({"error": _t("请求格式不对")}, 413); return
        try:
            raw = self.rfile.read(length) if length > 0 else b"{}"
            d = json.loads(raw.decode("utf-8"))
            if not isinstance(d, dict):
                raise ValueError("body must be object")
        except (ValueError, UnicodeDecodeError, OSError):
            self.reply_json({"error": _t("请求格式不对")}, 400); return
        if not hubpty.capabilities().get("available"):
            self.reply_json({"error": "unsupported_platform"}, 503); return
        try:
            proj = pick_project(q, d)
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                name = str(d.get("name") or "")
                if not valid_name(name) or not known_agent(name):
                    self.reply_json({"error": _t("没有会话 {}", name)}, 404); return
                try:
                    wins = _pty_window_names()
                except Exception:
                    wins = set()
                if name not in wins:
                    self.reply_json({"error": _t("会话 {} 没有对应的 tmux 窗口", name)}, 404); return
                session = _session()
                panel_pids = PTY_MANAGER.panel_pids()
                reason = PTY_MANAGER.conflict_reason(
                    proj or "", name, lambda: _pty_external_attached(session, panel_pids))
                tinfo = PTY_MANAGER.issue_ticket(proj or "", name)
            payload = dict(tinfo)
            payload.update({"already_open": bool(reason), "open_reason": reason or ""})
            self.reply_json(payload)
        except KeyError:
            self.reply_json({"error": _t("没有项目 {}", d.get("project") if isinstance(d, dict) else "")}, 404)
        except (TypeError, ValueError):
            self.reply_json({"error": _t("请求格式不对")}, 400)

    def _handle_pty_ws(self, q):
        # 浏览器 WebSocket 不能设置 X-UI-Token；只靠一次性票据 + local_only + Origin + Upgrade/Key 校验
        origin = self.headers.get("Origin")
        server_port = None
        try:
            if getattr(self.server, "server_address", None):
                server_port = self.server.server_address[1]
        except Exception:
            pass
        if not hubpty.origin_allowed(origin, self.headers.get("Host", ""), server_port):
            self.reply_json({"error": "bad origin"}, 403); return
        ok, why = hubpty.check_handshake_headers(self.headers)
        if not ok:
            self.reply_json({"error": why}, 400); return
        if not hubpty.capabilities().get("available"):
            self.reply_json({"error": "unsupported_platform"}, 503); return
        ticket = (q.get("ticket") or [""])[0]
        tinfo = PTY_MANAGER.consume_ticket(ticket)
        if not tinfo:
            self.reply_json({"error": hubpty.TICKET_EXPIRED_MESSAGE}, 403); return
        project = tinfo.get("project") or ""
        name = tinfo.get("name") or ""
        cols = hubpty.clamp_cols((q.get("cols") or ["100"])[0])
        rows = hubpty.clamp_rows((q.get("rows") or ["30"])[0])
        takeover = (q.get("takeover") or ["0"])[0] == "1"
        reservation = None
        upgraded = False
        try:
            ctx = use_project(project) if (MULTI and project) else nullcontext()
            with ctx:
                if not valid_name(name) or not known_agent(name):
                    self.reply_json({"error": _t("没有会话 {}", name)}, 404); return
                try:
                    wins = _pty_window_names()
                except Exception:
                    wins = set()
                if name not in wins:
                    self.reply_json({"error": _t("会话 {} 没有对应的 tmux 窗口", name)}, 404); return
                session = _session()
                panel_pids = PTY_MANAGER.panel_pids()
                conflict = PTY_MANAGER.conflict_reason(
                    project, name, lambda: _pty_external_attached(session, panel_pids))
                if takeover:
                    PTY_MANAGER.close_existing(project, name, notify=True)
                if not (conflict and not takeover):
                    reservation = PTY_MANAGER.reserve()
                    if reservation is None:
                        self.reply_json({"error": hubpty.TOO_MANY_MESSAGE}, 429); return
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = hubpty.ws_accept_key(key)
                self.close_connection = True
                try:
                    self.connection.sendall((
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii"))
                except OSError:
                    return
                upgraded = True
                initial = b""
                try:
                    self.connection.settimeout(0.01)
                    initial = self.rfile.read1(65536) or b""
                except Exception:
                    initial = b""
                finally:
                    try:
                        self.connection.settimeout(None)
                    except Exception:
                        pass
                readonly = lambda: _pty_readonly(project, name)
                external = lambda: _pty_external_attached(session, PTY_MANAGER.panel_pids())
                try:
                    PTY_MANAGER.open(
                        self.connection, project, name, session, name, None, cols, rows,
                        readonly_fn=readonly, external_fn=external, takeover=takeover,
                        reservation=reservation, initial=initial,
                        tmux_cmd=TMUX, tmux_run=tmux)
                except Exception:
                    try:
                        self.connection.close()
                    except OSError:
                        pass
        except KeyError:
            if reservation is not None:
                PTY_MANAGER.release_reservation(reservation)
            if not upgraded:
                self.reply_json({"error": _t("没有项目 {}", project)}, 404)
        finally:
            if reservation is not None:
                PTY_MANAGER.release_reservation(reservation)

    def _handle_upload_file(self, q):
        """找不到原文件时的副本上传：?name= 原文件名，正文是原始内容。可以是空文件。"""
        def refuse(code, msg, reason):
            self.close_connection = True
            return self.reply_json({"ok": False, "error": msg, "reason": reason}, code)

        try:
            length = int(self.headers.get("Content-Length", "") or "")
        except ValueError:
            length = -1
        if length < 0:
            return refuse(400, _t("空文件或缺少 Content-Length"), "bad_request")
        if length > MAX_COPY_BYTES:
            return refuse(413, _platform_text(
                _t("超过 20MB，没有复制。在访达里选中它按 Option+Command+C 拷贝路径，再粘贴"),
                _t("超过 20MB，没有复制。请拷贝它的路径再粘贴")), "too_big")
        name = (q.get("name") or [""])[0]
        proj = None
        try:
            proj = pick_project(q)
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                data = bytearray()
                while len(data) < length:
                    chunk = self.rfile.read(min(65536, length - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                if len(data) != length:
                    return refuse(400, _t("上传内容不完整"), "bad_request")
                data = bytes(data)
                if is_runnable(name, data):
                    return refuse(415, _platform_text(
                        _t("可执行文件和脚本不复制。在访达里选中它按 Option+Command+C 拷贝路径，再粘贴"),
                        _t("可执行文件和脚本不复制。请拷贝它的路径再粘贴")), "runnable")
                maybe_cleanup_attachments()
                path = save_copy(data, name)
                self.reply_json({"ok": True, "path": str(path), "name": path.name, "size": len(data), "copy": True})
        except KeyError:
            refuse(404, _t("没有项目 {}", proj), "bad_request")
        except ValueError as e:
            refuse(400, str(e), "failed")
        except Exception as e:
            refuse(500, _t("上传失败：{}", e), "failed")

    def _handle_upload(self, q):
        """原始二进制 + 面板口令；流式计数，魔数定类型，服务端生成文件名。"""
        try:
            length = int(self.headers.get("Content-Length", "") or "")
        except ValueError:
            length = -1
        if length <= 0:
            return self.reply_json({"ok": False, "error": _t("空文件或缺少 Content-Length")}, 400)
        if length > MAX_IMAGE_BYTES:
            self.close_connection = True
            return self.reply_json({"ok": False, "error": _t("图片不能超过 10MB")}, 413)
        try:
            proj = pick_project(q)
            ctx = use_project(proj) if proj else nullcontext()
            with ctx:
                data = bytearray()
                while len(data) < length:
                    chunk = self.rfile.read(min(65536, length - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        self.close_connection = True
                        return self.reply_json({"ok": False, "error": _t("图片不能超过 10MB")}, 413)
                if len(data) != length:
                    return self.reply_json({"ok": False, "error": _t("上传内容不完整")}, 400)
                if not _image_ext(bytes(data)):
                    return self.reply_json({"ok": False, "error": _t("只支持 png/jpg/gif/webp 图片（SVG 不收）")}, 415)
                maybe_cleanup_attachments()
                path = save_attachment(bytes(data))
                self.reply_json({"ok": True, "path": str(path), "name": path.name, "size": len(data)})
        except KeyError:
            self.reply_json({"ok": False, "error": _t("没有项目 {}", proj)}, 404)
        except ValueError as e:
            self.reply_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            self.reply_json({"ok": False, "error": _t("上传失败：{}", e)}, 500)


if __name__ == "__main__":
    token()  # 只有真正启动面板时才生成/读取 token
    maybe_cleanup_attachments()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(_t("hub 界面：http://127.0.0.1:{}", PORT), flush=True)
    def _pty_stop(signum=None, frame=None):
        try:
            PTY_MANAGER.close_all()
        finally:
            raise SystemExit(0)
    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_sig, _pty_stop)
        except Exception:
            pass
    try:
        srv.serve_forever()
    finally:
        PTY_MANAGER.close_all()
        srv.server_close()
