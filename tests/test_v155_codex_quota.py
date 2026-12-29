"""v1.5.5：codex 实时额度从会话 jsonl 的 token_count.rate_limits 只读接入。"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import util


def event_line(primary_pct=37.0, primary_min=300, primary_reset=1798567033,
               secondary_pct=31.0, secondary_min=10080, secondary_reset=1799111551,
               plan_type="plus", timestamp="2026-12-29T15:00:47.528Z"):
    return json.dumps({
        "timestamp": timestamp,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"model_context_window": 258400},
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": primary_pct, "window_minutes": primary_min,
                            "resets_at": primary_reset},
                "secondary": {"used_percent": secondary_pct, "window_minutes": secondary_min,
                              "resets_at": secondary_reset},
                "plan_type": plan_type,
            },
        },
    }, ensure_ascii=False)


class CodexQuotaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agenthub-v155-"))
        self.saved_env = dict(os.environ)
        for k in ("HUB_CODEX_SESSIONS_DIR", "CODEX_SESSIONS_DIR", "HUB_CODEX_SESSION_DIR",
                  "HUB_CODEX_SESSIONS", "CODEX_SESSIONS_PATH", "CODEX_HOME"):
            os.environ.pop(k, None)
        self.hv = util.load_module(util.ROOT / "hubvendor.py")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        util.safe_rmtree(self.tmp)

    def session_file(self, rel="2026/12/29/rollout-a.jsonl", lines=()):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return p

    def test_parse_normal_session_quota(self):
        self.session_file(lines=[
            json.dumps({"type": "session_meta", "payload": {"id": "x"}}),
            event_line(),
        ])
        q = self.hv.read_codex_session_quota(self.tmp)
        self.assertIsNotNone(q)
        self.assertEqual(q["plan_type"], "plus")
        self.assertEqual([w["name"] for w in q["windows"]], ["5h", "7d"])
        self.assertEqual([w["used_pct"] for w in q["windows"]], [37.0, 31.0])
        self.assertEqual([w["resets_at"] for w in q["windows"]], [1798567033, 1799111551])
        self.assertEqual(q["primary"]["used_percent"], 37.0)
        self.assertEqual(q["primary"]["window_minutes"], 300)
        self.assertEqual(q["secondary"]["used_percent"], 31.0)
        self.assertEqual(q["secondary"]["window_minutes"], 10080)
        self.assertGreater(q["as_of"], 0)

    def test_env_override_and_param_priority(self):
        d1 = self.tmp / "env-sessions"
        d2 = self.tmp / "param-sessions"
        for d, pct in ((d1, 11.0), (d2, 22.0)):
            (d / "2026" / "12" / "29").mkdir(parents=True, exist_ok=True)
            (d / "2026" / "12" / "29" / "rollout.jsonl").write_text(event_line(primary_pct=pct) + "\n")
        os.environ["HUB_CODEX_SESSIONS_DIR"] = str(d1)
        self.assertEqual(self.hv.read_codex_session_quota()["windows"][0]["used_pct"], 11.0)
        self.assertEqual(self.hv.read_codex_session_quota(d2)["windows"][0]["used_pct"], 22.0)
        os.environ.pop("HUB_CODEX_SESSIONS_DIR")
        os.environ["CODEX_HOME"] = str(self.tmp / "codex-home")
        (self.tmp / "codex-home" / "sessions" / "a" / "b" / "c").mkdir(parents=True, exist_ok=True)
        (self.tmp / "codex-home" / "sessions" / "a" / "b" / "c" / "r.jsonl").write_text(
            event_line(primary_pct=33.0) + "\n")
        self.assertEqual(self.hv.read_codex_session_quota()["windows"][0]["used_pct"], 33.0)

    def test_newest_file_by_mtime_wins_and_corrupt_lines_skipped(self):
        old = self.session_file("2026/12/28/rollout-old.jsonl", [event_line(primary_pct=10.0)])
        new = self.session_file("2026/12/29/rollout-new.jsonl", [
            event_line(primary_pct=55.0),
            "{broken json",
            "\x00\x01not json",
            json.dumps({"type": "event_msg", "payload": {"type": "token_count"}}),
        ])
        os.utime(old, (time.time() - 1000, time.time() - 1000))
        os.utime(new, (time.time(), time.time()))
        q = self.hv.read_codex_session_quota(self.tmp)
        self.assertEqual(q["windows"][0]["used_pct"], 55.0)
        self.assertEqual(q["session_file"], str(new))
        # 最新文件整份损坏时继续找下一个较老文件
        newer = self.session_file("2026/12/30/rollout-broken.jsonl", ["{oops", "also bad"])
        os.utime(newer, (time.time() + 100, time.time() + 100))
        q2 = self.hv.read_codex_session_quota(self.tmp)
        self.assertEqual(q2["windows"][0]["used_pct"], 55.0)

    def test_empty_and_missing_directory_return_none(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertIsNone(self.hv.read_codex_session_quota(empty))
        self.assertIsNone(self.hv.read_codex_session_quota(self.tmp / "missing"))

    def test_vendor_snapshot_prefers_footer_then_falls_back_to_session(self):
        sess_dir = self.tmp / "sessions"
        sess_dir.joinpath("2026", "12", "29").mkdir(parents=True)
        sess_dir.joinpath("2026", "12", "29", "rollout.jsonl").write_text(event_line() + "\n")
        os.environ["HUB_CODEX_SESSIONS_DIR"] = str(sess_dir)
        base_row = {"name": "x1", "kind": "codex", "provider": "codex",
                    "st": "idle", "running": True, "usage": {}}
        snap = self.hv.vendor_snapshot({"agents": [base_row]}, now=time.time())
        x = snap["codex"]
        self.assertEqual(x["source"], "会话日志")
        self.assertEqual(x["state"], "ok")
        self.assertEqual([(w["name"], w["used_pct"]) for w in x["windows"]],
                         [("5h", 37.0), ("7d", 31.0)])
        self.assertEqual(x["plan_type"], "plus")
        # footer 存在时优先使用 footer，不理会会话日志里的数值
        footer_row = dict(base_row, usage={"codex_footer": "5h limit: 6% left · resets at 10:30 PM"})
        snap2 = self.hv.vendor_snapshot({"agents": [footer_row]}, now=time.time())
        x2 = snap2["codex"]
        self.assertEqual(x2["source"], "底栏")
        self.assertEqual(x2["windows"][0]["used_pct"], 94.0)


if __name__ == "__main__":
    unittest.main()
