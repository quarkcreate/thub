#!/usr/bin/env python3
"""C5 v2.4 性能与内存基线工具（独立、仅标准库）。

采集可复现 JSON 基线：
1. 模块冷导入耗时、CLI --help 启动耗时（独立子进程实测）；
2. 模拟轮询/切换场景的 capture-pane 调用计数（注入 capture 回调，不依赖真实 tmux）；
3. 当前进程 RSS 内存（KB/MB，兼容 macOS 与 Linux）；
4. hub / ui.py / ui.html 及 hub*.py 的代码行数与字节数；
5. compare(baseline, current, max_mem_pct=20.0) 检测内存增长 > 阈值、
   capture-pane 次数增加、启动耗时退化，返回结构化告警；
6. CLI --output / --compare：严格校验路径，拒绝 symlink，0600 原子写盘。

任何配置/路径/数据/子进程异常一律 fail-closed 抛 BenchError，不猜测成功。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import resource
import secrets
import stat
import statistics
import subprocess
import sys
import time
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_RUNS = 3
DEFAULT_MODULE = "hubstate"
DEFAULT_SESSIONS = 6
DEFAULT_POLL_CYCLES = 3
DEFAULT_SWITCHES = 4
DEFAULT_MAX_MEM_PCT = 20.0
DEFAULT_MAX_STARTUP_PCT = 20.0
DEFAULT_TIMEOUT = 30.0
MAX_RUNS = 20
MAX_TIMEOUT = 300.0
MAX_JSON_BYTES = 8 * 1024 * 1024
CORE_CODE_FILES = ("hub", "ui.py", "ui.html")

_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
_SYSTEM_SYMLINK_OK = {"/var", "/tmp", "/etc"}


class BenchError(RuntimeError):
    """性能基线采集/比较/读写的统一错误；调用方必须 fail-closed。"""


def _err(msg):
    return BenchError(str(msg))


def _positive_int(value, label, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _err(f"invalid {label}")
    if maximum is not None and value > maximum:
        raise _err(f"invalid {label}: too large")
    return value


def _nonneg_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _err(f"invalid {label}")
    f = float(value)
    if not math.isfinite(f) or f < 0:
        raise _err(f"invalid {label}")
    return f


def _validate_timeout(timeout):
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise _err("invalid timeout")
    t = float(timeout)
    if not math.isfinite(t) or t <= 0 or t > MAX_TIMEOUT:
        raise _err("invalid timeout")
    return t


def _child_env(extra=None):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


# ---------- 1) 启动耗时 ----------

_IMPORT_PROBE = (
    "import importlib, json, sys, time\n"
    "sys.path.insert(0, sys.argv[2])\n"
    "t0 = time.perf_counter()\n"
    "importlib.import_module(sys.argv[1])\n"
    "ms = (time.perf_counter() - t0) * 1000.0\n"
    "print(json.dumps({'ms': ms}))\n"
)


def _stats(samples, runs):
    vals = [round(float(x), 3) for x in samples]
    return {
        "runs": runs,
        "median_ms": round(float(statistics.median(vals)), 3),
        "min_ms": round(float(min(vals)), 3),
        "max_ms": round(float(max(vals)), 3),
    }


def measure_module_import(module=DEFAULT_MODULE, runs=DEFAULT_RUNS, *, root=None,
                          python=None, timeout=DEFAULT_TIMEOUT, env=None):
    """在独立冷子进程中导入指定模块并测量 import 耗时（毫秒）。"""
    if not isinstance(module, str) or not _MODULE_RE.fullmatch(module):
        raise _err(f"invalid module name: {module!r}")
    runs = _positive_int(runs, "runs", MAX_RUNS)
    timeout = _validate_timeout(timeout)
    root_path = Path(os.path.abspath(str(root if root is not None else Path(__file__).parent)))
    if not root_path.is_dir():
        raise _err("root directory missing")
    py = python or sys.executable
    samples = []
    total_samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        try:
            p = subprocess.run(
                [py, "-c", _IMPORT_PROBE, module, str(root_path)],
                cwd=str(root_path), shell=False, capture_output=True, text=True,
                timeout=timeout, env=_child_env(env),
            )
        except subprocess.TimeoutExpired:
            raise _err(f"cold import of {module} timed out after {timeout}s")
        except OSError as e:
            raise _err(f"cannot start python for cold import: {e}")
        total_ms = (time.perf_counter() - t0) * 1000.0
        if p.returncode != 0:
            detail = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[0]
            raise _err(f"cold import of {module} failed: {detail[:200]}")
        try:
            data = json.loads((p.stdout or "").strip().splitlines()[-1])
            ms = float(data["ms"])
        except (ValueError, KeyError, TypeError, IndexError):
            raise _err(f"cold import of {module} produced invalid probe output")
        if not math.isfinite(ms) or ms < 0:
            raise _err(f"cold import of {module} produced invalid duration")
        samples.append(ms)
        total_samples.append(total_ms)
    out = _stats(samples, runs)
    out.update({"module": module, "median_total_ms": round(float(statistics.median(total_samples)), 3)})
    return out


def measure_cli_help(hub_path=None, runs=DEFAULT_RUNS, *, python=None, cwd=None,
                     timeout=DEFAULT_TIMEOUT, env=None):
    """在独立冷子进程中运行 `<python> hub --help` 并测量端到端启动耗时。"""
    runs = _positive_int(runs, "runs", MAX_RUNS)
    timeout = _validate_timeout(timeout)
    root_path = Path(os.path.abspath(str(cwd if cwd is not None else Path(__file__).parent)))
    hp = Path(os.path.abspath(str(hub_path if hub_path is not None else root_path / "hub")))
    if not hp.is_file():
        raise _err("hub CLI file missing")
    py = python or sys.executable
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        try:
            p = subprocess.run(
                [py, str(hp), "--help"],
                cwd=str(root_path), shell=False, capture_output=True, text=True,
                timeout=timeout, env=_child_env(env),
            )
        except subprocess.TimeoutExpired:
            raise _err(f"CLI help timed out after {timeout}s")
        except OSError as e:
            raise _err(f"cannot start CLI help: {e}")
        ms = (time.perf_counter() - t0) * 1000.0
        if p.returncode != 0:
            detail = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[0]
            raise _err(f"hub --help failed (exit {p.returncode}): {detail[:200]}")
        samples.append(ms)
    out = _stats(samples, runs)
    out["command"] = "hub --help"
    return out


def measure_startup(*, modules=(DEFAULT_MODULE,), runs=DEFAULT_RUNS, root=None,
                    hub_path=None, python=None, timeout=DEFAULT_TIMEOUT, env=None):
    """采集模块冷导入与 CLI 帮助启动耗时。"""
    if isinstance(modules, str):
        modules = (modules,)
    if not isinstance(modules, (list, tuple)) or not modules:
        raise _err("modules must be a non-empty list")
    imports = {}
    for mod in modules:
        imports[mod] = measure_module_import(
            mod, runs, root=root, python=python, timeout=timeout, env=env)
    cli = measure_cli_help(
        hub_path=hub_path, runs=runs, python=python, cwd=root, timeout=timeout, env=env)
    return {"module_imports": imports, "cli_help": cli}


# ---------- 2) capture-pane 调用计数 ----------

def simulate_capture_scenario(capture_fn, *, sessions=DEFAULT_SESSIONS,
                              poll_cycles=DEFAULT_POLL_CYCLES,
                              switches=DEFAULT_SWITCHES):
    """模拟后台轮询 + 切换视图场景，统计 capture-pane 调用次数。

    capture_fn(name) 是被计数的抓屏调用（真实环境可注入 tmux capture-pane 包装，
    测试/基线可注入轻量回调）；本模块不直接启动 tmux。
    """
    if not callable(capture_fn):
        raise _err("capture_fn must be callable")
    sessions = _positive_int(sessions, "sessions", 1000)
    poll_cycles = _positive_int(poll_cycles, "poll_cycles", 10000)
    if isinstance(switches, bool) or not isinstance(switches, int) or switches < 0 \
            or switches > 10000:
        raise _err("invalid switches")
    names = [f"s{i}" for i in range(sessions)]
    calls = 0
    poll_calls = 0
    switch_calls = 0

    def capture(name):
        nonlocal calls
        calls += 1
        try:
            return capture_fn(name)
        except Exception as e:
            raise _err(f"capture_fn failed for {name}: {e}")

    for cycle in range(poll_cycles):
        for name in names:
            capture(name)
            poll_calls += 1
    for i in range(switches):
        capture(names[(i + 1) % sessions])
        switch_calls += 1
    return {
        "scenario": "poll_switch",
        "sessions": sessions,
        "poll_cycles": poll_cycles,
        "switches": switches,
        "poll_calls": poll_calls,
        "switch_calls": switch_calls,
        "capture_pane_calls": calls,
    }


# ---------- 3) RSS 内存 ----------

def parse_statm_kb(text, page_size):
    """解析 Linux /proc/self/statm 的 resident 页数并换算为 KB。"""
    if page_size is None or isinstance(page_size, bool) or not isinstance(page_size, int) \
            or page_size <= 0:
        raise _err("invalid page_size")
    parts = str(text or "").split()
    if len(parts) < 2:
        raise _err("invalid statm content")
    try:
        pages = int(parts[1])
    except ValueError:
        raise _err("invalid statm content")
    if pages < 0:
        raise _err("invalid statm content")
    return (pages * page_size) // 1024


def parse_ru_maxrss_kb(value, platform):
    """将 resource.ru_maxrss 换算为 KB：macOS 返回字节，Linux 返回 KB。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise _err("invalid ru_maxrss")
    if platform == "darwin":
        return int(round(float(value) / 1024.0))
    return int(round(float(value)))


def read_rss_kb():
    """读取当前进程 RSS（KB）；Linux 优先 /proc/self/statm，macOS 用 ru_maxrss。"""
    platform = sys.platform
    if platform.startswith("linux"):
        try:
            text = Path("/proc/self/statm").read_text(encoding="utf-8")
            return parse_statm_kb(text, os.sysconf("SC_PAGE_SIZE"))
        except (OSError, ValueError) as e:
            # 回退到 ru_maxrss（Linux 单位为 KB）
            try:
                ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            except (OSError, ValueError) as e2:
                raise _err(f"cannot read RSS: {e2}")
            return parse_ru_maxrss_kb(ru, platform)
    try:
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (OSError, ValueError) as e:
        raise _err(f"cannot read RSS: {e}")
    return parse_ru_maxrss_kb(ru, platform)


def read_rss():
    """返回当前进程 RSS：{rss_kb, rss_mb, method}。"""
    kb = read_rss_kb()
    if kb < 0:
        raise _err("invalid RSS value")
    method = "ru_maxrss" if sys.platform == "darwin" or not sys.platform.startswith("linux") \
        else "proc_statm_or_ru_maxrss"
    return {"rss_kb": int(kb), "rss_mb": round(kb / 1024.0, 3), "method": method}


# ---------- 4) 代码体量 ----------

def _safe_text_read(path):
    p = Path(path)
    try:
        st = os.lstat(str(p))
    except OSError as e:
        raise _err(f"code file missing or unreadable: {p.name}: {e}")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise _err(f"code path must be a regular non-symlink file: {p.name}")
    try:
        raw = p.read_bytes()
        return raw.decode("utf-8", "replace"), len(raw)
    except OSError as e:
        raise _err(f"cannot read code file {p.name}: {e}")


def collect_code_size(root=None):
    """统计 hub / ui.py / ui.html 及所有 hub*.py 的行数与字节数。"""
    root_path = Path(os.path.abspath(str(root if root is not None else Path(__file__).parent)))
    try:
        rst = os.lstat(str(root_path))
    except OSError as e:
        raise _err(f"root directory missing: {e}")
    if stat.S_ISLNK(rst.st_mode) or not stat.S_ISDIR(rst.st_mode):
        raise _err("root must be a real directory")
    names = list(CORE_CODE_FILES)
    try:
        hub_pys = sorted(p.name for p in root_path.iterdir()
                         if p.name.startswith("hub") and p.name.endswith(".py")
                         and p.name not in names)
    except OSError as e:
        raise _err(f"cannot list root directory: {e}")
    for n in hub_pys:
        names.append(n)
    files = {}
    total_lines = 0
    total_bytes = 0
    for name in names:
        text, size = _safe_text_read(root_path / name)
        lines = len(text.splitlines())
        files[name] = {"lines": lines, "bytes": size}
        total_lines += lines
        total_bytes += size
    return {"files": files, "total_lines": total_lines, "total_bytes": total_bytes}


# ---------- 采集基线 ----------

def _stub_capture(_name):
    return ""


def collect_baseline(root=None, *, module=DEFAULT_MODULE, runs=DEFAULT_RUNS,
                     sessions=DEFAULT_SESSIONS, poll_cycles=DEFAULT_POLL_CYCLES,
                     switches=DEFAULT_SWITCHES, capture_fn=None, timeout=DEFAULT_TIMEOUT,
                     hub_path=None, python=None, env=None):
    """采集一份可复现 JSON 基线（schema=1）。"""
    root_path = Path(os.path.abspath(str(root if root is not None else Path(__file__).parent)))
    startup = measure_startup(modules=(module,), runs=runs, root=root_path,
                              hub_path=hub_path, python=python, timeout=timeout, env=env)
    capture = simulate_capture_scenario(
        capture_fn if capture_fn is not None else _stub_capture,
        sessions=sessions, poll_cycles=poll_cycles, switches=switches)
    memory = read_rss()
    code_size = collect_code_size(root_path)
    return {
        "schema": SCHEMA_VERSION,
        "startup": startup,
        "capture": capture,
        "memory": memory,
        "code_size": code_size,
    }


# ---------- 5) 对比告警 ----------

def _metric_number(data, path, label="metric"):
    cur = data
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            raise _err(f"invalid baseline/current: missing {path}")
        cur = cur[key]
    if isinstance(cur, bool) or not isinstance(cur, (int, float)):
        raise _err(f"invalid {label} {path}")
    f = float(cur)
    if not math.isfinite(f) or f < 0:
        raise _err(f"invalid {label} {path}")
    return f


def compare(baseline, current, max_mem_pct=DEFAULT_MAX_MEM_PCT,
            max_startup_pct=DEFAULT_MAX_STARTUP_PCT):
    """对比两份基线，返回结构化告警（内存增长 > max_mem_pct、抓屏增加、启动退化）。"""
    if not isinstance(baseline, dict) or not isinstance(current, dict):
        raise _err("baseline/current must be JSON objects")
    mem_pct = _nonneg_number(max_mem_pct, "max_mem_pct")
    start_pct = _nonneg_number(max_startup_pct, "max_startup_pct")
    alerts = []
    metrics = {}

    base_mem = _metric_number(baseline, "memory.rss_kb", "baseline")
    cur_mem = _metric_number(current, "memory.rss_kb", "current")
    if base_mem > 0:
        mem_growth = (cur_mem - base_mem) / base_mem * 100.0
    elif cur_mem > 0:
        mem_growth = float("inf")
    else:
        mem_growth = 0.0
    metrics["memory"] = {
        "baseline_kb": base_mem, "current_kb": cur_mem,
        "delta_kb": cur_mem - base_mem,
        "growth_pct": None if not math.isfinite(mem_growth) else round(mem_growth, 2),
        "threshold_pct": mem_pct,
    }
    if mem_growth > mem_pct:
        pct_txt = "N/A" if not math.isfinite(mem_growth) else f"{mem_growth:.1f}%"
        alerts.append({
            "type": "memory_growth",
            "severity": "warning",
            "metric": "memory.rss_kb",
            "baseline": base_mem,
            "current": cur_mem,
            "delta": cur_mem - base_mem,
            "percent": None if not math.isfinite(mem_growth) else round(mem_growth, 2),
            "threshold_pct": mem_pct,
            "message": f"RSS 内存增长 {pct_txt} 超过阈值 {mem_pct}%",
        })

    base_cap = _metric_number(baseline, "capture.capture_pane_calls", "baseline")
    cur_cap = _metric_number(current, "capture.capture_pane_calls", "current")
    metrics["capture"] = {
        "baseline_calls": int(base_cap), "current_calls": int(cur_cap),
        "delta_calls": int(cur_cap - base_cap),
    }
    if cur_cap > base_cap:
        alerts.append({
            "type": "capture_increase",
            "severity": "warning",
            "metric": "capture.capture_pane_calls",
            "baseline": int(base_cap),
            "current": int(cur_cap),
            "delta": int(cur_cap - base_cap),
            "message": f"capture-pane 调用次数增加：{int(base_cap)} -> {int(cur_cap)}",
        })

    startup_metrics = {}
    base_startup = baseline.get("startup")
    cur_startup = current.get("startup")
    if not isinstance(base_startup, dict) or not isinstance(cur_startup, dict):
        raise _err("invalid baseline/current: missing startup object")

    def _check_startup(name, b_val, c_val):
        startup_metrics[name] = {"baseline_ms": b_val, "current_ms": c_val,
                                 "threshold_pct": start_pct}
        if b_val > 0:
            pct = (c_val - b_val) / b_val * 100.0
        elif c_val > 0:
            pct = float("inf")
        else:
            pct = 0.0
        startup_metrics[name]["delta_pct"] = None if not math.isfinite(pct) else round(pct, 2)
        if pct > start_pct:
            pct_txt = "N/A" if not math.isfinite(pct) else f"{pct:.1f}%"
            alerts.append({
                "type": "startup_regression",
                "severity": "warning",
                "metric": f"startup.{name}.median_ms",
                "baseline": b_val,
                "current": c_val,
                "delta": round(c_val - b_val, 3),
                "percent": None if not math.isfinite(pct) else round(pct, 2),
                "threshold_pct": start_pct,
                "message": f"启动耗时退化 {pct_txt} 超过阈值 {start_pct}% ({name})",
            })

    has_cli = isinstance(base_startup.get("cli_help"), dict) or isinstance(
        cur_startup.get("cli_help"), dict)
    if has_cli:
        b_cli = _metric_number(base_startup, "cli_help.median_ms", "baseline")
        c_cli = _metric_number(cur_startup, "cli_help.median_ms", "current")
        _check_startup("cli_help", b_cli, c_cli)
    base_mods = base_startup.get("module_imports")
    cur_mods = cur_startup.get("module_imports")
    if base_mods is not None or cur_mods is not None:
        if not isinstance(base_mods, dict) or not isinstance(cur_mods, dict):
            raise _err("invalid baseline/current: module_imports must be object")
        for mod in sorted(base_mods):
            b = _metric_number(base_mods, f"{mod}.median_ms", "baseline")
            if mod not in cur_mods:
                raise _err(f"current missing startup.module_imports.{mod}")
            c = _metric_number(cur_mods, f"{mod}.median_ms", "current")
            _check_startup(f"module_imports.{mod}", b, c)
    if not startup_metrics:
        raise _err("invalid baseline/current: no startup metrics to compare")
    metrics["startup"] = startup_metrics
    return {"ok": len(alerts) == 0, "alerts": alerts, "metrics": metrics}


# ---------- 6) 路径安全与原子写 ----------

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


def validate_output_path(path):
    """严格校验输出路径：非空、无 .. 遍历/控制字符、非 symlink、最终须普通文件或不存在。"""
    if path is None or str(path) == "":
        raise _err("output path required")
    raw = str(path)
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise _err("invalid output path")
    if ".." in Path(raw).parts:
        raise _err("output path must not contain ..")
    p = Path(os.path.abspath(raw))
    if p == Path(p.anchor) or p.name in ("", ".", ".."):
        raise _err("invalid output path")
    _check_no_symlink(p)
    try:
        st = os.lstat(str(p))
    except FileNotFoundError:
        st = None
    except OSError as e:
        raise _err(f"cannot inspect output path: {e}")
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise _err("output path must be a regular file or not exist")
    parent = p.parent
    if not parent.is_dir():
        raise _err("output parent directory missing")
    if os.path.islink(str(parent)):
        raise _err("output parent must not be a symlink")
    return p


def _open_parent_dir(p, create=False):
    _check_no_symlink(p)
    parent = p.parent
    if create:
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise _err(f"cannot create output directory: {e}")
    _check_no_symlink(parent)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dfd = os.open(str(parent), flags)
    except OSError as e:
        raise _err(f"cannot open output directory: {e}")
    return dfd


def write_json_secure(path, data):
    """0600 原子写 JSON：dir_fd + O_NOFOLLOW + O_EXCL 临时文件 + fsync 文件/目录 + replace。"""
    p = validate_output_path(path)
    name = p.name
    dfd = _open_parent_dir(p, create=False)
    tmpname = None
    try:
        if os.path.lexists(str(p)):
            try:
                st = os.lstat(str(p))
            except OSError as e:
                raise _err(f"cannot inspect output path: {e}")
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise _err("output path must be a regular file")
        for _ in range(16):
            cand = "." + name + "." + secrets.token_hex(8) + ".tmp"
            try:
                fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dfd)
                tmpname = cand
                break
            except FileExistsError:
                continue
        else:
            raise _err("cannot allocate temp output file")
        try:
            os.fchmod(fd, 0o600)
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            view = memoryview(payload)
            while view:
                n = os.write(fd, view)
                if n <= 0:
                    raise _err("short write")
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmpname, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        tmpname = None
        os.fsync(dfd)
    except BenchError:
        raise
    except OSError as e:
        raise _err(f"cannot write output file: {e}")
    finally:
        if tmpname is not None:
            try:
                os.unlink(tmpname, dir_fd=dfd)
            except OSError:
                pass
        try:
            os.close(dfd)
        except OSError:
            pass
    return p


def read_json_secure(path, label="baseline"):
    """严格路径读取 JSON（拒绝 symlink/目录/过大/损坏 JSON）。"""
    if path is None or str(path) == "":
        raise _err(f"{label} path required")
    raw = str(path)
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise _err(f"invalid {label} path")
    if ".." in Path(raw).parts:
        raise _err(f"{label} path must not contain ..")
    p = Path(os.path.abspath(raw))
    _check_no_symlink(p)
    try:
        st = os.lstat(str(p))
    except OSError as e:
        raise _err(f"{label} missing or unreadable: {e}")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise _err(f"{label} must be a regular non-symlink file")
    if st.st_size > MAX_JSON_BYTES:
        raise _err(f"{label} file too large")
    dfd = _open_parent_dir(p, create=False)
    fd = None
    try:
        try:
            fd = os.open(p.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dfd)
        except OSError as e:
            raise _err(f"{label} open failed: {e}")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_JSON_BYTES:
                raise _err(f"{label} file too large")
        raw_bytes = b"".join(chunks)
    except BenchError:
        raise
    except OSError as e:
        raise _err(f"{label} read failed: {e}")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.close(dfd)
        except OSError:
            pass
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise _err(f"{label} corrupt JSON: {e}")
    if not isinstance(data, dict):
        raise _err(f"{label} must be a JSON object")
    return data


# ---------- CLI ----------

def build_parser():
    p = argparse.ArgumentParser(prog="hubbench", description="可复现性能/内存基线采集与对比")
    p.add_argument("--output", metavar="PATH", help="将 JSON 结果原子写入指定路径（0600，拒 symlink）")
    p.add_argument("--compare", metavar="BASELINE", help="读取基线 JSON 并采集当前值对比")
    p.add_argument("--max-mem-pct", type=float, default=DEFAULT_MAX_MEM_PCT,
                   help="内存增长告警阈值百分比（默认 20.0）")
    p.add_argument("--max-startup-pct", type=float, default=DEFAULT_MAX_STARTUP_PCT,
                   help="启动耗时退化告警阈值百分比（默认 20.0）")
    p.add_argument("--runs", type=int, default=DEFAULT_RUNS, help="启动测量重复次数")
    p.add_argument("--module", default=DEFAULT_MODULE, help="冷导入模块名")
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        baseline = read_json_secure(args.compare, "baseline") if args.compare else None
        current = collect_baseline(module=args.module, runs=args.runs)
        if args.compare:
            result = compare(baseline, current, max_mem_pct=args.max_mem_pct,
                             max_startup_pct=args.max_startup_pct)
            text = json.dumps(result, ensure_ascii=False, indent=2)
            if args.output:
                write_json_secure(args.output, result)
            print(text)
            return 0 if result.get("ok") else 1
        text = json.dumps(current, ensure_ascii=False, indent=2)
        if args.output:
            write_json_secure(args.output, current)
        print(text)
        return 0
    except BenchError as e:
        print(f"hubbench: error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
