"""v2.4 C5：性能与内存基线工具 hubbench.py 测试（无真实 tmux/网络访问）。"""
import contextlib
import io
import json
import math
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import util

HB = util.load_module(util.ROOT / "hubbench.py")


def make_baseline(mem=1000, cap=10, cli=100.0, mod=50.0):
    return {
        "schema": 1,
        "memory": {"rss_kb": mem, "rss_mb": round(mem / 1024.0, 3), "method": "mock"},
        "capture": {"scenario": "poll_switch", "capture_pane_calls": cap},
        "startup": {
            "cli_help": {"median_ms": cli, "min_ms": cli, "max_ms": cli, "runs": 1},
            "module_imports": {"hubstate": {"median_ms": mod, "min_ms": mod,
                                             "max_ms": mod, "runs": 1}},
        },
        "code_size": {"files": {}, "total_lines": 1, "total_bytes": 1},
    }


class BenchBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agenthub-bench-"))

    def tearDown(self):
        for dirpath, dirnames, filenames in os.walk(self.tmp, topdown=True):
            try:
                os.chmod(dirpath, 0o700)
            except OSError:
                pass
            for fn in filenames:
                try:
                    os.chmod(os.path.join(dirpath, fn), 0o600)
                except OSError:
                    pass
        util.safe_rmtree(self.tmp)

    def write_code_tree(self, name="code"):
        root = self.tmp / name
        root.mkdir()
        (root / "hub").write_text("line1\nline2\n", encoding="utf-8")
        (root / "ui.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
        (root / "ui.html").write_text("<html>\n</html>\n", encoding="utf-8")
        (root / "hubfoo.py").write_text("1\n2\n3\n4\n", encoding="utf-8")
        (root / "other.py").write_text("ignored\n", encoding="utf-8")
        return root


class StartupTest(BenchBase):
    def test_module_cold_import_measures_real_subprocess(self):
        root = self.tmp / "modroot"
        root.mkdir()
        (root / "bench_fixture_mod.py").write_text("X = 1\n", encoding="utf-8")
        res = HB.measure_module_import("bench_fixture_mod", runs=2, root=root,
                                       python=sys.executable, timeout=10)
        self.assertEqual(res["module"], "bench_fixture_mod")
        self.assertEqual(res["runs"], 2)
        for k in ("median_ms", "min_ms", "max_ms", "median_total_ms"):
            self.assertIn(k, res)
            self.assertGreaterEqual(res[k], 0)
        self.assertLessEqual(res["min_ms"], res["median_ms"])
        self.assertLessEqual(res["median_ms"], res["max_ms"])
        # 不存在的模块 fail-closed
        with self.assertRaises(HB.BenchError):
            HB.measure_module_import("no_such_module_xyz", runs=1, root=root, python=sys.executable)
        for bad_mod in ("", "a b", "../x", "a;rm", None, 123):
            with self.assertRaises(HB.BenchError):
                HB.measure_module_import(bad_mod, runs=1, root=root)
        for bad_runs in (0, -1, True, 1.5, 21, "2"):
            with self.assertRaises(HB.BenchError):
                HB.measure_module_import("bench_fixture_mod", runs=bad_runs, root=root)
        for bad_t in (0, -1, True, "5", float("nan"), float("inf"), 301):
            with self.assertRaises(HB.BenchError):
                HB.measure_module_import("bench_fixture_mod", runs=1, root=root, timeout=bad_t)

    def test_cli_help_measures_fixture_and_fails_closed(self):
        script = self.tmp / "hub"
        script.write_text("print('usage: fixture')\n", encoding="utf-8")
        res = HB.measure_cli_help(hub_path=script, runs=2, python=sys.executable,
                                  cwd=self.tmp, timeout=10)
        self.assertEqual(res["command"], "hub --help")
        self.assertEqual(res["runs"], 2)
        self.assertGreaterEqual(res["median_ms"], 0)
        self.assertLessEqual(res["min_ms"], res["max_ms"])
        bad = self.tmp / "badhub"
        bad.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
        with self.assertRaises(HB.BenchError):
            HB.measure_cli_help(hub_path=bad, runs=1, python=sys.executable, cwd=self.tmp)
        with self.assertRaises(HB.BenchError):
            HB.measure_cli_help(hub_path=self.tmp / "missing-hub", runs=1, python=sys.executable)
        with mock.patch.object(HB.subprocess, "run",
                               side_effect=HB.subprocess.TimeoutExpired(["hub"], 1)):
            with self.assertRaises(HB.BenchError):
                HB.measure_cli_help(hub_path=script, runs=1, python=sys.executable, cwd=self.tmp)
        with self.assertRaises(HB.BenchError):
            HB.measure_cli_help(hub_path=script, runs=0, python=sys.executable)

    def test_measure_startup_wraps_modules_and_cli(self):
        with mock.patch.object(HB, "measure_module_import",
                               return_value={"module": "hubstate", "median_ms": 1.0}) as mi, \
                mock.patch.object(HB, "measure_cli_help",
                                  return_value={"median_ms": 2.0}) as ch:
            out = HB.measure_startup(modules=("hubstate", "hubci"), runs=2,
                                     root=self.tmp, timeout=5)
        self.assertEqual([c.args[0] for c in mi.call_args_list], ["hubstate", "hubci"])
        self.assertEqual(ch.call_count, 1)
        self.assertEqual(out["cli_help"]["median_ms"], 2.0)
        self.assertIn("hubci", out["module_imports"])
        with self.assertRaises(HB.BenchError):
            HB.measure_startup(modules=(), runs=1)
        with self.assertRaises(HB.BenchError):
            HB.measure_startup(modules="bad", runs=1) if False else HB.measure_startup(modules=123)


class CaptureTest(unittest.TestCase):
    def test_poll_switch_scenario_counts_every_capture(self):
        seen = []

        def capture(name):
            seen.append(name)
            return f"screen-{name}"

        res = HB.simulate_capture_scenario(capture, sessions=4, poll_cycles=3, switches=2)
        self.assertEqual(res["scenario"], "poll_switch")
        self.assertEqual((res["sessions"], res["poll_cycles"], res["switches"]), (4, 3, 2))
        self.assertEqual(res["poll_calls"], 12)
        self.assertEqual(res["switch_calls"], 2)
        self.assertEqual(res["capture_pane_calls"], 14)
        self.assertEqual(len(seen), 14)
        self.assertEqual(seen[:4], ["s0", "s1", "s2", "s3"])
        # switches=0
        res0 = HB.simulate_capture_scenario(lambda n: "", sessions=2, poll_cycles=1, switches=0)
        self.assertEqual((res0["capture_pane_calls"], res0["switch_calls"]), (2, 0))

    def test_invalid_scenario_and_capture_error_fail_closed(self):
        with self.assertRaises(HB.BenchError):
            HB.simulate_capture_scenario("not callable")
        with self.assertRaises(HB.BenchError):
            HB.simulate_capture_scenario(lambda n: "", sessions=0)
        with self.assertRaises(HB.BenchError):
            HB.simulate_capture_scenario(lambda n: "", poll_cycles=0)
        with self.assertRaises(HB.BenchError):
            HB.simulate_capture_scenario(lambda n: "", switches=-1)
        with self.assertRaises(HB.BenchError):
            HB.simulate_capture_scenario(lambda n: "", switches=True)
        with self.assertRaises(HB.BenchError):
            HB.simulate_capture_scenario(lambda n: (_ for _ in ()).throw(RuntimeError("boom")))


class MemoryTest(unittest.TestCase):
    def test_parse_statm_and_ru_maxrss_cross_platform(self):
        self.assertEqual(HB.parse_statm_kb("100 25 0 0 0 0 0\n", 4096), 100)
        self.assertEqual(HB.parse_statm_kb("10 1 0", 1024), 1)
        self.assertEqual(HB.parse_statm_kb("10 3 1", 4096), 12)
        for bad in ("", "1", "1 x", "1 -2"):
            with self.assertRaises(HB.BenchError):
                HB.parse_statm_kb(bad, 4096)
        for bad_ps in (0, -1, True, None, "4096"):
            with self.assertRaises(HB.BenchError):
                HB.parse_statm_kb("1 2 0", bad_ps)
        self.assertEqual(HB.parse_ru_maxrss_kb(5 * 1024 * 1024, "darwin"), 5120)
        self.assertEqual(HB.parse_ru_maxrss_kb(2048, "linux"), 2048)
        self.assertEqual(HB.parse_ru_maxrss_kb(0, "darwin"), 0)
        for bad in (-1, True, "100", None):
            with self.assertRaises(HB.BenchError):
                HB.parse_ru_maxrss_kb(bad, "linux")

    def test_read_rss_current_process_and_platform_mock(self):
        res = HB.read_rss()
        self.assertIsInstance(res["rss_kb"], int)
        self.assertGreater(res["rss_kb"], 0)
        self.assertAlmostEqual(res["rss_mb"], round(res["rss_kb"] / 1024.0, 3), places=3)
        self.assertIn("method", res)
        with mock.patch.object(HB.sys, "platform", "darwin"), \
                mock.patch.object(HB.resource, "getrusage",
                                  return_value=SimpleNamespace(ru_maxrss=2 * 1024 * 1024)):
            self.assertEqual(HB.read_rss_kb(), 2048)
        # Linux /proc 路径读取失败时回退 ru_maxrss（KB）
        def boom(*a, **k):
            raise OSError("no proc")

        with mock.patch.object(HB.sys, "platform", "linux"), \
                mock.patch.object(HB.Path, "read_text", boom), \
                mock.patch.object(HB.resource, "getrusage",
                                  return_value=SimpleNamespace(ru_maxrss=4096)):
            self.assertEqual(HB.read_rss_kb(), 4096)


class CodeSizeTest(BenchBase):
    def test_collect_code_size_counts_core_and_hub_py(self):
        root = self.write_code_tree()
        res = HB.collect_code_size(root)
        self.assertEqual(res["files"]["hub"], {"lines": 2, "bytes": 12})
        self.assertEqual(res["files"]["ui.py"]["lines"], 3)
        self.assertEqual(res["files"]["ui.html"]["lines"], 2)
        self.assertEqual(res["files"]["hubfoo.py"]["lines"], 4)
        self.assertNotIn("other.py", res["files"])
        self.assertEqual(sorted(res["files"]), ["hub", "hubfoo.py", "ui.html", "ui.py"])
        self.assertEqual(res["total_lines"], 2 + 3 + 2 + 4)
        self.assertEqual(res["total_bytes"], sum(v["bytes"] for v in res["files"].values()))

    def test_code_size_missing_symlink_and_bad_root_fail_closed(self):
        root = self.write_code_tree()
        (root / "hub").unlink()
        with self.assertRaises(HB.BenchError):
            HB.collect_code_size(root)
        root2 = self.write_code_tree("code2")
        (root2 / "ui.html").unlink()
        (root2 / "real.html").write_text("x\n", encoding="utf-8")
        os.symlink(str(root2 / "real.html"), str(root2 / "ui.html"))
        with self.assertRaises(HB.BenchError):
            HB.collect_code_size(root2)
        link = self.tmp / "root-link"
        os.symlink(str(root2), str(link))
        with self.assertRaises(HB.BenchError):
            HB.collect_code_size(link)
        with self.assertRaises(HB.BenchError):
            HB.collect_code_size(self.tmp / "missing-root")
        # 真实仓库统计可用且包含核心文件
        real = HB.collect_code_size(util.ROOT)
        for name in ("hub", "ui.py", "ui.html", "hubstate.py", "hubbench.py"):
            self.assertIn(name, real["files"])


class CompareTest(BenchBase):
    def test_no_alerts_and_threshold_boundaries(self):
        base = make_baseline(1000, 10, 100.0, 50.0)
        same = make_baseline(1000, 10, 100.0, 50.0)
        r = HB.compare(base, same)
        self.assertTrue(r["ok"])
        self.assertEqual(r["alerts"], [])
        # 恰好 20% 不告警（要求 > 20%）
        at_limit = make_baseline(1200, 10, 120.0, 60.0)
        r = HB.compare(base, at_limit)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["alerts"], [])
        # 超过 20% 各自告警
        r = HB.compare(base, make_baseline(1201, 11, 120.1, 60.1))
        self.assertFalse(r["ok"])
        types = [a["type"] for a in r["alerts"]]
        self.assertIn("memory_growth", types)
        self.assertIn("capture_increase", types)
        self.assertEqual(types.count("startup_regression"), 2)
        mem_alert = next(a for a in r["alerts"] if a["type"] == "memory_growth")
        self.assertEqual((mem_alert["metric"], mem_alert["baseline"], mem_alert["current"]),
                         ("memory.rss_kb", 1000.0, 1201.0))
        self.assertAlmostEqual(mem_alert["percent"], 20.1, places=2)
        self.assertEqual(mem_alert["threshold_pct"], 20.0)
        cap_alert = next(a for a in r["alerts"] if a["type"] == "capture_increase")
        self.assertEqual((cap_alert["baseline"], cap_alert["current"], cap_alert["delta"]),
                         (10, 11, 1))
        self.assertEqual(r["metrics"]["memory"]["delta_kb"], 201.0)
        self.assertEqual(r["metrics"]["capture"]["delta_calls"], 1)

    def test_custom_thresholds_and_invalid_inputs_fail_closed(self):
        base = make_baseline(1000, 10, 100.0, 50.0)
        cur = make_baseline(1101, 10, 100.0, 50.0)
        r = HB.compare(base, cur, max_mem_pct=10.0)
        self.assertFalse(r["ok"])
        self.assertEqual([a["type"] for a in r["alerts"]], ["memory_growth"])
        self.assertEqual(r["alerts"][0]["threshold_pct"], 10.0)
        r2 = HB.compare(base, make_baseline(1100, 10, 100.0, 50.0), max_mem_pct=10.0)
        self.assertTrue(r2["ok"])
        # 抓屏减少/decrease 不告警，启动变快不告警
        faster = make_baseline(500, 5, 50.0, 25.0)
        self.assertTrue(HB.compare(base, faster)["ok"])
        for bad in (-1, True, float("nan"), float("inf"), "20"):
            with self.assertRaises(HB.BenchError):
                HB.compare(base, cur, max_mem_pct=bad)
        for bad in (None, [], "x", {}):
            with self.assertRaises(HB.BenchError):
                HB.compare(bad, cur)
            with self.assertRaises(HB.BenchError):
                HB.compare(base, bad)
        for broken in (
            {k: v for k, v in base.items() if k != "memory"},
            {**base, "memory": {"rss_kb": "x"}},
            {**base, "capture": {}},
            {**base, "startup": None},
            {**base, "startup": {"cli_help": None}},
        ):
            with self.assertRaises(HB.BenchError):
                HB.compare(broken, cur)

    def test_module_import_startup_regression(self):
        base = make_baseline(cli=100.0, mod=50.0)
        cur = make_baseline(cli=100.0, mod=60.1)
        r = HB.compare(base, cur)
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["alerts"]), 1)
        a = r["alerts"][0]
        self.assertEqual(a["type"], "startup_regression")
        self.assertEqual(a["metric"], "startup.module_imports.hubstate.median_ms")
        self.assertEqual(r["metrics"]["startup"]["cli_help"]["delta_pct"], 0.0)

    def test_collect_baseline_composes_schema(self):
        root = self.write_code_tree()
        with mock.patch.object(HB, "measure_startup",
                               return_value={"module_imports": {"hubstate": {"median_ms": 1.0}},
                                             "cli_help": {"median_ms": 2.0}}) as ms, \
                mock.patch.object(HB, "read_rss",
                                  return_value={"rss_kb": 2048, "rss_mb": 2.0, "method": "mock"}):
            base = HB.collect_baseline(root, module="hubstate", runs=1)
        self.assertEqual(base["schema"], 1)
        self.assertEqual(base["memory"]["rss_kb"], 2048)
        self.assertEqual(base["capture"]["scenario"], "poll_switch")
        self.assertEqual(base["capture"]["capture_pane_calls"],
                         HB.DEFAULT_SESSIONS * HB.DEFAULT_POLL_CYCLES + HB.DEFAULT_SWITCHES)
        self.assertIn("hubfoo.py", base["code_size"]["files"])
        self.assertEqual(ms.call_args.kwargs["modules"], ("hubstate",))
        self.assertEqual(json.loads(json.dumps(base)), base)


class SecureIoAndCliTest(BenchBase):
    def test_write_json_secure_0600_atomic_and_path_safety(self):
        out = self.tmp / "base.json"
        data = {"schema": 1, "中文": "值", "n": [1, 2]}
        p = HB.write_json_secure(out, data)
        self.assertEqual(p, out)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), data)
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertEqual([x for x in self.tmp.iterdir() if x.name.endswith(".tmp")], [])
        # 覆盖已有普通文件仍为 0600
        os.chmod(out, 0o644)
        HB.write_json_secure(out, {"schema": 2})
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), {"schema": 2})
        # symlink 输出拒绝且目标不被覆盖
        target = self.tmp / "target.json"
        target.write_text("orig", encoding="utf-8")
        link = self.tmp / "out-link.json"
        os.symlink(str(target), str(link))
        with self.assertRaises(HB.BenchError):
            HB.write_json_secure(link, {"bad": 1})
        self.assertEqual(target.read_text(encoding="utf-8"), "orig")
        # 父目录 symlink、路径穿越、目录目标、缺失父目录均拒绝
        realdir = self.tmp / "realdir"
        realdir.mkdir()
        dlink = self.tmp / "dirlink"
        os.symlink(str(realdir), str(dlink))
        with self.assertRaises(HB.BenchError):
            HB.write_json_secure(dlink / "x.json", {"a": 1})
        with self.assertRaises(HB.BenchError):
            HB.write_json_secure(self.tmp / "sub" / ".." / "x.json", {"a": 1})
        with self.assertRaises(HB.BenchError):
            HB.write_json_secure(self.tmp, {"a": 1})
        with self.assertRaises(HB.BenchError):
            HB.write_json_secure(self.tmp / "missing" / "x.json", {"a": 1})
        with self.assertRaises(HB.BenchError):
            HB.write_json_secure("", {"a": 1})
        # 权限异常 fail-closed
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            ro = self.tmp / "ro"
            ro.mkdir()
            try:
                os.chmod(ro, 0o500)
                with self.assertRaises(HB.BenchError):
                    HB.write_json_secure(ro / "x.json", {"a": 1})
            finally:
                os.chmod(ro, 0o700)

    def test_read_json_secure_rejects_bad_inputs(self):
        good = self.tmp / "good.json"
        HB.write_json_secure(good, {"schema": 1})
        self.assertEqual(HB.read_json_secure(good), {"schema": 1})
        link = self.tmp / "good-link.json"
        os.symlink(str(good), str(link))
        with self.assertRaises(HB.BenchError):
            HB.read_json_secure(link)
        for bad_text in ("{broken", "[]", "123", '"str"'):
            p = self.tmp / "bad.json"
            p.write_text(bad_text, encoding="utf-8")
            with self.assertRaises(HB.BenchError):
                HB.read_json_secure(p)
        with self.assertRaises(HB.BenchError):
            HB.read_json_secure(self.tmp / "missing.json")
        with self.assertRaises(HB.BenchError):
            HB.read_json_secure(self.tmp)
        with self.assertRaises(HB.BenchError):
            HB.read_json_secure(self.tmp / "a" / ".." / "good.json")

    def test_cli_output_and_compare(self):
        base = make_baseline(1000, 10, 100.0, 50.0)
        out = self.tmp / "baseline.json"
        buf = io.StringIO()
        with mock.patch.object(HB, "collect_baseline", return_value=base) as cb, \
                contextlib.redirect_stdout(buf):
            rc = HB.main(["--output", str(out), "--runs", "1", "--module", "hubstate"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue()), base)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), base)
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertEqual(cb.call_count, 1)
        # compare 无告警返回 0
        err = io.StringIO()
        buf = io.StringIO()
        with mock.patch.object(HB, "collect_baseline", return_value=base), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = HB.main(["--compare", str(out), "--runs", "1"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(buf.getvalue())["ok"])
        # compare 有告警返回 1，并可用 --output 写告警结果
        worse = make_baseline(1300, 12, 150.0, 80.0)
        cmp_out = self.tmp / "cmp.json"
        buf = io.StringIO()
        with mock.patch.object(HB, "collect_baseline", return_value=worse), \
                contextlib.redirect_stdout(buf):
            rc = HB.main(["--compare", str(out), "--output", str(cmp_out), "--runs", "1"])
        self.assertEqual(rc, 1)
        res = json.loads(buf.getvalue())
        self.assertFalse(res["ok"])
        self.assertEqual({a["type"] for a in res["alerts"]},
                         {"memory_growth", "capture_increase", "startup_regression"})
        self.assertEqual(json.loads(cmp_out.read_text(encoding="utf-8")), res)
        self.assertEqual(stat.S_IMODE(os.stat(cmp_out).st_mode), 0o600)
        # 自定义内存阈值
        buf = io.StringIO()
        with mock.patch.object(HB, "collect_baseline",
                               return_value=make_baseline(1101, 10, 100.0, 50.0)), \
                contextlib.redirect_stdout(buf):
            rc = HB.main(["--compare", str(out), "--max-mem-pct", "10", "--runs", "1"])
        self.assertEqual(rc, 1)
        self.assertEqual([a["type"] for a in json.loads(buf.getvalue())["alerts"]],
                         ["memory_growth"])

    def test_cli_errors_fail_closed_and_never_overwrite_symlink(self):
        base = make_baseline()
        # 输出 symlink 拒绝
        target = self.tmp / "target.json"
        target.write_text("orig", encoding="utf-8")
        link = self.tmp / "out-link.json"
        os.symlink(str(target), str(link))
        err = io.StringIO()
        with mock.patch.object(HB, "collect_baseline", return_value=base), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = HB.main(["--output", str(link), "--runs", "1"])
        self.assertEqual(rc, 2)
        self.assertIn("hubbench: error", err.getvalue())
        self.assertEqual(target.read_text(encoding="utf-8"), "orig")
        # compare 损坏/缺失/symlink 基线时，在采集前失败
        bad = self.tmp / "bad-base.json"
        bad.write_text("{broken", encoding="utf-8")
        with mock.patch.object(HB, "collect_baseline") as cb, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc1 = HB.main(["--compare", str(bad), "--runs", "1"])
            rc2 = HB.main(["--compare", str(link), "--runs", "1"])
            rc3 = HB.main(["--compare", str(self.tmp / "missing.json"), "--runs", "1"])
        self.assertEqual((rc1, rc2, rc3), (2, 2, 2))
        self.assertEqual(cb.call_count, 0)
        # 非法内存阈值
        good = self.tmp / "good-base.json"
        HB.write_json_secure(good, base)
        with mock.patch.object(HB, "collect_baseline", return_value=base), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = HB.main(["--compare", str(good), "--max-mem-pct", "-1", "--runs", "1"])
        self.assertEqual(rc, 2)
        # 路径穿越输出
        with mock.patch.object(HB, "collect_baseline", return_value=base), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = HB.main(["--output", str(self.tmp / "x" / ".." / "out.json"), "--runs", "1"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
