#!/usr/bin/env python3
"""v2.12.0 可信项目动态时间线（独立、仅标准库）。

追加写 `state/timeline.jsonl`：每条事件一行 JSON，写入用同目录锁文件 flock 串行，
文件与锁文件权限 0600；读时跳过损坏行/坏条目，不因单行损坏拖垮整条时间线。

事件字段：id, ts, source, kind(start|progress|blocked|deliver|review|recover),
task_id, round, valid, summary, read。新增一轮 deliver 时自动把同 task_id 旧的
有效 deliver 标为 valid=false（superseded）。
"""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path

KINDS = ("start", "progress", "blocked", "deliver", "review", "recover")
FILE_NAME = "timeline.jsonl"
LOCK_NAME = ".timeline.lock"
REQUIRED_FIELDS = ("id", "ts", "source", "kind", "task_id", "round", "valid", "summary", "read")
MAX_SUMMARY_CHARS = 4000
_LOCAL_LOCKS = {}
_LOCAL_LOCKS_GUARD = threading.Lock()
_EXTRA_KEYS = ("superseded_by", "invalid_reason", "superseded")


class TimelineError(RuntimeError):
    """时间线读写/校验失败；调用方应 fail-closed，不把失败当成功。"""


def _err(msg):
    return TimelineError(str(msg))


def path_for(base):
    """state 目录或 timeline.jsonl 文件路径 -> 实际 timeline.jsonl 路径。"""
    p = Path(base)
    if p.name == FILE_NAME or p.suffix == ".jsonl":
        return p
    return p / FILE_NAME


# 常用别名
def timeline_path(base):
    return path_for(base)


event_path = path_for
timeline_file = path_for


def _now_ts():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


def _check_bool(value, default, label):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise _err(f"invalid {label}: must be boolean")


def _check_round(value):
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise _err("invalid round")
    if isinstance(value, int):
        n = value
    elif isinstance(value, float) and value.is_integer():
        n = int(value)
    elif isinstance(value, str) and value.strip().lstrip("+").isdigit():
        n = int(value.strip())
    else:
        raise _err("invalid round")
    if n < 0:
        raise _err("invalid round")
    return n


def _check_task_id(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        raise _err("invalid task_id")
    if isinstance(value, int):
        if value < 0:
            raise _err("invalid task_id")
        return value
    if isinstance(value, str):
        s = value.strip()
        if len(s) > 128 or any(ord(ch) < 32 for ch in s):
            raise _err("invalid task_id")
        return s
    raise _err("invalid task_id")


def _check_text(value, label, limit):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _err(f"invalid {label}: must be string")
    s = value.replace("\x00", "")
    if limit and len(s) > limit:
        s = s[:limit]
    return s


def _check_id(value):
    if value is None or value == "":
        return uuid.uuid4().hex[:16]
    if isinstance(value, bool):
        raise _err("invalid id")
    if not isinstance(value, str):
        value = str(value)
    s = value.strip()
    if not s or len(s) > 128 or any(ord(ch) < 32 for ch in s):
        raise _err("invalid id")
    return s


def normalize_event(event, now=None):
    """校验并补全事件字段，返回新的标准事件 dict；非法事件抛 TimelineError。"""
    if not isinstance(event, dict):
        raise _err("invalid event: expected object")
    kind = event.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise _err(f"invalid kind: {kind!r}")
    kind = kind.strip().lower()
    ts = event.get("ts")
    if ts is None or ts == "":
        ts = _now_ts() if now is None else now
    elif isinstance(ts, bool) or not isinstance(ts, (int, float, str)):
        raise _err("invalid ts")
    elif isinstance(ts, str) and (not ts.strip() or len(ts) > 128 or any(ord(ch) < 32 for ch in ts)):
        raise _err("invalid ts")
    try:
        if isinstance(ts, float) and (ts != ts or ts in (float("inf"), float("-inf"))):
            raise _err("invalid ts")
    except OverflowError:
        raise _err("invalid ts")
    return {
        "id": _check_id(event.get("id")),
        "ts": ts,
        "source": _check_text(event.get("source"), "source", 128),
        "kind": kind,
        "task_id": _check_task_id(event.get("task_id")),
        "round": _check_round(event.get("round")),
        "valid": _check_bool(event.get("valid"), True, "valid"),
        "summary": _check_text(event.get("summary"), "summary", MAX_SUMMARY_CHARS),
        "read": _check_bool(event.get("read"), False, "read"),
    }


def validate_event(event, now=None):
    """validate_event 与 normalize_event 同义，方便调用方按“校验并返回规范化结果”使用。"""
    return normalize_event(event, now=now)


def _read_raw_events(path):
    """读取文件里可解析的事件；坏行/坏条目跳过。文件不存在返回 []。"""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return []
    except OSError as e:
        if getattr(e, "errno", None) == getattr(os, "ELOOP", None):
            raise _err("timeline file is a symlink")
        raise _err(f"cannot read timeline: {e}")
    try:
        with os.fdopen(fd, "rb") as f:
            data = f.read()
    except OSError as e:
        raise _err(f"cannot read timeline: {e}")
    out = []
    for raw in data.splitlines():
        if not raw.strip():
            continue
        try:
            line = raw.decode("utf-8")
            obj = json.loads(line)
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        if not isinstance(obj.get("id"), str) or not obj.get("id").strip():
            continue
        kind = obj.get("kind")
        if not isinstance(kind, str) or kind not in KINDS:
            continue
        try:
            ev = normalize_event(obj)
        except TimelineError:
            continue
        for k in _EXTRA_KEYS:
            if k in obj and k not in ev:
                v = obj.get(k)
                if k == "superseded":
                    if isinstance(v, bool):
                        ev[k] = v
                elif isinstance(v, str) and len(v) <= 128 and not any(ord(ch) < 32 for ch in v):
                    ev[k] = v
        out.append(ev)
    return out


def _local_lock(path):
    key = str(path)
    with _LOCAL_LOCKS_GUARD:
        lk = _LOCAL_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _LOCAL_LOCKS[key] = lk
        return lk


def read_events(base, kind=None, unread=False, task_id=None, include_invalid=True):
    """读取时间线事件（追加顺序）；默认包含失效事件，可过滤 kind/unread/task_id。"""
    path = path_for(base)
    events = _read_raw_events(path)
    kinds = None
    if kind not in (None, ""):
        if isinstance(kind, (list, tuple, set)):
            kinds = {str(x).strip().lower() for x in kind if str(x).strip()}
        elif isinstance(kind, str):
            kinds = {kind.strip().lower()}
        else:
            raise _err("invalid kind filter")
        if any(k not in KINDS for k in kinds):
            raise _err("invalid kind filter")
    want_task = None if task_id in (None, "") else str(task_id)
    unread = bool(unread)
    out = []
    for ev in events:
        if kinds is not None and ev["kind"] not in kinds:
            continue
        if unread and ev.get("read"):
            continue
        if want_task is not None and str(ev.get("task_id")) != want_task:
            continue
        if not include_invalid and not ev.get("valid", True):
            continue
        out.append(dict(ev))
    return out


def unread_count(base, kind=None):
    return sum(1 for e in read_events(base, kind=kind) if not e.get("read"))


# 别名
read = read_events
load_events = read_events
list_events = read_events
load_timeline = read_events


def _ensure_parent(path):
    parent = path.parent
    if parent.exists():
        st = os.lstat(str(parent))
        if os.path.islink(str(parent)) or not os.path.isdir(str(parent)):
            raise _err("timeline directory is not a safe directory")
    else:
        parent.mkdir(parents=True, exist_ok=True)


def _open_lock(path):
    lock_path = path.parent / LOCK_NAME
    try:
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        raise _err(f"cannot lock timeline: {e}")
    try:
        os.fchmod(fd, 0o600)
    except OSError as e:
        try:
            os.close(fd)
        except OSError:
            pass
        raise _err(f"cannot set timeline lock permissions: {e}")
    try:
        return os.fdopen(fd, "a+")
    except Exception as e:
        try:
            os.close(fd)
        except OSError:
            pass
        raise _err(f"cannot open timeline lock: {e}")


def _append_one(path, event):
    line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        raise _err(f"cannot append timeline: {e}")
    try:
        os.fchmod(fd, 0o600)
    except OSError as e:
        try:
            os.close(fd)
        except OSError:
            pass
        raise _err(f"cannot set timeline permissions: {e}")
    try:
        st = os.fstat(fd)
        if st.st_size > 0:
            try:
                last = os.pread(fd, 1, st.st_size - 1)
            except OSError:
                last = b""
            if last != b"\n":
                line = b"\n" + line
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        raise _err(f"cannot append timeline: {e}")


def _rewrite_all(path, events):
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        raise _err(f"cannot write timeline: {e}")
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError as e:
            try:
                os.close(fd)
            except OSError:
                pass
            fd = -1
            raise _err(f"cannot set timeline permissions: {e}")
        with os.fdopen(fd, "wb") as f:
            fd = -1
            for ev in events:
                f.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
    except Exception as e:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
        if isinstance(e, TimelineError):
            raise
        raise _err(f"cannot write timeline: {e}")


def append_event(base, event=None, **fields):
    """追加一条时间线事件；返回写入后的标准事件。

    新 deliver 事件会把同 task_id、轮次不高于新轮次的旧有效 deliver 标为
    valid=false（superseded_by=新事件 id）。
    """
    if event is None:
        event = {}
    elif isinstance(event, dict):
        event = dict(event)
    else:
        raise _err("invalid event: expected object")
    if fields:
        event.update(fields)
    ev = normalize_event(event)
    path = path_for(base)
    with _local_lock(path):
        _ensure_parent(path)
        lf = _open_lock(path)
        try:
            fcntl.flock(lf, fcntl.LOCK_EX)
            events = _read_raw_events(path)
            changed = False
            if ev["kind"] == "deliver" and ev.get("valid", True):
                new_task = str(ev.get("task_id"))
                new_round = int(ev.get("round") or 0)
                for old in events:
                    if (old.get("kind") == "deliver" and old.get("valid", True)
                            and str(old.get("task_id")) == new_task
                            and str(old.get("id")) != str(ev["id"])
                            and int(old.get("round") or 0) <= new_round):
                        old["valid"] = False
                        old["superseded_by"] = ev["id"]
                        old["invalid_reason"] = "superseded"
                        old["superseded"] = True
                        changed = True
            if changed:
                events.append(ev)
                _rewrite_all(path, events)
            else:
                _append_one(path, ev)
            return dict(ev)
        finally:
            try:
                fcntl.flock(lf, fcntl.LOCK_UN)
            finally:
                lf.close()


# 别名
append = append_event
add_event = append_event
record = append_event
record_event = append_event
write_event = append_event
put_event = append_event


def mark_read(base, event_id=None, all=False, all_items=None):
    """标记单条或全部事件已读；返回本次新标记的条数（已读/不存在不计）。"""
    if all_items is not None:
        all = all_items
    path = path_for(base)
    try:
        if not path.exists():
            return 0
    except OSError:
        return 0
    if not all:
        if event_id is None or str(event_id).strip() == "":
            return 0
        event_id = str(event_id).strip()
    with _local_lock(path):
        lf = _open_lock(path)
        try:
            fcntl.flock(lf, fcntl.LOCK_EX)
            events = _read_raw_events(path)
            hit = 0
            for ev in events:
                if all or str(ev.get("id")) == event_id:
                    if not ev.get("read"):
                        ev["read"] = True
                        hit += 1
            if hit:
                _rewrite_all(path, events)
            return hit
        finally:
            try:
                fcntl.flock(lf, fcntl.LOCK_UN)
            finally:
                lf.close()


def mark_read_all(base):
    return mark_read(base, None, all=True)


mark_all_read = mark_read_all
append_timeline = append_event
add_timeline_event = append_event
read_timeline = read_events
mark_timeline_read = mark_read
mark_timeline_read_all = mark_read_all
