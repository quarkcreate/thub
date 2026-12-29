"""厂商额度集中栏只读快照：只从已有 state/缓存数据计算，不发任何网络或 CLI 请求。

入口：
- vendor_state(...) -> "ok" | "warn" | "quota" | "unknown" | "offline"
- vendor_snapshot(state, now=None) -> {vendor: {state, tone, windows, as_of, source, sessions, ...}}
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path


def _load_i18n():
    """双语文字，全进程共用一份。"""
    import importlib.util
    import sys
    if "hubi18n" not in sys.modules:
        spec = importlib.util.spec_from_file_location("hubi18n", Path(__file__).resolve().parent / "hubi18n.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["hubi18n"] = mod
    return sys.modules["hubi18n"]


hubi18n = _load_i18n()
_t = hubi18n.t
VENDOR_NAMES = {
    "claude": "Claude",
    "codex": "Codex / GPT",
    "agy": "agy / Gemini",
    "ollama": "Ollama",
    "deepseek": "DeepSeek",
    "kimi": "Kimi",
    "glm": "GLM",
    "qwen": "Qwen",
}
STATE_TEXT = {"ok": _t("可用"), "warn": _t("快用完"), "quota": _t("已用完"), "unknown": _t("查不到"), "offline": _t("没连上")}
TONE = {"ok": "ok", "warn": "warn", "quota": "danger", "unknown": "unknown", "offline": "unknown"}
STALE_SEC = 600


def _num(v):
    if v is None or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return None if n != n else n


def _window(name, used_pct=None, resets_at=None, family=None, family_label=None):
    out = {"name": str(name or _t("额度")), "used_pct": used_pct, "resets_at": resets_at}
    if family:
        out["family"] = family
        out["family_label"] = family_label or str(family)
    return out


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CODEX_LIMIT = re.compile(
    r"(?i)(?P<name>[A-Za-z0-9][A-Za-z0-9 _-]{0,15}?)\s+limit:\s*(?P<left>\d+(?:\.\d+)?)%\s+left"
    r"(?:\s*[·•|,;\-–]\s*resets\s+at\s+(?P<reset>[^\n]+?))?\s*$")


def parse_codex_footer(text):
    """解析 codex 屏幕底部自带额度行，例如：
    `5h limit: 6% left · resets at 10:30 PM` -> [{name:"5h", used_pct:94, resets_at:"10:30 PM"}]。
    只读文本，不发任何 /usage 或 /status 命令；读不到返回 []。
    """
    out = []
    index = {}
    for raw in _ANSI.sub("", str(text or "")).splitlines():
        m = _CODEX_LIMIT.search(raw)
        if not m:
            continue
        left = _num(m.group("left"))
        if left is None:
            continue
        used = max(0.0, min(100.0, 100.0 - left))
        reset = m.group("reset")
        w = _window(m.group("name").strip(), used, reset.strip() if reset else None)
        name = w["name"]
        if name in index:
            out[index[name]] = w
        else:
            index[name] = len(out)
            out.append(w)
    return out


CODEX_SESSION_TAIL_BYTES = 512 * 1024


def _codex_sessions_dir(sessions_dir=None):
    if sessions_dir is not None:
        return Path(sessions_dir).expanduser()
    for key in ("HUB_CODEX_SESSIONS_DIR", "CODEX_SESSIONS_DIR", "HUB_CODEX_SESSION_DIR",
                "HUB_CODEX_SESSIONS", "CODEX_SESSIONS_PATH"):
        val = os.environ.get(key)
        if val:
            return Path(val).expanduser()
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return Path(codex_home).expanduser() / "sessions"
    return Path(os.path.expanduser("~/.codex/sessions"))


def _codex_sessions_overridden():
    return any(os.environ.get(k) for k in (
        "HUB_CODEX_SESSIONS_DIR", "CODEX_SESSIONS_DIR", "HUB_CODEX_SESSION_DIR",
        "HUB_CODEX_SESSIONS", "CODEX_SESSIONS_PATH", "CODEX_HOME"))


def _codex_session_files(root):
    root = Path(root)
    try:
        if not root.is_dir():
            return []
        rows = []
        for p in root.rglob("*.jsonl"):
            try:
                if p.is_file():
                    rows.append((p.stat().st_mtime, str(p), p))
            except OSError:
                continue
    except OSError:
        return []
    rows.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [(p, mtime) for mtime, _s, p in rows]


def _codex_tail_lines(path, limit=CODEX_SESSION_TAIL_BYTES):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - limit)
            f.seek(start)
            raw = f.read()
    except OSError:
        return []
    if start > 0:
        cut = raw.find(b"\n")
        raw = raw[cut + 1:] if cut >= 0 else b""
    return raw.decode("utf-8", "replace").splitlines()


def _codex_event_ts(value):
    s = str(value or "").strip()
    if not s:
        return None
    try:
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, TypeError):
        return None


def _codex_window_name(minutes, fallback):
    if minutes is not None:
        if abs(minutes - 300) < 1:
            return "5h"
        if abs(minutes - 10080) < 1:
            return "7d"
    return fallback


def _codex_window_row(obj, fallback_name):
    if not isinstance(obj, dict):
        return None, None
    used = _num(obj.get("used_percent"))
    if used is None:
        used = _num(obj.get("used_pct"))
    minutes = _num(obj.get("window_minutes"))
    resets = obj.get("resets_at")
    if used is None:
        return None, None
    if used < 0:
        used = 0.0
    if used > 100:
        used = 100.0
    name = _codex_window_name(minutes, fallback_name)
    win = _window(name, used, resets)
    raw = dict(obj)
    raw["used_percent"] = used
    raw["used_pct"] = used
    raw["window_minutes"] = minutes
    raw["resets_at"] = resets
    return win, raw


def read_codex_session_quota(sessions_dir=None):
    """只读解析 codex 会话 jsonl 里最新的 token_count rate_limits。

    按文件 mtime 倒序读尾部，跳过损坏行；找不到任何额度数据返回 None。
    不发网络请求，也不调用 codex CLI。目录可用参数或环境变量
    HUB_CODEX_SESSIONS_DIR / CODEX_SESSIONS_DIR / CODEX_HOME 覆盖。
    """
    root = _codex_sessions_dir(sessions_dir)
    for path, mtime in _codex_session_files(root):
        for line in reversed(_codex_tail_lines(path)):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except (ValueError, TypeError, RecursionError):
                continue
            if not isinstance(ev, dict) or ev.get("type") != "event_msg":
                continue
            payload = ev.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != "token_count":
                continue
            rl = payload.get("rate_limits")
            if not isinstance(rl, dict):
                continue
            primary_win, primary = _codex_window_row(rl.get("primary"), "5h")
            secondary_win, secondary = _codex_window_row(rl.get("secondary"), "7d")
            windows = [w for w in (primary_win, secondary_win) if w]
            if not windows:
                continue
            plan_type = rl.get("plan_type")
            as_of = _codex_event_ts(ev.get("timestamp"))
            if as_of is None:
                as_of = mtime
            out = {
                "windows": windows,
                "primary": primary,
                "secondary": secondary,
                "plan_type": str(plan_type) if plan_type is not None else "",
                "as_of": as_of,
                "mtime": mtime,
                "session_file": str(path),
                "source": "session",
            }
            if ev.get("timestamp"):
                out["timestamp"] = ev.get("timestamp")
            return out
    return None


def _offline_reason(reason):
    r = str(reason or "")
    if not r:
        return False
    if any(x in r for x in (_t("没有配置 key"), _t("没有配置"), _t("缺少"), _t("未登录"), _t("需要登录"), _t("连不上"),
                            _t("自定义地址"), _t("没检测到"), _t("未安装"))):
        return True
    return bool(re.search(r"not logged|no key|unauthor|not installed", r, re.I))


def vendor_state(vendor=None, windows=None, balance=None, quota=False, offline=False):
    """统一四态判定：可用/快用完(已用>80%)/已用完(>=100%或余额<=0)/没连上或查不到。

    80% 本身仍算可用；达到 100% 或剩余=0 算已用完；缺失值保持 None，绝不猜 0。
    """
    if isinstance(vendor, dict):
        windows = vendor.get("windows", windows)
        balance = vendor.get("balance", balance)
        quota = quota or bool(vendor.get("quota")) or vendor.get("st") == "quota"
        offline = offline or bool(vendor.get("offline"))
    elif isinstance(vendor, list):
        windows = vendor
    if offline:
        return "offline"
    if quota:
        return "quota"
    any_value = False
    warn = False
    for w in windows or []:
        if not isinstance(w, dict):
            continue
        u = _num(w.get("used_pct"))
        r = _num(w.get("remaining"))
        if r is not None:
            if r <= 0:
                return "quota"
            any_value = True
        if u is not None:
            any_value = True
            if u >= 100:
                return "quota"
            if u > 80:
                warn = True
        elif r is not None:
            any_value = True
    if warn:
        return "warn"
    if isinstance(balance, dict) and balance.get("available"):
        rem = _num(balance.get("remaining"))
        if rem is not None:
            if rem <= 0:
                return "quota"
            allow = _num(balance.get("allowance"))
            if allow and allow > 0 and (100.0 - rem * 100.0 / allow) > 80:
                return "warn"
            return "ok"
    if any_value:
        return "ok"
    return "unknown"


def _is_running(a):
    if "running" in a:
        return bool(a.get("running"))
    return a.get("st") not in ("off",)


def _ts(v):
    n = _num(v)
    if n is None:
        return 0.0
    return n / 1000.0 if n > 1e11 else n


def _latest(rows, get_obj, get_ts=None):
    """Pick the available object with newest timestamp (ties: later row)."""
    best = None
    best_ts = -1.0
    for a in rows:
        obj = get_obj(a)
        if not isinstance(obj, dict) or not obj.get("available"):
            continue
        ts = _ts((get_ts(a, obj) if get_ts else obj.get("updated_ts")))
        if best is None or ts >= best_ts:
            best, best_ts = (a, obj), ts
    return best


def _balance_view(b):
    if not isinstance(b, dict) or not b.get("available"):
        return None
    return {k: b.get(k) for k in ("remaining", "allowance", "currency", "resets_at", "source") if b.get(k) is not None} | {"available": True}


def _claude_windows(st):
    if not isinstance(st, dict) or not st.get("available"):
        return []
    out = []
    for key, name in (("five_hour", _t("5 小时")), ("seven_day", _t("7 天"))):
        row = st.get(key) or {}
        out.append(_window(name, _num(row.get("used")), row.get("resets_at")))
    return out


def _agy_windows(sub):
    if not isinstance(sub, dict) or not sub.get("available"):
        return []
    out = []
    for b in sub.get("buckets") or []:
        if not isinstance(b, dict):
            continue
        rem = _num(b.get("remaining"))
        used = None if rem is None else max(0.0, min(100.0, 100.0 - rem))
        group = str(b.get("group") or b.get("family") or "").strip()
        gl = group.casefold()
        if "gemini" in gl:
            fam, flab = "gemini", "Gemini"
        elif "claude" in gl:
            fam, flab = "claude", "Claude"
        else:
            fam, flab = (gl or None), (group or None)
        out.append(_window(b.get("window") or group or _t("额度"), used,
                           b.get("reset") or b.get("resets_at"), fam, flab))
    return out


def _glm_windows(bal):
    if not isinstance(bal, dict) or not bal.get("available"):
        return []
    out = []
    for b in bal.get("buckets") or []:
        if not isinstance(b, dict):
            continue
        rem = _num(b.get("remaining"))
        used = None if rem is None else max(0.0, min(100.0, 100.0 - rem))
        out.append(_window(b.get("window") or _t("额度"), used, b.get("reset") or b.get("resets_at")))
    return out


def _provider_of(a):
    return (a.get("provider") or {"claude": "claude", "ollama": "ollama", "agy": "agy", "codex": "codex"}.get(a.get("kind"), "")
            or a.get("kind") or "")


def vendor_snapshot(state, now=None):
    """从 /api/state 形状的数据构造厂商额度快照；纯读，不调用网络/CLI。"""
    now = time.time() if now is None else now
    if isinstance(state, dict):
        rows = state.get("agents")
        if isinstance(rows, dict):
            rows = [dict(v, name=k) for k, v in rows.items()]
        rows = rows or []
    elif isinstance(state, list):
        rows = state
    else:
        rows = []
    grouped = {}
    for a in rows:
        if not isinstance(a, dict):
            continue
        key = _provider_of(a)
        if not key:
            continue
        grouped.setdefault(key, []).append(a)
    out = {}
    for vendor, agents in grouped.items():
        sessions = [str(a.get("name") or "") for a in agents if a.get("name")]
        windows = []
        bal_view = None
        as_of = None
        source = ""
        reason = ""
        quota_flag = any(a.get("st") == "quota" for a in agents)
        resets_at = None
        plan_type = ""
        for a in agents:
            if a.get("st") == "quota" and a.get("quota_reset_at"):
                r = a.get("quota_reset_at")
                if resets_at is None or _ts(r) > _ts(resets_at):
                    resets_at = r
        if vendor == "claude":
            avail = _latest(agents, lambda a: (a.get("usage") or {}).get("status"))
            if avail:
                a, st = avail
                windows = _claude_windows(st)
                as_of = st.get("updated_ts")
                source = _t("状态条")
            else:
                st = next(((a.get("usage") or {}).get("status") for a in agents
                           if isinstance((a.get("usage") or {}).get("status"), dict)), {}) or {}
                reason = st.get("reason") or _t("还没有 statusLine 数据（首次回复后才有）")
                source = _t("状态条")
        elif vendor == "agy":
            avail = _latest(agents, lambda a: (a.get("usage") or {}).get("subscription"))
            if avail:
                a, sub = avail
                windows = _agy_windows(sub)
                as_of = sub.get("updated_ts")
                source = _t("命令输出")
            else:
                sub = next(((a.get("usage") or {}).get("subscription") for a in agents
                            if isinstance((a.get("usage") or {}).get("subscription"), dict)), {}) or {}
                reason = sub.get("reason") or _t("还没查询（打开页面或点刷新）")
                source = _t("命令输出")
        elif vendor == "codex":
            source = _t("撞额度屏幕") if quota_flag else _t("无被动数据源")
            for a in agents:
                u = a.get("usage") or {}
                cand = u.get("codex") or u.get("codex_footer") or u.get("footer") or a.get("screen_tail")
                wins = []
                ts = None
                if isinstance(cand, dict):
                    if isinstance(cand.get("windows"), list):
                        wins = cand["windows"]
                        ts = cand.get("updated_ts")
                    elif cand.get("text"):
                        wins = parse_codex_footer(cand.get("text"))
                        ts = cand.get("updated_ts")
                elif isinstance(cand, list):
                    wins = cand
                elif isinstance(cand, str):
                    wins = parse_codex_footer(cand)
                if wins:
                    windows = wins
                    as_of = ts or a.get("updated_ts")
                    source = _t("底栏")
                    reason = ""
                    break
            if not windows:
                sess = read_codex_session_quota()
                if isinstance(sess, dict) and sess.get("windows"):
                    sess_ts = _ts(sess.get("as_of"))
                    # 显式传入更早的 now 时，不把“未来”的默认 HOME 会话数据算进来（单测防串真实数据）
                    if (now is not None and sess_ts and sess_ts > now + 60
                            and not _codex_sessions_overridden()):
                        sess = None
                if isinstance(sess, dict) and sess.get("windows"):
                    windows = sess["windows"]
                    as_of = sess.get("as_of")
                    plan_type = str(sess.get("plan_type") or "")
                    source = _t("会话日志")
                    reason = ""
            if not windows and not quota_flag:
                reason = _t("查不到（撞额度时才知道）")
        elif vendor == "glm":
            avail = _latest(agents, lambda a: (a.get("usage") or {}).get("balance"))
            if avail:
                a, bal = avail
                windows = _glm_windows(bal)
                bal_view = _balance_view(bal)
                as_of = bal.get("updated_ts")
                source = _t("余额接口")
                if not windows and not bal_view:
                    reason = bal.get("reason") or _t("没有可识别的额度数据")
            else:
                bal = next(((a.get("usage") or {}).get("balance") for a in agents
                            if isinstance((a.get("usage") or {}).get("balance"), dict)), {}) or {}
                reason = bal.get("reason") or _t("查不到余额")
                source = _t("余额接口")
        else:
            avail = _latest(agents, lambda a: (a.get("usage") or {}).get("balance"))
            if avail:
                a, bal = avail
                bal_view = _balance_view(bal)
                as_of = bal.get("updated_ts")
                source = _t("余额接口")
                if not bal_view:
                    reason = bal.get("reason") or _t("查不到余额")
            else:
                bal = next(((a.get("usage") or {}).get("balance") for a in agents
                            if isinstance((a.get("usage") or {}).get("balance"), dict)), {}) or {}
                reason = bal.get("reason") or _t("查不到余额")
                source = _t("余额接口")
        offline = bool(not quota_flag and reason and _offline_reason(reason) and not windows and not bal_view)
        st = vendor_state(windows=windows, balance=bal_view, quota=quota_flag, offline=offline)
        if st == "quota" and not resets_at:
            resets_at = next((w.get("resets_at") for w in windows if w.get("resets_at")), None)
        stale = False
        if agents and all(not _is_running(a) for a in agents):
            stale = True
        if as_of and now is not None and _ts(as_of) and now - _ts(as_of) > STALE_SEC:
            stale = True
        item = {"state": st, "tone": TONE.get(st, "unknown"), "state_text": STATE_TEXT.get(st, st),
                "windows": windows, "as_of": as_of, "source": source, "sessions": sessions,
                "name": VENDOR_NAMES.get(vendor, vendor), "stale": stale}
        if bal_view:
            item["balance"] = bal_view
        if plan_type:
            item["plan_type"] = plan_type
        if reason and st in ("unknown", "offline"):
            item["reason"] = reason
        if resets_at:
            item["resets_at"] = resets_at
        out[vendor] = item
    return out


# 兼容旧/外部叫法：快照构造入口也叫 build_vendor_snapshot
build_vendor_snapshot = vendor_snapshot
