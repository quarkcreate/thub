#!/usr/bin/env python3
"""v2.5.1 lightweight release smoke regression suite.

Covers without touching real user state:
1. Version consistency & install.sh core module manifest
2. Delivery retry decision semantics (hubdeliver)
3. Task round & structured review authorization (hubtask)
4. Approval footer stripping & safe parsing (hubapprove + sanitized sample)
5. Benchmark baseline comparison structure (hubbench)
6. Upgrade-preservation fields for config / task snapshot / split preference
"""
import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    path = ROOT / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class ReleaseSmokeTest(unittest.TestCase):
    def test_version_and_install_manifest(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        for mod in (
            "hubtask.py",
            "hubdeliver.py",
            "hubapprove.py",
            "hubbench.py",
            "hubsched.py",
            "hubci.py",
            "hubdeps.py",
            "hubworktree.py",
            "hubpty.py",
            "hubstate.py",
        ):
            self.assertTrue((ROOT / mod).is_file(), f"missing {mod}")
            self.assertEqual(install.count(mod), 2, f"install.sh must list {mod} twice")

    def test_delivery_retry_decisions(self):
        hd = _load("hubdeliver")
        # Never sent + idle -> send; busy -> wait
        self.assertEqual(hd.decide({"id": "abc12345", "status": "queued"}, "idle", 100.0, False), "send")
        self.assertEqual(hd.decide({"id": "abc12345", "status": "queued"}, "busy", 100.0, False), "wait")
        # Found on screen -> delivered
        self.assertEqual(
            hd.decide({"id": "abc12345", "status": "queued", "sent_ts": 50.0}, "busy", 60.0, True),
            "delivered",
        )
        # Enter stuck -> wait (never re-paste)
        self.assertEqual(
            hd.decide(
                {"id": "abc12345", "status": "queued", "sent_ts": 50.0, "enter_stuck": True},
                "idle",
                200.0,
                False,
            ),
            "wait",
        )
        # Confirm window elapsed + tries exhausted -> failed
        self.assertEqual(
            hd.decide(
                {"id": "abc12345", "status": "queued", "sent_ts": 50.0, "tries": 3},
                "idle",
                200.0,
                False,
                confirm_sec=30.0,
                max_tries=3,
            ),
            "failed",
        )
        self.assertEqual(hd.marker({"id": "abcdef1234"}), "#abcdef")

    def test_task_round_and_review_auth(self):
        ht = _load("hubtask")
        task = {
            "id": 1,
            "owner": "worker",
            "status": "完成",
            "delivery_round": 2,
            "reviews": [
                {
                    "round": 1,
                    "reviewer": "boss",
                    "reviewer_project": "projA",
                    "reviewer_role": "boss",
                    "verdict": "accept",
                }
            ],
        }
        # Round 1 accept does not approve round 2
        self.assertFalse(ht.accepted(task, "boss", project="projA"))
        # Same-project self-review rejected
        self.assertFalse(
            ht.reviewer_allowed(task, "worker", boss="worker", caller_project="projA", task_project="projA")
        )
        # Cross-project hq chief with same name is allowed
        self.assertTrue(
            ht.reviewer_allowed(
                task,
                "worker",
                boss="boss",
                caller_project="hq",
                task_project="projA",
                chief_fn=lambda: "worker",
            )
        )
        # Frozen role remains valid after boss change
        task["reviews"].append(
            {
                "round": 2,
                "reviewer": "old_boss",
                "reviewer_project": "projA",
                "reviewer_role": "boss",
                "verdict": "accept",
            }
        )
        self.assertTrue(ht.accepted(task, "new_boss", project="projA"))

    def test_approval_footer_strip_sanitized_sample(self):
        ha = _load("hubapprove")
        sample = (
            "Bash command\n"
            "  python3 -m unittest tests/test_demo.py\n"
            "ctrl+g edit/expand command\n"
            "Do you want to proceed?\n"
            "1. Yes\n"
            "2. No\n"
            "Esc to cancel · Tab to amend\n"
        )
        stripped = ha.strip_ask_footer(sample)
        self.assertIn("python3 -m unittest tests/test_demo.py", stripped)
        self.assertNotIn("Esc to cancel", stripped)
        self.assertIn("ctrl+g edit/expand command", stripped)

    def test_hubbench_compare_contract(self):
        hb = _load("hubbench")
        base = {
            "schema": 1,
            "startup": {"cli_help": {"median_ms": 100.0}, "module_imports": {"hubstate": {"median_ms": 15.0}}},
            "capture": {"capture_pane_calls": 22},
            "memory": {"rss_kb": 24000},
        }
        good = {
            "schema": 1,
            "startup": {"cli_help": {"median_ms": 102.0}, "module_imports": {"hubstate": {"median_ms": 15.5}}},
            "capture": {"capture_pane_calls": 22},
            "memory": {"rss_kb": 25000},
        }
        res_ok = hb.compare(base, good, max_mem_pct=20.0)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["alerts"], [])

        bad = {
            "schema": 1,
            "startup": {"cli_help": {"median_ms": 102.0}, "module_imports": {"hubstate": {"median_ms": 15.5}}},
            "capture": {"capture_pane_calls": 25},
            "memory": {"rss_kb": 32000},
        }
        res_bad = hb.compare(base, bad, max_mem_pct=20.0)
        self.assertFalse(res_bad["ok"])
        self.assertGreaterEqual(len(res_bad["alerts"]), 2)

    def test_upgrade_preservation_markers(self):
        ui_html = (ROOT / "ui.html").read_text(encoding="utf-8")
        # Split preference, view preference, and snapshot-only review markers remain intact
        for marker in ("splitMode", "ptySelectModeBtn", "ptyCopyText", "snapshot_only"):
            self.assertIn(marker, ui_html, f"missing upgrade-preservation marker {marker}")
        # No accidental duplicate static id for key terminal copy controls
        self.assertEqual(len(re.findall(r'id="ptySelectModeBtn"', ui_html)), 1)


if __name__ == "__main__":
    unittest.main()
