#!/usr/bin/env python3
"""C1 v2.2 GitHub PR/CI 只读关联模块（独立、仅标准库）。

严格只读：
- 只允许 `gh pr view`、`gh pr list`、`gh pr checks` 三类只读命令；
- 参数始终以列表传给 subprocess，明确 shell=False，绝不经过 shell 拼接；
- 硬编码拒绝 push / merge / close / comment / release 等写操作及危险参数；
- 推送、合并、发布永远保留人工批准，本模块不提供任何写接口。

失败一律 fail-closed：gh 缺失、未登录、超时、非零错误、损坏/类型不符的 JSON、
非法 repo 或 PR 号都会抛出 CiError（或子类），不会返回猜测的成功结果。
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess

DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 300.0

ALLOWED_GH_COMMANDS = (("pr", "view"), ("pr", "list"), ("pr", "checks"))
# 硬编码写操作/非只读子命令词表：即使调用方尝试拼接也直接拒绝
FORBIDDEN_OPERATIONS = frozenset({
    "push", "merge", "close", "comment", "release", "edit", "create", "delete",
    "reopen", "review", "ready", "lock", "unlock", "checkout", "sync", "update",
    "transfer", "rename", "archive", "restore", "fork", "clone", "auth", "api",
    "config", "secret", "ssh-key", "gpg-key", "run", "workflow", "issue", "label",
    "milestone", "project", "repo", "gist", "extension", "alias", "import", "watch",
    "unwatch", "status", "set", "add", "remove", "clear", "disable", "enable",
})
FORBIDDEN_FLAGS = frozenset({"--web", "-w", "--watch", "--fill", "--auto", "--editor", "-e",
                             "--raw-field", "-f"})

MAX_TITLE_CHARS = 160
MAX_CHECK_NAME_CHARS = 120
MAX_DESCRIPTION_CHARS = 240
MAX_SUMMARY_CHARS = 600
MAX_FEEDBACK_CHARS = 800

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_SECRET_TOKEN_RE = re.compile(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9]{6,}|github_pat_[A-Za-z0-9_]{8,})\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_ASSIGN_RE = re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key|authorization|access_token)"
                        r"\s*([:=])\s*[^\s,;\"']+")
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")


class CiError(RuntimeError):
    """只读 CI 关联模块的统一错误基类；调用方必须转人工，不可当作 CI 通过。"""


class GhMissingError(CiError):
    """找不到 gh CLI。"""


class GhAuthError(CiError):
    """gh 未登录或认证失败。"""


class GhTimeoutError(CiError):
    """gh 命令超时。"""


class GhCommandError(CiError):
    """gh 返回非零且不是可解析的 checks 结果。"""


class CiParseError(CiError):
    """gh 输出不是合法/完整的 JSON。"""


def _err(msg):
    return CiError(str(msg))


def redact_text(text, max_len=MAX_DESCRIPTION_CHARS, multiline=False):
    """脱敏并限长：去掉常见 token/口令/Authorization，再按 max_len 截断加省略号。"""
    if max_len is None:
        max_len = MAX_DESCRIPTION_CHARS
    if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < 1:
        raise _err("invalid max_len")
    s = str(text if text is not None else "")
    s = s.replace("\x00", "")
    if not multiline:
        s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
    else:
        s = re.sub(r"\r\n?", "\n", s)
        s = "".join(ch for ch in s if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127))
        s = "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in s.split("\n"))
    s = _SECRET_TOKEN_RE.sub("[REDACTED]", s)
    s = _BEARER_RE.sub("Bearer [REDACTED]", s)
    s = _ASSIGN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", s)
    s = _AWS_KEY_RE.sub("[REDACTED]", s)
    if len(s) > max_len:
        s = s[:max_len - 1].rstrip() + "…"
    return s


def _validate_timeout(timeout):
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise _err("invalid timeout")
    t = float(timeout)
    if not math.isfinite(t) or t <= 0 or t > MAX_TIMEOUT:
        raise _err("invalid timeout")
    return t


def validate_repo(repo):
    """校验 GitHub 仓库为严格的 owner/name；拒绝 URL、路径穿越、空白和选项注入。"""
    if not isinstance(repo, str):
        raise _err("invalid repo: must be owner/name")
    s = repo.strip()
    if not s or s != repo or not _REPO_RE.fullmatch(s):
        raise _err("invalid repo: must be owner/name")
    owner, name = s.split("/", 1)
    if owner in (".", "..") or name in (".", "..") or ".." in owner or ".." in name:
        raise _err("invalid repo: path traversal rejected")
    if owner.startswith("-") or name.startswith("-"):
        raise _err("invalid repo: option injection rejected")
    return s


def validate_pr_number(number):
    """校验 PR 号为正整数（接受 int 或纯数字字符串），拒绝 0/负数/bool/小数/注入字符。"""
    if isinstance(number, bool) or number is None:
        raise _err("invalid PR number")
    if isinstance(number, int):
        n = number
    elif isinstance(number, str) and re.fullmatch(r"[0-9]+", number):
        n = int(number)
    else:
        raise _err("invalid PR number")
    if n < 1:
        raise _err("invalid PR number")
    return n


def validate_gh_args(args):
    """严格校验 gh 只读 argv：只允许 gh pr view/list/checks，拒绝写操作和危险参数。"""
    if isinstance(args, (str, bytes)) or not isinstance(args, (list, tuple)):
        raise _err("gh arguments must be a list, never a shell string")
    out = []
    for tok in args:
        if not isinstance(tok, str) or not tok or "\x00" in tok or "\n" in tok or "\r" in tok:
            raise _err("invalid gh argument token")
        out.append(tok)
    if len(out) < 3 or out[0] != "gh" or out[1] != "pr":
        raise _err("only read-only gh pr view/list/checks commands are allowed")
    sub = out[2]
    if sub not in ("view", "list", "checks"):
        raise _err(f"read-only gh command rejected: gh pr {sub}")
    if sub in FORBIDDEN_OPERATIONS:
        raise _err(f"write operation rejected: {sub}")
    for idx, tok in enumerate(out):
        low = tok.lower()
        if low in FORBIDDEN_OPERATIONS:
            raise _err(f"write operation rejected: {tok}")
        if low in FORBIDDEN_FLAGS:
            raise _err(f"forbidden gh flag rejected: {tok}")
        if low in ("--repo", "-r"):
            if idx + 1 >= len(out):
                raise _err("missing repo value")
            validate_repo(out[idx + 1])
        elif low.startswith("--repo="):
            validate_repo(tok.split("=", 1)[1])
    return out


def _gh_env():
    env = dict(os.environ)
    env["GH_PROMPT_DISABLED"] = "1"
    env["GH_NO_UPDATE_NOTIFIER"] = "1"
    env["NO_COLOR"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


_AUTH_HINTS = (
    "not logged in", "gh auth login", "authentication required", "requires authentication",
    "bad credentials", "unauthorized", "http 401", "http 403", "token is invalid",
    "no oauth token", "invalid token", "login required", "auth login",
)


def _is_auth_error(text):
    low = str(text or "").lower()
    return any(h in low for h in _AUTH_HINTS)


def _run_gh(argv, timeout=DEFAULT_TIMEOUT, ok_exit_codes=(0,)):
    argv = validate_gh_args(argv)
    timeout = _validate_timeout(timeout)
    try:
        p = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_gh_env(),
        )
    except FileNotFoundError:
        raise GhMissingError("gh CLI not found; install GitHub CLI and login first")
    except subprocess.TimeoutExpired:
        raise GhTimeoutError(f"gh {' '.join(argv[1:3])} timed out after {timeout}s")
    except PermissionError as e:
        raise GhMissingError(f"gh CLI not executable: {e}")
    except OSError as e:
        raise CiError(f"gh CLI failed to start: {e}")
    stderr = p.stderr or ""
    stdout = p.stdout or ""
    if p.returncode != 0:
        if _is_auth_error(stderr) or (not stderr.strip() and _is_auth_error(stdout)):
            detail = redact_text((stderr or stdout).strip(), 160)
            raise GhAuthError("gh is not logged in or authentication failed" + (f": {detail}" if detail else ""))
        if p.returncode in ok_exit_codes and stdout.strip():
            return stdout
        detail = redact_text((stderr or stdout or "").strip(), 240)
        if not detail:
            detail = f"exit {p.returncode}"
        raise GhCommandError(f"gh {' '.join(argv[1:3])} failed (exit {p.returncode}): {detail}")
    return stdout


def run_gh_readonly(args, timeout=DEFAULT_TIMEOUT):
    """校验并执行只读 gh 命令（argv 列表、shell=False），返回 stdout；任何错误抛 CiError。"""
    return _run_gh(args, timeout, ok_exit_codes=(0,))


def _parse_json(stdout, what="gh output"):
    if not isinstance(stdout, str) or not stdout.strip():
        raise CiParseError(f"{what}: empty output")
    try:
        data = json.loads(stdout)
    except ValueError as e:
        raise CiParseError(f"{what}: invalid JSON: {e}")
    return data


PR_VIEW_FIELDS = ("number,title,state,isDraft,url,headRefName,headRefOid,baseRefName,"
                  "author,mergeable,mergeStateStatus,reviewDecision,updatedAt")
PR_LIST_FIELDS = "number,title,state,isDraft,url,headRefName,baseRefName,author,updatedAt"
PR_CHECKS_FIELDS = "name,state,bucket,link,workflow,description"


def parse_pr_view(data):
    """解析 gh pr view --json 结果，返回规范化 PR 信息；结构不符 fail-closed。"""
    if not isinstance(data, dict):
        raise CiParseError("invalid pr view JSON: expected object")
    if "number" not in data or "state" not in data:
        raise CiParseError("invalid pr view JSON: missing number/state")
    try:
        number = validate_pr_number(data.get("number"))
    except CiError:
        raise CiParseError("invalid pr view JSON: bad number")
    state_raw = data.get("state")
    if not isinstance(state_raw, str):
        raise CiParseError("invalid pr view JSON: bad state")
    state = state_raw.strip().upper()
    if not state:
        raise CiParseError("invalid pr view JSON: empty state")
    if "isDraft" in data and not isinstance(data.get("isDraft"), bool):
        raise CiParseError("invalid pr view JSON: bad isDraft")
    for key in ("title", "url", "headRefName", "headRefOid", "baseRefName", "mergeable",
                "mergeStateStatus", "reviewDecision", "updatedAt"):
        if key in data and data.get(key) is not None and not isinstance(data.get(key), str):
            raise CiParseError(f"invalid pr view JSON: bad {key}")
    author = data.get("author")
    if isinstance(author, dict):
        login = author.get("login")
        if login is not None and not isinstance(login, str):
            raise CiParseError("invalid pr view JSON: bad author")
        author = str(login or "")
    elif author is None:
        author = ""
    elif not isinstance(author, str):
        raise CiParseError("invalid pr view JSON: bad author")
    else:
        author = str(author)
    return {
        "number": number,
        "title": redact_text(data.get("title") or "", MAX_TITLE_CHARS),
        "state": state,
        "is_draft": bool(data.get("isDraft")) if isinstance(data.get("isDraft"), bool) else False,
        "url": redact_text(data.get("url") or "", 300),
        "head_ref": redact_text(data.get("headRefName") or "", 160),
        "head_sha": redact_text(data.get("headRefOid") or "", 80),
        "base_ref": redact_text(data.get("baseRefName") or "", 160),
        "author": redact_text(author, 80),
        "mergeable": redact_text(data.get("mergeable") or "", 40),
        "merge_state_status": redact_text(data.get("mergeStateStatus") or "", 40),
        "review_decision": redact_text(data.get("reviewDecision") or "", 40),
        "updated_at": redact_text(data.get("updatedAt") or "", 64),
    }


def fetch_pr_view(repo, number, timeout=DEFAULT_TIMEOUT):
    repo = validate_repo(repo)
    number = validate_pr_number(number)
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", PR_VIEW_FIELDS]
    stdout = _run_gh(argv, timeout, ok_exit_codes=(0,))
    return parse_pr_view(_parse_json(stdout, "gh pr view"))


def _classify_check(state, bucket):
    st = str(state or "").strip().lower()
    bk = str(bucket or "").strip().lower()
    if bk in ("fail", "failing", "failure", "error", "cancelled", "canceled", "timed_out", "timeout") \
            or st in ("failure", "error", "timed_out", "startup_failure", "action_required",
                      "cancelled", "canceled"):
        return "failed"
    if bk in ("pending", "running") or st in ("pending", "in_progress", "queued", "waiting",
                                              "requested", "expected"):
        return "running"
    if bk in ("pass", "passing", "success") or st in ("success",):
        return "passed"
    if bk in ("skipping", "skipped") or st in ("skipped", "neutral"):
        return "skipped"
    return "unknown"


def parse_checks(data):
    """解析 gh pr checks --json 结果，汇总通过/失败/运行中与脱敏限长的失败摘要。"""
    if not isinstance(data, list):
        raise CiParseError("invalid checks JSON: expected array")
    checks = []
    counts = {"passed": 0, "failed": 0, "running": 0, "skipped": 0, "unknown": 0}
    for item in data:
        if not isinstance(item, dict):
            raise CiParseError("invalid checks JSON: entry must be object")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CiParseError("invalid checks JSON: missing check name")
        state = item.get("state")
        bucket = item.get("bucket")
        if state is None:
            state = ""
        if bucket is None:
            bucket = ""
        if not isinstance(state, str) or not isinstance(bucket, str):
            raise CiParseError("invalid checks JSON: bad state/bucket")
        if not state.strip() and not bucket.strip():
            raise CiParseError("invalid checks JSON: missing state")
        status = _classify_check(state, bucket)
        counts[status] += 1
        desc = item.get("description")
        link = item.get("link")
        workflow = item.get("workflow")
        for field, val in (("description", desc), ("link", link), ("workflow", workflow)):
            if val is not None and not isinstance(val, str):
                raise CiParseError(f"invalid checks JSON: bad {field}")
        desc = "" if desc is None else desc
        link = "" if link is None else link
        workflow = "" if workflow is None else workflow
        checks.append({
            "name": redact_text(name, MAX_CHECK_NAME_CHARS),
            "state": redact_text(state, 40),
            "bucket": redact_text(bucket, 40),
            "status": status,
            "description": redact_text(desc, MAX_DESCRIPTION_CHARS),
            "link": redact_text(link, 240),
            "workflow": redact_text(workflow, 80),
        })
    failures = [{"name": c["name"], "state": c["state"], "description": c["description"],
                 "link": c["link"], "workflow": c["workflow"]}
                for c in checks if c["status"] == "failed"]
    parts = []
    for f in failures:
        desc = f["description"] or f["state"] or "failed"
        parts.append(f"{f['name']}: {desc}")
    summary = redact_text("; ".join(parts), MAX_SUMMARY_CHARS)
    total = len(checks)
    if counts["failed"] > 0:
        overall = "failed"
    elif counts["running"] > 0:
        overall = "running"
    elif counts["unknown"] > 0:
        overall = "unknown"
    elif total > 0:
        overall = "passed"
    else:
        overall = "none"
    return {
        "status": overall,
        "total": total,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "running": counts["running"],
        "skipped": counts["skipped"],
        "unknown": counts["unknown"],
        "checks": checks,
        "failures": failures,
        "failure_summary": summary,
    }


def fetch_pr_checks(repo, number, timeout=DEFAULT_TIMEOUT):
    repo = validate_repo(repo)
    number = validate_pr_number(number)
    argv = ["gh", "pr", "checks", str(number), "--repo", repo, "--json", PR_CHECKS_FIELDS]
    try:
        # gh pr checks 在检查失败/运行中时分别以 1/8 退出，但 stdout 仍是有效 JSON
        stdout = _run_gh(argv, timeout, ok_exit_codes=(0, 1, 8))
    except GhCommandError as e:
        if "no checks reported" in str(e).lower():
            return parse_checks([])
        raise
    return parse_checks(_parse_json(stdout, "gh pr checks"))


def list_prs(repo, state="open", limit=20, timeout=DEFAULT_TIMEOUT):
    repo = validate_repo(repo)
    st = str(state or "").strip().lower()
    if st not in ("open", "closed", "merged", "all"):
        raise _err("invalid PR state filter")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
        raise _err("invalid PR list limit")
    argv = ["gh", "pr", "list", "--repo", repo, "--state", st, "--limit", str(limit),
            "--json", PR_LIST_FIELDS]
    stdout = _run_gh(argv, timeout, ok_exit_codes=(0,))
    data = _parse_json(stdout, "gh pr list")
    if not isinstance(data, list):
        raise CiParseError("invalid pr list JSON: expected array")
    return [parse_pr_view(item) for item in data]


fetch_pr_list = list_prs
pr_view = fetch_pr_view
pr_checks = fetch_pr_checks


def fetch_pr_info(repo, number, timeout=DEFAULT_TIMEOUT):
    """只读拉取并解析 PR 状态与 CI checks；任何 gh/JSON 错误 fail-closed。"""
    repo = validate_repo(repo)
    number = validate_pr_number(number)
    pr = fetch_pr_view(repo, number, timeout=timeout)
    checks = fetch_pr_checks(repo, number, timeout=timeout)
    info = dict(pr)
    info["repo"] = repo
    info["checks"] = checks
    info["ci_status"] = checks["status"]
    info["failure_summary"] = checks["failure_summary"]
    return info


pr_info = fetch_pr_info


def _feedback_task_id(task_id):
    if isinstance(task_id, bool) or task_id is None:
        raise _err("invalid task_id")
    s = str(task_id).strip()
    if not s:
        raise _err("invalid task_id")
    return redact_text(s, 80)


def _safe_count(value, default=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def format_ci_feedback(task_id, pr_info):
    """生成发给原执行者的精简返工提示（脱敏、限长）；CI 未失败时给出对应简短说明。"""
    tid = _feedback_task_id(task_id)
    if not isinstance(pr_info, dict):
        raise _err("invalid pr_info")
    number = validate_pr_number(pr_info.get("number"))
    repo = str(pr_info.get("repo") or "").strip()
    if repo:
        repo = validate_repo(repo)
    checks = pr_info.get("checks")
    if not isinstance(checks, dict):
        raise _err("invalid pr_info: missing checks")
    status = str(checks.get("status") or pr_info.get("ci_status") or "").strip().lower()
    if status not in ("failed", "passed", "running", "unknown", "none"):
        raise _err("invalid pr_info: bad checks status")
    failures_raw = checks.get("failures") if isinstance(checks.get("failures"), list) else []
    failures = [f for f in failures_raw if isinstance(f, dict)]
    failed = _safe_count(checks.get("failed"), len(failures))
    passed = _safe_count(checks.get("passed"), 0)
    running = _safe_count(checks.get("running"), 0)
    total = _safe_count(checks.get("total"), failed + passed + running)
    if failed == 0 and status == "failed":
        failed = len(failures)
    title = redact_text(pr_info.get("title") or "", MAX_TITLE_CHARS)
    url = redact_text(pr_info.get("url") or "", 200)
    head_ref = redact_text(pr_info.get("head_ref") or "", 80)
    pr_state = redact_text(pr_info.get("state") or "", 20)

    if status == "failed" or failed > 0:
        lines = [f"任务 {tid} 的 PR #{number} CI 检查未通过，请返工修复后重新交付。"]
        meta = []
        if repo:
            meta.append(f"仓库 {repo}")
        if pr_state:
            meta.append(f"状态 {pr_state}")
        if head_ref:
            meta.append(f"分支 {head_ref}")
        if meta:
            lines.append("；".join(meta))
        if title:
            lines.append(f"标题：{title}")
        lines.append(f"检查：通过 {passed}/{total}，失败 {failed}，运行中 {running}")
        shown = 0
        if failures:
            lines.append("失败摘要：")
            for f in failures[:5]:
                name = redact_text(f.get("name") or "unknown", 80)
                desc = redact_text(f.get("description") or f.get("state") or "failed", 180)
                lines.append(f"- {name}: {desc}")
                shown += 1
            if failed > shown:
                lines.append(f"- 另有 {failed - shown} 项失败")
        else:
            summary = redact_text(checks.get("failure_summary") or pr_info.get("failure_summary") or "",
                                  MAX_SUMMARY_CHARS)
            if summary:
                lines.append(f"失败摘要：{summary}")
        if url:
            lines.append(f"详情：{url}")
        lines.append("请修复并重新测试后按原任务交付；不要直接推送、合并或发布。")
    elif status == "passed":
        lines = [f"任务 {tid} 的 PR #{number} CI 检查已通过（{passed}/{total}）。"]
        if repo:
            lines.append(f"仓库 {repo}；请等待验收。")
        else:
            lines.append("请等待验收。")
    elif status == "running":
        lines = [f"任务 {tid} 的 PR #{number} CI 检查仍在运行（通过 {passed}/{total}，运行中 {running}），"
                 f"请等待完成后再验收。"]
    else:
        lines = [f"任务 {tid} 的 PR #{number} CI 状态无法确认（{status}），请人工检查。"]
    return redact_text("\n".join(lines), MAX_FEEDBACK_CHARS, multiline=True)
