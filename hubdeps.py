#!/usr/bin/env python3
"""B6 v2.1 任务依赖与自动编排核心模块（独立、仅标准库）。

职责：
- DAG 依赖解析与环检测：拒绝自依赖与任意长度环，并给出完整环路径；
- ready_tasks()：只有所有前置任务结构化验收通过（accepted）才可派发；
- 失败重试上限 max_retries 与人工退出状态 needs_human；
- 幂等派单：dispatch_key / generation 持久化在任务记录中，重启不重复派单；
- 严格分离执行者与验收者：assignee（兼容 owner）不得等于 reviewer。

任务记录直接随 tasks.json 保存，本模块不另建登记表。调用方负责把 tasks 原子写回，
可提供 load_tasks / save_tasks_atomic 辅助函数。所有状态变更函数直接更新任务 dict 并
返回结果；遇到非法配置、环、过期回调或损坏的持久化派单信息一律 fail-closed 抛
DepsError（或子类），不静默重派、不把失败/自审包装成验收通过。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

DEFAULT_MAX_RETRIES = 0
DISPATCH_STATES = ("pending", "dispatched", "running", "review", "rework",
                    "accepted", "needs_human", "cancelled")
ACTIVE_STATES = ("dispatched", "running")
READY_STATES = ("pending", "rework")
VERDICTS = ("accept", "rework")


class DepsError(RuntimeError):
    """依赖/编排配置或状态错误；调用方必须停下转人工，不可忽略。"""


class DependencyCycleError(DepsError):
    """检测到依赖环；path/cycle 为 ['A', ..., 'A'] 形式的完整环路径。"""

    def __init__(self, path, self_dependency=False):
        self.path = [str(x) for x in path]
        self.cycle = list(self.path)
        self.self_dependency = bool(self_dependency)
        if self_dependency:
            msg = "self dependency: " + " -> ".join(self.path)
        else:
            msg = "dependency cycle: " + " -> ".join(self.path)
        super().__init__(msg)


def _err(msg):
    return DepsError(str(msg))


def _now_ts(ts=None):
    if ts is not None:
        return str(ts)
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


def _id_key(value, label="task id"):
    if isinstance(value, bool) or value is None:
        raise _err(f"invalid {label}: {value!r}")
    s = str(value).strip()
    if not s:
        raise _err(f"invalid {label}: empty")
    return s


def _task_key(task):
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    return _id_key(task.get("id"), "task id")


def _task_deps(task):
    raw = task.get("depends_on")
    if raw is None:
        raw = task.get("deps")
    if raw is None:
        raw = task.get("dependencies")
    if raw is None:
        return []
    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        raise _err(f"invalid depends_on for task {task.get('id')!r}: must be a list")
    out = []
    for dep in raw:
        key = _id_key(dep, "dependency id")
        if key not in out:
            out.append(key)
    return out


def _nonneg_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise _err(f"invalid {label}: {value!r}")
    if value < 0:
        raise _err(f"invalid {label}: must be >= 0")
    return value


def _positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise _err(f"invalid {label}: {value!r}")
    if value < 1:
        raise _err(f"invalid {label}: must be >= 1")
    return value


def _index_tasks(tasks):
    if not isinstance(tasks, (list, tuple)):
        raise _err("tasks must be a list")
    index = {}
    for task in tasks:
        key = _task_key(task)
        if key in index:
            raise _err(f"duplicate task id: {key}")
        index[key] = task
    return index


def _resolve_deps(tasks):
    """校验任务 ID、依赖存在性并返回规范化依赖表；环检测在这里完成。"""
    index = _index_tasks(tasks)
    deps = {}
    for key, task in index.items():
        ds = _task_deps(task)
        for dep in ds:
            if dep == key:
                raise DependencyCycleError([key, key], self_dependency=True)
            if dep not in index:
                raise _err(f"task {key} depends on unknown task {dep}")
        deps[key] = ds
    # 三色迭代 DFS：发现回边即提取栈中的完整环路径；不依赖递归深度，任意长度环都能检出
    color = {k: 0 for k in index}
    for start in index:
        if color[start] != 0:
            continue
        color[start] = 1
        stack = [start]
        iters = [0]
        while stack:
            node = stack[-1]
            ds = deps[node]
            if iters[-1] < len(ds):
                nxt = ds[iters[-1]]
                iters[-1] += 1
                if color[nxt] == 1:
                    pos = stack.index(nxt)
                    raise DependencyCycleError(stack[pos:] + [nxt])
                if color[nxt] == 0:
                    color[nxt] = 1
                    stack.append(nxt)
                    iters.append(0)
            else:
                color[node] = 2
                stack.pop()
                iters.pop()
    return index, deps


def validate_dependencies(tasks):
    """校验整个任务依赖图并返回 {task_id: [dependency_id, ...]}；有错抛 DepsError。"""
    _, deps = _resolve_deps(tasks)
    return deps


def topological_order(tasks):
    """返回依赖优先的拓扑序（任务 ID 字符串列表）；有环/错误抛 DepsError。"""
    index, deps = _resolve_deps(tasks)
    indeg = {key: len(ds) for key, ds in deps.items()}
    dependents = {key: [] for key in index}
    for key, ds in deps.items():
        for dep in ds:
            dependents[dep].append(key)
    queue = [key for key in index if indeg[key] == 0]
    order = []
    while queue:
        node = queue.pop(0)
        order.append(node)
        for nxt in dependents[node]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if len(order) != len(index):
        raise _err("dependency graph changed during topological sort")
    return order


# ---------- 执行者 / 验收者分离与结构化验收 ----------

def executor_of(task):
    """任务的执行者标识：优先 assignee，兼容历史 owner 字段。"""
    if not isinstance(task, dict):
        return ""
    for key in ("assignee", "owner"):
        val = str(task.get(key) or "").strip()
        if val:
            return val
    return ""


def set_roles(task, assignee, reviewer):
    """设置执行者与验收者；两者必须非空且不能相同（严格分离）。"""
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    a = str(assignee or "").strip()
    r = str(reviewer or "").strip()
    if not a or not r:
        raise _err("assignee and reviewer are required")
    if a == r:
        raise _err("assignee and reviewer must be different")
    if task.get("dispatch_state") in ACTIVE_STATES:
        raise _err("cannot change roles while a dispatch is active")
    task["assignee"] = a
    task["reviewer"] = r
    return task


def validate_roles(task):
    """校验执行者/验收者配置；返回 (executor, reviewer)。违反分离则抛 DepsError。"""
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    executor = executor_of(task)
    reviewer = str(task.get("reviewer") or "").strip()
    assignee = str(task.get("assignee") or "").strip()
    owner = str(task.get("owner") or "").strip()
    if not executor:
        raise _err(f"task {task.get('id')!r} has no assignee/executor")
    if not reviewer:
        raise _err(f"task {task.get('id')!r} has no reviewer")
    if reviewer == executor or (assignee and reviewer == assignee) or (owner and reviewer == owner):
        raise _err(f"task {task.get('id')!r}: assignee and reviewer must be different")
    return executor, reviewer


def _review_round(r):
    """解析单条 review 的轮次；显式给出的 round/gen 非法（0、负数、bool、小数等）直接拒绝，绝不回退到 1。"""
    if not isinstance(r, dict):
        raise _err("invalid review record: must be a dict")
    chosen = None
    for key in ("round", "gen"):
        if key in r:
            n = _positive_int(r.get(key), f"review {key}")
            if chosen is None:
                chosen = n
    if chosen is not None:
        return chosen
    return 1 if r else 0


def current_round(task):
    """当前交付轮次：显式 delivery_round 等必须严格正整数（拒 0/1.5/bool/字符串），绝不回退或截断。"""
    if not isinstance(task, dict):
        return 1
    for key in ("delivery_round", "round", "snapshot_gen"):
        if key in task:
            return _positive_int(task.get(key), key)
    vals = [_review_round(r) for r in (task.get("reviews") or []) if isinstance(r, dict)]
    vals = [v for v in vals if v > 0]
    return max(vals) if vals else 1


def latest_review(task):
    """当前交付轮次的最新一条结构化验收记录；旧轮次结论不影响新一轮。"""
    if not isinstance(task, dict):
        return None
    rnd = current_round(task)
    reviews = task.get("reviews")
    if not isinstance(reviews, list):
        return None
    cur = [r for r in reviews if isinstance(r, dict) and _review_round(r) == rnd]
    return cur[-1] if cur else None


def _reviewer_separated(task, reviewer):
    r = str(reviewer or "").strip()
    if not r:
        return False
    executor = executor_of(task)
    if not executor:
        return False  # 执行者为空无法确认分离，拒绝通过
    assignee = str(task.get("assignee") or "").strip()
    owner = str(task.get("owner") or "").strip()
    if r == assignee or r == owner or r == executor:
        return False
    configured = str(task.get("reviewer") or "").strip()
    if configured and r != configured:
        return False
    return True


def task_accepted(task):
    """仅当前轮次最新结构化 review 为 accept 且验收者与执行者分离才算通过。

    不认 notes 里的“验收通过”/ACCEPTED 文字，也不认执行者自审记录。
    """
    if not isinstance(task, dict):
        return False
    r = latest_review(task)
    if not r:
        return False
    if str(r.get("verdict") or "").strip().lower() != "accept":
        return False
    return _reviewer_separated(task, r.get("reviewer"))


def _state_of(task):
    state = task.get("dispatch_state")
    if state is None or state == "":
        return "pending"
    state = str(state)
    if state not in DISPATCH_STATES:
        raise _err(f"task {task.get('id')!r} has invalid dispatch_state: {state!r}")
    return state


def ready_tasks(tasks):
    """返回当前可派发的任务 dict 列表（保持输入顺序）。

    条件：依赖图合法；自身状态为 pending/rework 且未通过验收/未退出人工；
    所有前置任务都通过当前轮次的结构化验收。仅查依赖，不修改任务。
    """
    deps = validate_dispatch_state(tasks)
    index = {_task_key(t): t for t in tasks}
    out = []
    for task in tasks:
        key = _task_key(task)
        state = _state_of(task)
        if state not in READY_STATES:
            continue
        if task.get("needs_human") is True:
            continue
        if task_accepted(task):
            continue
        if all(task_accepted(index[dep]) for dep in deps[key]):
            out.append(task)
    return out


def ready_task_ids(tasks):
    return [_task_key(t) for t in ready_tasks(tasks)]


# ---------- 幂等派单与持久化 ----------

def _dispatch_key_for(task_id, generation):
    raw = f"{task_id}\0{generation}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:12]
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(task_id))[:40]
    return f"dsp-{safe}-g{int(generation)}-{digest}"


HISTORY_STATUSES = ("dispatched", "running", "review", "accepted", "rework",
                    "failed_retry", "needs_human", "cancelled")
_STATE_TO_HISTORY = {
    "pending": "failed_retry",
    "dispatched": "dispatched",
    "running": "running",
    "review": "review",
    "rework": "rework",
    "accepted": "accepted",
    "needs_human": "needs_human",
    "cancelled": "cancelled",
}


def _validate_dispatch_fields(task):
    """校验任务上持久化的派单字段，损坏/被篡改/状态与历史不一致时 fail-closed。"""
    task_id = _task_key(task)
    raw_state = task.get("dispatch_state")
    state = _state_of(task)
    gen_raw = task.get("generation", 0)
    gen = _nonneg_int(gen_raw, f"generation of task {task_id!r}")
    key = task.get("dispatch_key", "")
    if key is None:
        key = ""
    if not isinstance(key, str):
        raise _err(f"invalid dispatch_key on task {task_id!r}")
    if key:
        expected = _dispatch_key_for(task_id, gen)
        if gen < 1 or key != expected:
            raise _err(f"corrupt dispatch_key/generation on task {task_id!r}")
    history = task.get("dispatch_history")
    if history is not None and not isinstance(history, list):
        raise _err(f"invalid dispatch_history on task {task_id!r}")
    hist = history or []
    seen = set()
    prev_g = None
    failed_retries = 0
    for rec in hist:
        if not isinstance(rec, dict):
            raise _err(f"invalid dispatch_history record on task {task_id!r}")
        k = rec.get("dispatch_key")
        if not isinstance(k, str) or not k:
            raise _err(f"invalid dispatch_history key on task {task_id!r}")
        if k in seen:
            raise _err(f"duplicate dispatch_key in history on task {task_id!r}")
        seen.add(k)
        try:
            g = _positive_int(rec.get("generation"), "history generation")
        except DepsError:
            raise _err(f"invalid dispatch_history generation on task {task_id!r}")
        if k != _dispatch_key_for(task_id, g):
            raise _err(f"corrupt dispatch_history key on task {task_id!r}")
        if prev_g is not None and g != prev_g + 1:
            raise _err(f"non-contiguous dispatch_history generation on task {task_id!r}")
        prev_g = g
        status = rec.get("status")
        if not isinstance(status, str) or status not in HISTORY_STATUSES:
            raise _err(f"invalid dispatch_history status on task {task_id!r}")
        if status == "failed_retry":
            failed_retries += 1
    # 重试配置与已用计数前置校验（>=0 整数，拒绝负数/bool/float/字符串）
    max_retries = _max_retries(task)
    if failed_retries > 0 and "retry_count" not in task:
        raise _err(f"missing retry_count with failed_retry history on task {task_id!r}")
    used = _retry_count(task)
    failures = _nonneg_int(task.get("failure_count", 0), f"failure_count of task {task_id!r}")
    if used != failed_retries:
        raise _err(f"retry_count does not match failed_retry history on task {task_id!r}")
    if used > max_retries:
        raise _err(f"retry_count exceeds max_retries on task {task_id!r}")
    if failures < used:
        raise _err(f"failure_count is less than retry_count on task {task_id!r}")
    if hist:
        if not isinstance(raw_state, str) or raw_state not in DISPATCH_STATES:
            raise _err(f"missing dispatch_state with existing dispatch_history on task {task_id!r}")
        latest = hist[-1]
        if latest.get("generation") != gen or latest.get("dispatch_key") != key:
            raise _err(f"dispatch_state/history/generation mismatch on task {task_id!r}")
        expected_status = _STATE_TO_HISTORY.get(state)
        if expected_status != latest.get("status"):
            raise _err(f"dispatch_state {state!r} inconsistent with latest dispatch_history on task {task_id!r}")
    else:
        if key and key not in seen:
            raise _err(f"current dispatch_key missing from history on task {task_id!r}")
        if raw_state in ACTIVE_STATES or raw_state in ("review", "rework"):
            raise _err(f"dispatch metadata missing history on task {task_id!r}")
        if key or gen > 0:
            raise _err(f"dispatch metadata has key/generation without history on task {task_id!r}")
    if state in ACTIVE_STATES and (gen < 1 or not key):
        raise _err(f"active dispatch on task {task_id!r} missing dispatch_key/generation")
    return state, gen, key

def validate_dispatch_state(tasks):
    """校验所有任务的派单持久化状态；重复/损坏的 key 或 generation 一律报错。"""
    _index, deps = _resolve_deps(tasks)
    seen_keys = set()
    for task in tasks:
        state, gen, key = _validate_dispatch_fields(task)
        if key:
            if key in seen_keys:
                raise _err(f"duplicate dispatch_key across tasks: {key}")
            seen_keys.add(key)
        if task.get("needs_human") is True and state != "needs_human":
            raise _err(f"task {task.get('id')!r} has needs_human flag but state {state!r}")
    return deps


def _require_ready_roles(task):
    return validate_roles(task)


def dispatch_ready(tasks, now=None):
    """为所有满足依赖的 ready 任务生成并持久化唯一派单，返回新派单记录列表。

    幂等：任务一旦进入 dispatched/running/review 等状态不再是 ready，重复调用（包括
    重启后从 JSON 恢复）不会重复派单；generation 只在新派单时递增，dispatch_key 由
    (task_id, generation) 确定性生成并与历史一起持久化。
    """
    deps_map = validate_dispatch_state(tasks)
    ready = ready_tasks(tasks)
    ts = _now_ts(now)
    planned = []
    # 先全部校验并生成计划，任何一个任务角色非法都不留下半派发状态
    for task in ready:
        key = _task_key(task)
        executor, reviewer = _require_ready_roles(task)
        prev_gen = _nonneg_int(task.get("generation", 0), f"generation of task {key}")
        gen = prev_gen + 1
        dkey = _dispatch_key_for(key, gen)
        record = {
            "task_id": key,
            "dispatch_key": dkey,
            "generation": gen,
            "assignee": executor,
            "reviewer": reviewer,
            "dependencies": list(deps_map[key]),
            "ts": ts,
        }
        planned.append((task, record))
    out = []
    for task, record in planned:
        task["generation"] = record["generation"]
        task["dispatch_key"] = record["dispatch_key"]
        task["dispatch_state"] = "dispatched"
        task["dispatched_ts"] = record["ts"]
        task["needs_human"] = False
        hist = task.setdefault("dispatch_history", [])
        hist.append(dict(record, status="dispatched"))
        out.append(record)
    return out


def recover_dispatches(tasks):
    """重启恢复：校验持久化派单状态并返回仍处于 dispatched/running 的派单记录。

    不创建新派单、不递增 generation；已持久化的活跃派单原样返回供调用方核对/接管。
    """
    validate_dispatch_state(tasks)
    out = []
    for task in tasks:
        state = _state_of(task)
        if state not in ACTIVE_STATES:
            continue
        key = _task_key(task)
        out.append({
            "task_id": key,
            "dispatch_key": task.get("dispatch_key"),
            "generation": int(task.get("generation") or 0),
            "assignee": executor_of(task),
            "reviewer": str(task.get("reviewer") or ""),
            "state": state,
            "ts": task.get("dispatched_ts") or "",
        })
    return out


def _active_matches(task, dispatch_key=None, generation=None):
    """校验回调携带的 dispatch_key/generation 是否匹配当前活跃派单。"""
    state = _state_of(task)
    if state not in ACTIVE_STATES:
        raise _err(f"task {task.get('id')!r} has no active dispatch (state={state!r})")
    if dispatch_key is not None and str(dispatch_key) != str(task.get("dispatch_key") or ""):
        raise _err(f"stale dispatch_key for task {task.get('id')!r}")
    if generation is not None:
        gen = _positive_int(generation, "generation")
        if gen != int(task.get("generation") or 0):
            raise _err(f"stale generation for task {task.get('id')!r}")
    return state


def _require_dispatch_callback(dispatch_key, generation, name):
    """自动回调必须携带当前活跃派单的 dispatch_key + generation（严格校验类型）。"""
    if dispatch_key is None or generation is None:
        raise _err(f"{name} requires current dispatch_key and generation")
    if not isinstance(dispatch_key, str) or not dispatch_key.strip():
        raise _err(f"invalid dispatch_key for {name}")
    return dispatch_key, _positive_int(generation, "generation")


def ack_dispatch(task, dispatch_key=None, generation=None):
    """确认派单已送达执行者：dispatched -> running；必须带当前 dispatch_key/generation。"""
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    _validate_dispatch_fields(task)
    key, gen = _require_dispatch_callback(dispatch_key, generation, "ack_dispatch")
    state = _active_matches(task, key, gen)
    if state != "dispatched":
        raise _err(f"task {task.get('id')!r} dispatch is not awaiting ack")
    task["dispatch_state"] = "running"
    task["running_ts"] = _now_ts()
    _mark_history_status(task, "running")
    return task


def _mark_history_status(task, status):
    key = task.get("dispatch_key")
    hist = task.get("dispatch_history")
    if not isinstance(hist, list):
        return
    for rec in reversed(hist):
        if isinstance(rec, dict) and rec.get("dispatch_key") == key:
            rec["status"] = status
            break


def submit_delivery(task, dispatch_key=None, generation=None, now=None):
    """执行者交付：必须带当前活跃派单的 dispatch_key/generation；返工后先重新派单。

    dispatched/running -> review；返工后的新交付（上一轮 review 为 rework）递增 delivery_round。
    """
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    _validate_dispatch_fields(task)
    key, gen = _require_dispatch_callback(dispatch_key, generation, "submit_delivery")
    state = _state_of(task)
    if state not in ACTIVE_STATES:
        raise _err(f"task {task.get('id')!r} has no active dispatch (state={state!r})")
    _active_matches(task, key, gen)
    last = latest_review(task)
    if last and str(last.get("verdict") or "").strip().lower() == "rework":
        rnd = current_round(task) + 1  # 返工后的新交付进入下一轮
    else:
        rnd = current_round(task)
    task["delivery_round"] = rnd
    task["dispatch_state"] = "review"
    task["submitted_ts"] = _now_ts(now)
    task.pop("rework_reason", None)
    _mark_history_status(task, "review")
    return task


def record_review(task, reviewer, verdict, reason="", ts=None, round=None, expected_round=None):
    """记录结构化验收（accept/rework）；必须绑定预期 round，拒绝迟到/错轮与自审。"""
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    _validate_dispatch_fields(task)
    if round is None and expected_round is None:
        raise _err("record_review requires expected round")
    if round is not None and expected_round is not None:
        if _positive_int(round, "review round") != _positive_int(expected_round, "review round"):
            raise _err("conflicting review round arguments")
    expected = _positive_int(round if round is not None else expected_round, "review round")
    state = _state_of(task)
    if state != "review":
        raise _err(f"task {task.get('id')!r} is not awaiting review (state={state!r})")
    rv = str(verdict or "").strip().lower()
    if rv not in VERDICTS:
        raise _err(f"invalid verdict: {verdict!r}")
    reviewer = str(reviewer or "").strip()
    if not reviewer:
        raise _err("reviewer is required")
    executor = executor_of(task)
    if not executor:
        raise _err(f"task {task.get('id')!r} has no assignee/executor")
    if not _reviewer_separated(task, reviewer):
        # 区分配置不匹配与执行者自审，都拒绝
        if reviewer == executor or reviewer == str(task.get("assignee") or "").strip() \
                or reviewer == str(task.get("owner") or "").strip():
            raise _err("reviewer must differ from assignee/executor")
        raise _err(f"reviewer {reviewer!r} does not match configured reviewer")
    rnd = current_round(task)
    if expected != rnd:
        raise _err(f"stale review round: current round is {rnd}, got {expected}")
    rec = {
        "round": rnd,
        "gen": rnd,
        "reviewer": reviewer,
        "verdict": rv,
        "reason": str(reason or ""),
        "ts": _now_ts(ts),
    }
    for key in ("reviewer_project", "reviewer_role"):
        if task.get(key):
            rec[key] = task.get(key)
    reviews = task.get("reviews")
    if reviews is None:
        reviews = []
        task["reviews"] = reviews
    if not isinstance(reviews, list):
        raise _err(f"invalid reviews on task {task.get('id')!r}")
    reviews.append(rec)
    if rv == "accept":
        task["dispatch_state"] = "accepted"
        task["accepted_ts"] = rec["ts"]
        _mark_history_status(task, "accepted")
    else:
        task["dispatch_state"] = "rework"
        task["rework_reason"] = rec["reason"]
        task["rework_ts"] = rec["ts"]
        _mark_history_status(task, "rework")
    return rec


# ---------- 失败重试与人工退出 ----------

def _max_retries(task):
    raw = task.get("max_retries", DEFAULT_MAX_RETRIES)
    return _nonneg_int(raw, f"max_retries of task {task.get('id')!r}")


def _retry_count(task):
    raw = task.get("retry_count", 0)
    return _nonneg_int(raw, f"retry_count of task {task.get('id')!r}")


def record_failure(task, error="", dispatch_key=None, generation=None, now=None):
    """记录一次执行失败：未超 max_retries 则调度重试，否则进入人工退出 needs_human。

    自动回调必须携带当前活跃派单的 dispatch_key 和 generation，缺失/错误/过期一律拒绝。
    重试不会在这里直接派单：任务回到 pending，下一次 dispatch_ready 会递增 generation
    并生成新的 dispatch_key。
    """
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    _validate_dispatch_fields(task)
    key, gen = _require_dispatch_callback(dispatch_key, generation, "record_failure")
    _active_matches(task, key, gen)
    max_retries = _max_retries(task)
    used = _retry_count(task)
    failures = _nonneg_int(task.get("failure_count", 0), f"failure_count of task {task.get('id')!r}")
    task["failure_count"] = failures + 1
    task["last_error"] = str(error or "")
    ts = _now_ts(now)
    result = {
        "task_id": _task_key(task),
        "dispatch_key": task.get("dispatch_key") or "",
        "generation": int(task.get("generation") or 0),
        "max_retries": max_retries,
        "failure_count": failures + 1,
        "ts": ts,
    }
    if used < max_retries:
        task["retry_count"] = used + 1
        task["dispatch_state"] = "pending"
        task["retry_scheduled_ts"] = ts
        task["needs_human"] = False
        task.pop("human_exit_reason", None)
        _mark_history_status(task, "failed_retry")
        result.update({"action": "retry", "retry_count": used + 1,
                       "next_generation": int(task.get("generation") or 0) + 1})
        return result
    task["dispatch_state"] = "needs_human"
    task["needs_human"] = True
    task["human_exit_reason"] = "retries_exhausted"
    task["needs_human_ts"] = ts
    _mark_history_status(task, "needs_human")
    result.update({"action": "needs_human", "retry_count": used,
                   "reason": "retries_exhausted"})
    return result


def mark_needs_human(task, reason="", dispatch_key=None, generation=None, now=None):
    """人工退出：把任务挂起为 needs_human，禁止继续自动派发/重试。"""
    if not isinstance(task, dict):
        raise _err("task must be a dict")
    _validate_dispatch_fields(task)
    state = _state_of(task)
    if state in ACTIVE_STATES and (dispatch_key is not None or generation is not None):
        _active_matches(task, dispatch_key, generation)
    if state not in ACTIVE_STATES:
        # 非活跃状态仍拒绝过期回调误改
        if dispatch_key is not None and str(dispatch_key) != str(task.get("dispatch_key") or ""):
            raise _err(f"stale dispatch_key for task {task.get('id')!r}")
        if generation is not None:
            gen = _positive_int(generation, "generation")
            if gen != int(task.get("generation") or 0):
                raise _err(f"stale generation for task {task.get('id')!r}")
    if state in ("accepted", "cancelled"):
        raise _err(f"task {task.get('id')!r} is terminal ({state})")
    ts = _now_ts(now)
    task["dispatch_state"] = "needs_human"
    task["needs_human"] = True
    task["human_exit_reason"] = str(reason or "manual")
    if state in ACTIVE_STATES or state == "pending":
        task["last_error"] = str(reason or task.get("last_error") or "")
    task["needs_human_ts"] = ts
    _mark_history_status(task, "needs_human")
    return task


# ---------- 任务文件读写（可选辅助） ----------

def load_tasks(path):
    """读取 tasks 文件（支持 {"items": [...]} 或直接列表）；格式错误抛 DepsError。"""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise _err(f"cannot load tasks: {e}")
    if isinstance(data, dict):
        items = data.get("items")
        if not isinstance(items, list):
            raise _err("tasks file must contain an items list")
        return items
    if isinstance(data, list):
        return data
    raise _err("tasks file must be a list or an object with items")


def save_tasks_atomic(path, tasks, wrapper=None):
    """原子写回任务列表（默认保留调用方传入的包装结构：dict 原样写，list 写为 {"items": [...]}）。"""
    if not isinstance(tasks, (list, dict)):
        raise _err("tasks must be a list or dict")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = wrapper if wrapper is not None else (tasks if isinstance(tasks, dict) else {"items": tasks})
    fd, tmp = tempfile.mkstemp(prefix="." + p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(p))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p
