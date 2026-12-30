#!/usr/bin/env python3
"""C3 v2.3 定时与事件自动化核心模块（独立、仅标准库）。

四类触发：
- 定时：daily_digest（日报）、nightly_regression（夜间回归）；
- 事件：failure_alert（失败提醒）、task_done（任务完成触发）。

安全与可靠性约定：
- 只调用受控 Python handler 注册表（动作名必须在 ALLOWED_ACTIONS 白名单内），
  绝不接受任意 shell 字符串，模块内也不执行任何子进程/命令；
- 暂停/恢复支持单条规则与全局开关，并持久化；
- 跨实例用 state.json.lock 排他 flock：操作在锁内重读状态并预留，handler 在锁外执行，
  完成时锁内重读合并结果；持久化全部走固定 dir_fd + O_NOFOLLOW + 0600 权限校验；
- 去重键按 规则 + 目标 + 时间窗/事件ID 生成；定时与事件分开裁剪（事件默认 TTL 14 天、
  上限 max_event_dedup，定时上限 max_scheduled_dedup，并保护活跃时间窗与 running）；
  触发前先把去重记录与 running 历史落盘，重启加载持久化状态后不会重复触发；
- 执行历史记录时间、规则、触发原因、状态和脱敏限长摘要，超过上限裁剪；
- 配置/状态 JSON 损坏、非法时间/事件/规则、symlink 或权限异常一律 fail-closed
  抛出 SchedError，不猜测成功、不静默跳过。
"""
from __future__ import annotations

import copy
import datetime
import fcntl
import json
import math
import os
import re
import secrets
import stat
import time
from contextlib import contextmanager
from pathlib import Path

TRIGGER_KINDS = ("daily_digest", "nightly_regression", "failure_alert", "task_done")
SCHEDULED_KINDS = ("daily_digest", "nightly_regression")
EVENT_KINDS = ("failure_alert", "task_done")
ALLOWED_ACTIONS = frozenset({
    "notify", "send_message", "create_task", "run_regression",
    "daily_digest", "nightly_regression", "failure_alert", "task_done",
})
HANDLER_STATUSES = ("ok", "failed", "skipped")
HISTORY_STATUSES = ("running", "ok", "failed", "skipped")
STATE_VERSION = 1

MAX_HISTORY_SUMMARY_CHARS = 300
MAX_REASON_CHARS = 240
MAX_EVENT_SUMMARY_CHARS = 240
MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_STATE_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_SCHEDULED_DEDUP = 1000
DEFAULT_MAX_EVENT_DEDUP = 1000
DEFAULT_EVENT_DEDUP_TTL = 14 * 24 * 3600.0  # 事件去重默认保留 14 天

_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_RULE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TARGET_RE = re.compile(r"^(?:\*|[A-Za-z0-9][A-Za-z0-9_.:/@#-]{0,199})$")

_SECRET_TOKEN_RE = re.compile(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9]{6,}|github_pat_[A-Za-z0-9_]{8,})\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_ASSIGN_RE = re.compile(
    r"""(?i)(["']?)(token|password|passwd|secret|api[_-]?key|authorization|access_token)\1"""
    r"""(\s*[:=]\s*)(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\s,;]+)"""
)
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_SENSITIVE_LABEL_RE = re.compile(
    r"(?i)(?:gh[pousr]_[A-Za-z0-9]{6,}|github_pat_[A-Za-z0-9_]{8,}|AKIA[0-9A-Z]{16}|"
    r"(?:token|password|passwd|secret|api[_-]?key|authorization|access_token)\s*[:=])"
)
_FORBIDDEN_RULE_KEYS = ("command", "cmd", "shell", "script", "exec", "argv")


class SchedError(RuntimeError):
    """定时/事件自动化配置、状态、时间或持久化错误；必须 fail-closed 拒绝。"""


def _err(msg):
    return SchedError(str(msg))


def redact_text(text, max_len=MAX_HISTORY_SUMMARY_CHARS, multiline=False):
    """脱敏并限长：移除常见 token/口令/Authorization，再截断并加省略号。"""
    if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < 1:
        raise _err("invalid max_len")
    s = str(text if text is not None else "")
    s = s.replace("\x00", "")
    if multiline:
        s = re.sub(r"\r\n?", "\n", s)
        s = "".join(ch for ch in s if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127))
        s = "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in s.split("\n"))
    else:
        s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
    s = _SECRET_TOKEN_RE.sub("[REDACTED]", s)
    s = _BEARER_RE.sub("Bearer [REDACTED]", s)
    def _redact_assign(m):
        q = m.group(1)
        key = m.group(2)
        sep = m.group(3)
        if q:
            return f'{q}{key}{q}{sep}"[REDACTED]"'
        return f"{key}{sep}[REDACTED]"
    s = _ASSIGN_RE.sub(_redact_assign, s)
    s = _AWS_KEY_RE.sub("[REDACTED]", s)
    if len(s) > max_len:
        s = s[:max_len - 1].rstrip() + "…"
    return s


def parse_time_hhmm(value):
    """严格解析 HH:MM（00:00–23:59）；非法时间 fail-closed。"""
    if not isinstance(value, str):
        raise _err("invalid time: must be HH:MM string")
    m = _TIME_RE.fullmatch(value)
    if not m:
        raise _err(f"invalid time: {value!r} (expected HH:MM)")
    return int(m.group(1)), int(m.group(2))


def _validate_rule_id(rule_id):
    if not isinstance(rule_id, str) or not _RULE_ID_RE.fullmatch(rule_id) \
            or rule_id in (".", "..") or ".." in rule_id:
        raise _err(f"invalid rule id: {rule_id!r}")
    if _SENSITIVE_LABEL_RE.search(rule_id):
        raise _err("invalid rule id: sensitive value not allowed")
    return rule_id


def _validate_target(target):
    if not isinstance(target, str):
        raise _err("invalid target: must be non-empty string")
    t = target.strip()
    if not t or t != target:
        raise _err("invalid target: must be non-empty without outer whitespace")
    if not _TARGET_RE.fullmatch(t) or ".." in t:
        raise _err("invalid target: unsafe characters or format")
    if _SENSITIVE_LABEL_RE.search(t):
        raise _err("invalid target: sensitive value not allowed")
    return t


def _validate_action(action):
    if not isinstance(action, str) or not _ACTION_RE.fullmatch(action):
        raise _err(f"invalid action: {action!r}")
    if action not in ALLOWED_ACTIONS:
        raise _err(f"action not allowed: {action!r}")
    return action


def validate_config(config):
    """校验并规范化规则配置；非法/损坏/含 shell 命令一律抛 SchedError。"""
    if isinstance(config, dict):
        if "rules" not in config or not isinstance(config.get("rules"), list):
            raise _err("invalid config: rules list required")
        raw_rules = config["rules"]
    elif isinstance(config, list):
        raw_rules = config
    else:
        raise _err("invalid config: expected object or list")
    if len(raw_rules) > 1000:
        raise _err("invalid config: too many rules")
    rules = []
    seen = set()
    for idx, r in enumerate(raw_rules):
        if not isinstance(r, dict):
            raise _err(f"invalid rule at index {idx}: expected object")
        for bad_key in _FORBIDDEN_RULE_KEYS:
            if bad_key in r:
                raise _err(f"invalid rule at index {idx}: shell/command field not allowed ({bad_key})")
        rid = _validate_rule_id(r.get("id"))
        if rid in seen:
            raise _err(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = r.get("kind", r.get("trigger"))
        if not isinstance(kind, str) or kind not in TRIGGER_KINDS:
            raise _err(f"invalid rule {rid}: unknown trigger kind {kind!r}")
        target = _validate_target(r.get("target"))
        action = _validate_action(r.get("action"))
        enabled = r.get("enabled", True)
        if not isinstance(enabled, bool):
            raise _err(f"invalid rule {rid}: enabled must be boolean")
        norm = {"id": rid, "kind": kind, "target": target, "action": action, "enabled": enabled}
        if kind in SCHEDULED_KINDS:
            tv = r.get("time")
            if tv is None:
                raise _err(f"invalid rule {rid}: time HH:MM required for {kind}")
            hh, mm = parse_time_hhmm(tv)
            norm["time"] = f"{hh:02d}:{mm:02d}"
        else:
            tv = r.get("time")
            if tv not in (None, ""):
                raise _err(f"invalid rule {rid}: time is not allowed for event trigger {kind}")
        rules.append(norm)
    return rules


def validate_event(event):
    """校验事件（failure_alert/task_done），拒绝非法类型/ID/目标并脱敏摘要。"""
    if not isinstance(event, dict):
        raise _err("invalid event: expected object")
    kind = event.get("kind", event.get("trigger"))
    if not isinstance(kind, str) or kind not in EVENT_KINDS:
        raise _err(f"invalid event kind: {kind!r}")
    eid = event.get("event_id")
    if isinstance(eid, bool) or eid is None:
        raise _err("invalid event_id")
    if isinstance(eid, int):
        if eid < 0:
            raise _err("invalid event_id")
        eid = str(eid)
    elif not isinstance(eid, str):
        raise _err("invalid event_id")
    # 整数转字符串后同样执行格式与 128 位上限校验
    if not _EVENT_ID_RE.fullmatch(eid):
        raise _err("invalid event_id: unsafe format or too long")
    if _SENSITIVE_LABEL_RE.search(eid):
        raise _err("invalid event_id: sensitive value not allowed")
    target = _validate_target(event.get("target"))
    if target == "*":
        raise _err("invalid event target: wildcard not allowed in event")
    summary = event.get("summary", "")
    if summary is None:
        summary = ""
    if not isinstance(summary, str):
        raise _err("invalid event summary: must be string")
    return {"kind": kind, "event_id": eid, "target": target,
            "summary": redact_text(summary, MAX_EVENT_SUMMARY_CHARS)}


def _dedup_key(prefix, parts):
    for part in parts:
        if not isinstance(part, str) or not part or re.search(r"[\x00-\x1f\x7f]", part):
            raise _err("invalid dedup key component")
    return prefix + ":" + json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))


def scheduled_dedup_key(rule_id, target, window):
    """定时触发去重键：规则 + 目标 + 时间窗。"""
    if not isinstance(window, str) or not window:
        raise _err("invalid dedup time window")
    return _dedup_key("sched", [str(rule_id), str(target), window])


def event_dedup_key(rule_id, target, event_id):
    """事件触发去重键：规则 + 目标 + 事件 ID。"""
    return _dedup_key("event", [str(rule_id), str(target), str(event_id)])


# ---------- 安全文件读写 ----------

_SYSTEM_SYMLINK_OK = {"/var", "/tmp", "/etc"}  # macOS/Linux 系统顶层链接，不视为用户越界 symlink


def _check_no_symlink(path):
    p = Path(os.path.abspath(str(path)))
    for anc in [p] + list(p.parents):
        try:
            st = os.lstat(str(anc))
        except FileNotFoundError:
            continue
        except OSError as e:
            raise _err(f"cannot inspect path {anc}: {e}")
        if stat.S_ISLNK(st.st_mode):
            if str(anc) in _SYSTEM_SYMLINK_OK:
                continue
            raise _err(f"symlink rejected: {anc}")


def _basename(p):
    name = p.name
    if not name or name in (".", "..") or "/" in name or "\x00" in name:
        raise _err("invalid file name")
    return name


def _open_parent_dir_fd(p, create=False):
    _check_no_symlink(p)
    parent = p.parent
    if create:
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise _err(f"cannot create state directory: {e}")
    _check_no_symlink(parent)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dfd = os.open(str(parent), flags)
    except OSError as e:
        raise _err(f"cannot open trusted directory: {e}")
    try:
        st = os.fstat(dfd)
        if not stat.S_ISDIR(st.st_mode):
            raise _err("parent path is not a directory")
    except Exception:
        os.close(dfd)
        raise
    return dfd


def _require_private_file(fd, label):
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise _err(f"{label} must be a regular file")
    if stat.S_IMODE(st.st_mode) != 0o600:
        raise _err(f"{label} permissions must be 0600 (got {oct(stat.S_IMODE(st.st_mode))})")


def _secure_read_json(path, label, dfd=None):
    if path is None or str(path) == "":
        raise _err(f"{label} path required")
    p = Path(os.path.abspath(str(path)))
    name = _basename(p)
    own_dfd = dfd is None
    if own_dfd:
        dfd = _open_parent_dir_fd(p, create=False)
    fd = None
    try:
        try:
            st_link = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            if stat.S_ISLNK(st_link.st_mode):
                raise _err(f"{label} symlink rejected")
            fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dfd)
        except SchedError:
            raise
        except OSError as e:
            raise _err(f"{label} missing or unreadable: {e}")
        _require_private_file(fd, label)
        limit = MAX_CONFIG_BYTES if label == "config" else MAX_STATE_BYTES
        size = os.fstat(fd).st_size
        if size > limit:
            raise _err(f"{label} file too large")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                raise _err(f"{label} file too large")
        raw = b"".join(chunks)
    except SchedError:
        raise
    except OSError as e:
        raise _err(f"{label} read failed: {e}")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if own_dfd:
            try:
                os.close(dfd)
            except OSError:
                pass
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise _err(f"{label} corrupt JSON: {e}")


def _secure_write_json(path, data, label="state", dfd=None):
    p = Path(os.path.abspath(str(path)))
    name = _basename(p)
    own_dfd = dfd is None
    if own_dfd:
        dfd = _open_parent_dir_fd(p, create=True)
    tmpname = None
    try:
        # 既有文件必须是普通文件且权限严格 0600；否则拒绝覆盖（symlink 由 O_NOFOLLOW 拒绝）
        try:
            oldfd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dfd)
        except FileNotFoundError:
            oldfd = None
        except OSError as e:
            raise _err(f"{label} existing file rejected (symlink/invalid): {e}")
        if oldfd is not None:
            try:
                _require_private_file(oldfd, label)
            finally:
                os.close(oldfd)
        for _ in range(16):
            cand = "." + name + "." + secrets.token_hex(8) + ".tmp"
            try:
                wfd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                              | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dfd)
                tmpname = cand
                break
            except FileExistsError:
                continue
        else:
            raise _err(f"cannot allocate temp file for {label}")
        try:
            os.fchmod(wfd, 0o600)
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            view = memoryview(payload)
            while view:
                n = os.write(wfd, view)
                if n <= 0:
                    raise _err(f"short write for {label}")
                view = view[n:]
            os.fsync(wfd)
        finally:
            os.close(wfd)
        try:
            os.replace(tmpname, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            tmpname = None
            os.fsync(dfd)  # replace 后 fsync 目录，确保目录项落盘
        except OSError as e:
            raise _err(f"cannot replace {label}: {e}")
    except SchedError:
        raise
    except OSError as e:
        raise _err(f"cannot write {label}: {e}")
    finally:
        if tmpname is not None:
            try:
                os.unlink(tmpname, dir_fd=dfd)
            except OSError:
                pass
        if own_dfd:
            try:
                os.close(dfd)
            except OSError:
                pass
    return p


@contextmanager
def _state_lock(state_path):
    """跨进程排他锁：固定父目录 dir_fd 打开 0600 锁文件并 flock LOCK_EX。"""
    p = Path(os.path.abspath(str(state_path)))
    name = _basename(p) + ".lock"
    dfd = None
    fd = None
    locked = False
    try:
        dfd = _open_parent_dir_fd(p, create=True)
        try:
            fd = os.open(name, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                         0o600, dir_fd=dfd)
            _require_private_file(fd, "lock file")
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
            yield dfd
        finally:
            if locked:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
    except SchedError:
        raise
    except OSError as e:
        raise _err(f"cannot lock state: {e}")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if dfd is not None:
            try:
                os.close(dfd)
            except OSError:
                pass

def load_config(path):
    """从 JSON 文件安全加载并校验配置。"""
    data = _secure_read_json(path, "config")
    return validate_config(data)


# ---------- 状态校验 ----------

def _finite_ts(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _err(f"invalid {label}")
    f = float(value)
    if not math.isfinite(f):
        raise _err(f"invalid {label}")
    return f


def _default_state():
    return {"version": STATE_VERSION, "global_paused": False, "paused_rules": [],
            "history": [], "dedup": {}}


def _validate_state(data):
    if not isinstance(data, dict):
        raise _err("corrupt state: expected object")
    ver = data.get("version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver != STATE_VERSION:
        raise _err("corrupt state: unsupported version")
    gp = data.get("global_paused")
    if not isinstance(gp, bool):
        raise _err("corrupt state: global_paused must be boolean")
    paused = data.get("paused_rules")
    if not isinstance(paused, list):
        raise _err("corrupt state: paused_rules must be list")
    seen_paused = set()
    for rid in paused:
        if not isinstance(rid, str) or not rid or rid in seen_paused:
            raise _err("corrupt state: invalid paused_rules entry")
        seen_paused.add(rid)
    history = data.get("history")
    if not isinstance(history, list):
        raise _err("corrupt state: history must be list")
    for h in history:
        if not isinstance(h, dict):
            raise _err("corrupt state: history entry must be object")
        _finite_ts(h.get("ts"), "history ts")
        for key in ("time", "rule_id", "kind", "target", "reason", "status", "summary", "dedup_key"):
            if not isinstance(h.get(key), str):
                raise _err(f"corrupt state: history missing/bad {key}")
        if not h["rule_id"] or not h["dedup_key"]:
            raise _err("corrupt state: history rule_id/dedup_key empty")
        if h["kind"] not in TRIGGER_KINDS:
            raise _err("corrupt state: history kind invalid")
        if h["status"] not in HISTORY_STATUSES:
            raise _err("corrupt state: history status invalid")
    dedup = data.get("dedup")
    if not isinstance(dedup, dict):
        raise _err("corrupt state: dedup must be object")
    for k, v in dedup.items():
        if not isinstance(k, str) or not k:
            raise _err("corrupt state: invalid dedup key")
        if not isinstance(v, dict):
            raise _err("corrupt state: dedup entry must be object")
        _finite_ts(v.get("ts"), "dedup ts")
        for key in ("rule_id", "kind", "target"):
            if not isinstance(v.get(key), str):
                raise _err(f"corrupt state: dedup entry bad {key}")
        if v["kind"] not in TRIGGER_KINDS:
            raise _err("corrupt state: dedup kind invalid")
        if "bucket" in v and v["bucket"] not in ("scheduled", "event"):
            raise _err("corrupt state: dedup bucket invalid")
        if "window" in v and not isinstance(v["window"], str):
            raise _err("corrupt state: dedup window invalid")
        if "event_id" in v and not isinstance(v["event_id"], str):
            raise _err("corrupt state: dedup event_id invalid")
    # history 中每条 dedup_key 必须仍能在 dedup 表找到；history 非空但 dedup 缺失即 fail-closed
    for h in history:
        if h["dedup_key"] not in dedup:
            raise _err("corrupt state: history dedup_key missing from dedup table")
    return data


def _positive_config_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _err(f"invalid {label}")
    return value


def _normalize_now(now):
    if now is None:
        return float(time.time())
    if isinstance(now, datetime.datetime):
        try:
            ts = now.timestamp()
        except (OverflowError, OSError, ValueError) as e:
            raise _err(f"invalid time: {e}")
        if not math.isfinite(ts):
            raise _err("invalid time")
        return float(ts)
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise _err("invalid time: expected unix timestamp or datetime")
    f = float(now)
    if not math.isfinite(f):
        raise _err("invalid time: non-finite")
    return f


def _normalize_result(result):
    if result is None:
        return "ok", ""
    if isinstance(result, str):
        return "ok", result
    if isinstance(result, dict):
        st = result.get("status", "ok")
        if not isinstance(st, str) or st.strip().lower() not in HANDLER_STATUSES:
            return "failed", f"invalid handler result status: {st!r}"
        st = st.strip().lower()
        summary = result.get("summary", "")
        if summary is None:
            summary = ""
        if not isinstance(summary, str):
            summary = str(summary)
        return st, summary
    return "failed", f"invalid handler result type: {type(result).__name__}"


def _positive_config_float(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _err(f"invalid {label}")
    f = float(value)
    if not math.isfinite(f) or f <= 0:
        raise _err(f"invalid {label}")
    return f


class Scheduler:
    """可持久化的定时/事件自动化调度器；动作只经注册表内的 Python handler 执行。"""

    def __init__(self, config=None, state_path=None, handlers=None, *, config_path=None,
                 max_history=100, max_scheduled_dedup=DEFAULT_MAX_SCHEDULED_DEDUP,
                 max_event_dedup=DEFAULT_MAX_EVENT_DEDUP,
                 event_dedup_ttl=DEFAULT_EVENT_DEDUP_TTL, max_dedup=None):
        if config is not None and config_path is not None:
            raise _err("provide either config or config_path, not both")
        if config_path is not None:
            self._rules = load_config(config_path)
        elif config is not None:
            self._rules = validate_config(config)
        else:
            raise _err("config or config_path required")
        if state_path is None or str(state_path) == "":
            raise _err("state_path required")
        self.state_path = Path(os.path.abspath(str(state_path)))
        self.max_history = _positive_config_int(max_history, "max_history")
        if max_dedup is not None:
            # 兼容旧参数：分别作为定时/事件去重上限
            max_scheduled_dedup = max_event_dedup = max_dedup
        self.max_scheduled_dedup = _positive_config_int(max_scheduled_dedup, "max_scheduled_dedup")
        self.max_event_dedup = _positive_config_int(max_event_dedup, "max_event_dedup")
        self.event_dedup_ttl = _positive_config_float(event_dedup_ttl, "event_dedup_ttl")
        self._rule_map = {r["id"]: r for r in self._rules}
        self._handlers = {}
        if handlers is not None:
            if not isinstance(handlers, dict):
                raise _err("handlers must be a mapping of action -> callable")
            for name, fn in handlers.items():
                self.register_handler(name, fn)
        # 固定可信父目录并初始化状态（全程 dir_fd + flock）
        dfd = _open_parent_dir_fd(self.state_path, create=True)
        try:
            os.close(dfd)
        except OSError:
            pass
        with _state_lock(self.state_path) as dfd:
            self._state = self._init_state_locked(dfd)

    # ----- 状态与配置访问 -----
    @property
    def rules(self):
        return copy.deepcopy(self._rules)

    @property
    def state(self):
        return copy.deepcopy(self._state)

    def history(self):
        return copy.deepcopy(self._state["history"])

    def dedup_keys(self):
        return list(self._state["dedup"].keys())

    def paused_state(self):
        return {"global": self._state["global_paused"],
                "rules": list(self._state["paused_rules"])}

    def _read_state_locked(self, dfd=None):
        _check_no_symlink(self.state_path)
        data = _secure_read_json(self.state_path, "state", dfd=dfd)
        return _validate_state(data)

    def _init_state_locked(self, dfd=None):
        _check_no_symlink(self.state_path)
        try:
            if dfd is not None:
                os.stat(self.state_path.name, dir_fd=dfd, follow_symlinks=False)
            else:
                os.lstat(str(self.state_path))
            exists = True
        except FileNotFoundError:
            exists = False
        except OSError as e:
            raise _err(f"cannot inspect state path: {e}")
        if exists:
            return self._read_state_locked(dfd)
        data = _default_state()
        _secure_write_json(self.state_path, data, dfd=dfd)
        return data

    def _commit_locked(self, new_state, dfd=None):
        """先写盘深拷贝副本，成功后才替换内存状态；失败时内存保持原样可重试。"""
        _secure_write_json(self.state_path, new_state, dfd=dfd)
        self._state = new_state

    def register_handler(self, name, fn):
        """注册受控动作 handler；动作名必须在白名单内，handler 必须是可调用对象。"""
        if not isinstance(name, str) or not _ACTION_RE.fullmatch(name) or name not in ALLOWED_ACTIONS:
            raise _err(f"action not allowed: {name!r}")
        if not callable(fn):
            raise _err(f"handler for {name!r} must be callable, not a shell/string")
        self._handlers[name] = fn
        return self

    # ----- 暂停 / 恢复（锁内重读，绝不覆盖其他实例的修改） -----
    def pause(self, rule_id=None):
        """暂停单条规则（rule_id）或全局（rule_id=None），锁内重读并事务提交。"""
        if rule_id is not None:
            rid = _validate_rule_id(rule_id)
            if rid not in self._rule_map:
                raise _err(f"unknown rule: {rid}")
        with _state_lock(self.state_path) as dfd:
            fresh = self._read_state_locked(dfd)
            new_state = copy.deepcopy(fresh)
            if rule_id is None:
                new_state["global_paused"] = True
            elif rid not in new_state["paused_rules"]:
                new_state["paused_rules"].append(rid)
            self._commit_locked(new_state, dfd)
        return self.paused_state()

    def resume(self, rule_id=None):
        """恢复单条规则或全局开关，锁内重读并事务提交。"""
        if rule_id is not None:
            rid = _validate_rule_id(rule_id)
            if rid not in self._rule_map:
                raise _err(f"unknown rule: {rid}")
        with _state_lock(self.state_path) as dfd:
            fresh = self._read_state_locked(dfd)
            new_state = copy.deepcopy(fresh)
            if rule_id is None:
                new_state["global_paused"] = False
            else:
                new_state["paused_rules"] = [x for x in new_state["paused_rules"] if x != rid]
            self._commit_locked(new_state, dfd)
        return self.paused_state()

    pause_all = lambda self: self.pause(None)
    resume_all = lambda self: self.resume(None)

    def pause_rule(self, rule_id):
        return self.pause(rule_id)

    def resume_rule(self, rule_id):
        return self.resume(rule_id)

    def _is_paused_in(self, state, rule_id):
        return bool(state["global_paused"] or rule_id in state["paused_rules"])

    # ----- 裁剪与去重策略 -----
    def _prune_expired_events(self, state, now):
        """按当前时间清理过期 event TTL 去重键（running 保护），同步清理孤立完成历史。"""
        running_keys = {h["dedup_key"] for h in state["history"] if h.get("status") == "running"}
        cutoff = now - self.event_dedup_ttl
        removed = set()
        for k, v in list(state["dedup"].items()):
            bucket = v.get("bucket") or ("scheduled" if k.startswith("sched:") else "event")
            if bucket != "event" or k in running_keys:
                continue
            if float(v.get("ts") or 0.0) < cutoff:
                del state["dedup"][k]
                removed.add(k)
        if removed:
            state["history"] = [h for h in state["history"]
                                if h.get("status") == "running" or h["dedup_key"] not in removed]
        return bool(removed)

    def _trim_state(self, state, now, protect_keys=None):
        """裁剪 history 与去重表：定时/事件分开裁剪；保护活跃时间窗、running 与指定键。"""
        self._prune_expired_events(state, now)
        history = state["history"]
        running_keys = {h["dedup_key"] for h in history if h.get("status") == "running"}
        if protect_keys:
            running_keys |= set(protect_keys)
        ded = state["dedup"]
        sched_items, event_items = [], []
        for k, v in ded.items():
            bucket = v.get("bucket") or ("scheduled" if k.startswith("sched:") else "event")
            if bucket == "scheduled":
                sched_items.append((k, v))
            else:
                event_items.append((k, v))
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        protected_s = {}
        rest_s = []
        for k, v in sched_items:
            if k in running_keys:
                protected_s[k] = v
                continue
            window = v.get("window")
            if isinstance(window, str) and window.split("T", 1)[0] >= today:
                protected_s[k] = v
                continue
            if not isinstance(window, str):
                try:
                    wdate = time.strftime("%Y-%m-%d", time.localtime(float(v.get("ts") or 0)))
                except (ValueError, OverflowError, OSError):
                    wdate = ""
                if wdate and wdate >= today:
                    protected_s[k] = v
                    continue
            rest_s.append((k, v))
        rest_s.sort(key=lambda kv: (float(kv[1].get("ts") or 0.0), kv[0]))
        room_s = max(0, self.max_scheduled_dedup - len(protected_s))
        kept_s = dict(rest_s[-room_s:]) if room_s > 0 and rest_s else {}
        kept_s.update(protected_s)
        protected_e = {}
        active_e = []
        cutoff = now - self.event_dedup_ttl
        for k, v in event_items:
            ts = float(v.get("ts") or 0.0)
            if k in running_keys:
                protected_e[k] = v
            elif ts >= cutoff:
                active_e.append((k, v))
        active_e.sort(key=lambda kv: (float(kv[1].get("ts") or 0.0), kv[0]))
        room_e = max(0, self.max_event_dedup - len(protected_e))
        kept_e = dict(active_e[-room_e:]) if room_e > 0 and active_e else {}
        kept_e.update(protected_e)
        kept_dedup = {**kept_s, **kept_e}
        state["dedup"] = kept_dedup
        # 一致性不变式：history 中每条 dedup_key 必须在 dedup 表中；被裁剪/过期键对应的旧历史同步移除
        history = [h for h in state["history"] if h["dedup_key"] in kept_dedup]
        # history 上限只裁已完成记录，绝不裁掉 status == 'running' 条目
        completed = [h for h in history if h.get("status") != "running"]
        if len(completed) > self.max_history:
            drop_ids = {id(h) for h in completed[:-self.max_history]}
            history = [h for h in history if id(h) not in drop_ids]
        state["history"] = history

    # ----- 执行预留与完成合并 -----
    def _require_handler_for(self, rule):
        fn = self._handlers.get(rule["action"])
        if not callable(fn):
            raise _err(f"no handler registered for action {rule['action']!r} (rule {rule['id']!r})")
        return fn

    def _reserve_locked(self, state, rule, actual_target, dedup_key, reason, now,
                        extra_context=None, window=None):
        """锁内把 running 历史与去重键写入新状态副本；调用方负责提交。"""
        handler = self._require_handler_for(rule)
        tm = time.localtime(now)
        iso = time.strftime("%Y-%m-%d %H:%M:%S", tm)
        run_id = secrets.token_hex(8)
        entry = {
            "run_id": run_id,
            "ts": float(now),
            "time": iso,
            "rule_id": rule["id"],
            "kind": rule["kind"],
            "target": actual_target,
            "action": rule["action"],
            "reason": redact_text(reason, MAX_REASON_CHARS),
            "status": "running",
            "summary": "",
            "dedup_key": dedup_key,
        }
        ded = {
            "ts": float(now), "time": iso, "rule_id": rule["id"], "kind": rule["kind"],
            "target": actual_target,
            "bucket": "scheduled" if rule["kind"] in SCHEDULED_KINDS else "event",
        }
        if window is not None:
            ded["window"] = window
        if extra_context and extra_context.get("event_id") is not None:
            entry["event_id"] = extra_context["event_id"]
            ded["event_id"] = extra_context["event_id"]
        state["history"].append(entry)
        state["dedup"][dedup_key] = ded
        context = {
            "rule_id": rule["id"], "kind": rule["kind"], "action": rule["action"],
            "target": actual_target, "reason": entry["reason"], "dedup_key": dedup_key,
            "now": float(now), "time": iso,
        }
        if extra_context:
            for k, v in extra_context.items():
                if k in ("event_id", "event_summary", "event_kind"):
                    context[k] = v
        return {"run_id": run_id, "handler": handler, "context": context,
                "entry_template": copy.deepcopy(entry), "now": float(now)}

    def _run_reserved(self, item):
        """handler 在锁外执行；完成时锁内重读、按 run_id 合并结果，失败不改内存。"""
        try:
            result = item["handler"](item["context"])
            status, summary = _normalize_result(result)
        except Exception as e:
            status = "failed"
            summary = f"handler error: {type(e).__name__}: {e}"
        if status not in HANDLER_STATUSES:
            bad_status = status
            status = "failed"
            summary = f"invalid handler status: {bad_status!r} {summary}"
        summary = redact_text(summary, MAX_HISTORY_SUMMARY_CHARS)
        with _state_lock(self.state_path) as dfd:
            fresh = self._read_state_locked(dfd)
            new_state = copy.deepcopy(fresh)
            found = None
            found_idx = None
            for i, h in enumerate(new_state["history"]):
                if h.get("run_id") == item["run_id"]:
                    found, found_idx = h, i
                    break
            if found is None:
                found = copy.deepcopy(item["entry_template"])
                dk = found["dedup_key"]
                if dk not in new_state["dedup"]:
                    # 极端并发裁剪下补回去重记录，保持 history ↔ dedup 一致性
                    ded = {"ts": float(item["now"]),
                           "time": found["time"],
                           "rule_id": found["rule_id"], "kind": found["kind"],
                           "target": found["target"],
                           "bucket": "scheduled" if found["kind"] in SCHEDULED_KINDS else "event"}
                    if found.get("event_id") is not None:
                        ded["event_id"] = found["event_id"]
                    new_state["dedup"][dk] = ded
                found["status"] = status
                found["summary"] = summary
                new_state["history"].append(found)
            else:
                # 完成记录移到末尾，按完成先后保留；running 条目不参与裁剪
                new_state["history"].pop(found_idx)
                found["status"] = status
                found["summary"] = summary
                new_state["history"].append(found)
            self._trim_state(new_state, item["now"], protect_keys={found["dedup_key"]})
            self._commit_locked(new_state, dfd)
            return copy.deepcopy(found)

    # ----- 定时触发 -----
    def tick(self, now=None):
        """执行当前到期的定时规则（daily_digest / nightly_regression），返回本次记录。"""
        ts = _normalize_now(now)
        tm = time.localtime(ts)
        date_str = time.strftime("%Y-%m-%d", tm)
        cur_min = tm.tm_hour * 60 + tm.tm_min
        reserved = []
        with _state_lock(self.state_path) as dfd:
            fresh = self._read_state_locked(dfd)
            new_state = copy.deepcopy(fresh)
            changed = self._prune_expired_events(new_state, ts)
            planned = []
            for rule in self._rules:
                if rule["kind"] not in SCHEDULED_KINDS or not rule.get("enabled", True):
                    continue
                if self._is_paused_in(new_state, rule["id"]):
                    continue
                hh, mm = parse_time_hhmm(rule["time"])
                if cur_min < hh * 60 + mm:
                    continue
                window = f"{date_str}T{rule['time']}"
                key = scheduled_dedup_key(rule["id"], rule["target"], window)
                if key in new_state["dedup"]:
                    continue
                self._require_handler_for(rule)
                planned.append((rule, key, f"{rule['kind']} {rule['time']} {date_str}", window))
            for rule, key, reason, window in planned:
                reserved.append(self._reserve_locked(
                    new_state, rule, rule["target"], key, reason, ts, window=window))
            if reserved or changed:
                self._trim_state(new_state, ts)
                self._commit_locked(new_state, dfd)
        return [self._run_reserved(item) for item in reserved]

    # ----- 事件触发 -----
    def emit_event(self, event, now=None):
        """处理 failure_alert / task_done 事件；同规则+目标+事件 ID 只执行一次。"""
        ev = validate_event(event)
        ts = _normalize_now(now)
        reserved = []
        with _state_lock(self.state_path) as dfd:
            fresh = self._read_state_locked(dfd)
            new_state = copy.deepcopy(fresh)
            changed = self._prune_expired_events(new_state, ts)
            planned = []
            for rule in self._rules:
                if rule["kind"] != ev["kind"] or not rule.get("enabled", True):
                    continue
                if rule["target"] != "*" and rule["target"] != ev["target"]:
                    continue
                if self._is_paused_in(new_state, rule["id"]):
                    continue
                key = event_dedup_key(rule["id"], ev["target"], ev["event_id"])
                if key in new_state["dedup"]:
                    continue
                self._require_handler_for(rule)
                reason = f"{ev['kind']} event {ev['event_id']} target {ev['target']}"
                planned.append((rule, key, reason))
            for rule, key, reason in planned:
                reserved.append(self._reserve_locked(
                    new_state, rule, ev["target"], key, reason, ts,
                    extra_context={"event_id": ev["event_id"], "event_kind": ev["kind"],
                                   "event_summary": ev["summary"]},
                ))
            if reserved or changed:
                self._trim_state(new_state, ts)
                self._commit_locked(new_state, dfd)
        return [self._run_reserved(item) for item in reserved]
