"""v2.5.1 模块依赖边界守护测试（纯 AST 静态校验，不执行业务代码）。"""
import ast
import re
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
PURE_MODULES = ("hubtask.py", "hubdeliver.py", "hubapprove.py")
FORBIDDEN_PURE_IMPORTS = {
    "hub", "ui", "os", "subprocess", "threading", "fcntl", "sqlite3", "urllib", "pathlib",
}
FORBIDDEN_CALLS = {"open", "Path", "exec", "eval"}
CORE_MODULES = (
    "hubtask.py", "hubdeliver.py", "hubapprove.py", "hubbench.py",
    "hubsched.py", "hubci.py", "hubdeps.py", "hubworktree.py",
)


def parse_module(path):
    return ast.parse(Path(path).read_text(encoding="utf-8"), filename=str(path))


def import_roots(tree):
    """返回 (module_root, imported_names_for_relative) 列表用于边界检查。"""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                out.append(node.module.split(".")[0])
            else:
                # from . import hub / ui 也属于反向导入
                for alias in node.names:
                    out.append(alias.name.split(".")[0])
    return out


def local_module_stems():
    return {p.stem for p in ROOT.glob("*.py")}


class PureModuleBoundaryTest(unittest.TestCase):
    def test_pure_modules_import_only_safe_stdlib(self):
        local = local_module_stems()
        for name in PURE_MODULES:
            path = ROOT / name
            self.assertTrue(path.is_file(), f"missing pure module {name}")
            tree = parse_module(path)
            roots = import_roots(tree)
            for root in roots:
                self.assertNotIn(root, FORBIDDEN_PURE_IMPORTS,
                                 f"{name} imports forbidden module {root}")
                # 纯模块也不能依赖其他本地 hub*.py / ui.py 兄弟模块
                if root in local:
                    self.fail(f"{name} imports local sibling module {root}")

    def test_pure_modules_do_not_call_open_path_exec_eval(self):
        for name in PURE_MODULES:
            tree = parse_module(ROOT / name)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                called = None
                if isinstance(fn, ast.Name):
                    called = fn.id
                elif isinstance(fn, ast.Attribute):
                    called = fn.attr
                if called in FORBIDDEN_CALLS:
                    self.fail(f"{name}:{getattr(node, 'lineno', '?')} calls forbidden {called}()")
                if isinstance(fn, ast.Name) and fn.id == "__import__":
                    self.fail(f"{name}:{getattr(node, 'lineno', '?')} uses __import__")

    def test_pure_modules_have_no_io_lock_or_subprocess_calls(self):
        # 纯模块内除 re/time 外不应出现文件/锁/进程相关属性访问
        bad_attrs = {"system", "popen", "run", "Popen", "flock", "open", "mkdir", "unlink",
                     "read_text", "write_text", "exists", "expanduser", "resolve"}
        for name in PURE_MODULES:
            tree = parse_module(ROOT / name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in bad_attrs:
                    # 允许 dict/list/str 等无副作用方法名？当前纯模块完全不出现这些属性
                    self.fail(f"{name}:{getattr(node, 'lineno', '?')} accesses forbidden .{node.attr}")


class ReverseDependencyBoundaryTest(unittest.TestCase):
    def test_all_hub_modules_do_not_reverse_import_hub_or_ui(self):
        files = sorted(ROOT.glob("hub*.py"))
        self.assertGreaterEqual(len(files), 10)
        for path in files:
            tree = parse_module(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        name = alias.name
                        self.assertFalse(
                            name == "hub" or name.startswith("hub.") or
                            name == "ui" or name.startswith("ui."),
                            f"{path.name} reverse-imports {name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(
                        mod == "hub" or mod.startswith("hub.") or
                        mod == "ui" or mod.startswith("ui."),
                        f"{path.name} reverse-imports from {mod}")
                    if node.module is None:
                        for alias in node.names:
                            self.assertNotIn(alias.name.split(".")[0], ("hub", "ui"),
                                             f"{path.name} relatively imports {alias.name}")
            # 也不允许反向用 _load_module 动态加载 hub/ui
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                        and node.func.id == "_load_module" and node.args \
                        and isinstance(node.args[0], ast.Constant) \
                        and isinstance(node.args[0].value, str):
                    target = node.args[0].value
                    self.assertNotIn(target, ("hub", "hub.py", "ui", "ui.py"),
                                     f"{path.name} reverse-loads {target}")
        self.assertTrue(files)


class InstallManifestBoundaryTest(unittest.TestCase):
    def test_install_sh_both_manifests_include_core_modules(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        blocks = re.findall(r"for f in (.*?);\s*do", text, re.S)
        self.assertGreaterEqual(len(blocks), 2, "install.sh should contain two manifests")
        manifests = []
        for block in blocks:
            tokens = [tok for tok in block.split() if tok != "\\"]
            manifests.append(set(tokens))
        self.assertEqual(len(manifests), 2, f"expected exactly two file manifests, got {len(manifests)}")
        for idx, manifest in enumerate(manifests, 1):
            missing = [m for m in CORE_MODULES if m not in manifest]
            self.assertEqual(missing, [], f"install.sh manifest #{idx} missing {missing}")
            self.assertIn("hub", manifest)
            self.assertIn("ui.py", manifest)
            self.assertIn("ui.html", manifest)

    def test_manifest_core_modules_exist_on_disk(self):
        for name in CORE_MODULES:
            self.assertTrue((ROOT / name).is_file(), f"core module missing: {name}")


class HubLoaderBoundaryTest(unittest.TestCase):
    def test_hub_does_not_bare_import_local_sibling_modules(self):
        tree = parse_module(ROOT / "hub")
        local = local_module_stems() | {"hub", "ui"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    self.assertNotIn(root, local,
                                     f"hub bare-imports local sibling module {alias.name}; use _load_module")
            elif isinstance(node, ast.ImportFrom):
                root = (node.module or "").split(".")[0]
                self.assertNotIn(root, local,
                                 f"hub bare-imports from local sibling module {node.module}; use _load_module")
                if node.module is None:
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], local,
                                         f"hub relatively imports local module {alias.name}")

    def test_hub_loads_sibling_modules_via_load_module(self):
        tree = parse_module(ROOT / "hub")
        loaded = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "_load_module" and node.args \
                    and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                loaded.add(node.args[0].value)
        expected = {
            "hubi18n.py", "hubstate.py", "hubquota.py", "hubprojects.py", "hubconfig.py",
            "hubmodel.py", "hubplat.py", "hubtask.py", "hubdeliver.py", "hubapprove.py",
            "hubpty.py",
        }
        missing = sorted(expected - loaded)
        self.assertEqual(missing, [], f"hub should load sibling modules via _load_module: {missing}")
        for filename in sorted(loaded):
            self.assertTrue((ROOT / filename).is_file(),
                            f"_load_module targets missing file {filename}")
            self.assertNotIn(filename, ("hub", "hub.py", "ui", "ui.py"))


if __name__ == "__main__":
    unittest.main()
