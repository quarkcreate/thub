"""v2.2 C1：GitHub PR/CI 只读关联模块 hubci.py 测试（全部使用 mock，不访问网络）。"""
import json
import math
import subprocess
import unittest
from unittest import mock

import util

CI = util.load_module(util.ROOT / "hubci.py")


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=["gh"], returncode=returncode, stdout=stdout, stderr=stderr)


def ok_json(obj, returncode=0):
    return completed(json.dumps(obj, ensure_ascii=False), "", returncode)


PR_VIEW_JSON = {
    "number": 42, "title": "Fix CI", "state": "OPEN", "isDraft": False,
    "url": "https://github.com/owner/repo/pull/42",
    "headRefName": "thub/p1/42", "headRefOid": "abcdef123456",
    "baseRefName": "main", "author": {"login": "worker"},
    "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
    "reviewDecision": "REVIEW_REQUIRED", "updatedAt": "2026-12-30T10:00:00Z",
}

CHECKS_FAIL_JSON = [
    {"name": "unit-tests", "state": "FAILURE", "bucket": "fail",
     "description": "pytest failed: 2 errors token=supersecret", "link": "https://ci/1",
     "workflow": "CI"},
    {"name": "lint", "state": "SUCCESS", "bucket": "pass", "description": "", "link": "", "workflow": "CI"},
    {"name": "e2e", "state": "IN_PROGRESS", "bucket": "pending", "description": "running", "link": "", "workflow": "CI"},
]


class GhReadonlySecurityTest(unittest.TestCase):
    def test_validate_gh_args_allows_only_readonly_commands(self):
        cases = [
            ["gh", "pr", "view", "12", "--repo", "owner/repo", "--json", "number,title"],
            ["gh", "pr", "list", "--repo", "owner/repo", "--state", "open", "--limit", "20",
             "--json", "number,title"],
            ["gh", "pr", "checks", "12", "--repo", "owner/repo", "--json", "name,state,bucket"],
        ]
        for argv in cases:
            self.assertEqual(CI.validate_gh_args(argv), list(argv))

    def test_rejects_write_operations_flags_and_shell_strings(self):
        bad = [
            ["gh", "pr", "merge", "1"],
            ["gh", "pr", "close", "1"],
            ["gh", "pr", "comment", "1", "--body", "hi"],
            ["gh", "pr", "push", "1"],
            ["gh", "pr", "release", "1"],
            ["gh", "pr", "edit", "1"],
            ["gh", "pr", "review", "1"],
            ["gh", "pr", "create"],
            ["gh", "pr", "delete", "1"],
            ["gh", "api", "repos/o/r"],
            ["gh", "repo", "delete", "o/r"],
            ["gh", "auth", "status"],
            ["gh", "pr", "view", "1", "--web"],
            ["gh", "pr", "checks", "1", "--watch"],
            ["gh", "pr", "view", "1", "--repo", "owner/repo", "merge"],
            ["gh", "pr", "view", "1", "--repo", "bad repo/x"],
            ["gh", "pr", "view", "1", "--repo", "owner/"],
            ["/usr/bin/gh", "pr", "view", "1"],
            ["gh", "pr", "view", "1\n--repo", "owner/repo"],
            ["gh", "pr", "view", "1", "--repo", "owner/repo", "--body", "push"],
            "gh pr view 1 --repo owner/repo",
            "gh pr merge 1",
            ["bash", "-c", "gh pr merge 1"],
            [],
        ]
        for argv in bad:
            with self.assertRaises(CI.CiError, msg=repr(argv)):
                CI.validate_gh_args(argv)

    def test_invalid_repo_pr_number_timeout_and_filters_fail_closed_before_exec(self):
        bad_repos = ["", "owner", "owner/repo/extra", "../x", "owner/..", "owner/repo name",
                     "-bad/repo", "owner/-repo", "https://github.com/o/r", "o/r;rm -rf /",
                     "o/r\nx", "o/repo.git/", None, 123, ["o/r"]]
        bad_prs = [0, -1, True, False, 1.5, "0", "-1", "1;rm -rf /", "abc", " 1", "1 ",
                   "01;", "1.0", None, [], {}]
        bad_timeouts = [0, -1, True, False, "5", None, float("nan"), float("inf"), 301, []]
        with mock.patch.object(CI.subprocess, "run") as run:
            for repo in bad_repos:
                with self.assertRaises(CI.CiError, msg=repr(repo)):
                    CI.fetch_pr_view(repo, 1)
                with self.assertRaises(CI.CiError, msg=repr(repo)):
                    CI.fetch_pr_checks("owner/repo", 1, timeout=1) if False else CI.fetch_pr_checks(repo, 1)
                with self.assertRaises(CI.CiError, msg=repr(repo)):
                    CI.fetch_pr_info(repo, 1)
                with self.assertRaises(CI.CiError, msg=repr(repo)):
                    CI.list_prs(repo)
            for pr in bad_prs:
                with self.assertRaises(CI.CiError, msg=repr(pr)):
                    CI.fetch_pr_view("owner/repo", pr)
                with self.assertRaises(CI.CiError, msg=repr(pr)):
                    CI.fetch_pr_checks("owner/repo", pr)
            for t in bad_timeouts:
                with self.assertRaises(CI.CiError, msg=repr(t)):
                    CI.fetch_pr_view("owner/repo", 1, timeout=t)
            for st in ("", "draft", "OPEN; rm", None):
                with self.assertRaises(CI.CiError, msg=repr(st)):
                    CI.list_prs("owner/repo", state=st)
            for lim in (0, -1, 101, True, 1.5, "20", None):
                with self.assertRaises(CI.CiError, msg=repr(lim)):
                    CI.list_prs("owner/repo", limit=lim)
            run.assert_not_called()
        self.assertEqual(CI.validate_repo("owner/repo"), "owner/repo")
        self.assertEqual(CI.validate_pr_number("42"), 42)
        self.assertEqual(CI.validate_pr_number(42), 42)

    def test_run_gh_readonly_uses_argv_list_no_shell_and_hardened_env(self):
        with mock.patch.object(CI.subprocess, "run", return_value=completed("ok\n")) as run:
            out = CI.run_gh_readonly(["gh", "pr", "view", "1", "--repo", "owner/repo",
                                      "--json", "number,title"], timeout=12)
        self.assertEqual(out, "ok\n")
        args, kwargs = run.call_args
        self.assertIsInstance(args[0], list)
        self.assertEqual(args[0], ["gh", "pr", "view", "1", "--repo", "owner/repo",
                                   "--json", "number,title"])
        self.assertIs(kwargs["shell"], False)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["timeout"], 12.0)
        self.assertEqual(kwargs["env"]["GH_PROMPT_DISABLED"], "1")
        self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_gh_missing_auth_timeout_and_command_errors(self):
        argv = ["gh", "pr", "view", "1", "--repo", "owner/repo", "--json", "number,state"]
        with mock.patch.object(CI.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaises(CI.GhMissingError):
                CI.run_gh_readonly(argv)
        with mock.patch.object(CI.subprocess, "run", side_effect=PermissionError("denied")):
            with self.assertRaises(CI.GhMissingError):
                CI.run_gh_readonly(argv)
        with mock.patch.object(CI.subprocess, "run", side_effect=OSError("boom")):
            with self.assertRaises(CI.CiError):
                CI.run_gh_readonly(argv)
        with mock.patch.object(CI.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(argv, 1)):
            with self.assertRaises(CI.GhTimeoutError):
                CI.run_gh_readonly(argv)
        for msg in ("You are not logged in to any GitHub hosts. To log in, run: gh auth login",
                    "HTTP 401: Bad credentials", "requires authentication"):
            with mock.patch.object(CI.subprocess, "run",
                                   return_value=completed("", msg, returncode=1)):
                with self.assertRaises(CI.GhAuthError):
                    CI.run_gh_readonly(argv)
        # 非零输出里含 token 时必须脱敏
        with mock.patch.object(CI.subprocess, "run",
                               return_value=completed("", "failed token=ghp_1234567890secret", returncode=1)):
            with self.assertRaises(CI.GhCommandError) as cm:
                CI.run_gh_readonly(argv)
        self.assertNotIn("ghp_1234567890secret", str(cm.exception))
        self.assertIn("[REDACTED]", str(cm.exception))

    def test_corrupt_json_and_bad_shapes_fail_closed(self):
        bad_view = ["", "not json", "[]", "{}", '{"number":0,"state":"OPEN"}',
                    '{"number":5}', '{"number":5,"state":""}', '{"number":"x","state":"OPEN"}',
                    '{"number":5,"state":"OPEN","title":5}',
                    '{"number":5,"state":"OPEN","isDraft":"yes"}',
                    '{"number":5,"state":"OPEN","author":7}']
        for out in bad_view:
            with mock.patch.object(CI.subprocess, "run", return_value=completed(out)) as run:
                with self.assertRaises(CI.CiParseError, msg=out):
                    CI.fetch_pr_view("owner/repo", 1)
            self.assertEqual(run.call_count, 1)
        bad_checks = ["", "not json", "{}", "[1]", '[{"name":""}]', '[{"name":"x"}]',
                      '[{"name":"x","state":5}]', '[{"name":"x","state":"","bucket":""}]',
                      '[{"name":"x","state":"SUCCESS","description":5}]']
        for out in bad_checks:
            with mock.patch.object(CI.subprocess, "run", return_value=completed(out)) as run:
                with self.assertRaises(CI.CiParseError, msg=out):
                    CI.fetch_pr_checks("owner/repo", 1)
        # fetch_pr_info 中任一步损坏都不能当作成功
        calls = [completed("not json"), ok_json(CHECKS_FAIL_JSON)]

        def fake(argv, **kwargs):
            return calls.pop(0) if calls else completed("[]")

        with mock.patch.object(CI.subprocess, "run", side_effect=fake):
            with self.assertRaises(CI.CiParseError):
                CI.fetch_pr_info("owner/repo", 42)
        # checks 损坏
        calls[:] = [ok_json(PR_VIEW_JSON), completed("{broken")]
        with mock.patch.object(CI.subprocess, "run", side_effect=fake):
            with self.assertRaises(CI.CiParseError):
                CI.fetch_pr_info("owner/repo", 42)

    def test_pr_checks_failure_and_pending_exit_codes_still_parse(self):
        with mock.patch.object(CI.subprocess, "run",
                               return_value=ok_json(CHECKS_FAIL_JSON, returncode=1)):
            res = CI.fetch_pr_checks("owner/repo", 42)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["failed"], 1)
        pending = [{"name": "e2e", "state": "IN_PROGRESS", "bucket": "pending"}]
        with mock.patch.object(CI.subprocess, "run",
                               return_value=ok_json(pending, returncode=8)):
            res = CI.fetch_pr_checks("owner/repo", 42)
        self.assertEqual((res["status"], res["running"]), ("running", 1))
        # 非 0/1/8 必须报错
        with mock.patch.object(CI.subprocess, "run",
                               return_value=completed("", "network error", returncode=2)):
            with self.assertRaises(CI.GhCommandError):
                CI.fetch_pr_checks("owner/repo", 42)
        # checks 失败退出但 stderr 明确未登录仍按认证失败处理
        with mock.patch.object(CI.subprocess, "run",
                               return_value=completed(json.dumps(CHECKS_FAIL_JSON),
                                                      "You are not logged in", returncode=1)):
            with self.assertRaises(CI.GhAuthError):
                CI.fetch_pr_checks("owner/repo", 42)
        # 无 checks 提示按空列表（none）处理，其它空错误仍然 fail-closed
        with mock.patch.object(CI.subprocess, "run",
                               return_value=completed("", "no checks reported on the 'x' branch",
                                                      returncode=1)):
            res = CI.fetch_pr_checks("owner/repo", 42)
        self.assertEqual((res["status"], res["total"]), ("none", 0))


class ParseAndSummaryTest(unittest.TestCase):
    def test_parse_pr_view_normalizes_and_redacts(self):
        data = dict(PR_VIEW_JSON, title="Fix token=ghp_1234567890abcdef",
                    isDraft=True, state="open")
        pr = CI.parse_pr_view(data)
        self.assertEqual((pr["number"], pr["state"], pr["is_draft"]), (42, "OPEN", True))
        self.assertEqual(pr["head_ref"], "thub/p1/42")
        self.assertEqual(pr["head_sha"], "abcdef123456")
        self.assertEqual(pr["author"], "worker")
        self.assertEqual(pr["mergeable"], "MERGEABLE")
        self.assertNotIn("ghp_1234567890abcdef", pr["title"])
        self.assertIn("[REDACTED]", pr["title"])
        self.assertNotIn("1234567890", pr["title"])
        with self.assertRaises(CI.CiParseError):
            CI.parse_pr_view(None)

    def test_parse_checks_statuses_counts_and_failure_summary(self):
        res = CI.parse_checks(CHECKS_FAIL_JSON)
        self.assertEqual((res["status"], res["total"], res["failed"], res["passed"],
                          res["running"]), ("failed", 3, 1, 1, 1))
        self.assertEqual([f["name"] for f in res["failures"]], ["unit-tests"])
        self.assertIn("unit-tests", res["failure_summary"])
        self.assertIn("pytest failed", res["failure_summary"])
        self.assertNotIn("supersecret", res["failure_summary"])
        self.assertIn("[REDACTED]", res["failure_summary"])
        # 全通过 / 仅运行中 / 跳过 / 未知
        passed = [{"name": "a", "state": "SUCCESS", "bucket": "pass"},
                  {"name": "b", "state": "SKIPPED", "bucket": "skipping"}]
        r = CI.parse_checks(passed)
        self.assertEqual((r["status"], r["passed"], r["skipped"], r["failed"]), ("passed", 1, 1, 0))
        r = CI.parse_checks([{"name": "e2e", "state": "QUEUED"}])
        self.assertEqual((r["status"], r["running"]), ("running", 1))
        r = CI.parse_checks([{"name": "x", "state": "WEIRD"}])
        self.assertEqual((r["status"], r["unknown"]), ("unknown", 1))
        r = CI.parse_checks([])
        self.assertEqual((r["status"], r["total"]), ("none", 0))
        cancelled = CI.parse_checks([{"name": "c", "state": "CANCELLED", "bucket": "cancel"}])
        self.assertEqual((cancelled["status"], cancelled["failed"]), ("failed", 1))

    def test_failure_summary_redaction_and_length_limits(self):
        secret_desc = (
            "Authorization: Bearer abcdefSECRET123 token=supersecret password=hunter2 "
            "ghp_1234567890secret github_pat_abcdefghijklmnop AKIAABCDEFGHIJKLMNOP " + ("x" * 5000)
        )
        res = CI.parse_checks([{"name": "build-" + "n" * 300, "state": "FAILURE",
                                "bucket": "fail", "description": secret_desc,
                                "link": "https://ci/1?token=leakme"}])
        self.assertLessEqual(len(res["failure_summary"]), CI.MAX_SUMMARY_CHARS)
        self.assertLessEqual(len(res["checks"][0]["description"]), CI.MAX_DESCRIPTION_CHARS)
        self.assertLessEqual(len(res["checks"][0]["name"]), CI.MAX_CHECK_NAME_CHARS)
        self.assertLessEqual(len(res["checks"][0]["link"]), 240)
        for bad in ("abcdefSECRET123", "supersecret", "hunter2", "ghp_1234567890secret",
                    "github_pat_abcdefghijklmnop", "AKIAABCDEFGHIJKLMNOP", "leakme"):
            self.assertNotIn(bad, json.dumps(res, ensure_ascii=False))
        self.assertEqual(CI.redact_text("ghp_abcdef123456", 100), "[REDACTED]")
        self.assertLessEqual(len(CI.redact_text("x" * 500, 40)), 40)
        self.assertTrue(CI.redact_text("x" * 500, 40).endswith("…"))
        with self.assertRaises(CI.CiError):
            CI.redact_text("x", 0)


class FeedbackTest(unittest.TestCase):
    def pr_info(self, checks=None, **kw):
        info = {
            "repo": "owner/repo", "number": 42, "title": "Fix CI", "state": "OPEN",
            "url": "https://github.com/owner/repo/pull/42", "head_ref": "thub/p1/42",
            "checks": checks if checks is not None else CI.parse_checks(CHECKS_FAIL_JSON),
        }
        info.update(kw)
        return info

    def test_format_ci_feedback_failed_concise_redacted(self):
        info = self.pr_info(title="Fix token=ghp_1234567890abc")
        text = CI.format_ci_feedback("123", info)
        self.assertIn("任务 123", text)
        self.assertIn("PR #42", text)
        self.assertIn("未通过", text)
        self.assertIn("unit-tests", text)
        self.assertIn("pytest failed", text)
        self.assertIn("不要直接推送、合并或发布", text)
        self.assertNotIn("supersecret", text)
        self.assertNotIn("ghp_1234567890abc", text)
        self.assertLessEqual(len(text), CI.MAX_FEEDBACK_CHARS)
        # 失败项过多时只列前 5 项并说明剩余数量
        failures = [{"name": f"check-{i}", "description": f"failed {i}"} for i in range(12)]
        checks = {"status": "failed", "failed": 12, "passed": 0, "running": 0,
                  "total": 12, "failures": failures}
        text = CI.format_ci_feedback("123", self.pr_info(checks=checks))
        self.assertIn("check-4", text)
        self.assertNotIn("check-5", text)
        self.assertIn("另有 7 项失败", text)
        self.assertLessEqual(len(text), CI.MAX_FEEDBACK_CHARS)

    def test_format_ci_feedback_passed_running_unknown_and_invalid(self):
        passed = {"status": "passed", "passed": 3, "failed": 0, "running": 0, "total": 3}
        text = CI.format_ci_feedback(7, self.pr_info(checks=passed))
        self.assertIn("已通过", text)
        self.assertIn("等待验收", text)
        running = {"status": "running", "passed": 1, "failed": 0, "running": 2, "total": 3}
        text = CI.format_ci_feedback("t", self.pr_info(checks=running))
        self.assertIn("仍在运行", text)
        unknown = {"status": "unknown", "passed": 0, "failed": 0, "running": 0, "total": 1}
        text = CI.format_ci_feedback("t", self.pr_info(checks=unknown))
        self.assertIn("无法确认", text)
        none = {"status": "none", "passed": 0, "failed": 0, "running": 0, "total": 0}
        self.assertIn("人工检查", CI.format_ci_feedback("t", self.pr_info(checks=none)))
        for bad_task in ("", "   ", None, True):
            with self.assertRaises(CI.CiError):
                CI.format_ci_feedback(bad_task, self.pr_info())
        for bad in (None, [], "x", {}, {"number": 0, "checks": {"status": "failed"}},
                    {"number": 1},
                    {"number": 1, "repo": "../bad", "checks": {"status": "passed"}},
                    {"number": 1, "checks": {"status": "weird"}},
                    {"number": 1, "checks": []}):
            with self.assertRaises(CI.CiError, msg=repr(bad)):
                CI.format_ci_feedback("1", bad)

    def test_format_ci_feedback_truncates_long_content(self):
        failures = [{"name": "f" * 500, "description": ("ghp_1234567890abc " + "y" * 4000)} for _ in range(5)]
        checks = {"status": "failed", "failed": 5, "total": 5, "failures": failures}
        text = CI.format_ci_feedback("123", self.pr_info(checks=checks, title="t" * 2000))
        self.assertLessEqual(len(text), CI.MAX_FEEDBACK_CHARS)
        self.assertNotIn("ghp_1234567890abc", text)
        self.assertTrue(text.endswith("…"))


class FetchIntegrationMockTest(unittest.TestCase):
    def test_fetch_pr_info_runs_view_and_checks_and_combines(self):
        seen = []

        def fake(argv, **kwargs):
            seen.append((argv, kwargs))
            if argv[2] == "view":
                return ok_json(PR_VIEW_JSON)
            if argv[2] == "checks":
                return ok_json(CHECKS_FAIL_JSON, returncode=1)
            raise AssertionError(argv)

        with mock.patch.object(CI.subprocess, "run", side_effect=fake):
            info = CI.fetch_pr_info("owner/repo", "42", timeout=9)
        self.assertEqual([a[0][:4] for a in seen],
                         [["gh", "pr", "view", "42"], ["gh", "pr", "checks", "42"]])
        self.assertEqual(seen[0][0][4:], ["--repo", "owner/repo", "--json", CI.PR_VIEW_FIELDS])
        self.assertEqual(seen[1][0][4:], ["--repo", "owner/repo", "--json", CI.PR_CHECKS_FIELDS])
        for _argv, kwargs in seen:
            self.assertIs(kwargs["shell"], False)
            self.assertEqual(kwargs["timeout"], 9.0)
        self.assertEqual((info["repo"], info["number"], info["state"]), ("owner/repo", 42, "OPEN"))
        self.assertEqual(info["ci_status"], "failed")
        self.assertEqual(info["checks"]["failures"][0]["name"], "unit-tests")
        self.assertIn("unit-tests", info["failure_summary"])

    def test_list_prs_parses_and_validates(self):
        item = dict(PR_VIEW_JSON, number=43, title="Another PR", state="OPEN")
        seen = []

        def fake(argv, **kwargs):
            seen.append(argv)
            return ok_json([item])

        with mock.patch.object(CI.subprocess, "run", side_effect=fake):
            prs = CI.list_prs("owner/repo", state="open", limit=5, timeout=5)
        self.assertEqual(len(prs), 1)
        self.assertEqual((prs[0]["number"], prs[0]["title"]), (43, "Another PR"))
        self.assertEqual(seen[0], ["gh", "pr", "list", "--repo", "owner/repo", "--state", "open",
                                   "--limit", "5", "--json", CI.PR_LIST_FIELDS])
        for out in ("not json", "{}", "[1]", '[{"state":"OPEN"}]'):
            with mock.patch.object(CI.subprocess, "run", return_value=completed(out)):
                with self.assertRaises(CI.CiParseError, msg=out):
                    CI.list_prs("owner/repo")

    def test_fetch_pr_info_propagates_auth_timeout_and_missing_gh(self):
        with mock.patch.object(CI.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaises(CI.GhMissingError):
                CI.fetch_pr_info("owner/repo", 42)
        with mock.patch.object(CI.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(["gh"], 1)):
            with self.assertRaises(CI.GhTimeoutError):
                CI.fetch_pr_info("owner/repo", 42)
        with mock.patch.object(CI.subprocess, "run",
                               return_value=completed("", "not logged in", returncode=1)):
            with self.assertRaises(CI.GhAuthError):
                CI.fetch_pr_info("owner/repo", 42)


if __name__ == "__main__":
    unittest.main()
