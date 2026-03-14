#!/usr/bin/env python3
"""Unit tests for pre-lock status checks."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from prelock_status_check import (
    build_prelock_report,
    infer_draftgroup_from_artifact_context,
    infer_period_from_artifact_context,
    resolve_player_status,
)


class PrelockStatusCheckTests(unittest.TestCase):
    def test_infers_period_and_draftgroup_from_run_artifact_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            run_dir = Path(tmpdir)
            artifact_path = run_dir / "latest_research.json"
            artifact_path.write_text("{}\n", encoding="utf-8")
            (run_dir / "launch_status.json").write_text(
                json.dumps(
                    {
                        "draftgroupId": 143756,
                        "readiness": {
                            "checks": [
                                {
                                    "code": "linestar_overlay_match",
                                    "details": {"periodId": 2527},
                                }
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )
            (run_dir / "run.json").write_text(json.dumps({"draftgroupId": "143756"}), encoding="utf-8")

            self.assertEqual(infer_period_from_artifact_context(artifact_path), 2527)
            self.assertEqual(infer_draftgroup_from_artifact_context(artifact_path), 143756)

    def test_resolve_player_status_prefers_linestar_then_dk_fallback(self) -> None:
        linestar_feed = {
            "alpha guard": {"STAT": 4, "Notes": '[{"Note":"Out"}]'},
        }
        dk_feed = {
            "beta wing": {"name": "Beta Wing", "status": "Q", "is_disabled": False, "draft_alerts": []},
        }

        alpha = resolve_player_status("Alpha Guard", linestar_feed, dk_feed)
        beta = resolve_player_status("Beta Wing", linestar_feed, dk_feed)
        gamma = resolve_player_status("Gamma Big", linestar_feed, dk_feed)

        self.assertEqual(alpha["source"], "LS")
        self.assertEqual(alpha["level"], "HARD")
        self.assertEqual(beta["source"], "DK")
        self.assertEqual(beta["level"], "WARN")
        self.assertEqual(gamma["source"], "--")
        self.assertEqual(gamma["level"], "WARN")

    def test_build_prelock_report_includes_lock_context_and_counts(self) -> None:
        dk_feed = {
            "alpha guard": {
                "name": "Alpha Guard",
                "game_key": "AAA@BBB",
                "start_time": datetime(2026, 3, 13, 0, 30, tzinfo=timezone.utc),
                "status": "Q",
                "is_disabled": False,
                "draft_alerts": [],
            }
        }
        report = build_prelock_report(
            players=["Alpha Guard"],
            linestar_feed={},
            dk_feed=dk_feed,
            db_path=Path("/tmp/does-not-exist.db"),
            now_utc=datetime(2026, 3, 13, 0, 0, tzinfo=timezone.utc),
            l5_hard_minutes=8.0,
            l5_warn_minutes=12.0,
            period_id=2527,
            draftgroup_id=143756,
        )

        self.assertEqual(report["hardCount"], 0)
        self.assertEqual(report["warnCount"], 1)
        self.assertEqual(report["coverage"]["dk"]["count"], 1)
        self.assertEqual(report["players"][0]["gameKey"], "AAA@BBB")
        self.assertFalse(report["players"][0]["isLocked"])
        self.assertEqual(report["players"][0]["minutesToLock"], 30)


if __name__ == "__main__":
    unittest.main()
