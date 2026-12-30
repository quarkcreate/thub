#!/usr/bin/env python3
"""C5-step1 纯任务轮次/验收判定/旧结论冻结策略（仅标准库，无副作用）。

本模块不读写文件、不加锁、不启动子进程、不反向导入 hub/ui，也不在导入时绑定任何可变路径。
所有上下文（当前项目、总管名、用户/终端身份、时间戳解析、当前时间）均由调用方注入；
hub 中的私有函数保留原签名，仅作为薄封装把实时上下文传入这里，保证零行为变更。
"""
from __future__ import annotations

import re
import time

ACCEPT_FALLBACK_SEC = 3 * 86400  # 没有总管上任记录（老数据）时只看最近 3 天
USER = "我"
TERMINAL = "终端"

# 英文验收备注：“名字 ACCEPTED”。前面只许是写备注的人自己的名字，“not ACCEPTED”不算
_ACCEPTED_EN = re.compile(r"\S+ \S+ ([^\s:]+): (?:\1 )?ACCEPTED\b(?!\s*\?)")


def _ctx(value):
    """读取注入的上下文：可调用则实时调用，否则直接用值；None 视为空字符串。"""
    if value is None:
        return ""
    if callable(value):
        val = value()
        return "" if val is None else val
    return value


def parse_ts(s):
    """原 hub._parse_ts 的纯实现；保持完全一致的解析与异常回退行为。"""
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return 0.0


def project_key(project):
    return str(project or "")


def boss_name(data):
    return str(data.get("boss") or "")


def task_round(t):
    """当前交付轮次：优先结构化 delivery_round/snapshot_gen，旧任务回退到已有 review 轮次或 1。"""
    for key in ("delivery_round", "round", "snapshot_gen"):
        try:
            n = int(t.get(key))
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    vals = []
    for r in t.get("reviews") or []:
        if isinstance(r, dict):
            for key in ("round", "gen"):
                try:
                    n = int(r.get(key))
                    if n > 0:
                        vals.append(n)
                except (TypeError, ValueError):
                    pass
    return max(vals) if vals else 1


def delivered_round(t):
    """已实际交付的轮次上限；未交付返回 0，旧任务有 done_ts 视为第 1 轮。"""
    for key in ("delivery_round", "snapshot_gen"):
        try:
            n = int(t.get(key))
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    return 1 if t.get("done_ts") else 0


def reviewer_role_for(name, caller_project, task_project, project_boss=None, *,
                      current_boss_fn=None, chief_fn=None, user=USER, terminal=TERMINAL):
    """按 project + 身份判定验收角色：boss（本项目）/ chief（hq 大总管）/ user（人类）。"""
    name = str(name or "").strip()
    cp, tp = str(caller_project or ""), str(task_project or "")
    if not name:
        return ""
    if name in (user, terminal):
        return "user"
    if cp == "hq":
        chief = str(_ctx(chief_fn) or "")
        if chief and name == chief:
            return "chief"
    if cp == tp:
        boss_val = project_boss if project_boss is not None else _ctx(current_boss_fn)
        boss_name_val = str(boss_val)
        if boss_name_val and name == boss_name_val:
            return "boss"
    return ""


def reviewer_allowed(t, reviewer, boss=None, caller_project=None, task_project=None,
                      reviewer_project=None, *, project_key_fn=None, current_boss_fn=None,
                      chief_fn=None, user=USER, terminal=TERMINAL):
    """兼容旧 review（无固化角色）：按本项目 boss/用户/大总管，且自审按 (project,name) 判断。"""
    reviewer = str(reviewer or "").strip()
    owner = str(t.get("owner") or "").strip()
    if not reviewer:
        return False
    cp = str(caller_project if caller_project is not None else _ctx(project_key_fn))
    tp = str(task_project if task_project is not None else _ctx(project_key_fn))
    rp = str(reviewer_project if reviewer_project is not None else cp)
    if owner and (rp, reviewer) == (tp, owner):
        return False
    if reviewer in (user, terminal):
        return True
    if cp == tp:
        boss_val = boss if boss is not None else _ctx(current_boss_fn)
        boss_str = str(boss_val)
        if boss_str and reviewer == boss_str:
            return True
    chief = str(_ctx(chief_fn) or "")
    if chief and reviewer == chief and (caller_project is None or cp == "hq"):
        return True
    return False


def review_authorized_record(t, r, boss=None, project=None, *, project_key_fn=None,
                             current_boss_fn=None, chief_fn=None,
                             user=USER, terminal=TERMINAL):
    """校验一条结构化 review：优先认写入时固化的 reviewer_project/reviewer_role。"""
    if not isinstance(r, dict):
        return False
    reviewer = str(r.get("reviewer") or "").strip()
    owner = str(t.get("owner") or "").strip()
    tp = str(project if project is not None else _ctx(project_key_fn))
    reviewer_project = str(r.get("reviewer_project") or "")
    if not reviewer or (owner and (reviewer_project, reviewer) == (tp, owner)):
        return False
    role = str(r.get("reviewer_role") or "").strip().lower()
    if role:
        if role == "user":
            return True
        if role == "boss":
            return reviewer_project == tp
        if role == "chief":
            return reviewer_project == "hq"
        return False
    has_rp = "reviewer_project" in r
    cp = reviewer_project if has_rp else tp
    return reviewer_allowed(
        t, reviewer, boss, caller_project=cp, task_project=tp,
        reviewer_project=reviewer_project if has_rp else None,
        project_key_fn=project_key_fn, current_boss_fn=current_boss_fn,
        chief_fn=chief_fn, user=user, terminal=terminal)


def review_round(r):
    for key in ("round", "gen"):
        try:
            n = int(r.get(key))
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    return 1


def max_review_round(t):
    vals = []
    for r in t.get("reviews") or []:
        if isinstance(r, dict):
            vals.append(review_round(r))
    return max(vals) if vals else 0


def latest_review(t):
    """当前交付轮次的最新结构化验收记录；旧轮次结论不影响新一轮。"""
    rnd = task_round(t)
    cur = [r for r in (t.get("reviews") or [])
           if isinstance(r, dict) and review_round(r) == rnd]
    return cur[-1] if cur else None


def accepted(t, boss, project=None, *, project_key_fn=None, current_boss_fn=None,
             chief_fn=None, user=USER, terminal=TERMINAL):
    """结构化任务只看当前轮次 reviews 的最新结论；旧任务无 reviews 字段时保留历史备注兼容。"""
    if "reviews" in t:
        r = latest_review(t)
        if r:
            if str(r.get("verdict") or "").lower() != "accept":
                return False
            return review_authorized_record(
                t, r, boss, project, project_key_fn=project_key_fn,
                current_boss_fn=current_boss_fn, chief_fn=chief_fn,
                user=user, terminal=terminal)
        legacy = t.get("legacy")
        if isinstance(legacy, dict) and int(legacy.get("round") or 1) == task_round(t):
            return bool(legacy.get("accepted"))
        return False
    owner = t.get("owner")
    for n in t.get("notes") or []:
        if not ("验收通过" in n or _ACCEPTED_EN.match(n)):
            continue
        m = re.match(r"\S+ \S+ ([^\s:]+): ", n)
        if not (m and m.group(1) == owner and owner != boss):
            return True
    return False


def needs_accept(t, boss, since, project=None, *, parse_ts=parse_ts, project_key_fn=None,
                 current_boss_fn=None, chief_fn=None, user=USER, terminal=TERMINAL):
    """完成、没验收、且在现任总管上任后完成的才催；完成时间不明的照样催。
    结构化任务当前轮次已退回（rework）不催，新一轮 done 后重新需要验收。"""
    if t.get("status") != "完成" or accepted(
            t, boss, project, project_key_fn=project_key_fn,
            current_boss_fn=current_boss_fn, chief_fn=chief_fn,
            user=user, terminal=terminal):
        return False
    tp = str(project if project is not None else _ctx(project_key_fn))
    if "reviews" in t:
        r = latest_review(t)
        if r:
            if (str(r.get("verdict") or "").lower() == "rework"
                    and review_authorized_record(
                        t, r, boss, project, project_key_fn=project_key_fn,
                        current_boss_fn=current_boss_fn, chief_fn=chief_fn,
                        user=user, terminal=terminal)):
                return False
            done = parse_ts(t.get("done_ts")) or max(
                (parse_ts(n) for n in t.get("notes") or []), default=0)
            return not done or done >= since
        legacy = t.get("legacy")
        if isinstance(legacy, dict) and int(legacy.get("round") or 1) == task_round(t):
            return bool(legacy.get("needs_accept"))
        done = parse_ts(t.get("done_ts")) or max(
            (parse_ts(n) for n in t.get("notes") or []), default=0)
        return not done or done >= since
    done = parse_ts(t.get("done_ts")) or max(
        (parse_ts(n) for n in t.get("notes") or []), default=0)
    owner = t.get("owner")
    for n in t.get("notes") or []:
        m = re.match(r"\S+ \S+ ([^\s:]+): (?:(?:\S+ )?返工|(?:\1 )?REWORK)[：:]", n)
        if m and (m.group(1) != owner or owner == boss) \
                and parse_ts(n) >= parse_ts(t.get("done_ts")):
            return False
    return not done or done >= since


def freeze_legacy_acceptance(t, *, current_boss_fn=None, boss_since_fn=None, now_fn=None,
                             stamp_fn=None, parse_ts=parse_ts, project_key_fn=None,
                             chief_fn=None, user=USER, terminal=TERMINAL):
    """旧任务（无 reviews）新增备注前，把旧验收结论冻结到 legacy 并切换为结构化空列表。"""
    if "reviews" in t:
        return
    boss = str(_ctx(current_boss_fn) or "")

    def _now():
        return now_fn() if callable(now_fn) else time.time()

    try:
        since_val = boss_since_fn() if callable(boss_since_fn) else boss_since_fn
        since = float(since_val or (_now() - ACCEPT_FALLBACK_SEC))
    except Exception:
        since = _now() - ACCEPT_FALLBACK_SEC
    accepted_val = bool(accepted(
        t, boss, None, project_key_fn=project_key_fn,
        current_boss_fn=current_boss_fn, chief_fn=chief_fn,
        user=user, terminal=terminal))
    needs = bool(needs_accept(
        t, boss, since, None, parse_ts=parse_ts, project_key_fn=project_key_fn,
        current_boss_fn=current_boss_fn, chief_fn=chief_fn,
        user=user, terminal=terminal))
    frozen = stamp_fn() if callable(stamp_fn) else (stamp_fn if stamp_fn is not None else "")
    t["legacy"] = {"round": task_round(t), "accepted": accepted_val,
                   "needs_accept": needs, "frozen_ts": frozen}
    t["reviews"] = []


def stale(t, stale_min, now, *, parse_ts=parse_ts):
    if t.get("status") != "进行中":
        return False
    stamps = [parse_ts(n) for n in (t.get("notes") or [])]
    stamps = [s for s in stamps if s]
    last = max(stamps) if stamps else parse_ts(t.get("created"))
    return bool(last) and now - last > stale_min * 60
