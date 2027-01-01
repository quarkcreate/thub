"""B1 任务工作区隔离核心模块（独立、仅标准库）。

支持三种模式：
- worktree：独立 Git worktree + 专属分支，严格限制在 workspace_root/<project>/<workspace_id>
- shared：登记原目录；同一目录只允许一个写入工作区，后来的等待
- readonly：从 A3 快照或指定提交导出只读副本，报告写入独立 report 目录

安全约定：拒绝路径穿越与 symlink 越界；创建/归档/合并绝不使用强制覆盖或丢弃；
合并冲突保留独立集成目录与双方内容，挂起转人工。
任务记录通过 task["workspace"] 保存，调用方负责原子写回 tasks.json。
"""
from __future__ import annotations

import errno
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

MODES = ("worktree", "shared", "readonly")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.\-\u4e00-\u9fff]{1,64}$")
_THREAD_LOCKS = {}
_THREAD_LOCKS_GUARD = threading.Lock()


class WorkspaceError(RuntimeError):
    pass


def _err(msg):
    return WorkspaceError(str(msg))


def _git_missing_text():
    if sys.platform == "darwin":
        return "需要先安装 git（macOS 可运行 xcode-select --install，或 brew install git）"
    return "需要先安装 git（请用系统包管理器安装 git）"


def _git_bin():
    """解析可用的 git：macOS 没装命令行工具时 /usr/bin/git 是占位程序，绝不去调用它。"""
    candidates = []
    try:
        found = shutil.which("git")
        if found:
            candidates.append(found)
    except OSError:
        pass
    if sys.platform == "darwin":
        candidates += ["/opt/homebrew/bin/git", "/usr/local/bin/git", "/opt/local/bin/git"]
    candidates += ["/usr/bin/git", "/bin/git", "/usr/local/bin/git"]
    seen = set()
    for p in candidates:
        if p in seen:
            continue
        seen.add(p)
        try:
            if not os.path.isfile(p) or not os.access(p, os.X_OK):
                continue
            if os.path.realpath(p) == "/usr/bin/git" and sys.platform == "darwin":
                try:
                    r = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=5)
                except Exception:
                    r = None
                if r is None or r.returncode != 0:
                    continue
        except OSError:
            continue
        return p
    raise _err(_git_missing_text())


def _now():
    return time.time()


def _seg(value, label):
    s = str(value if value is not None else "").strip()
    if not s or s in (".", "..") or not _SEGMENT_RE.fullmatch(s) or ".." in s:
        raise _err(f"invalid {label}: path traversal or unsafe name")
    return s


def _positive_int(value, label="generation"):
    if isinstance(value, bool):
        raise _err(f"invalid {label}")
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise _err(f"invalid {label}")
    if n < 1:
        raise _err(f"invalid {label}")
    return n


def _git_env(extra=None):
    env = dict(os.environ)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def _git(repo, *args, input_text=None, check=False):
    cmd = [
        _git_bin(), "-C", str(repo),
        "-c", "core.fsmonitor=", "-c", "diff.external=",
        "-c", "user.name=Thub", "-c", "user.email=thub@local",
        *args,
    ]
    try:
        p = subprocess.run(cmd, input=input_text, capture_output=True, text=True,
                           timeout=60, env=_git_env())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise _err(f"git command failed: {e}")
    if check and p.returncode != 0:
        detail = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[0]
        raise _err(f"git {' '.join(args[:2])} failed: {detail[:240]}")
    return p


def _git_bytes(repo, *args):
    cmd = [
        _git_bin(), "-C", str(repo),
        "-c", "core.fsmonitor=", "-c", "diff.external=",
        *args,
    ]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60, env=_git_env())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise _err(f"git command failed: {e}")


def _is_git_repo(path):
    if not path or not os.path.isdir(str(path)):
        return False
    try:
        p = _git(path, "rev-parse", "--is-inside-work-tree")
    except WorkspaceError:
        return False
    return p.returncode == 0 and p.stdout.strip() == "true"


def _git_toplevel(path):
    if not path or not os.path.isdir(str(path)):
        return None
    p = _git(path, "rev-parse", "--show-toplevel")
    if p.returncode != 0 or not p.stdout.strip():
        return None
    return Path(p.stdout.strip()).resolve()


def _common_dir(repo):
    p = _git(repo, "rev-parse", "--git-common-dir")
    if p.returncode != 0 or not p.stdout.strip():
        return None
    d = Path(p.stdout.strip())
    if not d.is_absolute():
        d = Path(repo) / d
    return str(d.resolve())


def _resolve_commit(repo, ref):
    if not str(ref or "").strip():
        raise _err("empty git ref")
    p = _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if p.returncode != 0:
        raise _err(f"invalid git ref or empty repository: {ref}")
    return p.stdout.strip()


def _branch_exists(repo, branch):
    p = _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    return p.returncode == 0


def _branch_head(repo, branch):
    p = _git(repo, "rev-parse", "--verify", f"refs/heads/{branch}")
    return p.stdout.strip() if p.returncode == 0 else ""


def _head(path):
    p = _git(path, "rev-parse", "HEAD")
    return p.stdout.strip() if p.returncode == 0 else ""


def _current_branch(path):
    p = _git(path, "rev-parse", "--abbrev-ref", "HEAD")
    return p.stdout.strip() if p.returncode == 0 else ""


def _status_info(path):
    """解析 git status（-z），返回修改/暂存/未跟踪/未合并/冲突文件。"""
    if not _is_git_repo(path):
        return {"available": False, "staged": [], "unstaged": [], "untracked": [],
                "unmerged": [], "conflict": [], "dirty": False}
    p = _git(path, "status", "--porcelain=v1", "-z")
    if p.returncode != 0:
        return {"available": False, "staged": [], "unstaged": [], "untracked": [],
                "unmerged": [], "conflict": [], "dirty": False}
    parts = p.stdout.split("\0")
    staged, unstaged, untracked, unmerged, conflict = [], [], [], [], []
    i = 0
    while i < len(parts):
        item = parts[i]
        i += 1
        if not item or len(item) < 3:
            continue
        code, rel = item[:2], item[3:]
        if code[0] in ("R", "C") and i < len(parts):
            i += 1  # -z rename 后紧跟旧路径
        if code == "??":
            untracked.append(rel)
        elif code[0] == "U" or code[1] == "U" or code in ("AA", "DD"):
            unmerged.append(rel)
            conflict.append(rel)
        else:
            if code[0] not in (" ", "?"):
                staged.append(rel)
            if code[1] not in (" ", "?"):
                unstaged.append(rel)
    dirty = bool(staged or unstaged or untracked or unmerged or conflict)
    return {"available": True, "staged": staged, "unstaged": unstaged,
            "untracked": untracked, "unmerged": unmerged, "conflict": conflict,
            "dirty": dirty}


def _merge_in_progress(path):
    if not _is_git_repo(path):
        return False
    p = _git(path, "rev-parse", "--git-path", "MERGE_HEAD")
    if p.returncode == 0:
        mp = Path(p.stdout.strip())
        if not mp.is_absolute():
            mp = Path(path) / mp
        if mp.exists():
            return True
    return bool(_status_info(path).get("unmerged"))


def _unmerged_commits(path, target_ref=None, base_sha=None):
    if not _is_git_repo(path):
        return []
    base = ""
    if target_ref:
        try:
            base = _resolve_commit(path, target_ref)
        except WorkspaceError:
            base = ""
    if not base:
        base = str(base_sha or "")
    if not base:
        return []
    p = _git(path, "rev-list", "--reverse", f"{base}..HEAD")
    if p.returncode != 0:
        return []
    return [x for x in p.stdout.splitlines() if x.strip()]


def _worktree_entries(repo):
    p = _git(repo, "worktree", "list", "--porcelain")
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip().splitlines()
        raise _err("git worktree list failed: " + (detail[0][:200] if detail else f"rc={p.returncode}"))
    if not str(p.stdout or "").strip():
        raise _err("git worktree list returned no entries")
    out, cur = [], {}
    for raw in p.stdout.splitlines():
        line = raw.rstrip("\r")
        if not line:
            if cur:
                out.append(cur)
                cur = {}
            continue
        if line.startswith("worktree "):
            cur["path"] = line[len("worktree "):]
        elif line.startswith("HEAD "):
            cur["head"] = line[len("HEAD "):]
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch "):]
        elif line == "detached":
            cur["detached"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
    if cur:
        out.append(cur)
    if not out:
        raise _err("git worktree list returned no worktree entries")
    return out


def _worktree_entry(repo, path):
    target = os.path.realpath(str(path))
    for e in _worktree_entries(repo):
        try:
            if os.path.realpath(str(e.get("path") or "")) == target:
                return e
        except OSError:
            continue
    return None


@contextmanager
def _thread_lock(key):
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.setdefault(str(key), threading.Lock())
    lk.acquire()
    try:
        yield
    finally:
        lk.release()


def _locks_dir(root):
    d = Path(root) / ".locks"
    if os.path.islink(str(d)):
        raise _err("locks directory must not be a symlink")
    if not d.exists():
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = d.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise _err("invalid locks directory")
    return d


@contextmanager
def _file_lock(root, key):
    d = _locks_dir(root)
    lp = d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', str(key))}.lock"
    with _thread_lock(lp):
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as e:
            raise _err(f"cannot open lock file: {e}")
        with os.fdopen(fd, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


@contextmanager
def _repo_lock(root, git_common_dir):
    key = "repo-" + hashlib.sha256(os.path.realpath(str(git_common_dir)).encode("utf-8")).hexdigest()[:20]
    with _file_lock(root, key):
        yield


def _safe_root(root):
    raw = Path(os.path.expanduser(str(root)))
    if raw.is_symlink():
        raise _err("workspace_root must not be a symlink")
    p = Path(os.path.abspath(str(raw)))
    if p.exists():
        if p.is_symlink() or not p.is_dir():
            raise _err("workspace_root is not a safe directory")
    else:
        p.mkdir(parents=True, mode=0o700, exist_ok=True)
    if p.is_symlink() or not p.is_dir():
        raise _err("workspace_root is not a safe directory")
    return p


def _safe_child(root, *parts, create_dirs=True, final_must_not_exist=False):
    root = Path(root)
    cur = root
    for idx, part in enumerate(parts):
        part = _seg(part, "path segment")
        nxt = cur / part
        if os.path.islink(str(nxt)):
            raise _err(f"path traversal rejected: symlink at {nxt}")
        last = idx == len(parts) - 1
        if last and final_must_not_exist:
            if os.path.lexists(str(nxt)):
                raise _err(f"target path already exists: {nxt}")
            cur = nxt
            break
        if os.path.lexists(str(nxt)):
            if os.path.islink(str(nxt)) or not nxt.is_dir():
                raise _err(f"path is not a safe directory: {nxt}")
            cur = nxt
            continue
        if create_dirs:
            os.mkdir(str(nxt), 0o700)
            cur = nxt
        else:
            cur = nxt
    root_rp = os.path.realpath(str(root))
    parent = cur.parent if final_must_not_exist else cur
    parent_rp = os.path.realpath(str(parent))
    if not (parent_rp == root_rp or parent_rp.startswith(root_rp + os.sep)):
        raise _err("path escapes workspace_root (path traversal)")
    return cur


def _workspace_path_for_new(root, project_id, workspace_id):
    parent = _safe_child(root, project_id, create_dirs=True)
    target = parent / workspace_id
    if os.path.islink(str(target)):
        raise _err("workspace path must not be a symlink")
    if os.path.lexists(str(target)):
        raise _err("workspace path already exists")
    return target


def _existing_dir(raw):
    if not raw:
        raise _err("directory is required")
    raw_s = str(raw)
    if any(part == ".." for part in Path(raw_s.replace("\\", "/")).parts):
        raise _err("path traversal rejected: directory contains '..'")
    rawp = Path(os.path.expanduser(raw_s))
    if rawp.is_symlink():
        raise _err("symlink directory is not allowed")
    p = Path(os.path.abspath(str(rawp)))
    if p.is_symlink() or not p.is_dir():
        raise _err(f"directory does not exist: {raw}")
    return p.resolve()


def _paths_overlap(a, b):
    if not a or not b:
        return False
    try:
        ar = os.path.realpath(str(a))
        br = os.path.realpath(str(b))
    except OSError:
        return True
    return ar == br or ar.startswith(br + os.sep) or br.startswith(ar + os.sep)


_REPORT_MARKER = ".thub-report.json"


def _report_dir_fd(report_dir):
    """打开独占 report 目录：拒绝 symlink，返回 dir_fd（并校验 marker 由调用方做）。"""
    try:
        st = os.lstat(str(report_dir))
    except OSError:
        raise _err("report directory missing")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise _err("report directory must be a real directory, not a symlink")
    ap = Path(os.path.abspath(str(report_dir)))
    for anc in [ap] + list(ap.parents):
        if os.path.islink(str(anc)):
            raise _err("report directory must not be a symlink or under a symlink")
    try:
        fd = os.open(str(ap), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                     | getattr(os, "O_NOFOLLOW", 0))
    except OSError as e:
        raise _err(f"cannot open report directory safely: {e}")
    return fd


def _read_report_marker(dfd):
    try:
        fd = os.open(_REPORT_MARKER, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dfd)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write_report_marker(dfd, ws):
    data = {"workspace_id": ws.get("id"), "instance_id": ws.get("instance_id"),
            "project_id": ws.get("project_id"), "task_id": ws.get("task_id"),
            "kind": "thub-report"}
    fd = os.open(_REPORT_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dfd)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())


def _marker_matches(marker, ws, kind="thub-report"):
    return bool(isinstance(marker, dict)
                and marker.get("kind") == kind
                and marker.get("workspace_id") == ws.get("id")
                and marker.get("instance_id") == ws.get("instance_id")
                and marker.get("project_id") == ws.get("project_id")
                and marker.get("task_id") == ws.get("task_id"))


_READONLY_MARKER = ".thub-readonly.json"


def _write_readonly_marker(path, ws):
    st = os.lstat(str(path))
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise _err("readonly source path must be a real directory")
    dfd = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                  | getattr(os, "O_NOFOLLOW", 0))
    try:
        data = {"workspace_id": ws.get("id"), "instance_id": ws.get("instance_id"),
                "project_id": ws.get("project_id"), "task_id": ws.get("task_id"),
                "kind": "thub-readonly"}
        fd = os.open(_READONLY_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dfd)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
    finally:
        os.close(dfd)


def _read_readonly_marker(path):
    try:
        st = os.lstat(str(path))
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None
        dfd = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                      | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        fd = os.open(_READONLY_MARKER, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dfd)
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None
    finally:
        os.close(dfd)


def _prepare_report_dir(ws, root, report_dir, repo_root, source_path, extra_source=None):
    """创建绑定本 workspace/instance 的独占 report_dir；拒绝与仓库/源目录重叠及 symlink。"""
    try:
        if report_dir:
            raw_s = str(report_dir)
            if any(part == ".." for part in Path(raw_s.replace("\\", "/")).parts):
                raise _err("report_dir path traversal rejected")
            rawp = Path(os.path.expanduser(raw_s))
            rp = Path(os.path.abspath(str(rawp)))
            for anc in [rp] + list(rp.parents):
                if os.path.islink(str(anc)):
                    raise _err("report_dir must not be a symlink or under a symlink")
        else:
            rp = _safe_child(root, ws["project_id"], f"{ws['id']}-report", create_dirs=False)
            if os.path.islink(str(rp)):
                raise _err("report_dir must not be a symlink")
        if repo_root and _paths_overlap(rp, repo_root):
            raise _err("report_dir overlaps the original repository or its subdirectory")
        if source_path and _paths_overlap(rp, source_path):
            raise _err("report_dir must not overlap readonly source copy")
        if extra_source and _paths_overlap(rp, extra_source):
            raise _err("report_dir must not overlap snapshot source_dir")
        if report_dir:
            if os.path.lexists(str(rp)):
                if os.path.islink(str(rp)) or not os.path.isdir(str(rp)):
                    raise _err("report_dir is not a real directory")
                if any(rp.iterdir()):
                    raise _err("report_dir must be an empty dedicated directory")
            else:
                rp.mkdir(mode=0o700, parents=True)
            if os.path.islink(str(rp)) or not os.path.isdir(str(rp)):
                raise _err("report_dir is not a safe directory")
        else:
            if os.path.lexists(str(rp)):
                raise _err("report_dir already exists")
            os.mkdir(str(rp), 0o700)
        dfd = _report_dir_fd(rp)
        try:
            _write_report_marker(dfd, ws)
        finally:
            os.close(dfd)
        return rp
    except WorkspaceError:
        raise
    except OSError as e:
        raise _err(f"cannot create report_dir: {e}")


def _shared_key(path):
    return hashlib.sha256(os.path.realpath(str(path)).encode("utf-8")).hexdigest()[:20]


def _lease_path(root, path):
    return _locks_dir(root) / f"shared-{_shared_key(path)}.json"


def _lease_binding(ws):
    return {"workspace_id": ws.get("id"),
            "instance_id": ws.get("instance_id"),
            "project": ws.get("project_id"),
            "task_id": ws.get("task_id"),
            "generation": int(ws.get("generation") or 1),
            "session_id": ws.get("session_id") or ""}


def _lease_valid(d):
    if not isinstance(d, dict):
        return False
    for key in ("workspace_id", "instance_id", "project", "task_id"):
        if not isinstance(d.get(key), str) or not d.get(key):
            return False
    gen = d.get("generation")
    if not isinstance(gen, int) or isinstance(gen, bool) or gen < 1:
        return False
    if not isinstance(d.get("session_id"), str):
        return False
    return True


def _lease_matches(lease, ws):
    if not _lease_valid(lease):
        return False
    b = _lease_binding(ws)
    return all(lease.get(k) == v for k, v in b.items())


def _lease_read_state(root, path):
    """返回 (status, lease)：missing / ok / corrupt；损坏租约必须 fail-closed。"""
    lp = _lease_path(root, path)
    try:
        st = os.lstat(str(lp))
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "corrupt", None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return "corrupt", None
    try:
        d = json.loads(lp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "corrupt", None
    if not _lease_valid(d):
        return "corrupt", None
    return "ok", d


def _lease_read(root, path):
    state, lease = _lease_read_state(root, path)
    return lease if state == "ok" else None


def _lease_write(root, path, ws, extra=None):
    lease = _lease_binding(ws)
    if extra:
        lease.update(extra)
    lp = _lease_path(root, path)
    tmp = lp.parent / f".shared-{uuid_hex()}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            f.write(json.dumps(lease, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(lp))
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.lexists(str(tmp)):
                os.unlink(str(tmp))
        except OSError:
            pass
    return lease


def _lease_clear(root, path, ws):
    with _file_lock(root, f"shared-{_shared_key(path)}"):
        state, lease = _lease_read_state(root, path)
        if state != "ok" or not _lease_matches(lease, ws):
            return False
        try:
            os.unlink(str(_lease_path(root, path)))
        except OSError:
            pass
        return True


def uuid_hex():
    return secrets.token_hex(8)


def _write_roots_worktree(ws, root):
    temp = _safe_child(root, ws["project_id"], f"{ws['id']}.tmp", create_dirs=False)
    parent = temp.parent
    if not os.path.lexists(str(temp)):
        os.mkdir(str(temp), 0o700)
    elif os.path.islink(str(temp)) or not temp.is_dir():
        raise _err("private temp path is not safe")
    return [str(ws["path"]), str(temp)]


def _policy(mode, write_roots, **extra):
    p = {"mode": mode, "write_roots": list(write_roots), "verified": True,
         "source_write_allowed": mode != "readonly"}
    p.update(extra)
    return p


def _block(ws, msg):
    ws["state"] = "blocked"
    ws["last_error"] = str(msg)[:600]
    ws["blocked_ts"] = _now()
    return ws


def _new_workspace(task, mode, root, project_id, task_id, workspace_id, generation,
                   owner, session_id, base_ref, target_ref):
    ws = {
        "id": workspace_id,
        "instance_id": secrets.token_hex(12),
        "mode": mode,
        "state": "preparing",
        "generation": generation,
        "project_id": project_id,
        "task_id": task_id,
        "repo_root": None,
        "git_common_dir": None,
        "base_ref": base_ref,
        "base_sha": None,
        "branch": None,
        "path": None,
        "target_ref": target_ref,
        "owner": owner or "",
        "session_id": session_id or "",
        "write_roots": [],
        "policy": {},
        "workspace_root": str(root),
        "snapshot_ids": [],
        "review_snapshot_id": None,
        "last_error": "",
        "created_ts": _now(),
    }
    if isinstance(task, dict):
        task["workspace"] = ws
    return ws


def create_workspace(task, mode, *, workspace_root, project_id, task_id=None, workspace_id=None,
                     repo_root=None, base_ref="HEAD", target_ref=None, owner="", session_id="",
                     generation=1, directory=None, snapshot=None, commit=None, report_dir=None):
    """创建并登记一个任务工作区；成功返回 workspace dict，部分创建失败返回 state=blocked。"""
    if mode not in MODES:
        raise _err(f"unsupported workspace mode: {mode}")
    project_id = _seg(project_id, "project_id")
    tid_raw = task_id if task_id is not None else (task.get("id") if isinstance(task, dict) else "")
    task_id = _seg(tid_raw, "task_id")
    generation = _positive_int(generation, "generation")
    if workspace_id is None:
        workspace_id = f"ws-{task_id[:24]}-{secrets.token_hex(3)}"
    else:
        workspace_id = _seg(workspace_id, "workspace_id")
    root = _safe_root(workspace_root)
    ws = _new_workspace(task, mode, root, project_id, task_id, workspace_id, generation,
                        owner, session_id, base_ref, target_ref)
    if mode == "worktree":
        return _create_worktree(ws, root, repo_root, base_ref, target_ref)
    if mode == "shared":
        return _create_shared(ws, root, directory if directory is not None else repo_root,
                              owner, session_id, generation)
    return _create_readonly(ws, root, repo_root, snapshot, commit, base_ref, report_dir)


def create_worktree(task, **kwargs):
    kwargs["mode"] = "worktree"
    if "workspace_root" not in kwargs:
        raise _err("workspace_root is required")
    return create_workspace(task, **kwargs)


def create_shared(task, **kwargs):
    kwargs["mode"] = "shared"
    if "workspace_root" not in kwargs:
        raise _err("workspace_root is required")
    return create_workspace(task, **kwargs)


def create_readonly(task, **kwargs):
    kwargs["mode"] = "readonly"
    if "workspace_root" not in kwargs:
        raise _err("workspace_root is required")
    return create_workspace(task, **kwargs)


def _unique_branch(repo, project_id, task_id):
    for _ in range(10):
        branch = f"thub/{project_id}/{task_id}-{secrets.token_hex(3)}"
        if not _branch_exists(repo, branch):
            return branch
    raise _err("branch already exists; refusing to overwrite")


def _worktree_identity(ws):
    path = ws.get("path") or ""
    if not path or os.path.islink(path) or not os.path.isdir(path):
        return "worktree path missing or is a symlink"
    repo = ws.get("repo_root") or ""
    if not repo or not os.path.isdir(repo):
        return "repository root missing"
    head = _head(path)
    if not head:
        return "worktree HEAD invalid"
    branch = _current_branch(path)
    if branch != ws.get("branch"):
        return "worktree branch mismatch"
    try:
        entry = _worktree_entry(repo, path)
    except WorkspaceError as e:
        return str(e)
    if not entry:
        return "worktree not registered in git worktree list"
    if entry.get("branch") != f"refs/heads/{ws.get('branch')}":
        return "worktree branch registration mismatch"
    if entry.get("head") and entry.get("head") != head:
        return "worktree HEAD registration mismatch"
    return ""


def _create_worktree(ws, root, repo_root, base_ref, target_ref):
    if not repo_root:
        return _block(ws, "worktree mode requires repo_root (not a git repository)")
    try:
        raw_repo = Path(os.path.expanduser(str(repo_root)))
        if raw_repo.is_symlink():
            raise _err("repo_root must not be a symlink")
        if not raw_repo.is_dir():
            return _block(ws, "not a git repository: repo_root does not exist")
        repo = _git_toplevel(raw_repo)
        if repo is None:
            return _block(ws, "not a git repository（不是 Git 仓库）")
        base_ref = str(base_ref or "HEAD")
        base_sha = _resolve_commit(repo, base_ref)
        common = _common_dir(repo)
        if not common:
            return _block(ws, "cannot resolve git common dir")
    except WorkspaceError as e:
        return _block(ws, str(e))
    ws.update({"repo_root": str(repo), "git_common_dir": common,
               "base_ref": base_ref, "base_sha": base_sha, "target_ref": target_ref})
    if target_ref:
        try:
            ws["target_base_sha"] = _resolve_commit(repo, target_ref)
        except WorkspaceError:
            ws["target_base_sha"] = None
    main_status = _status_info(repo)
    if main_status.get("available") and main_status.get("dirty"):
        ws["main_dirty"] = main_status
        ws["warnings"] = ["main repository has uncommitted changes; worktree starts from committed base only"]
    try:
        path = _workspace_path_for_new(root, ws["project_id"], ws["id"])
    except WorkspaceError as e:
        ws["state"] = "blocked"
        ws["last_error"] = str(e)
        raise
    with _repo_lock(root, common):
        try:
            branch = _unique_branch(repo, ws["project_id"], ws["task_id"])
        except WorkspaceError as e:
            ws.update({"branch": None, "path": str(path)})
            return _block(ws, str(e))
        ws["branch"] = branch
        ws["path"] = str(path)
        if os.path.lexists(str(path)):
            return _block(ws, "workspace path already exists")
        r = _git(repo, "worktree", "add", "-b", branch, str(path), base_sha)
        if r.returncode != 0:
            detail = ((r.stderr or r.stdout or "").strip().splitlines() or [""])[0]
            # 两者都不存在：视为创建中断，保持 preparing 以便幂等重试
            if not os.path.lexists(str(path)) and not _branch_exists(repo, branch):
                ws["state"] = "preparing"
                ws["retryable"] = True
                ws["last_error"] = f"worktree add failed: {detail[:300]}"
            else:
                _block(ws, f"worktree add failed: {detail[:300]}")
            return ws
        err = _worktree_identity(ws)
        if err:
            return _block(ws, err)
        try:
            ws["write_roots"] = _write_roots_worktree(ws, root)
        except WorkspaceError as e:
            return _block(ws, str(e))
        ws["policy"] = _policy("worktree", ws["write_roots"], branch=ws["branch"],
                               base_sha=base_sha, main_dirty=bool(main_status.get("dirty")))
        ws["state"] = "ready"
        ws["retryable"] = False
        ws["ready_ts"] = _now()
        ws["head_sha"] = _head(path)
        return ws


def _create_shared(ws, root, directory, owner, session_id, generation):
    try:
        path = _existing_dir(directory)
    except WorkspaceError as e:
        ws["state"] = "blocked"
        ws["last_error"] = str(e)
        raise
    ws["path"] = str(path)
    repo = _git_toplevel(path) if _is_git_repo(path) else None
    ws["existing_changes"] = _status_info(path)
    if repo:
        ws["repo_root"] = str(repo)
        ws["git_common_dir"] = _common_dir(repo)
        try:
            ws["base_sha"] = _head(repo)
        except WorkspaceError:
            ws["base_sha"] = None
    with _file_lock(root, f"shared-{_shared_key(path)}"):
        l_state, lease = _lease_read_state(root, path)
        if l_state == "corrupt":
            return _block(ws, "corrupted shared write lease; fail-closed, manual cleanup required")
        if l_state == "ok" and not _lease_matches(lease, ws):
            ws["state"] = "waiting"
            ws["waiting_for"] = lease.get("workspace_id")
            ws["occupants"] = {"workspace_id": lease.get("workspace_id"),
                               "owner": lease.get("owner"),
                               "session_id": lease.get("session_id")}
            ws["write_roots"] = []
            ws["policy"] = _policy("shared", [], write_lock=False,
                                   waiting_for=lease.get("workspace_id"))
            return ws
        _lease_write(root, path, ws, {"owner": owner, "acquired_ts": _now()})
    ws["state"] = "ready"
    ws["write_roots"] = [str(path)]
    ws["policy"] = _policy("shared", ws["write_roots"], write_lock=True,
                           note="shared directory cannot attribute external edits")
    ws["ready_ts"] = _now()
    return ws


def acquire_shared(task, session_id=None, generation=None):
    """等待中的共享工作区在写入者释放后接管写锁。"""
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict) or ws.get("mode") != "shared":
        raise _err("not a shared workspace")
    if generation is not None and _positive_int(generation, "generation") != int(ws.get("generation") or 1):
        return _block(ws, "stale generation")
    root = Path(ws.get("workspace_root") or "")
    path = ws.get("path")
    if not path or os.path.islink(path) or not os.path.isdir(path):
        return _block(ws, "shared directory missing")
    with _file_lock(root, f"shared-{_shared_key(path)}"):
        l_state, lease = _lease_read_state(root, path)
        if l_state == "corrupt":
            return _block(ws, "corrupted shared write lease; fail-closed, manual cleanup required")
        if l_state == "ok":
            prev = dict(ws)
            if session_id:
                ws["session_id"] = session_id
            if not _lease_matches(lease, ws):
                ws["session_id"] = prev.get("session_id") or ""
                ws["state"] = "waiting"
                ws["waiting_for"] = lease.get("workspace_id")
                ws["write_roots"] = []
                return ws
            _lease_write(root, path, ws, {"owner": ws.get("owner") or "", "acquired_ts": _now()})
        else:
            if session_id:
                ws["session_id"] = session_id
            _lease_write(root, path, ws, {"owner": ws.get("owner") or "", "acquired_ts": _now()})
    ws["state"] = "ready"
    ws["waiting_for"] = None
    ws["write_roots"] = [str(path)]
    ws["policy"] = _policy("shared", ws["write_roots"], write_lock=True)
    ws["ready_ts"] = _now()
    return ws


def release_shared(task):
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict) or ws.get("mode") != "shared":
        return ws
    root = ws.get("workspace_root")
    path = ws.get("path")
    if root and path:
        _lease_clear(root, path, ws)
    ws["write_roots"] = []
    if ws.get("state") == "ready":
        ws["state"] = "released"
    ws["policy"] = _policy("shared", [], write_lock=False)
    return ws


def _extract_tar_bytes(data, dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        for m in tf.getmembers():
            name = str(m.name or "").replace("\\", "/")
            while name.startswith("./"):
                name = name[2:]
            if not name or name == ".":
                continue
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if name.startswith("/") or any(p == ".." for p in parts):
                raise _err(f"unsafe path in archive: {m.name}")
            target = dest.joinpath(*parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif m.issym():
                link = str(m.linkname or "")
                if os.path.isabs(link) or ".." in Path(link).parts:
                    raise _err(f"symlink escapes in archive: {m.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(str(target)):
                    if os.path.islink(str(target)):
                        os.unlink(str(target))
                    else:
                        raise _err(f"archive path conflict: {m.name}")
                os.symlink(link, str(target))
            elif m.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.path.islink(str(target)):
                    raise _err(f"archive path symlink conflict: {m.name}")
                src = tf.extractfile(m)
                if src is None:
                    continue
                with open(str(target), "wb") as f:
                    f.write(src.read())
            elif m.islnk():
                raise _err(f"hardlink not allowed in archive: {m.name}")


def _export_commit(repo, ref, dest):
    sha = _resolve_commit(repo, ref)
    p = _git_bytes(repo, "archive", "--format=tar", sha)
    if p.returncode != 0:
        detail = ((p.stderr or b"").decode("utf-8", "replace").strip().splitlines() or [""])[0]
        raise _err(f"git archive failed: {detail[:200]}")
    _extract_tar_bytes(p.stdout, dest)
    return sha


def _validate_patch_paths(diff_text):
    for line in str(diff_text or "").splitlines():
        if not line.startswith("diff --git "):
            continue
        rest = line[len("diff --git "):].strip()
        pieces = rest.split(" ")
        if len(pieces) < 2:
            raise _err("unsafe snapshot diff header")
        for raw in pieces[:2]:
            p = raw.strip('"')
            if p.startswith(("a/", "b/")):
                p = p[2:]
            if (not p or p.startswith("/") or "\\" in p or "\x00" in p
                    or ".." in Path(p).parts or p.startswith(".git/")):
                raise _err("unsafe path in snapshot diff (path traversal or .git)")


def _apply_patch(dest, diff_text):
    if not str(diff_text or "").strip():
        return
    _validate_patch_paths(diff_text)
    try:
        p = subprocess.run([_git_bin(), "apply", "--whitespace=nowarn", "-"],
                           cwd=str(dest), input=diff_text, capture_output=True, text=True,
                           timeout=60, env=_git_env())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise _err(f"git apply failed: {e}")
    if p.returncode != 0:
        detail = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[0]
        raise _err(f"snapshot diff apply failed: {detail[:240]}")


def _chmod_readonly(root):
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(str(root), topdown=False, followlinks=False):
        dp = Path(dirpath)
        for fn in filenames:
            p = dp / fn
            try:
                st = p.lstat()
                if stat.S_ISREG(st.st_mode):
                    os.chmod(str(p), 0o444)
            except OSError:
                pass
        for dn in dirnames:
            p = dp / dn
            try:
                st = p.lstat()
                if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                    os.chmod(str(p), 0o555)
            except OSError:
                pass
    try:
        os.chmod(str(root), 0o555)
    except OSError:
        pass


def _chmod_writable(root):
    root = Path(root)
    try:
        os.chmod(str(root), 0o700)
    except OSError:
        pass
    for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, followlinks=False):
        dp = Path(dirpath)
        try:
            os.chmod(str(dp), 0o700)
        except OSError:
            pass
        for dn in list(dirnames):
            p = dp / dn
            if p.is_symlink():
                dirnames.remove(dn)


def _load_snapshot(snapshot):
    if isinstance(snapshot, (str, os.PathLike)):
        p = Path(os.path.expanduser(str(snapshot)))
        if p.is_dir():
            return {"source_dir": str(p)}
        if p.is_symlink():
            raise _err("snapshot path must not be a symlink")
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise _err(f"cannot read snapshot: {e}")
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot is None:
        return None
    raise _err("invalid snapshot")


def _create_readonly(ws, root, repo_root, snapshot, commit, base_ref, report_dir):
    path = None
    try:
        path = _workspace_path_for_new(root, ws["project_id"], ws["id"])
    except WorkspaceError as e:
        ws["state"] = "blocked"
        ws["last_error"] = str(e)
        raise
    try:
        snap = _load_snapshot(snapshot)
        source_desc = None
        repo = None
        raw_repo = repo_root or (snap.get("cwd") if isinstance(snap, dict) else None)
        if raw_repo:
            rpath = Path(os.path.expanduser(str(raw_repo)))
            if rpath.is_symlink():
                raise _err("repo_root must not be a symlink")
            if rpath.is_dir():
                repo = _git_toplevel(rpath)
        if repo:
            ws["repo_root"] = str(repo)
            ws["git_common_dir"] = _common_dir(repo)
        copy_src = None
        if snap and snap.get("source_dir"):
            copy_src = _existing_dir(snap["source_dir"])
        rp = _prepare_report_dir(ws, root, report_dir, repo, path, copy_src)
        os.mkdir(str(path), 0o700)
        if copy_src:
            shutil.copytree(str(copy_src), str(path), dirs_exist_ok=True, symlinks=True)
            source_desc = str(copy_src)
        else:
            diff_text = str(snap.get("diff") or "") if isinstance(snap, dict) else ""
            start_head = snap.get("start_head") if isinstance(snap, dict) else None
            done_head = snap.get("done_head") if isinstance(snap, dict) else None
            chosen_commit = commit or (snap.get("commit") if isinstance(snap, dict) else None)
            if diff_text:
                base = start_head
                if base:
                    if not repo:
                        raise _err("snapshot start_head requires a git repository")
                    ws["base_sha"] = _export_commit(repo, base, path)
                _apply_patch(path, diff_text)
                source_desc = ((snap.get("snapshot_id") if isinstance(snap, dict) else None) or
                               (f"r{snap.get('gen')}" if isinstance(snap, dict) and snap.get("gen") else "snapshot"))
                if done_head and not ws.get("base_sha"):
                    ws["base_sha"] = done_head
            elif chosen_commit or done_head or start_head or base_ref:
                if not repo:
                    raise _err("readonly commit/snapshot export requires a git repository")
                ref = chosen_commit or done_head or base_ref or start_head
                ws["base_sha"] = _export_commit(repo, ref, path)
                source_desc = str(ref)
            else:
                raise _err("readonly mode requires snapshot or commit")
        _write_readonly_marker(path, ws)
        _chmod_readonly(path)
        ws["path"] = str(path)
        ws["report_dir"] = str(rp)
        ws["write_roots"] = [str(rp)]
        ws["policy"] = _policy("readonly", ws["write_roots"], source_write_allowed=False,
                               report_dir=str(rp), readonly_source=str(path))
        ws["review_snapshot_id"] = source_desc
        ws["state"] = "ready"
        ws["ready_ts"] = _now()
        return ws
    except WorkspaceError as e:
        if path is not None and os.path.lexists(str(path)):
            ws["path"] = str(path)
        return _block(ws, str(e))
    except Exception as e:
        return _block(ws, f"readonly export failed: {e}")


def _path_in_root(root, raw):
    try:
        rootp = Path(root)
        rawp = Path(os.path.expanduser(str(raw)))
        if rawp.is_absolute():
            try:
                rel = rawp.relative_to(rootp)
            except ValueError:
                root_r = Path(os.path.realpath(str(rootp)))
                raw_r = Path(os.path.realpath(str(rawp)))
                return root_r == raw_r or root_r in raw_r.parents
        else:
            rel = rawp
            rawp = rootp / rawp
        if not rel.parts or any(p in ("..", ".") for p in rel.parts):
            return False
        cur = rootp
        for part in rel.parts:
            cur = cur / part
            if os.path.islink(str(cur)):
                return False
        root_r = os.path.realpath(str(rootp))
        raw_r = os.path.realpath(str(rawp))
        return raw_r == root_r or raw_r.startswith(root_r + os.sep)
    except (OSError, ValueError):
        return False


def can_write(task, path, session_id=None, generation=None):
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict):
        return False
    if generation is not None:
        try:
            if _positive_int(generation, "generation") != int(ws.get("generation") or 1):
                return False
        except WorkspaceError:
            return False
    if session_id is not None and ws.get("session_id") and str(session_id) != str(ws.get("session_id")):
        return False
    if ws.get("state") != "ready":
        return False
    if ws.get("mode") == "shared":
        root = ws.get("workspace_root")
        path0 = ws.get("path")
        if not root or not path0:
            return False
        l_state, lease = _lease_read_state(root, path0)
        if l_state != "ok" or not _lease_matches(lease, ws):
            return False
    for root in ws.get("write_roots") or []:
        if _path_in_root(root, path):
            return True
    return False


def require_write(task, path, session_id=None, generation=None):
    if not can_write(task, path, session_id, generation):
        raise _err("write rejected: path outside workspace write_roots or stale/expired workspace")
    return True


def reassign_workspace(task, owner, session_id, process_checker=None):
    """改派执行权：旧进程仍存活时阻止；成功则递增 generation，旧会话旧代次失效。"""
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict):
        raise _err("no workspace")
    old_session = ws.get("session_id") or ""
    if process_checker and old_session:
        try:
            alive = bool(process_checker(old_session))
        except Exception:
            alive = True
        if alive:
            ws["last_error"] = "old session process is still alive; stop it before reassigning"
            ws["reassign_blocked"] = True
            return ws

    def _apply():
        old_gen = int(ws.get("generation") or 1)
        ws["generation"] = old_gen + 1
        ws["previous_session_id"] = old_session
        ws["owner"] = owner or ""
        ws["session_id"] = session_id or ""
        ws["reassigned_ts"] = _now()
        ws["reassign_blocked"] = False

    root = ws.get("workspace_root")
    path = ws.get("path")
    if ws.get("mode") == "shared" and ws.get("state") == "ready" and root and path:
        with _file_lock(root, f"shared-{_shared_key(path)}"):
            l_state, lease = _lease_read_state(root, path)
            if l_state == "corrupt":
                ws["last_error"] = "corrupted shared write lease; fail-closed, manual cleanup required"
                ws["reassign_blocked"] = True
                return ws
            if l_state == "ok" and not _lease_matches(lease, ws):
                ws["last_error"] = "shared write lease held by another workspace"
                ws["reassign_blocked"] = True
                return ws
            _apply()
            _lease_write(root, path, ws, {"owner": ws.get("owner") or "", "acquired_ts": _now()})
        return ws
    _apply()
    return ws


def write_report(task, rel_path, content, session_id=None, generation=None):
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict) or ws.get("mode") != "readonly":
        raise _err("report can only be written for readonly workspaces")
    if generation is not None and _positive_int(generation, "generation") != int(ws.get("generation") or 1):
        raise _err("stale generation")
    if session_id is not None and ws.get("session_id") and str(session_id) != str(ws.get("session_id")):
        raise _err("write rejected: wrong session")
    if ws.get("state") != "ready":
        raise _err("readonly workspace is not ready")
    report = ws.get("report_dir")
    if not report:
        raise _err("missing report_dir")
    if ws.get("repo_root") and _paths_overlap(report, ws["repo_root"]):
        raise _err("report_dir overlaps original repository")
    if ws.get("path") and _paths_overlap(report, ws["path"]):
        raise _err("report_dir overlaps readonly source")
    raw = str(rel_path or "").replace("\\", "/")
    parts = raw.split("/")
    if not raw or raw.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise _err("unsafe report path")
    parts = [_seg(p, "report path segment") for p in parts]
    if parts[-1] == _REPORT_MARKER:
        raise _err("reserved report filename")
    dfd = _report_dir_fd(report)
    cur = dfd
    try:
        marker = _read_report_marker(dfd)
        if not _marker_matches(marker, ws):
            raise _err("report_dir binding marker mismatch or missing")
        for part in parts[:-1]:
            try:
                nxt = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                              | getattr(os, "O_NOFOLLOW", 0), dir_fd=cur)
            except FileNotFoundError:
                try:
                    os.mkdir(part, 0o700, dir_fd=cur)
                except FileExistsError:
                    pass
                try:
                    nxt = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                  | getattr(os, "O_NOFOLLOW", 0), dir_fd=cur)
                except OSError:
                    raise _err("report subdirectory is a symlink or not a directory")
            except OSError:
                raise _err("report subdirectory is a symlink or not a directory")
            if cur != dfd:
                os.close(cur)
                cur = dfd
            cur = nxt
        try:
            fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=cur)
        except OSError as e:
            raise _err(f"report file must not be a symlink or invalid: {e}")
        data = content if isinstance(content, (bytes, bytearray)) else str(content).encode("utf-8")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return Path(report) / Path(*parts)
    finally:
        if cur != dfd:
            try:
                os.close(cur)
            except OSError:
                pass
        try:
            os.close(dfd)
        except OSError:
            pass


def _archive_info(ws, root):
    mode = ws.get("mode")
    info = {"dirty_files": [], "untracked_files": [], "unmerged_commits": [],
            "conflict_files": [], "merge_in_progress": False, "available": False,
            "status_error": ""}
    path = ws.get("path")
    if mode in ("worktree", "shared"):
        if not path or os.path.islink(path) or not os.path.isdir(path):
            info["status_error"] = "workspace path missing or invalid"
            return info
        st = _status_info(path)
        if not st.get("available"):
            if mode == "shared" and not _is_git_repo(path):
                info["available"] = True
                info["git_status"] = "not_a_git_repository"
                return info
            info["status_error"] = "cannot read workspace git status"
            return info
        info["available"] = True
        info["dirty_files"] = sorted(set(st.get("staged", []) + st.get("unstaged", []) +
                                         st.get("unmerged", []) + st.get("conflict", [])))
        info["untracked_files"] = list(st.get("untracked", []))
        info["conflict_files"] = list(st.get("conflict", []))
        info["merge_in_progress"] = _merge_in_progress(path)
        if mode == "worktree":
            info["unmerged_commits"] = _unmerged_commits(
                path, ws.get("target_ref"), ws.get("base_sha"))
        info["has_unmerged_commits"] = bool(info["unmerged_commits"])
    if mode == "readonly":
        report = ws.get("report_dir")
        if not report or os.path.islink(report) or not os.path.isdir(report):
            info["status_error"] = "report_dir missing or invalid"
            return info
        try:
            dfd = _report_dir_fd(report)
            try:
                marker = _read_report_marker(dfd)
            finally:
                os.close(dfd)
        except (OSError, WorkspaceError):
            info["status_error"] = "cannot read report_dir binding marker"
            return info
        if not _marker_matches(marker, ws):
            info["status_error"] = "report_dir binding marker mismatch"
            return info
        src = ws.get("path")
        if not src or os.path.islink(src) or not os.path.isdir(src):
            info["status_error"] = "readonly source missing or invalid"
            return info
        src_marker = _read_readonly_marker(src)
        if not _marker_matches(src_marker, ws, kind="thub-readonly"):
            info["status_error"] = "readonly source instance marker mismatch or missing"
            return info
        info["available"] = True
        info["readonly_source"] = src
        info["report_dir"] = report
    if not mode:
        info["status_error"] = "unknown workspace mode"
    return info


def archive_workspace(task, snapshot_id=None, reason="", tasks=None, generation=None):
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict):
        raise _err("no workspace")
    if generation is not None and _positive_int(generation, "generation") != int(ws.get("generation") or 1):
        raise _err("stale generation")
    root = ws.get("workspace_root")
    info = _archive_info(ws, root)
    if snapshot_id is not None:
        sids = ws.setdefault("snapshot_ids", [])
        if snapshot_id not in sids:
            sids.append(snapshot_id)
        ws["last_snapshot"] = snapshot_id
    elif ws.get("snapshot_ids"):
        ws["last_snapshot"] = ws["snapshot_ids"][-1]
    ws["archive_info"] = info
    ws["archive_reason"] = str(reason or "")
    ws["archived_ts"] = _now()
    ws["archive_instance_id"] = ws.get("instance_id")
    ws["state"] = "archived"
    if ws.get("mode") == "shared":
        path = ws.get("path")
        if root and path:
            l_state, _lease = _lease_read_state(root, path)
            if l_state == "corrupt":
                ws["last_error"] = "corrupted shared write lease; fail-closed, manual cleanup required"
            else:
                _lease_clear(root, path, ws)
            ws["write_roots"] = []
            # 释放后自动唤醒下一个等待同一目录的任务（若调用方传入任务列表）
            if tasks:
                norm = os.path.realpath(str(path))
                for other in tasks:
                    ow = other.get("workspace") if isinstance(other, dict) else None
                    if not isinstance(ow, dict) or ow is ws:
                        continue
                    if (ow.get("mode") == "shared" and ow.get("state") == "waiting"
                            and ow.get("path") and os.path.realpath(str(ow.get("path"))) == norm):
                        with _file_lock(root, f"shared-{_shared_key(path)}"):
                            st2, lease2 = _lease_read_state(root, path)
                            if st2 != "missing":
                                break
                            _lease_write(root, path, ow, {"owner": ow.get("owner") or "",
                                                          "acquired_ts": _now()})
                        ow["state"] = "ready"
                        ow["waiting_for"] = None
                        ow["write_roots"] = [str(path)]
                        ow["policy"] = _policy("shared", ow["write_roots"], write_lock=True)
                        ow["promoted_ts"] = _now()
                        other["workspace"] = ow
                        break
    return ws


def cleanup_workspace(task, confirm=False, process_checker=None, generation=None,
                      instance_id=None):
    """归档后的单独清理操作：必须 confirm is True；核对 instance_id；有未交付修改/读取失败时阻止。"""
    ws = task.get("workspace") if isinstance(task, dict) else None
    result = {"ok": False, "status": "refused", "error": "", "workspace": ws}
    if not isinstance(ws, dict):
        result["error"] = "no workspace"
        return result
    if generation is not None:
        try:
            if _positive_int(generation, "generation") != int(ws.get("generation") or 1):
                result["error"] = "stale generation"
                return result
        except WorkspaceError as e:
            result["error"] = str(e)
            return result
    if confirm is not True:
        result["error"] = "explicit confirm=True (boolean) is required for cleanup"
        return result
    if ws.get("state") != "archived":
        result["error"] = "archive the workspace before cleanup"
        return result
    inst = ws.get("instance_id")
    arch_inst = ws.get("archive_instance_id")
    if not isinstance(inst, str) or not inst or not isinstance(arch_inst, str) or arch_inst != inst:
        ws["cleanup_blocked"] = True
        ws["last_error"] = "workspace instance_id missing or mismatch; cleanup blocked"
        result.update({"status": "blocked", "error": ws["last_error"]})
        return result
    if instance_id is not None and str(instance_id) != inst:
        ws["cleanup_blocked"] = True
        ws["last_error"] = "stale instance_id; cleanup blocked"
        result.update({"status": "blocked", "error": ws["last_error"]})
        return result
    session = ws.get("session_id") or ""
    if process_checker and session:
        try:
            if process_checker(session):
                ws["cleanup_blocked"] = True
                ws["last_error"] = "writer session still alive; stop it before cleanup"
                result.update({"status": "blocked", "error": ws["last_error"]})
                return result
        except Exception:
            ws["cleanup_blocked"] = True
            ws["last_error"] = "cannot verify writer process state"
            result.update({"status": "blocked", "error": ws["last_error"]})
            return result
    root = ws.get("workspace_root") or ""
    info = _archive_info(ws, root)
    if info.get("status_error"):
        ws["cleanup_blocked"] = True
        ws["cleanup_dirty"] = info
        ws["last_error"] = "status read failed; cleanup blocked: " + info["status_error"]
        result.update({"status": "blocked", "error": ws["last_error"], "info": info})
        return result
    dirty = (info.get("dirty_files") or info.get("untracked_files") or
             info.get("unmerged_commits") or info.get("conflict_files") or
             info.get("merge_in_progress"))
    if dirty:
        ws["cleanup_blocked"] = True
        ws["cleanup_dirty"] = info
        ws["last_error"] = "workspace has undelivered changes; cleanup blocked and preserved"
        result.update({"status": "blocked", "error": ws["last_error"], "info": info})
        return result
    mode = ws.get("mode")
    path = ws.get("path") or ""
    try:
        if mode == "worktree":
            repo = ws.get("repo_root") or ""
            if not repo or os.path.islink(repo) or not os.path.isdir(repo):
                raise _err("repository root missing or invalid")
            if path and os.path.lexists(path):
                if os.path.islink(path):
                    raise _err("worktree path became a symlink")
                if not _path_in_root(root, path):
                    raise _err("worktree path escapes workspace_root")
                ok_id, id_err = _verify_worktree_identity(ws)
                if not ok_id:
                    raise _err("workspace identity mismatch: " + id_err)
                r = _git(repo, "worktree", "remove", str(path))
                if r.returncode != 0:
                    ws["cleanup_blocked"] = True
                    ws["last_error"] = f"worktree remove failed: {(r.stderr or r.stdout).strip()[:200]}"
                    result.update({"status": "blocked", "error": ws["last_error"]})
                    return result
                ws["path_removed"] = True
        elif mode == "readonly":
            if path and os.path.lexists(path):
                if os.path.islink(path):
                    raise _err("readonly source path became a symlink")
                if not _path_in_root(root, path):
                    raise _err("readonly source path escapes workspace_root")
                if not _marker_matches(_read_readonly_marker(path), ws, kind="thub-readonly"):
                    raise _err("readonly source instance marker mismatch or missing")
                _chmod_writable(path)
                if os.path.isdir(path):
                    shutil.rmtree(path)
                ws["path_removed"] = True
        elif mode == "shared":
            # 共享原目录绝不自动删除；只释放占用
            ws["path_removed"] = False
        else:
            raise _err("unknown workspace mode")
        ws["cleaned_ts"] = _now()
        ws["cleanup_blocked"] = False
        ws["cleanup_result"] = "cleaned"
        result.update({"ok": True, "status": "cleaned", "error": ""})
        return result
    except (OSError, WorkspaceError) as e:
        ws["cleanup_blocked"] = True
        ws["last_error"] = str(e)[:300]
        result.update({"status": "blocked", "error": ws["last_error"]})
        return result


def recover_workspace(task, process_checker=None):
    """重启恢复：核对 git worktree list / 路径 / 分支 / 合并状态，不重置 HEAD，不删除现场。"""
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict):
        return ws
    action = "ok"
    detail = ""
    mode = ws.get("mode")
    state = ws.get("state")
    path = ws.get("path") or ""
    root = ws.get("workspace_root") or ""
    if state == "archived":
        ws["recovery"] = {"action": "archived", "ts": _now()}
        return ws
    if mode == "worktree":
        repo = ws.get("repo_root") or ""
        common = ws.get("git_common_dir") or ""
        if not repo or os.path.islink(repo) or not os.path.isdir(repo) or not _is_git_repo(repo):
            _block(ws, "recovery failed: repository missing or invalid")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        try:
            actual_top = _git_toplevel(repo)
            actual_common = _common_dir(repo)
            stored_common = ws.get("git_common_dir") or ""
            if actual_top is None or (stored_common and actual_common and
                                      os.path.realpath(str(actual_common)) != os.path.realpath(str(stored_common))):
                _block(ws, "recovery failed: repository identity mismatch")
                ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
                return ws
            if os.path.realpath(str(actual_top)) != os.path.realpath(str(repo)):
                _block(ws, "recovery failed: repository root mismatch")
                ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
                return ws
        except WorkspaceError:
            _block(ws, "recovery failed: repository identity mismatch")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        path_exists = bool(path) and os.path.exists(path)
        branch = ws.get("branch") or ""
        br_exists = bool(branch) and _branch_exists(repo, branch)
        try:
            entry = _worktree_entry(repo, path) if path_exists else None
        except WorkspaceError as e:
            _block(ws, "recovery failed: " + str(e))
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        if state == "preparing":
            if path_exists and br_exists and entry and entry.get("branch") == f"refs/heads/{branch}":
                err = _worktree_identity(ws)
                if not err:
                    ws["state"] = "ready"
                    ws["retryable"] = False
                    ws["recovered_ts"] = _now()
                    try:
                        ws["write_roots"] = ws.get("write_roots") or _write_roots_worktree(ws, Path(root))
                        ws["policy"] = _policy("worktree", ws["write_roots"], branch=branch)
                    except WorkspaceError as e:
                        _block(ws, str(e))
                        ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
                        return ws
                    ws["head_sha"] = _head(path)
                    ws["recovery"] = {"action": "recovered_ready", "ts": _now(), "head": ws["head_sha"]}
                    return ws
                _block(ws, f"recovery mismatch: {err}")
                ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
                return ws
            if not path_exists and not br_exists:
                ws["state"] = "preparing"
                ws["retryable"] = True
                ws["recovery"] = {"action": "retryable", "ts": _now()}
                return ws
            _block(ws, "recovery mismatch: path/branch partially exist or identity mismatch")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        # ready / running / conflict 等工作区
        if os.path.islink(path):
            _block(ws, "recovery failed: workspace path is a symlink")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        if not path_exists or not entry:
            _block(ws, "recovery failed: workspace path or worktree registration missing (needs human)")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        if _merge_in_progress(path) or state == "conflict" or ws.get("merge_conflicts"):
            _block(ws, "recovery failed: unfinished merge/conflict needs human")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        err = _worktree_identity(ws)
        if err:
            _block(ws, f"recovery identity mismatch: {err}")
            ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
            return ws
        head = _head(path)
        ws["head_sha"] = head  # 保留正常推进后的 HEAD，绝不重置到初始提交
        alive = None
        if process_checker and ws.get("session_id"):
            try:
                alive = bool(process_checker(ws["session_id"]))
            except Exception:
                alive = None
        ws["recovered_ts"] = _now()
        ws["recovery"] = {"action": "ok", "ts": _now(), "head": head, "session_alive": alive}
        return ws
    # shared / readonly
    if not path or os.path.islink(path) or not os.path.isdir(path):
        _block(ws, "recovery failed: workspace directory missing")
        ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
        return ws
    if mode == "shared":
        norm = os.path.realpath(path)
        with _file_lock(root, f"shared-{_shared_key(path)}"):
            l_state, lease = _lease_read_state(root, path)
            if l_state == "corrupt":
                _block(ws, "recovery failed: corrupted shared write lease; fail-closed")
                ws["recovery"] = {"action": "needs_human", "ts": _now(), "error": ws["last_error"]}
                return ws
            if state == "waiting":
                if l_state == "missing":
                    _lease_write(root, path, ws, {"owner": ws.get("owner") or "", "acquired_ts": _now()})
                    ws["state"] = "ready"
                    ws["waiting_for"] = None
                    ws["write_roots"] = [str(path)]
                    ws["policy"] = _policy("shared", ws["write_roots"], write_lock=True)
                    action = "promoted_ready"
                else:
                    ws["waiting_for"] = lease.get("workspace_id")
                    action = "waiting"
            elif state == "ready":
                if l_state == "ok" and not _lease_matches(lease, ws):
                    ws["state"] = "waiting"
                    ws["waiting_for"] = lease.get("workspace_id")
                    ws["write_roots"] = []
                    action = "waiting"
                elif l_state == "missing":
                    _lease_write(root, path, ws, {"owner": ws.get("owner") or "", "acquired_ts": _now()})
                    action = "lease_restored"
    elif mode == "readonly":
        if not ws.get("report_dir") or not os.path.isdir(ws["report_dir"]):
            ws["last_error"] = "recovery warning: report_dir missing"
            detail = ws["last_error"]
    ws["recovered_ts"] = _now()
    ws["recovery"] = {"action": action, "ts": _now(), "head": _head(path) if _is_git_repo(path) else ""}
    if detail:
        ws["recovery"]["warning"] = detail
    return ws


def recover_tasks(tasks, process_checker=None):
    out = []
    for task in tasks or []:
        if isinstance(task, dict) and isinstance(task.get("workspace"), dict):
            out.append(recover_workspace(task, process_checker=process_checker))
    return out


def retry_workspace(task, process_checker=None):
    """幂等重试 preparing 且目录/分支均不存在的 worktree 创建。"""
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict) or ws.get("mode") != "worktree":
        raise _err("not a worktree workspace")
    if ws.get("state") != "preparing":
        raise _err("retry only allowed for preparing workspace")
    root = Path(ws.get("workspace_root") or "")
    repo = ws.get("repo_root") or ""
    common = ws.get("git_common_dir") or _common_dir(repo)
    branch = ws.get("branch") or ""
    path = ws.get("path") or ""
    base_sha = ws.get("base_sha") or ""
    if not root or not repo or not branch or not path or not base_sha:
        return _block(ws, "retry failed: incomplete workspace plan")
    if os.path.lexists(path) or _branch_exists(repo, branch):
        if os.path.exists(path) and _branch_exists(repo, branch):
            recovered = recover_workspace(task, process_checker)
            return recovered
        return _block(ws, "retry failed: branch or path already exists with mismatched state")
    with _repo_lock(root, common):
        if os.path.lexists(path) or _branch_exists(repo, branch):
            return _block(ws, "retry failed: concurrent creation detected")
        r = _git(repo, "worktree", "add", "-b", branch, path, base_sha)
        if r.returncode != 0:
            detail = ((r.stderr or r.stdout or "").strip().splitlines() or [""])[0]
            return _block(ws, f"retry worktree add failed: {detail[:300]}")
        err = _worktree_identity(ws)
        if err:
            return _block(ws, err)
        try:
            ws["write_roots"] = _write_roots_worktree(ws, root)
        except WorkspaceError as e:
            return _block(ws, str(e))
        ws["policy"] = _policy("worktree", ws["write_roots"], branch=branch, base_sha=base_sha)
        ws["state"] = "ready"
        ws["retryable"] = False
        ws["ready_ts"] = _now()
        ws["head_sha"] = _head(path)
        return ws


def _verify_worktree_identity(ws):
    """合并/自动提交前核验仓库、工作区路径、分支与 HEAD 身份。返回 (ok, error)。"""
    repo = ws.get("repo_root") or ""
    path = ws.get("path") or ""
    root = ws.get("workspace_root") or ""
    branch = ws.get("branch") or ""
    if not repo or os.path.islink(repo) or not os.path.isdir(repo):
        return False, "repository root missing or invalid"
    if not branch:
        return False, "workspace branch missing"
    if not path or os.path.islink(path) or not os.path.isdir(path):
        return False, "worktree path missing or invalid"
    if root and not _path_in_root(root, path):
        return False, "worktree path escapes workspace_root"
    top = _git_toplevel(path)
    if not top or os.path.realpath(str(top)) != os.path.realpath(path):
        return False, "worktree path is not its own git worktree"
    cur_common = _common_dir(path)
    stored_common = ws.get("git_common_dir") or _common_dir(repo)
    if (not cur_common or not stored_common
            or os.path.realpath(cur_common) != os.path.realpath(stored_common)):
        return False, "git common dir mismatch"
    repo_common = _common_dir(repo)
    if not repo_common or os.path.realpath(repo_common) != os.path.realpath(cur_common):
        return False, "repository identity mismatch"
    if _current_branch(path) != branch:
        return False, "worktree branch mismatch"
    head = _head(path)
    if not head:
        return False, "cannot read source HEAD"
    try:
        entry = _worktree_entry(repo, path)
    except WorkspaceError as e:
        return False, str(e)
    if not entry:
        return False, "worktree is not registered in repository"
    if entry.get("detached") or entry.get("branch") != f"refs/heads/{branch}":
        return False, "registered worktree branch mismatch"
    if entry.get("head") and entry.get("head") != head:
        return False, "registered worktree HEAD mismatch"
    if _branch_head(repo, branch) != head:
        return False, "branch HEAD mismatch"
    return True, ""


def preflight_merge(task, target_ref):
    ws = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(ws, dict) or ws.get("mode") != "worktree":
        raise _err("merge requires a worktree workspace")
    if not target_ref:
        raise _err("target_ref required")
    ok, err = _verify_worktree_identity(ws)
    if not ok:
        raise _err("preflight refused: " + err)
    repo = ws.get("repo_root") or ""
    target_sha = _resolve_commit(repo, target_ref)
    source_sha = _head(ws.get("path") or "")
    if not source_sha:
        raise _err("cannot read source HEAD")
    ws["merge_preflight"] = {
        "workspace_id": ws.get("id"),
        "instance_id": ws.get("instance_id"),
        "generation": int(ws.get("generation") or 1),
        "target_ref": str(target_ref),
        "target_sha": target_sha,
        "source_sha": source_sha,
        "source_branch": ws.get("branch"),
        "ts": _now(),
    }
    ws["target_ref"] = str(target_ref)
    ws["last_error"] = ""
    return ws


def _conflict_files(path):
    p = _git(path, "diff", "--name-only", "--diff-filter=U", "-z")
    if p.returncode != 0:
        return []
    return sorted({x for x in p.stdout.split("\0") if x})


def merge_workspace(task, target_ref=None, *, approved=False, accepted=False,
                    expected_target_sha=None, include_uncommitted=False):
    """人工批准后把 worktree 分支预合并到独立集成目录，冲突保留双方并转人工。"""
    ws = task.get("workspace") if isinstance(task, dict) else None
    result = {"ok": False, "status": "refused", "error": "", "conflicts": [],
              "integration_path": None, "commit": None, "workspace": ws}
    if not isinstance(ws, dict) or ws.get("mode") != "worktree":
        result["error"] = "merge requires a worktree workspace"
        return result
    if approved is not True:
        ws["last_error"] = "human approval (approved=True) required before merge"
        result["error"] = ws["last_error"]
        return result
    if accepted is not True:
        ws["last_error"] = "workspace delivery must be explicitly accepted (accepted=True) before merge"
        result["error"] = ws["last_error"]
        return result
    if include_uncommitted is not True and include_uncommitted is not False:
        ws["last_error"] = "include_uncommitted must be boolean True or False (string values rejected)"
        result["error"] = ws["last_error"]
        return result
    target_ref = target_ref or ws.get("target_ref")
    if not target_ref:
        result["error"] = "target_ref required"
        return result
    target_ref = str(target_ref)
    repo = ws.get("repo_root") or ""
    path = ws.get("path") or ""
    root = Path(ws.get("workspace_root") or "")
    if ws.get("state") == "conflict":
        result.update({"status": "conflict", "conflicts": list(ws.get("merge_conflicts") or []),
                       "integration_path": ws.get("merge_integration_path"),
                       "error": "unresolved merge conflict; needs human"})
        return result
    pre = ws.get("merge_preflight")
    if not isinstance(pre, dict) or not pre.get("source_sha") or not pre.get("target_sha"):
        ws["last_error"] = "preflight_merge required before merge (source/target SHA binding)"
        result.update({"status": "preflight_required", "error": ws["last_error"]})
        return result
    if (str(pre.get("workspace_id") or "") != str(ws.get("id") or "")
            or str(pre.get("instance_id") or "") != str(ws.get("instance_id") or "")
            or not ws.get("instance_id")
            or int(pre.get("generation") or 0) != int(ws.get("generation") or 1)
            or str(pre.get("target_ref") or "") != target_ref
            or str(pre.get("source_branch") or "") != str(ws.get("branch") or "")):
        ws["last_error"] = "merge preflight binding mismatch; re-preflight required"
        result.update({"status": "preflight_stale", "error": ws["last_error"]})
        return result
    ok, err = _verify_worktree_identity(ws)
    if not ok:
        ws["last_error"] = "workspace identity mismatch: " + err
        result.update({"status": "identity_mismatch", "error": ws["last_error"]})
        return result
    try:
        target_sha = _resolve_commit(repo, target_ref)
    except WorkspaceError as e:
        result["error"] = str(e)
        return result
    if str(pre.get("target_sha")) != target_sha:
        ws["last_error"] = "target branch moved; re-preflight required"
        result.update({"status": "target_moved", "error": ws["last_error"]})
        return result
    if expected_target_sha is not None and str(expected_target_sha) != target_sha:
        ws["last_error"] = "target branch moved; re-preflight required"
        result.update({"status": "target_moved", "error": ws["last_error"]})
        return result
    source_sha = _head(path)
    if not source_sha or source_sha != str(pre.get("source_sha")):
        ws["last_error"] = "source branch moved since preflight; re-preflight required"
        result.update({"status": "source_moved", "error": ws["last_error"]})
        return result
    sym = _git(repo, "rev-parse", "--symbolic-full-name", target_ref)
    full_ref = sym.stdout.strip() if sym.returncode == 0 else ""
    if not full_ref.startswith("refs/heads/"):
        result["error"] = "target_ref must be a local branch (not detached commit)"
        return result
    if _branch_head(repo, full_ref[len("refs/heads/"):]) != target_sha:
        ws["last_error"] = "target branch moved; re-preflight required"
        result.update({"status": "target_moved", "error": ws["last_error"]})
        return result

    def _target_checked_out():
        for e in _worktree_entries(repo):
            if e.get("branch") == full_ref:
                return str(e.get("path") or "")
        return ""

    try:
        owner_path = _target_checked_out()
    except WorkspaceError as e:
        ws["last_error"] = "cannot verify target checkout state; merge blocked: " + str(e)
        result.update({"status": "blocked", "error": ws["last_error"]})
        return result
    if owner_path:
        ws["last_error"] = "target branch is checked out by a worktree; manual merge required"
        result.update({"ok": False, "status": "needs_human", "manual_merge": True,
                       "reason": "target_checked_out", "target_ref": target_ref,
                       "target_sha": target_sha, "checked_out_path": owner_path,
                       "error": ws["last_error"]})
        return result
    if _merge_in_progress(path):
        ws["state"] = "conflict"
        result.update({"status": "conflict", "error": "workspace has unfinished merge"})
        return result
    st = _status_info(path)
    if not st.get("available"):
        ws["last_error"] = "cannot read workspace git status; merge blocked"
        result.update({"status": "blocked", "error": ws["last_error"]})
        return result
    if st.get("dirty") or st.get("unmerged"):
        if include_uncommitted is not True:
            ws["last_error"] = "uncommitted changes present; commit or explicitly include_uncommitted"
            result.update({"status": "dirty", "error": ws["last_error"],
                           "info": _archive_info(ws, root)})
            return result
        if st.get("unmerged"):
            ws["last_error"] = "unresolved conflicts in workspace"
            result.update({"status": "conflict", "error": ws["last_error"]})
            return result
        # 先验仓库/分支/工作区身份，再 add/commit，避免对错误工作区反向暂存
        ok, err = _verify_worktree_identity(ws)
        if not ok:
            ws["last_error"] = "workspace identity mismatch before commit: " + err
            result.update({"status": "identity_mismatch", "error": ws["last_error"]})
            return result
        if _head(path) != source_sha:
            ws["last_error"] = "source branch moved before commit; re-preflight required"
            result.update({"status": "source_moved", "error": ws["last_error"]})
            return result
        r_add = _git(path, "add", "-A")
        if r_add.returncode != 0:
            result["error"] = "git add failed: " + (r_add.stderr or r_add.stdout).strip()[:200]
            return result
        r_commit = _git(path, "commit", "-m", f"thub: delivery for {ws.get('id')}")
        new_head = _head(path)
        if r_commit.returncode != 0 and new_head == source_sha:
            detail = (r_commit.stderr or r_commit.stdout or "").strip()
            if "nothing to commit" not in detail:
                result["error"] = f"commit uncommitted changes failed: {detail[:200]}"
                return result
        if new_head and new_head != source_sha:
            parent = _git(path, "rev-parse", "--verify", f"{new_head}^")
            if parent.returncode != 0 or parent.stdout.strip() != source_sha:
                ws["last_error"] = "unexpected source commit during include_uncommitted"
                result.update({"status": "identity_mismatch", "error": ws["last_error"]})
                return result
            ws["merged_uncommitted_commit"] = new_head
            ws["merge_uncommitted_previous_source_sha"] = pre.get("source_sha")
            ws["last_error"] = ("uncommitted changes committed as delivery commit; "
                                "re-preflight required to bind new source SHA")
            result.update({"ok": False, "status": "preflight_required", "commit": new_head,
                           "error": ws["last_error"], "workspace": ws})
            return result
        elif not new_head:
            result["error"] = "cannot read source HEAD after commit"
            return result
    ok, err = _verify_worktree_identity(ws)
    if not ok:
        ws["last_error"] = "workspace identity mismatch after commit: " + err
        result.update({"status": "identity_mismatch", "error": ws["last_error"]})
        return result
    source_sha = _head(path)
    if source_sha != str(ws["merge_preflight"].get("source_sha")):
        ws["last_error"] = "source branch moved; re-preflight required"
        result.update({"status": "source_moved", "error": ws["last_error"]})
        return result
    integration_id = f"{ws['id']}-integration-{secrets.token_hex(3)}"
    try:
        integration_path = _workspace_path_for_new(root, ws.get("project_id") or "p", integration_id)
    except WorkspaceError as e:
        result["error"] = str(e)
        return result
    common = ws.get("git_common_dir") or _common_dir(repo)
    with _repo_lock(root, common):
        try:
            owner_path = _target_checked_out()
        except WorkspaceError as e:
            ws["last_error"] = "cannot verify target checkout state; merge blocked: " + str(e)
            result.update({"status": "blocked", "error": ws["last_error"]})
            return result
        if owner_path:
            ws["last_error"] = "target branch is checked out by a worktree; manual merge required"
            result.update({"ok": False, "status": "needs_human", "manual_merge": True,
                           "reason": "target_checked_out", "target_ref": target_ref,
                           "target_sha": target_sha, "checked_out_path": owner_path,
                           "error": ws["last_error"]})
            return result
        r_add = _git(repo, "worktree", "add", "--detach", str(integration_path), target_sha)
        if r_add.returncode != 0:
            detail = ((r_add.stderr or r_add.stdout or "").strip().splitlines() or [""])[0]
            result["error"] = f"integration worktree add failed: {detail[:200]}"
            return result
        r_merge = _git(str(integration_path), "merge", "--no-ff", "--no-edit", source_sha)
        if r_merge.returncode != 0:
            conflicts = _conflict_files(integration_path)
            if conflicts:
                ws["state"] = "conflict"
                ws["merge_conflicts"] = conflicts
                ws["merge_integration_path"] = str(integration_path)
                ws["last_error"] = "merge conflict: " + ", ".join(conflicts[:5])
                result.update({"ok": False, "status": "conflict", "conflicts": conflicts,
                               "integration_path": str(integration_path),
                               "error": ws["last_error"], "workspace": ws})
                return result
            detail = ((r_merge.stderr or r_merge.stdout or "").strip().splitlines() or [""])[0]
            ws["merge_integration_path"] = str(integration_path)
            ws["last_error"] = f"merge failed: {detail[:200]}"
            result.update({"status": "failed", "integration_path": str(integration_path),
                           "error": ws["last_error"]})
            return result
        merge_sha = _head(integration_path)
        try:
            checked_now = _target_checked_out()
        except WorkspaceError as e:
            ws["last_error"] = "cannot verify target checkout state; merge blocked: " + str(e)
            result.update({"status": "blocked", "error": ws["last_error"],
                           "integration_path": str(integration_path)})
            return result
        if checked_now:
            rem = _git(repo, "worktree", "remove", str(integration_path))
            ws["last_error"] = "target branch became checked out; manual merge required"
            result.update({"ok": False, "status": "needs_human", "manual_merge": True,
                           "reason": "target_checked_out", "target_ref": target_ref,
                           "target_sha": target_sha, "commit": merge_sha,
                           "error": ws["last_error"]})
            return result
        upd = _git(repo, "update-ref", full_ref, merge_sha, target_sha)
        if upd.returncode != 0:
            ws["last_error"] = "target branch moved; re-preflight required"
            result.update({"status": "target_moved", "error": ws["last_error"],
                           "integration_path": str(integration_path)})
            return result
        ws["merge_result"] = {"target_ref": target_ref, "target_sha": merge_sha,
                              "old_target_sha": target_sha, "source_sha": source_sha,
                              "ts": _now()}
        ws["merged_commit"] = merge_sha
        ws["merged_ts"] = _now()
        ws["state"] = "merged"
        ws["last_error"] = ""
        ws["merge_conflicts"] = []
        ws["merge_preflight"] = {}
        rem = _git(repo, "worktree", "remove", str(integration_path))
        if rem.returncode == 0:
            ws["merge_integration_path"] = None
        else:
            ws["merge_integration_path"] = str(integration_path)
        result.update({"ok": True, "status": "merged", "commit": merge_sha,
                       "integration_path": ws.get("merge_integration_path"),
                       "error": "", "workspace": ws})
        return result

# ---------- v2.13.0 启动配方只读预览（严禁执行任何命令） ----------
RECIPES_FILENAME = ".thub-recipes.json"
RECIPES_MAX_BYTES = 64 * 1024
RECIPE_KINDS = ("deps", "service", "check", "custom")


def _recipe_inside(path, base):
    try:
        p = os.path.normpath(str(path))
        b = os.path.normpath(str(base))
        return p == b or p.startswith(b + os.sep)
    except (OSError, ValueError):
        return False


def _recipe_cwd(raw, workdir_abs, workdir_real):
    if raw is None or raw == "":
        return workdir_abs
    if not isinstance(raw, str):
        raise _err("invalid recipe cwd")
    s = raw.strip()
    if not s or len(s) > 1024 or "\x00" in s or any(ord(ch) < 32 for ch in s):
        raise _err("invalid recipe cwd")
    if s.startswith("~"):
        raise _err("recipe cwd escapes workdir")
    cand = os.path.normpath(s if os.path.isabs(s) else os.path.join(workdir_abs, s))
    if not _recipe_inside(cand, workdir_abs):
        raise _err("recipe cwd escapes workdir")
    try:
        real = os.path.realpath(cand)
    except (OSError, ValueError):
        raise _err("invalid recipe cwd")
    if not _recipe_inside(real, workdir_real):
        raise _err("recipe cwd escapes workdir via symlink")
    return cand


def _recipe_has_rm_rf(command):
    for m in re.finditer(r"(?<![\w.-])rm\s+([^;&|()\n]+)", str(command or ""), re.I):
        recursive = force = False
        for tok in re.split(r"\s+", m.group(1).strip()):
            if not tok or not tok.startswith("-"):
                break
            low = tok.lower()
            if low == "--recursive":
                recursive = True
            elif low == "--force":
                force = True
            elif low.startswith("--"):
                continue
            else:
                letters = low[1:]
                if "r" in letters:
                    recursive = True
                if "f" in letters:
                    force = True
        if recursive and force:
            return True
    return False


def _recipe_command_path_escape(command, workdir_abs, workdir_real):
    cmd = str(command or "")
    for m in re.finditer(r"(?<![\w:./-])(/[^\s\"'`;|&()<>]*)", cmd):
        raw = m.group(1).rstrip(",:")
        if not raw:
            continue
        cand = os.path.normpath(raw)
        try:
            real = os.path.realpath(cand)
        except (OSError, ValueError):
            real = cand
        if _recipe_inside(cand, workdir_abs) and _recipe_inside(real, workdir_real):
            continue
        return True
    for m in re.finditer(r"(?:^|[\s='\"(@])(~/[^\s\"'`;|&()<>]*)", cmd):
        try:
            cand = os.path.normpath(os.path.expanduser(m.group(1)))
            real = os.path.realpath(cand)
        except (OSError, ValueError):
            return True
        if _recipe_inside(cand, workdir_abs) and _recipe_inside(real, workdir_real):
            continue
        return True
    # 相对路径向上越界（../ 或 a/../../b）
    if re.search(r"(?:^|[\s='\"(@])(?:[^\s'\"()]*/)?\.\.(?:/|$|[\s'\"();|&])", cmd):
        return True
    return False


def _recipe_command_risks(command, workdir_abs, workdir_real):
    cmd = str(command or "")
    out = []
    if re.search(r"(?<![\w-])sudo(?![\w-])", cmd, re.I):
        out.append("sudo")
    if _recipe_has_rm_rf(cmd):
        out.append("rm -rf")
    if re.search(
            r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:sudo\s+)?"
            r"(?:(?:[^\s|'\"`;()&<>]+/)?env\s+)?"
            r"(?:[^\s|'\"`;()&<>]+/)?(?:ba|z|da|k)?sh\b",
            cmd, re.I):
        out.append("curl|sh")
    if re.search(r"\bchmod\s+(?:-[A-Za-z]+\s+)*(?:0?777|a\+rwx|ugo\+rwx)\b", cmd, re.I):
        out.append("chmod 777")
    if _recipe_command_path_escape(cmd, workdir_abs, workdir_real):
        out.append("absolute_path_escape")
    return out


def _read_recipes_bytes(path):
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        if getattr(e, "errno", None) in (errno.ELOOP, errno.EMLINK):
            raise _err("recipes file must not be a symlink")
        raise _err(f"cannot read recipes: {e}")
    try:
        try:
            st = os.fstat(fd)
        except OSError as e:
            raise _err(f"cannot stat recipes: {e}")
        if not stat.S_ISREG(st.st_mode):
            raise _err("recipes path is not a regular file")
        if st.st_size > RECIPES_MAX_BYTES:
            raise _err("recipes file too large (>64KB)")
        chunks = []
        total = 0
        while True:
            b = os.read(fd, 8192)
            if not b:
                break
            total += len(b)
            if total > RECIPES_MAX_BYTES:
                raise _err("recipes file too large (>64KB)")
            chunks.append(b)
        return b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _parse_recipes_json(raw, workdir_abs, workdir_real):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _err("invalid recipes JSON: not UTF-8")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise _err("invalid recipes JSON")
    if isinstance(data, dict):
        if "recipes" not in data:
            raise _err("invalid recipes structure: missing recipes")
        items = data.get("recipes")
    elif isinstance(data, list):
        items = data
    else:
        raise _err("invalid recipes structure: expected object with recipes list")
    if not isinstance(items, list):
        raise _err("invalid recipes structure: recipes must be a list")
    out = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise _err(f"invalid recipe #{idx + 1}: expected object")
        name = item.get("name")
        if (not isinstance(name, str) or not name.strip() or len(name.strip()) > 128
                or any(ord(ch) < 32 for ch in name)):
            raise _err(f"invalid recipe #{idx + 1}: name required")
        name = name.strip()
        kind = item.get("kind")
        if not isinstance(kind, str) or kind.strip().lower() not in RECIPE_KINDS:
            raise _err(f"invalid recipe {name}: kind must be one of {', '.join(RECIPE_KINDS)}")
        kind = kind.strip().lower()
        desc = item.get("description", "")
        if desc is None:
            desc = ""
        if not isinstance(desc, str):
            raise _err(f"invalid recipe {name}: description must be string")
        if len(desc) > 4000 or "\x00" in desc:
            raise _err(f"invalid recipe {name}: description invalid")
        cwd = _recipe_cwd(item.get("cwd"), workdir_abs, workdir_real)
        raw_cmds = item.get("commands")
        if not isinstance(raw_cmds, list):
            raise _err(f"invalid recipe {name}: commands must be a list of strings")
        commands = []
        for c in raw_cmds:
            if not isinstance(c, str) or not c.strip() or len(c) > 8192 or "\x00" in c:
                raise _err(f"invalid recipe {name}: command must be non-empty string")
            commands.append(c)
        risks = []
        for c in commands:
            for r in _recipe_command_risks(c, workdir_abs, workdir_real):
                if r not in risks:
                    risks.append(r)
        out.append({
            "name": name,
            "kind": kind,
            "description": desc,
            "cwd": cwd,
            "commands": commands,
            "risks": risks,
            "preview_only": True,
        })
    return out


def load_recipes_preview(workdir, recipe_file=None):
    """只读解析声明式启动配方（绝不执行任何命令）。

    默认读取 <workdir>/.thub-recipes.json；也可显式指定 recipe_file（如 state/worktree-recipes.json）。
    返回 {"ok": True, "recipes": [...], "preview_only": True}；缺文件视为无配方。
    软链、超过 64KB、损坏 JSON、非法结构、cwd 越界一律 fail-closed 抛 WorkspaceError。
    """
    if not isinstance(workdir, (str, os.PathLike)):
        raise _err("workdir required")
    wd_raw = str(workdir)
    if not wd_raw.strip() or "\x00" in wd_raw or len(wd_raw) > 4096:
        raise _err("invalid workdir")
    try:
        wst = os.lstat(wd_raw)
    except OSError:
        raise _err("workdir missing or invalid")
    if stat.S_ISLNK(wst.st_mode) or not stat.S_ISDIR(wst.st_mode):
        raise _err("workdir must be a real directory (not symlink)")
    workdir_abs = os.path.normpath(os.path.abspath(wd_raw))
    try:
        workdir_real = os.path.realpath(workdir_abs)
    except (OSError, ValueError):
        raise _err("invalid workdir")
    if recipe_file is not None:
        if not isinstance(recipe_file, (str, os.PathLike)):
            raise _err("invalid recipe_file")
        rf = str(recipe_file)
        if not rf.strip() or "\x00" in rf or len(rf) > 4096:
            raise _err("invalid recipe_file")
        path = Path(rf)
    else:
        path = Path(workdir_abs) / RECIPES_FILENAME
    raw = _read_recipes_bytes(path)
    if raw is None:
        return {"ok": True, "recipes": [], "preview_only": True}
    recipes = _parse_recipes_json(raw, workdir_abs, workdir_real)
    return {"ok": True, "recipes": recipes, "preview_only": True}


def save_tasks_atomic(path, tasks):
    """原子写回任务记录（workspace 随 task 保存）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = tasks if isinstance(tasks, dict) else {"items": list(tasks or [])}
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
