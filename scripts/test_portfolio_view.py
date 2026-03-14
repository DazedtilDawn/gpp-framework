#!/usr/bin/env python3
"""Tests for deterministic portfolio analysis."""

from __future__ import annotations

import unittest
from copy import deepcopy
import json
import tempfile
from pathlib import Path

from portfolio_view import build_portfolio_data, compare_portfolios


def sample_artifact() -> dict:
    player_cards = [
        {"name": "Alpha Stud", "team": "AAA", "position": "PG", "salary": 9000, "projected": 48, "proj_own": 24, "leverage": 10, "bust_pct": 8, "boom_pct": 12, "optimal_pct": 22, "chalk_score": 18},
        {"name": "Alpha Core", "team": "AAA", "position": "SF", "salary": 6200, "projected": 33, "proj_own": 18, "leverage": 12, "bust_pct": 12, "boom_pct": 9, "optimal_pct": 17, "chalk_score": 11},
        {"name": "Beta Anchor", "team": "BBB", "position": "C", "salary": 8700, "projected": 44, "proj_own": 21, "leverage": 8, "bust_pct": 9, "boom_pct": 11, "optimal_pct": 19, "chalk_score": 14},
        {"name": "Gamma Wing", "team": "CCC", "position": "SF/PF", "salary": 5800, "projected": 29, "proj_own": 12, "leverage": 16, "bust_pct": 13, "boom_pct": 8, "optimal_pct": 15, "chalk_score": 8},
        {"name": "Gamma Punt", "team": "CCC", "position": "SG", "salary": 3600, "projected": 18, "proj_own": 7, "leverage": 14, "bust_pct": 19, "boom_pct": 4, "optimal_pct": 10, "chalk_score": 4},
        {"name": "Delta Value", "team": "DDD", "position": "PF", "salary": 3900, "projected": 20, "proj_own": 9, "leverage": 11, "bust_pct": 22, "boom_pct": 4, "optimal_pct": 9, "chalk_score": 5},
        {"name": "Echo Guard", "team": "EEE", "position": "PG/SG", "salary": 5500, "projected": 27, "proj_own": 11, "leverage": 15, "bust_pct": 11, "boom_pct": 7, "optimal_pct": 14, "chalk_score": 7},
        {"name": "Foxtrot Wing", "team": "FFF", "position": "SF", "salary": 6000, "projected": 30, "proj_own": 10, "leverage": 13, "bust_pct": 10, "boom_pct": 8, "optimal_pct": 13, "chalk_score": 6},
    ]
    return {
        "date": "2026-03-11T01:00:00",
        "games": {
            "count": 2,
            "keys": ["AAA@BBB", "CCC@DDD"],
            "environment": {
                "AAA@BBB": {"teams": ["AAA", "BBB"]},
                "CCC@DDD": {"teams": ["CCC", "DDD", "EEE", "FFF"]},
            },
        },
        "player_cards": player_cards,
        "story_cards": [
            {"lineup_index": 1, "conflict_count": 0, "lane_multipliers": {"bass": 1.04, "rhythm": 1.02}, "top_drivers": []},
            {"lineup_index": 2, "conflict_count": 0, "lane_multipliers": {"bass": 1.01, "rhythm": 1.01}, "top_drivers": []},
            {"lineup_index": 3, "conflict_count": 0, "lane_multipliers": {"bass": 0.99, "rhythm": 1.05}, "top_drivers": []},
        ],
        "lineups": [
            {
                "archetype": "A",
                "players": ["Alpha Stud", "Alpha Core", "Gamma Punt", "Delta Value"],
                "slot_assignment": {"PG": "Alpha Stud", "SF": "Alpha Core", "SG": "Gamma Punt", "PF": "Delta Value"},
                "salary": 22700,
                "projected": 119,
                "gpp_score": 100,
                "p_gt_300": 10,
                "p_gt_350": 2,
                "lineup_intelligence": {"confidence_score": 68, "fragility_score": 54, "strongest_signal": "Alpha", "weakest_assumption": "Gamma Punt sticks", "swap_sensitivity": "medium", "components": {"cheap_value_count": 2, "catalyst_count": 2}},
                "confidence_score": 68,
                "fragility_score": 54,
                "strongest_signal": "Alpha",
                "weakest_assumption": "Gamma Punt sticks",
                "swap_sensitivity": "medium",
                "stack": "2 AAA + 1 CCC + 1 DDD",
            },
            {
                "archetype": "B",
                "players": ["Alpha Stud", "Alpha Core", "Echo Guard", "Gamma Wing"],
                "slot_assignment": {"PG": "Alpha Stud", "SF": "Alpha Core", "G": "Echo Guard", "PF": "Gamma Wing"},
                "salary": 26500,
                "projected": 137,
                "gpp_score": 110,
                "p_gt_300": 14,
                "p_gt_350": 3,
                "lineup_intelligence": {"confidence_score": 74, "fragility_score": 40, "strongest_signal": "Core", "weakest_assumption": "Gamma Wing stays live", "swap_sensitivity": "low", "components": {"cheap_value_count": 0, "catalyst_count": 0}},
                "confidence_score": 74,
                "fragility_score": 40,
                "strongest_signal": "Core",
                "weakest_assumption": "Gamma Wing stays live",
                "swap_sensitivity": "low",
                "stack": "2 AAA + 1 CCC + 1 EEE",
            },
            {
                "archetype": "C",
                "players": ["Beta Anchor", "Alpha Core", "Echo Guard", "Foxtrot Wing"],
                "slot_assignment": {"C": "Beta Anchor", "SF": "Alpha Core", "G": "Echo Guard", "UTIL": "Foxtrot Wing"},
                "salary": 28400,
                "projected": 134,
                "gpp_score": 112,
                "p_gt_300": 12,
                "p_gt_350": 4,
                "lineup_intelligence": {"confidence_score": 62, "fragility_score": 48, "strongest_signal": "Leverage", "weakest_assumption": "Foxtrot Wing lands", "swap_sensitivity": "medium", "components": {"cheap_value_count": 0, "catalyst_count": 0}},
                "confidence_score": 62,
                "fragility_score": 48,
                "strongest_signal": "Leverage",
                "weakest_assumption": "Foxtrot Wing lands",
                "swap_sensitivity": "medium",
                "stack": "1 AAA + 1 BBB + 1 EEE + 1 FFF",
            },
        ],
    }


class PortfolioViewTests(unittest.TestCase):
    def test_exposure_counts_are_grounded(self) -> None:
        data = build_portfolio_data(sample_artifact())
        player_exposure = data["exposure"]["player_lookup"]
        team_exposure = data["exposure"]["team_lookup"]

        self.assertEqual(player_exposure["Alpha Core"]["lineups"], 3)
        self.assertEqual(player_exposure["Alpha Stud"]["lineups"], 2)
        self.assertEqual(team_exposure["AAA"]["lineups"], 3)
        self.assertEqual(team_exposure["AAA"]["slots"], 5)

    def test_overlap_counts_match_lineups(self) -> None:
        data = build_portfolio_data(sample_artifact())
        pair = next(row for row in data["pairs"] if row["left"] == 1 and row["right"] == 2)
        self.assertEqual(pair["shared_count"], 2)
        self.assertEqual(pair["shared_core_count"], 2)

    def test_compare_portfolios_reports_added_removed_players(self) -> None:
        old = build_portfolio_data(sample_artifact())
        updated_artifact = deepcopy(sample_artifact())
        updated_artifact["lineups"][1]["players"] = ["Alpha Stud", "Alpha Core", "Echo Guard", "Delta Value"]
        updated_artifact["lineups"][1]["slot_assignment"] = {
            "PG": "Alpha Stud",
            "SF": "Alpha Core",
            "G": "Echo Guard",
            "PF": "Delta Value",
        }
        updated_artifact["lineups"][1]["weakest_assumption"] = "Delta Value holds"
        updated_artifact["lineups"][1]["lineup_intelligence"]["weakest_assumption"] = "Delta Value holds"
        new = build_portfolio_data(updated_artifact)
        diff = compare_portfolios(old, new)

        self.assertIn("Delta Value", diff["player_exposure_changes"][0]["name"])
        self.assertIn("Gamma Wing", diff["removed_players"])
        self.assertIn("Delta Value", diff["added_lineups"][0]["summary"])

    def test_compare_portfolios_captures_quality_deltas_and_operator_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            old_dir = root / "old"
            new_dir = root / "new"
            old_dir.mkdir()
            new_dir.mkdir()
            old_path = old_dir / "latest_research.json"
            new_path = new_dir / "latest_research.json"
            old_path.write_text(json.dumps(sample_artifact()), encoding="utf-8")
            new_path.write_text(json.dumps(sample_artifact()), encoding="utf-8")
            (old_dir / "launch_status.json").write_text(
                json.dumps(
                    {
                        "entrySafe": True,
                        "readiness": {
                            "signalQuality": "low",
                            "runQualityLevel": "degraded",
                            "projectionCoveragePct": 62.0,
                            "ownershipCoveragePct": 8.0,
                            "fallbackProjectionPct": 18.0,
                        },
                    }
                ),
                encoding="utf-8",
            )
            (new_dir / "launch_status.json").write_text(
                json.dumps(
                    {
                        "entrySafe": True,
                        "readiness": {
                            "signalQuality": "high",
                            "runQualityLevel": "normal",
                            "projectionCoveragePct": 95.0,
                            "ownershipCoveragePct": 55.0,
                            "fallbackProjectionPct": 0.0,
                        },
                    }
                ),
                encoding="utf-8",
            )
            old_data = build_portfolio_data(json.loads(old_path.read_text()), artifact_path=old_path)
            new_artifact = deepcopy(sample_artifact())
            new_artifact["lineups"][0]["players"] = ["Alpha Stud", "Alpha Core", "Echo Guard", "Delta Value"]
            new_artifact["lineups"][0]["slot_assignment"] = {
                "PG": "Alpha Stud",
                "SF": "Alpha Core",
                "G": "Echo Guard",
                "PF": "Delta Value",
            }
            new_path.write_text(json.dumps(new_artifact), encoding="utf-8")
            new_data = build_portfolio_data(json.loads(new_path.read_text()), artifact_path=new_path)
            diff = compare_portfolios(old_data, new_data)

            self.assertEqual(diff["quality"]["signal_quality_old"], "low")
            self.assertEqual(diff["quality"]["signal_quality_new"], "high")
            self.assertIn("more_trustworthy", diff["operatorImpactSummary"])


if __name__ == "__main__":
    unittest.main()
