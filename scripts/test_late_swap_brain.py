#!/usr/bin/env python3
"""Unit tests for strict late-swap legality."""

from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime, timezone

from late_swap_core import (
    build_late_swap_inventory_payload,
    build_late_swap_recommendations_payload,
    build_lineup_inventory,
    build_prelock_watch_payload,
    generate_late_swap_report,
    normalize_dk_draftables,
)


def sample_payload() -> dict:
    return {
        "games": {
            "keys": ["AAA@BBB", "CCC@DDD"],
            "environment": {
                "AAA@BBB": {"teams": ["AAA", "BBB"]},
                "CCC@DDD": {"teams": ["CCC", "DDD"]},
            },
        },
        "story_cards": [
            {
                "lineup_index": 1,
                "lane_multipliers": {"bass": 1.04, "rhythm": 1.02, "melody": 1.01, "harmony": 1.00},
                "top_drivers": [{"boost_pct": 15.0}],
                "conflict_count": 0,
            }
        ],
        "player_cards": [
            {"name": "Alpha Guard", "team": "AAA", "position": "PG", "base_positions": ["PG"], "salary": 7000, "projected": 36, "floor": 28, "ceiling": 48, "bust_pct": 9, "optimal_pct": 18, "leverage": 12, "proj_own": 14},
            {"name": "Alpha Wing", "team": "AAA", "position": "SG/SF", "base_positions": ["SG", "SF"], "salary": 6200, "projected": 31, "floor": 24, "ceiling": 42, "bust_pct": 11, "optimal_pct": 14, "leverage": 10, "proj_own": 16},
            {"name": "Beta Big", "team": "BBB", "position": "C", "base_positions": ["C"], "salary": 6600, "projected": 34, "floor": 26, "ceiling": 45, "bust_pct": 10, "optimal_pct": 17, "leverage": 9, "proj_own": 15},
            {"name": "Gamma Guard", "team": "CCC", "position": "PG/SG", "base_positions": ["PG", "SG"], "salary": 5400, "projected": 28, "floor": 20, "ceiling": 40, "bust_pct": 15, "optimal_pct": 13, "leverage": 18, "proj_own": 9},
            {"name": "Gamma Wing", "team": "CCC", "position": "SF/PF", "base_positions": ["SF", "PF"], "salary": 5000, "projected": 27, "floor": 18, "ceiling": 38, "bust_pct": 16, "optimal_pct": 12, "leverage": 19, "proj_own": 8},
            {
                "name": "Delta Value",
                "team": "DDD",
                "position": "PF/C",
                "base_positions": ["PF", "C"],
                "salary": 4200,
                "projected": 24,
                "floor": 14,
                "ceiling": 35,
                "bust_pct": 21,
                "optimal_pct": 11,
                "leverage": 8,
                "proj_own": 18,
                "participationTrust": {
                    "gateStatus": "warn",
                    "gateReason": "ghost_player_warn",
                    "gateSubreasons": ["thin_minutes"],
                    "initialState": "warn",
                    "currentState": "warn",
                    "transitionReason": "initial_classification",
                    "updatedAt": "2026-03-07T00:00:00Z",
                    "stateHistory": [{"state": "warn", "reason": "ghost_player_warn", "updatedAt": "2026-03-07T00:00:00Z"}],
                    "roleEvidence": {"avgL5Minutes": 10.0},
                    "contextEvidence": {"contextConsistencyScore": 0.42},
                    "officialEvidence": {"snapshots": []},
                },
                "trustFragile": True,
                "trustPenaltyPoints": 2,
                "trustPenaltyReasons": ["ghost_player_warn"],
            },
            {"name": "Late Safe", "team": "CCC", "position": "PG", "base_positions": ["PG"], "salary": 6900, "projected": 38, "floor": 31, "ceiling": 47, "bust_pct": 7, "optimal_pct": 19, "leverage": 11, "proj_own": 18},
            {"name": "Late Aggro", "team": "CCC", "position": "PG", "base_positions": ["PG"], "salary": 7000, "projected": 33, "floor": 22, "ceiling": 53, "bust_pct": 18, "optimal_pct": 21, "leverage": 24, "proj_own": 7},
            {"name": "Late Block", "team": "DDD", "position": "PG", "base_positions": ["PG"], "salary": 6800, "projected": 35, "floor": 29, "ceiling": 44, "bust_pct": 8, "optimal_pct": 20, "leverage": 10, "proj_own": 22},
            {"name": "Started Trap", "team": "BBB", "position": "PG", "base_positions": ["PG"], "salary": 6500, "projected": 37, "floor": 30, "ceiling": 46, "bust_pct": 8, "optimal_pct": 18, "leverage": 10, "proj_own": 20},
        ],
        "lineups": [
            {
                "archetype": "TEST",
                "players": [
                    "Alpha Guard",
                    "Alpha Wing",
                    "Beta Big",
                    "Gamma Guard",
                    "Gamma Wing",
                    "Delta Value",
                    "Late Block",
                    "Late Aggro",
                ],
                "slot_assignment": {
                    "PG": "Alpha Guard",
                    "SG": "Alpha Wing",
                    "SF": "Gamma Wing",
                    "PF": "Delta Value",
                    "C": "Beta Big",
                    "G": "Gamma Guard",
                    "F": "Late Block",
                    "UTIL": "Late Aggro",
                },
                "salary": 48200,
                "projected": 258,
                "p_gt_300": 8.0,
                "confidence_score": 58,
                "fragility_score": 62,
                "strongest_signal": "Lane agreement",
                "weakest_assumption": "Delta Value keeps the cheap catalyst minutes",
                "swap_sensitivity": "high",
            }
        ],
    }


def sample_dk_state() -> dict:
    return {
        "source": "fixture",
        "draftgroup_id": 999999,
        "salary_cap": 50000,
        "games": {
            "AAA@BBB": {"game_key": "AAA@BBB", "start_time": datetime(2026, 3, 7, 0, 0, tzinfo=timezone.utc), "competition_name": "AAA @ BBB"},
            "CCC@DDD": {"game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "competition_name": "CCC @ DDD"},
        },
        "players": [
            {"name": "Alpha Guard", "team": "AAA", "positions": ["PG"], "salary": 7000, "game_key": "AAA@BBB", "start_time": datetime(2026, 3, 7, 0, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Alpha Wing", "team": "AAA", "positions": ["SG", "SF"], "salary": 6200, "game_key": "AAA@BBB", "start_time": datetime(2026, 3, 7, 0, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Beta Big", "team": "BBB", "positions": ["C"], "salary": 6600, "game_key": "AAA@BBB", "start_time": datetime(2026, 3, 7, 0, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Gamma Guard", "team": "CCC", "positions": ["PG", "SG"], "salary": 5400, "game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Gamma Wing", "team": "CCC", "positions": ["SF", "PF"], "salary": 5000, "game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Delta Value", "team": "DDD", "positions": ["PF", "C"], "salary": 4200, "game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Late Safe", "team": "CCC", "positions": ["PG"], "salary": 6900, "game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Late Aggro", "team": "CCC", "positions": ["PG"], "salary": 7000, "game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Late Block", "team": "DDD", "positions": ["PG"], "salary": 6800, "game_key": "CCC@DDD", "start_time": datetime(2026, 3, 7, 2, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
            {"name": "Started Trap", "team": "BBB", "positions": ["PG"], "salary": 6500, "game_key": "AAA@BBB", "start_time": datetime(2026, 3, 7, 0, 0, tzinfo=timezone.utc), "status": "", "draft_alerts": [], "is_disabled": False, "is_swappable": True},
        ],
    }


class LateSwapBrainTests(unittest.TestCase):
    def test_draftables_classic_detection_uses_raw_slot_ids_before_dedupe(self) -> None:
        payload = {
            "draftables": [
                {
                    "displayName": "Alpha Flex",
                    "teamAbbreviation": "AAA",
                    "position": "PG",
                    "salary": 7000,
                    "rosterSlotId": roster_slot_id,
                    "competition": {"name": "AAA @ BBB", "startTime": "2026-03-07T00:00:00Z"},
                }
                for roster_slot_id in (458, 459, 460, 461, 462, 463, 464, 465)
            ]
        }
        normalized = normalize_dk_draftables(payload, draftgroup_id=999999)
        self.assertTrue(normalized["is_classic"])
        self.assertEqual(normalized["slot_count"], 8)
        self.assertEqual(len(normalized["players"]), 1)

    def test_pre_first_lock_has_no_locked_slots(self) -> None:
        inventory = build_lineup_inventory(
            sample_payload(),
            sample_dk_state(),
            lineup_index=0,
            now_utc=datetime(2026, 3, 6, 23, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(len(inventory["locked_slots"]), 0)
        self.assertEqual(len(inventory["unlocked_slots"]), 8)

    def test_mixed_lock_state_marks_started_games_locked(self) -> None:
        inventory = build_lineup_inventory(
            sample_payload(),
            sample_dk_state(),
            lineup_index=0,
            now_utc=datetime(2026, 3, 7, 0, 30, tzinfo=timezone.utc),
        )
        locked_names = {slot["name"] for slot in inventory["locked_slots"]}
        self.assertEqual(locked_names, {"Alpha Guard", "Alpha Wing", "Beta Big"})

    def test_started_game_candidate_is_not_legal_addable(self) -> None:
        inventory = build_lineup_inventory(
            sample_payload(),
            sample_dk_state(),
            lineup_index=0,
            now_utc=datetime(2026, 3, 7, 0, 30, tzinfo=timezone.utc),
        )
        addable_names = {player["name"] for player in inventory["legal_addable_pool"]}
        self.assertNotIn("Started Trap", addable_names)

    def test_locked_rostered_player_cannot_be_removed(self) -> None:
        report = generate_late_swap_report(
            sample_payload(),
            sample_dk_state(),
            now_utc=datetime(2026, 3, 7, 0, 30, tzinfo=timezone.utc),
            lineup_indices=[0],
        )
        recs = report["reports"][0]["recommendations"]
        for rec in recs.values():
            self.assertNotIn("Alpha Guard", rec["swap"])
            self.assertNotIn("Alpha Wing", rec["swap"])
            self.assertNotIn("Beta Big", rec["swap"])

    def test_no_swap_when_every_game_is_locked(self) -> None:
        dk_state = deepcopy(sample_dk_state())
        report = generate_late_swap_report(
            sample_payload(),
            dk_state,
            now_utc=datetime(2026, 3, 7, 3, 0, tzinfo=timezone.utc),
            lineup_indices=[0],
        )
        recs = report["reports"][0]["recommendations"]
        self.assertEqual(recs["safe"]["swap"], "NO SWAP")
        self.assertEqual(recs["aggressive"]["swap"], "NO SWAP")
        self.assertEqual(recs["block"]["swap"], "NO SWAP")

    def test_structured_swap_payloads_include_lock_context(self) -> None:
        report = generate_late_swap_report(
            sample_payload(),
            sample_dk_state(),
            now_utc=datetime(2026, 3, 7, 0, 30, tzinfo=timezone.utc),
            lineup_indices=[0],
        )
        inventory_payload = build_late_swap_inventory_payload(report)
        recommendations_payload = build_late_swap_recommendations_payload(report)
        watch_payload = build_prelock_watch_payload(report)

        slot = inventory_payload["lineups"][0]["inventory"]["slots"][0]
        self.assertIn("gameStartTimeEt", slot)
        self.assertIn("isLocked", slot)
        self.assertIn("minutesToLock", slot)
        self.assertIn("lockWindow", slot)
        self.assertIn("recommendations", recommendations_payload["lineups"][0])
        self.assertIn("lateWindowCount", watch_payload["lineups"][0])

    def test_prelock_watch_tags_trust_fragile_values(self) -> None:
        report = generate_late_swap_report(
            sample_payload(),
            sample_dk_state(),
            now_utc=datetime(2026, 3, 7, 0, 30, tzinfo=timezone.utc),
            lineup_indices=[0],
        )
        watch_payload = build_prelock_watch_payload(report)
        fragile = watch_payload["lineups"][0]["trustFragileValues"]

        self.assertTrue(any(item["name"] == "Delta Value" for item in fragile))
        self.assertEqual(watch_payload["lineups"][0]["tags"], ["trust_fragile_value"])


if __name__ == "__main__":
    unittest.main()
