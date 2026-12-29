import json
import os
import tempfile
import unittest

import util


class HookCasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self._saved_home = os.environ.get("HOME")
        # 测试隔离目录会被别的用例临时设为 HOME；这里固定一个隔离区外的家目录，
        # 保证 ~/agenthub 仍按真实语义判为“非隔离路径”。
        os.environ["HOME"] = "/Users/agenthub-test-home"
        for k, v in env.items():
            os.environ[k] = str(v)
        os.environ["AGENTHUB_ROOT"] = str(self.tmp)
        os.environ["HUB_PROJECT"] = "main"
        self.h = util.load_module(util.ROOT / "hooks.py")
        # 测试临时根随机器走（Ubuntu 是 /tmp/agenthub-tmp）；hooks 的隔离根对齐测试根
        self.h.ISOLATED_TMP = str(util.SAFE_BASE)
        self.home = str(self.tmp / "projects" / "main")
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "agents.json"), "w") as f:
            json.dump({"agents": {
                "x": {"kind": "claude", "cwd": self.home},
                "outside": {"kind": "claude", "cwd": "/Users/agenthub-test-home"},
                "nocwd": {"kind": "claude"},
            }}, f)

    def tearDown(self):
        if self._saved_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._saved_home
        util.safe_rmtree(self.tmp)

    def decision(self, cmd, agent="x"):
        return self.h._normal_guard({"tool_name": "Bash", "tool_input": {"command": cmd}},
                                    self.home, agent)

    def test_t17_high_risk_and_readonly_cases(self):
        T = ".ui" + "_token"
        cases = [
            ('echo "a\\"b"; hub rm x', True),
            ('hub send pm "说 \\"hub rm x\\" 危险"', False),
            ("echo it\\'s; hub rm x; echo 'a'", True),
            ('echo "it\'s"; hub rm x', True),
            ('echo "it\'s" && hub approve x; echo \'a\'', True),
            ('hub "approve" x', True),
            ("h''ub rm x", True),
            ("hub 'rm' x", True),
            ("hub r\\m x", True),
            ("{ hub rm x; }", True),
            ("if true; then hub rm x; else hub deny y; fi", True),
            ("echo `hub rm x`", True),
            ("echo $(hub rm x)", True),
            (f'echo "it\'s"; cat ~/agenthub/{T}; echo \'x\'', True),
            (f"cd /x; cat >> a.md <<'EOF'\n说明 `x` $(y) {T} it's\nhub rm z\nEOF\n"
             f'hub task add "改 {T}" --to a; hub task note 69 "通过：{T}"', False),
            (f"cat > a <<EOF\n$(cat ~/{T})\nEOF", True),
            (f"cat ~/{T} > a", True),
            (f"cat >> a < ~/{T}", True),
            (f"python3 - <<'E'\nopen('/x/{T}')\nE", True),
            ('hub send pm "别用 hub rm x; 它\'s 危险"', False),
            ('hub send pm "it\'s ok"; hub ls', False),
            ('hub send pm "rm"', False),
            ("cat > f <<'EOF'\nhub rm x\nEOF", False),
            ('git commit -m "hub rm: fix"', False),
            ('grep -n "hub rm" a.py', False),
            ('echo "(hub rm x)"', False),
            ("cat > f <<'E'\nE\nhub rm x", True),
        ]
        for cmd, ask in cases:
            r = self.decision(cmd)
            got = bool(r and r[0] == "ask")
            self.assertEqual(got, ask, (cmd, r))
            self.assertNotEqual(r and r[0], "allow", cmd)

    def test_isolated_ui_token_paths_are_allowed(self):
        T = ".ui" + "_token"
        iso = self.tmp / "iso"
        iso.mkdir()
        tok = iso / T
        tok.write_text("secret")
        (iso / "etc-link").symlink_to("/etc")
        # 隔离目录内：不弹 ask，仍绝不 allow
        for cmd in (f'cat "{tok}"', f'cat "{tok}" 2>/dev/null',
                    f'grep -n x "{tok}"'):
            r = self.decision(cmd)
            self.assertIsNone(r, (cmd, r))
        # 真实 ~/agenthub、混合路径、..、软链逃逸、变量/通配符：仍 ask
        cases = [
            f'cat "~/agenthub/{T}"',
            f'cat "{tok}" "/Users/quark/agenthub/{T}"',
            f'cat "{iso}/sub/../{T}"',
            f'cat "{iso}/etc-link/{T}"',
            f'cat "$D/{T}"',
            f'cat "{iso}/*{T}"',
            f'cat <(cat "{tok}")',
        ]
        for cmd in cases:
            r = self.decision(cmd)
            self.assertEqual(r and r[0], "ask", (cmd, r))

    def test_tok_ui_token_cases(self):
        T = ".ui" + "_token"
        cases = [
            (f'hub task done 72 "说明 /ui_token 和 {T}" >/dev/null 2>&1; echo done', False),
            (f'git status --short && git add a && git commit -m "x {T}"', False),
            (f"cat ~/agenthub/{T}", True),
            (f'cat "/Users/quark/agenthub/{T}"', True),
            (f'hub send a "$(cat ~/agenthub/{T})"', True),
            (f'hub send a "`cat {T}`"', True),
            (f'hub send a b; cat "/x/{T}"', True),
            (f"python3 -c \"open('/x/{T}')\"", True),
            (f"hub send a b < ~/agenthub/{T}", True),
            (f'cat "/x/{T}" | hub send a b', True),
            (f'git add "/x/{T}" && cp "/x/{T}" y', True),
            (f"python3 - <<'E'\nopen('/x/{T}')\nE", True),
            (f'git commit -F "/x/{T}"', True),
            (f'git add -f "/x/{T}"', True),
        ]
        for cmd, ask in cases:
            r = self.decision(cmd)
            got = bool(r and r[0] == "ask")
            self.assertEqual(got, ask, (cmd, r))
            self.assertNotEqual(r and r[0], "allow", cmd)

    def _iso_tok(self):
        iso = self.tmp / "iso"
        iso.mkdir(exist_ok=True)
        tok = iso / (".ui" + "_token")
        tok.write_text("secret")
        link = iso / "etc-link"
        if not link.exists() and not link.is_symlink():
            link.symlink_to("/etc")
        return iso, tok

    def test_ui_token_allow_isolated_with_unrelated_flags_and_paths(self):
        iso, tok = self._iso_tok()
        run_js = iso / "run.js"
        run_js.write_text("")
        cmd = (f"node {run_js} {tok}; /usr/bin/curl -s -o {iso}/out "
               f"-w '%{{http_code}}' http://127.0.0.1:$PORT/api/state")
        self.assertIsNone(self.decision(cmd), cmd)
        cmd2 = (f"/usr/bin/curl -w '%{{http_code}}' http://127.0.0.1:$PORT/api/state "
                f"/Users/quark/agenthub-product/foo ~/hub-work/agenthub; cat {tok}")
        self.assertIsNone(self.decision(cmd2), cmd2)

    def test_ui_token_rule1_bare_word_skipped_dot_path_judged(self):
        iso, tok = self._iso_tok()
        self.assertIsNone(self.decision("grep -n ui_token file.py", "outside"))
        self.assertIsNone(self.decision("python3 -c 'ui_token = 1'", "outside"))
        for cmd in ("grep -n .ui_token file.py", "echo key.ui_token"):
            r = self.decision(cmd, "outside")
            self.assertEqual(r and r[0], "ask", (cmd, r))
        self.assertIsNone(self.decision(f'cat "{tok}"', "x"))
        r = self.decision("cat .ui_token", "outside")
        self.assertEqual(r and r[0], "ask", r)

    def test_ui_token_rule2_interpreter_requires_absolute_isolated_literal(self):
        iso, tok = self._iso_tok()
        allow = [
            f"python3 -c \"open('{tok}')\"",
            f"node -e \"require('fs').readFileSync('{tok}')\"",
            f"python3 - <<'E'\nopen('{tok}')\nE",
        ]
        for cmd in allow:
            self.assertIsNone(self.decision(cmd), cmd)
        ask = [
            "python3 -c \"open('.ui_token')\"",
            "node -e \"require('fs').readFileSync('.ui_token')\"",
            "python3 - <<'E'\nopen('.ui_token')\nE",
            "python3 -c \"from pathlib import Path; open(Path.home()/'agenthub'/'.ui_token')\"",
            f"python3 -c \"import os; open(os.path.join('{iso}', '.ui_token'))\"",
            "python3 -c \"import os; open(os.path.expanduser('~/.ui_token'))\"",
            f"python3 -c \"open('{iso}' + '/.ui_token')\"",
            f"python3 -c \"from pathlib import Path; open(Path('{iso}') / '.ui_token')\"",
            f"python3 -c \"open('{iso}/../{iso.name}/.ui_token')\"",
            f"python3 -c \"open('{iso}/etc-link/.ui_token')\"",
        ]
        for cmd in ask:
            r = self.decision(cmd)
            self.assertEqual(r and r[0], "ask", (cmd, r))
            self.assertNotEqual(r and r[0], "allow", cmd)

    def test_ui_token_rule3_formal_root_and_ln_ask(self):
        iso, tok = self._iso_tok()
        formal = os.path.join(os.environ["HOME"], "agenthub")
        ask = [
            f'cat "{tok}" {formal}/.ui_token',
            f'cat "{tok}" ~/agenthub/x',
            f'cat "{tok}" $HOME/agenthub/x',
            f'cat "{tok}"; ls {formal}',
            f'ln -s "{tok}" /tmp/x',
            f'/bin/ln -s "{tok}" /tmp/x',
            'cd /Users/quark && cat agenthub/.ui_token',
            'cd /Users && cat quark/agenthub/.ui_token',
            'cat ./.ui_token',
            f"python3 -c \"open('{tok}')\" && cat $X/.ui_token",
        ]
        for cmd in ask:
            r = self.decision(cmd)
            self.assertEqual(r and r[0], "ask", (cmd, r))
            self.assertNotEqual(r and r[0], "allow", cmd)
        for cmd in (f'cat "{tok}" /Users/quark/agenthub-tmp/other',
                    f'cat "{tok}" /Users/quark/agenthub-product/file'):
            self.assertIsNone(self.decision(cmd), cmd)

    def test_ui_token_rule4_unknown_cwd_asks(self):
        iso, tok = self._iso_tok()
        for agent in ("y", "nocwd"):
            for cmd in (f'cat "{tok}"', "cat .ui_token"):
                r = self.decision(cmd, agent)
                self.assertEqual(r and r[0], "ask", (agent, cmd, r))


if __name__ == "__main__":
    unittest.main()
