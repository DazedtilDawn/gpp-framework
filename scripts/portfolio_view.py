#!/usr/bin/env python3
"""Deterministic portfolio analysis for Harmony artifacts."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from slate_intelligence import (
    DEFAULT_ARTIFACT,
    SLOT_ORDER,
    annotate_payload_lineups,
    assign_role_lineups,
    build_enriched_lineups,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze Harmony lineups as a portfolio")
    parser.add_argument(
        "artifact",
        nargs="?",
        default=str(DEFAULT_ARTIFACT),
        help="Path to Harmony artifact JSON (default: latest_research.json)",
    )
    parser.add_argument(
        "--compare",
        default="",
        help="Optional second artifact JSON for run-to-run change reporting",
    )
    parser.add_argument(
        "--output",
        "-o",
        default="",
        help="Markdown output path (default: artifact sibling/portfolio_view.md)",
    )
    parser.add_argument(
        "--json-output",
        default="",
        help="Optional JSON output path",
    )
    parser.add_argument(
        "--title",
        default="",
        help="Optional markdown title override",
    )
    return parser.parse_args()


def safe_float(value: object, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_int(value: object, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def compact_list(items: Sequence[str], limit: int = 8) -> str:
    filtered = [str(item).strip() for item in items if str(item).strip()]
    if not filtered:
        return "-"
    if len(filtered) <= limit:
        return ", ".join(filtered)
    head = ", ".join(filtered[:limit])
    return f"{head}, +{len(filtered) - limit} more"


def format_percent(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}%"


def format_salary(value: object) -> str:
    return f"${safe_int(value):,}"


def ownership_pct(value: object) -> float:
    numeric = safe_float(value)
    return numeric * 100.0 if 0.0 <= numeric <= 1.0 else numeric


def role_label(index: int, role_lookup: Dict[int, str]) -> str:
    return role_lookup.get(index, "")


def lineup_fingerprint(lineup: dict) -> str:
    assignment = dict(lineup.get("slot_assignment", {}) or {})
    return "|".join(f"{slot}:{assignment.get(slot, '')}" for slot in SLOT_ORDER if str(assignment.get(slot, "")).strip())


def lineup_summary(profile: dict, player_limit: int = 4) -> str:
    head = profile["player_names"][:player_limit]
    suffix = f" +{len(profile['player_names']) - player_limit}" if len(profile["player_names"]) > player_limit else ""
    return f"{profile['archetype']} | {compact_list(head, limit=player_limit)}{suffix}"


def load_artifact(path: Path) -> dict:
    payload = json.loads(path.read_text())
    if any(
        "confidence_score" not in (lineup or {})
        or "lineup_intelligence" not in (lineup or {})
        for lineup in payload.get("lineups", []) or []
    ):
        payload = annotate_payload_lineups(payload)
    return payload


def quality_rank(value: object) -> int:
    text = str(value or "").strip().lower()
    if text == "high":
        return 3
    if text == "medium":
        return 2
    if text == "low":
        return 1
    return 0


def load_run_quality(payload: dict, artifact_path: Optional[Path]) -> dict:
    embedded = dict(payload.get("run_quality") or payload.get("runQuality") or {})
    if embedded:
        return {
            "entry_safe": embedded.get("entrySafe"),
            "signal_quality": str(embedded.get("signalQuality", "")).strip().lower() or None,
            "run_quality_level": str(embedded.get("runQualityLevel", "")).strip().lower() or None,
            "run_quality_banner": str(embedded.get("runQualityBanner", "")).strip() or None,
            "projection_coverage_pct": safe_float(embedded.get("projectionCoveragePct")),
            "ownership_coverage_pct": safe_float(embedded.get("ownershipCoveragePct")),
            "fallback_projection_pct": safe_float(embedded.get("fallbackProjectionPct")),
        }
    if not artifact_path:
        return {
            "entry_safe": None,
            "signal_quality": None,
            "run_quality_level": None,
            "run_quality_banner": None,
            "projection_coverage_pct": 0.0,
            "ownership_coverage_pct": 0.0,
            "fallback_projection_pct": 0.0,
        }
    status_path = artifact_path.with_name("launch_status.json")
    if not status_path.exists():
        return {
            "entry_safe": None,
            "signal_quality": None,
            "run_quality_level": None,
            "run_quality_banner": None,
            "projection_coverage_pct": 0.0,
            "ownership_coverage_pct": 0.0,
            "fallback_projection_pct": 0.0,
        }
    try:
        launch_status = json.loads(status_path.read_text())
    except Exception:
        return {
            "entry_safe": None,
            "signal_quality": None,
            "run_quality_level": None,
            "run_quality_banner": None,
            "projection_coverage_pct": 0.0,
            "ownership_coverage_pct": 0.0,
            "fallback_projection_pct": 0.0,
        }
    readiness = dict(launch_status.get("readiness") or {})
    return {
        "entry_safe": launch_status.get("entrySafe"),
        "signal_quality": str(readiness.get("signalQuality", "")).strip().lower() or None,
        "run_quality_level": str(readiness.get("runQualityLevel", "")).strip().lower() or None,
        "run_quality_banner": str(readiness.get("runQualityBanner", "")).strip() or None,
        "projection_coverage_pct": safe_float(readiness.get("projectionCoveragePct")),
        "ownership_coverage_pct": safe_float(readiness.get("ownershipCoveragePct")),
        "fallback_projection_pct": safe_float(readiness.get("fallbackProjectionPct")),
    }


def build_portfolio_profiles(payload: dict) -> Tuple[List[dict], Dict[str, dict]]:
    enriched = build_enriched_lineups(payload)
    roles = assign_role_lineups(enriched)
    role_lookup: Dict[int, str] = {}
    for role_name, role in roles.items():
        role_lookup[safe_int(role.get("lineup", {}).get("index"))] = role_name

    profiles: List[dict] = []
    for lineup in enriched:
        players = [dict(player) for player in lineup.get("players", []) or []]
        for player in players:
            player["ownership_pct"] = ownership_pct(player.get("proj_own"))
        team_counts = Counter(str(player.get("team", "")).strip() for player in players if str(player.get("team", "")).strip())
        game_counts = Counter(str(player.get("game_key", "")).strip() for player in players if str(player.get("game_key", "")).strip())
        anchors = [player["name"] for player in players if str(player.get("role", "")) == "anchor"]
        catalysts = [player["name"] for player in players if str(player.get("role", "")) == "catalyst"]
        cheap_values = [player["name"] for player in players if safe_int(player.get("salary")) <= 4500]
        value_bridges = [player["name"] for player in players if safe_int(player.get("salary")) <= 4000]
        fragile_unlocks = [
            player["name"]
            for player in players
            if str(player.get("role", "")) == "catalyst" and safe_float(player.get("bust_pct")) >= 15.0
        ]
        profile = {
            "index": safe_int(lineup.get("index")),
            "label": f"L{safe_int(lineup.get('index'))}",
            "role": role_label(safe_int(lineup.get("index")), role_lookup),
            "archetype": str(lineup.get("archetype", "")).strip(),
            "stack": str(lineup.get("stack", "")).strip(),
            "salary": safe_int(lineup.get("salary")),
            "salary_left": safe_int(lineup.get("salary_left")),
            "projected": safe_float(lineup.get("projected")),
            "gpp_score": safe_float(lineup.get("gpp_score")),
            "confidence_score": safe_int(lineup.get("confidence_score")),
            "fragility_score": safe_int(lineup.get("fragility_score")),
            "strongest_signal": str(lineup.get("strongest_signal", "")).strip(),
            "weakest_assumption": str(lineup.get("weakest_assumption", "")).strip(),
            "swap_sensitivity": str(lineup.get("swap_sensitivity", "")).strip(),
            "players": players,
            "player_names": [player["name"] for player in players],
            "player_set": {player["name"] for player in players},
            "core_set": {player["name"] for player in players if str(player.get("role", "")) != "catalyst"},
            "team_counts": dict(team_counts),
            "teams": [team for team, _ in team_counts.most_common()],
            "game_counts": dict(game_counts),
            "games": [game for game, _ in game_counts.most_common()],
            "anchors": anchors,
            "catalysts": catalysts,
            "cheap_values": cheap_values,
            "value_bridges": value_bridges,
            "fragile_unlocks": fragile_unlocks,
            "lineup_intelligence": dict(lineup.get("intelligence", {}) or {}),
            "components": dict(lineup.get("components", {}) or {}),
            "fingerprint": lineup_fingerprint(lineup),
        }
        profiles.append(profile)

    role_profiles = {}
    for role_name, role in roles.items():
        lineup = role.get("lineup", {}) or {}
        idx = safe_int(lineup.get("index"))
        profile = next((item for item in profiles if item["index"] == idx), None)
        if profile:
            role_profiles[role_name] = {
                "index": idx,
                "reused": bool(role.get("reused", False)),
                "fingerprint": profile["fingerprint"],
                "profile": profile,
            }
    return profiles, role_profiles


def build_exposure_rows(
    lineup_counts: Counter,
    slot_counts: Counter,
    lineup_total: int,
    slot_total: int,
    key_name: str,
) -> List[dict]:
    rows = []
    for key, count in sorted(lineup_counts.items(), key=lambda item: (-item[1], str(item[0]))):
        slots = slot_counts.get(key, count)
        rows.append(
            {
                key_name: key,
                "lineups": count,
                "lineup_pct": round((count / max(lineup_total, 1)) * 100.0, 1),
                "slots": slots,
                "slot_pct": round((slots / max(slot_total, 1)) * 100.0, 1),
            }
        )
    return rows


def build_exposure_summary(profiles: Sequence[dict]) -> dict:
    lineup_total = len(profiles)
    slot_total = sum(len(profile["players"]) for profile in profiles)

    player_lineup = Counter()
    player_slots = Counter()
    team_lineup = Counter()
    team_slots = Counter()
    game_lineup = Counter()
    game_slots = Counter()
    anchor_lineup = Counter()
    anchor_slots = Counter()
    catalyst_lineup = Counter()
    catalyst_slots = Counter()
    cheap_lineup = Counter()
    cheap_slots = Counter()

    for profile in profiles:
        seen_players = set()
        seen_teams = set()
        seen_games = set()
        seen_anchors = set()
        seen_catalysts = set()
        seen_cheap = set()

        for player in profile["players"]:
            name = player["name"]
            player_slots[name] += 1
            seen_players.add(name)

            team = str(player.get("team", "")).strip()
            if team:
                team_slots[team] += 1
                seen_teams.add(team)

            game = str(player.get("game_key", "")).strip()
            if game:
                game_slots[game] += 1
                seen_games.add(game)

            if str(player.get("role", "")) == "anchor":
                anchor_slots[name] += 1
                seen_anchors.add(name)
            if str(player.get("role", "")) == "catalyst":
                catalyst_slots[name] += 1
                seen_catalysts.add(name)
            if safe_int(player.get("salary")) <= 4500:
                cheap_slots[name] += 1
                seen_cheap.add(name)

        player_lineup.update(seen_players)
        team_lineup.update(seen_teams)
        game_lineup.update(seen_games)
        anchor_lineup.update(seen_anchors)
        catalyst_lineup.update(seen_catalysts)
        cheap_lineup.update(seen_cheap)

    return {
        "lineup_total": lineup_total,
        "slot_total": slot_total,
        "players": build_exposure_rows(player_lineup, player_slots, lineup_total, slot_total, "name"),
        "teams": build_exposure_rows(team_lineup, team_slots, lineup_total, slot_total, "team"),
        "games": build_exposure_rows(game_lineup, game_slots, lineup_total, slot_total, "game"),
        "anchors": build_exposure_rows(anchor_lineup, anchor_slots, lineup_total, slot_total, "name"),
        "catalysts": build_exposure_rows(catalyst_lineup, catalyst_slots, lineup_total, slot_total, "name"),
        "cheap_values": build_exposure_rows(cheap_lineup, cheap_slots, lineup_total, slot_total, "name"),
        "player_lookup": {row["name"]: row for row in build_exposure_rows(player_lineup, player_slots, lineup_total, slot_total, "name")},
        "team_lookup": {row["team"]: row for row in build_exposure_rows(team_lineup, team_slots, lineup_total, slot_total, "team")},
        "game_lookup": {row["game"]: row for row in build_exposure_rows(game_lineup, game_slots, lineup_total, slot_total, "game")},
    }


def build_overlap_pairs(profiles: Sequence[dict]) -> List[dict]:
    rows = []
    by_index = {profile["index"]: profile for profile in profiles}
    for left, right in combinations(profiles, 2):
        shared_players = sorted(left["player_set"] & right["player_set"])
        shared_core = sorted(left["core_set"] & right["core_set"])
        rows.append(
            {
                "left": left["index"],
                "right": right["index"],
                "left_label": left["label"],
                "right_label": right["label"],
                "shared_players": shared_players,
                "shared_count": len(shared_players),
                "shared_core": shared_core,
                "shared_core_count": len(shared_core),
                "same_stack": bool(left["stack"] and left["stack"] == right["stack"]),
                "salary_gap": abs(left["salary"] - right["salary"]),
                "salary_left_gap": abs(left["salary_left"] - right["salary_left"]),
            }
        )
    rows.sort(key=lambda row: (-row["shared_count"], -row["shared_core_count"], row["left"], row["right"]))
    return rows


def build_overlap_matrix(profiles: Sequence[dict], pairs: Sequence[dict]) -> List[List[str]]:
    cells: Dict[Tuple[int, int], str] = {}
    for row in pairs:
        value = f"{row['shared_count']}/{row['shared_core_count']}"
        cells[(row["left"], row["right"])] = value
        cells[(row["right"], row["left"])] = value

    matrix = []
    header = ["Lineup"] + [profile["label"] for profile in profiles]
    matrix.append(header)
    for profile in profiles:
        row = [profile["label"]]
        for other in profiles:
            if profile["index"] == other["index"]:
                row.append("--")
            else:
                row.append(cells.get((profile["index"], other["index"]), "0/0"))
        matrix.append(row)
    return matrix


def build_duplication_risk(profiles: Sequence[dict], exposure: dict, pairs: Sequence[dict]) -> dict:
    pair_lookup: Dict[int, List[dict]] = defaultdict(list)
    for pair in pairs:
        pair_lookup[pair["left"]].append(pair)
        pair_lookup[pair["right"]].append(pair)

    stack_counts = Counter(profile["stack"] for profile in profiles if profile["stack"])
    player_exposure = exposure["player_lookup"]

    lineup_rows = []
    repeated_chalk: Counter = Counter()
    repeated_bridges: Counter = Counter()
    repeated_fragile: Counter = Counter()
    repeated_stacks = Counter(stack for stack, count in stack_counts.items() if count > 1)

    lineup_total = max(len(profiles), 1)
    chalk_repeat_cutoff = max(2, (lineup_total + 1) // 2)

    for profile in profiles:
        overlaps = pair_lookup.get(profile["index"], [])
        max_shared = max((item["shared_count"] for item in overlaps), default=0)
        max_shared_core = max((item["shared_core_count"] for item in overlaps), default=0)

        repeated_chalk_players = []
        for player in profile["players"]:
            own = ownership_pct(player.get("proj_own"))
            count = player_exposure.get(player["name"], {}).get("lineups", 0)
            if own >= 20.0 and count >= chalk_repeat_cutoff:
                repeated_chalk_players.append(player["name"])
                repeated_chalk[player["name"]] += 1

        repeated_bridge_players = []
        for name in profile["value_bridges"]:
            count = player_exposure.get(name, {}).get("lineups", 0)
            if count >= 2:
                repeated_bridge_players.append(name)
                repeated_bridges[name] += 1

        repeated_fragile_players = []
        for name in profile["fragile_unlocks"]:
            count = player_exposure.get(name, {}).get("lineups", 0)
            if count >= 2:
                repeated_fragile_players.append(name)
                repeated_fragile[name] += 1

        score = 0
        reasons = []

        if max_shared >= 5:
            score += 14
            reasons.append(f"shares {max_shared}/8 players with another shell")
        elif max_shared >= 4:
            score += 9
            reasons.append(f"shares {max_shared}/8 players with another shell")
        elif max_shared >= 3:
            score += 4

        if max_shared_core >= 4:
            score += 12
            reasons.append(f"shares {max_shared_core} core pieces with another shell")
        elif max_shared_core >= 3:
            score += 7
        elif max_shared_core >= 2:
            score += 3

        if repeated_chalk_players:
            score += min(len(repeated_chalk_players) * 4, 12)
            reasons.append(f"repeated chalk: {compact_list(sorted(set(repeated_chalk_players)), limit=3)}")

        if repeated_bridge_players:
            score += len(repeated_bridge_players) * 5
            reasons.append(f"value bridges repeat: {compact_list(sorted(set(repeated_bridge_players)), limit=3)}")

        if repeated_fragile_players:
            score += len(repeated_fragile_players) * 5
            reasons.append(f"fragile unlocks repeat: {compact_list(sorted(set(repeated_fragile_players)), limit=3)}")

        if profile["stack"] and stack_counts.get(profile["stack"], 0) > 1:
            score += 6
            reasons.append("stack structure repeats")

        if profile["salary_left"] <= 300:
            score += 4
        elif profile["salary_left"] <= 700:
            score += 2

        if score >= 24:
            label = "high"
        elif score >= 12:
            label = "medium"
        else:
            label = "low"

        lineup_rows.append(
            {
                "lineup": profile["label"],
                "archetype": profile["archetype"],
                "label": label,
                "score": score,
                "max_shared": max_shared,
                "max_shared_core": max_shared_core,
                "reasons": reasons[:3] or ["no obvious duplication pressure"],
            }
        )

    summary = {
        "repeated_chalk": [
            {"name": name, "portfolio_lineups": count}
            for name, count in sorted(repeated_chalk.items(), key=lambda item: (-item[1], item[0]))
        ],
        "repeated_value_bridges": [
            {"name": name, "portfolio_lineups": count}
            for name, count in sorted(repeated_bridges.items(), key=lambda item: (-item[1], item[0]))
        ],
        "repeated_fragile_unlocks": [
            {"name": name, "portfolio_lineups": count}
            for name, count in sorted(repeated_fragile.items(), key=lambda item: (-item[1], item[0]))
        ],
        "repeated_stacks": [
            {"stack": stack, "portfolio_lineups": count}
            for stack, count in sorted(repeated_stacks.items(), key=lambda item: (-item[1], item[0]))
        ],
    }
    return {"lineups": lineup_rows, "summary": summary}


def build_diversity_summary(profiles: Sequence[dict], pairs: Sequence[dict], exposure: dict, roles: Dict[str, dict]) -> dict:
    avg_pair = mean(row["shared_count"] for row in pairs) if pairs else 0.0
    max_pair = max((row["shared_count"] for row in pairs), default=0)
    avg_pair_core = mean(row["shared_core_count"] for row in pairs) if pairs else 0.0
    unique_players = len(exposure["players"])
    top_player = exposure["players"][0] if exposure["players"] else None
    top_game = exposure["games"][0] if exposure["games"] else None
    archetypes = Counter(profile["archetype"] for profile in profiles if profile["archetype"])

    role_pairs = []
    for left, right in combinations(("primary", "contrarian", "chaos"), 2):
        if left not in roles or right not in roles:
            continue
        left_profile = roles[left]["profile"]
        right_profile = roles[right]["profile"]
        shared = len(left_profile["player_set"] & right_profile["player_set"])
        shared_core = len(left_profile["core_set"] & right_profile["core_set"])
        role_pairs.append(
            {
                "left": left,
                "right": right,
                "shared_count": shared,
                "shared_core_count": shared_core,
            }
        )

    meaningful_roles = all(item["shared_count"] <= 4 and item["shared_core_count"] <= 3 for item in role_pairs) if role_pairs else True
    if avg_pair <= 3.0 and (top_player or {}).get("lineup_pct", 0.0) <= 66.7:
        label = "wide"
    elif avg_pair <= 4.25 and (top_player or {}).get("lineup_pct", 0.0) <= 80.0:
        label = "balanced"
    else:
        label = "tight"

    notes = []
    notes.append(
        f"Average pair overlap is {avg_pair:.2f}/8 with a max of {max_pair}/8 (core overlap {avg_pair_core:.2f})."
    )
    notes.append(f"Portfolio uses {unique_players} unique players across {len(profiles)} lineups.")
    if top_player:
        notes.append(
            f"Top player concentration is {top_player['name']} at {format_percent(top_player['lineup_pct'])} exposure."
        )
    if top_game:
        notes.append(
            f"Top game concentration is {top_game['game']} in {format_percent(top_game['lineup_pct'])} of lineups ({top_game['slots']} roster spots)."
        )
    if archetypes:
        notes.append(
            "Archetype mix: "
            + ", ".join(f"{name} x{count}" for name, count in archetypes.most_common())
            + "."
        )
    notes.append(
        "Primary / Contrarian / Chaos are "
        + ("meaningfully different." if meaningful_roles else "not meaningfully separated yet.")
    )

    return {
        "label": label,
        "avg_pair_overlap": round(avg_pair, 2),
        "max_pair_overlap": max_pair,
        "avg_pair_core_overlap": round(avg_pair_core, 2),
        "unique_players": unique_players,
        "role_pairs": role_pairs,
        "meaningful_roles": meaningful_roles,
        "notes": notes,
    }


def build_portfolio_data(payload: dict, artifact_path: Optional[Path] = None) -> dict:
    if any(
        "confidence_score" not in (lineup or {})
        or "lineup_intelligence" not in (lineup or {})
        for lineup in payload.get("lineups", []) or []
    ):
        payload = annotate_payload_lineups(dict(payload))

    profiles, roles = build_portfolio_profiles(payload)
    exposure = build_exposure_summary(profiles)
    pairs = build_overlap_pairs(profiles)
    overlap_matrix = build_overlap_matrix(profiles, pairs)
    duplication = build_duplication_risk(profiles, exposure, pairs)
    diversity = build_diversity_summary(profiles, pairs, exposure, roles)
    run_quality = load_run_quality(payload, artifact_path)

    avg_confidence = round(mean(profile["confidence_score"] for profile in profiles), 1) if profiles else 0.0
    avg_fragility = round(mean(profile["fragility_score"] for profile in profiles), 1) if profiles else 0.0
    avg_salary_left = round(mean(profile["salary_left"] for profile in profiles), 1) if profiles else 0.0
    fragile_punt_slots = int(sum(len(profile["fragile_unlocks"]) for profile in profiles))

    return {
        "artifact_path": str(artifact_path) if artifact_path else "",
        "artifact_timestamp": str(payload.get("date", "")).strip(),
        "lineup_count": len(profiles),
        "profiles": profiles,
        "roles": roles,
        "exposure": exposure,
        "pairs": pairs,
        "overlap_matrix": overlap_matrix,
        "duplication": duplication,
        "diversity": diversity,
        "run_quality": run_quality,
        "summary": {
            "avg_confidence": avg_confidence,
            "avg_fragility": avg_fragility,
            "avg_salary_left": avg_salary_left,
            "fragile_punt_slots": fragile_punt_slots,
        },
    }


def exposure_diff_rows(old_rows: Sequence[dict], new_rows: Sequence[dict], key_name: str) -> List[dict]:
    old_lookup = {row[key_name]: row for row in old_rows}
    new_lookup = {row[key_name]: row for row in new_rows}
    rows = []
    for key in sorted(set(old_lookup) | set(new_lookup)):
        old = old_lookup.get(key, {})
        new = new_lookup.get(key, {})
        old_pct = safe_float(old.get("lineup_pct"))
        new_pct = safe_float(new.get("lineup_pct"))
        old_count = safe_int(old.get("lineups"))
        new_count = safe_int(new.get("lineups"))
        if old_count == new_count and round(old_pct, 1) == round(new_pct, 1):
            continue
        rows.append(
            {
                key_name: key,
                "old_lineups": old_count,
                "new_lineups": new_count,
                "old_pct": round(old_pct, 1),
                "new_pct": round(new_pct, 1),
                "delta_pct": round(new_pct - old_pct, 1),
            }
        )
    rows.sort(key=lambda row: (-abs(row["delta_pct"]), str(row[key_name])))
    return rows


def compare_role_shells(old_roles: Dict[str, dict], new_roles: Dict[str, dict]) -> List[dict]:
    rows = []
    for role_name in ("primary", "contrarian", "chaos"):
        old = old_roles.get(role_name)
        new = new_roles.get(role_name)
        if not old and not new:
            continue
        old_profile = old.get("profile") if old else None
        new_profile = new.get("profile") if new else None
        if not old_profile or not new_profile:
            continue
        added = sorted(new_profile["player_set"] - old_profile["player_set"])
        removed = sorted(old_profile["player_set"] - new_profile["player_set"])
        rows.append(
            {
                "role": role_name,
                "changed": old_profile["fingerprint"] != new_profile["fingerprint"],
                "old_archetype": old_profile["archetype"],
                "new_archetype": new_profile["archetype"],
                "old_confidence": old_profile["confidence_score"],
                "new_confidence": new_profile["confidence_score"],
                "old_fragility": old_profile["fragility_score"],
                "new_fragility": new_profile["fragility_score"],
                "added_players": added,
                "removed_players": removed,
            }
        )
    return rows


def compare_portfolios(old_data: dict, new_data: dict) -> dict:
    old_profiles = {profile["fingerprint"]: profile for profile in old_data["profiles"]}
    new_profiles = {profile["fingerprint"]: profile for profile in new_data["profiles"]}

    added_lineups = [
        {
            "lineup": profile["label"],
            "archetype": profile["archetype"],
            "summary": lineup_summary(profile),
        }
        for fingerprint, profile in sorted(new_profiles.items(), key=lambda item: item[1]["index"])
        if fingerprint not in old_profiles
    ]
    removed_lineups = [
        {
            "lineup": profile["label"],
            "archetype": profile["archetype"],
            "summary": lineup_summary(profile),
        }
        for fingerprint, profile in sorted(old_profiles.items(), key=lambda item: item[1]["index"])
        if fingerprint not in new_profiles
    ]

    quality = {
        "entry_safe_old": old_data["run_quality"].get("entry_safe"),
        "entry_safe_new": new_data["run_quality"].get("entry_safe"),
        "signal_quality_old": old_data["run_quality"].get("signal_quality"),
        "signal_quality_new": new_data["run_quality"].get("signal_quality"),
        "projection_coverage_old": round(safe_float(old_data["run_quality"].get("projection_coverage_pct")), 1),
        "projection_coverage_new": round(safe_float(new_data["run_quality"].get("projection_coverage_pct")), 1),
        "ownership_coverage_old": round(safe_float(old_data["run_quality"].get("ownership_coverage_pct")), 1),
        "ownership_coverage_new": round(safe_float(new_data["run_quality"].get("ownership_coverage_pct")), 1),
        "fallback_projection_pct_old": round(safe_float(old_data["run_quality"].get("fallback_projection_pct")), 1),
        "fallback_projection_pct_new": round(safe_float(new_data["run_quality"].get("fallback_projection_pct")), 1),
    }

    operator_impact_summary: List[str] = []
    if quality["entry_safe_old"] is False and quality["entry_safe_new"] is True:
        operator_impact_summary.append("safer")
    elif safe_float(old_data["summary"].get("avg_fragility")) - safe_float(new_data["summary"].get("avg_fragility")) >= 5.0:
        operator_impact_summary.append("safer")
    if quality_rank(quality["signal_quality_new"]) > quality_rank(quality["signal_quality_old"]):
        operator_impact_summary.append("more_trustworthy")
    elif (quality["ownership_coverage_new"] - quality["ownership_coverage_old"]) >= 15.0:
        operator_impact_summary.append("more_trustworthy")
    if safe_float(new_data["summary"].get("avg_salary_left")) - safe_float(old_data["summary"].get("avg_salary_left")) >= 400.0:
        operator_impact_summary.append("more_swap_flexible")
    if safe_int(old_data["summary"].get("fragile_punt_slots")) - safe_int(new_data["summary"].get("fragile_punt_slots")) >= 1:
        operator_impact_summary.append("fewer_fragile_punts")
    if added_lineups or removed_lineups or any(row["changed"] for row in compare_role_shells(old_data["roles"], new_data["roles"])):
        operator_impact_summary.append("major_shell_changes")
    operator_impact_summary = list(dict.fromkeys(operator_impact_summary))
    if not operator_impact_summary:
        operator_impact_summary = ["no_meaningful_upgrade"]

    return {
        "added_players": sorted(
            set(row["name"] for row in new_data["exposure"]["players"])
            - set(row["name"] for row in old_data["exposure"]["players"])
        ),
        "removed_players": sorted(
            set(row["name"] for row in old_data["exposure"]["players"])
            - set(row["name"] for row in new_data["exposure"]["players"])
        ),
        "player_exposure_changes": exposure_diff_rows(
            old_data["exposure"]["players"], new_data["exposure"]["players"], "name"
        ),
        "team_exposure_changes": exposure_diff_rows(
            old_data["exposure"]["teams"], new_data["exposure"]["teams"], "team"
        ),
        "game_exposure_changes": exposure_diff_rows(
            old_data["exposure"]["games"], new_data["exposure"]["games"], "game"
        ),
        "role_changes": compare_role_shells(old_data["roles"], new_data["roles"]),
        "added_lineups": added_lineups,
        "removed_lineups": removed_lineups,
        "summary": {
            "lineup_count_old": old_data["lineup_count"],
            "lineup_count_new": new_data["lineup_count"],
            "avg_confidence_old": old_data["summary"]["avg_confidence"],
            "avg_confidence_new": new_data["summary"]["avg_confidence"],
            "avg_fragility_old": old_data["summary"]["avg_fragility"],
            "avg_fragility_new": new_data["summary"]["avg_fragility"],
            "avg_pair_overlap_old": old_data["diversity"]["avg_pair_overlap"],
            "avg_pair_overlap_new": new_data["diversity"]["avg_pair_overlap"],
            "avg_salary_left_old": old_data["summary"]["avg_salary_left"],
            "avg_salary_left_new": new_data["summary"]["avg_salary_left"],
            "fragile_punt_slots_old": old_data["summary"]["fragile_punt_slots"],
            "fragile_punt_slots_new": new_data["summary"]["fragile_punt_slots"],
        },
        "quality": quality,
        "operatorImpactSummary": operator_impact_summary,
    }


def markdown_table(rows: Sequence[Sequence[str]]) -> List[str]:
    if not rows:
        return []
    header = list(rows[0])
    lines = ["| " + " | ".join(header) + " |"]
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    for row in rows[1:]:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return lines


def render_inventory_table(data: dict) -> List[str]:
    rows = [[
        "Lineup",
        "Role",
        "Archetype",
        "Salary",
        "Conf",
        "Frag",
        "Players",
        "Teams",
        "Games",
        "Anchors",
        "Catalysts / Cheap",
    ]]
    for profile in data["profiles"]:
        catalyst_text = compact_list(
            sorted(set(profile["catalysts"]) | set(profile["cheap_values"])),
            limit=6,
        )
        rows.append(
            [
                profile["label"],
                profile["role"] or "-",
                profile["archetype"] or "-",
                format_salary(profile["salary"]),
                str(profile["confidence_score"]),
                str(profile["fragility_score"]),
                compact_list(profile["player_names"], limit=8),
                compact_list(profile["teams"], limit=6),
                compact_list(profile["games"], limit=6),
                compact_list(profile["anchors"], limit=4),
                catalyst_text,
            ]
        )
    return markdown_table(rows)


def render_exposure_table(title: str, rows: Sequence[dict], key_name: str, limit: int = 10) -> List[str]:
    lines = [f"### {title}"]
    table = [[key_name.title(), "Lineups", "Exposure", "Slots", "Slot Share"]]
    for row in rows[:limit]:
        table.append(
            [
                str(row[key_name]),
                str(row["lineups"]),
                format_percent(row["lineup_pct"]),
                str(row["slots"]),
                format_percent(row["slot_pct"]),
            ]
        )
    lines.extend(markdown_table(table))
    return lines


def render_duplication_table(rows: Sequence[dict]) -> List[str]:
    table = [["Lineup", "Risk", "Score", "Max Shared", "Max Core", "Drivers"]]
    for row in rows:
        table.append(
            [
                row["lineup"],
                row["label"],
                str(row["score"]),
                str(row["max_shared"]),
                str(row["max_shared_core"]),
                "; ".join(row["reasons"]),
            ]
        )
    return markdown_table(table)


def render_overlap_highlights(pairs: Sequence[dict]) -> List[str]:
    lines = ["- Matrix cell format is `shared players / shared core`."]
    if pairs:
        top = pairs[0]
        lines.append(
            f"- Tightest pair is {top['left_label']} vs {top['right_label']} with "
            f"{top['shared_count']} shared players and {top['shared_core_count']} shared core pieces."
        )
    return lines


def render_role_change(row: dict) -> str:
    if not row["changed"]:
        return (
            f"- {row['role'].title()} shell held steady "
            f"(confidence {row['old_confidence']} -> {row['new_confidence']}, "
            f"fragility {row['old_fragility']} -> {row['new_fragility']})."
        )
    details = []
    if row["old_archetype"] != row["new_archetype"]:
        details.append(f"archetype {row['old_archetype']} -> {row['new_archetype']}")
    if row["added_players"]:
        details.append(f"added {compact_list(row['added_players'], limit=4)}")
    if row["removed_players"]:
        details.append(f"removed {compact_list(row['removed_players'], limit=4)}")
    details.append(f"confidence {row['old_confidence']} -> {row['new_confidence']}")
    details.append(f"fragility {row['old_fragility']} -> {row['new_fragility']}")
    return f"- {row['role'].title()} shell changed: " + "; ".join(details) + "."


def render_markdown(
    data: dict,
    artifact_path: Path,
    compare_path: Optional[Path] = None,
    compare_data: Optional[dict] = None,
    compare_delta: Optional[dict] = None,
    title_override: str = "",
) -> str:
    title = title_override.strip() or f"Portfolio View — {artifact_path.stem.replace('_', ' ').title()}"
    lines = [f"# {title}", ""]
    lines.append(f"- Source artifact: `{artifact_path}`")
    lines.append(f"- Artifact timestamp: `{data.get('artifact_timestamp', 'unknown')}`")
    lines.append(f"- Lineups: `{data['lineup_count']}`")
    lines.append(
        f"- Average confidence / fragility: `{data['summary']['avg_confidence']}` / `{data['summary']['avg_fragility']}`"
    )
    if data.get("run_quality", {}).get("signal_quality"):
        lines.append(
            f"- Run quality: `{data['run_quality']['signal_quality']}` | "
            f"projection coverage `{data['run_quality']['projection_coverage_pct']:.1f}%` | "
            f"ownership coverage `{data['run_quality']['ownership_coverage_pct']:.1f}%`"
        )
    if data.get("run_quality", {}).get("run_quality_banner"):
        lines.append(f"- {data['run_quality']['run_quality_banner']}")
    lines.append("")

    lines.append("## Portfolio Inventory")
    lines.extend(render_inventory_table(data))

    lines.append("")
    lines.append("## Exposure Summary")
    lines.extend(
        [
            f"- Portfolio runs through {len(data['exposure']['players'])} unique players across {data['lineup_count']} shells.",
            f"- Diversity posture: {data['diversity']['label']}.",
        ]
    )
    lines.append("")
    lines.extend(render_exposure_table("Player Exposure", data["exposure"]["players"], "name", limit=12))
    lines.append("")
    lines.extend(render_exposure_table("Team Exposure", data["exposure"]["teams"], "team", limit=10))
    lines.append("")
    lines.extend(render_exposure_table("Game Exposure", data["exposure"]["games"], "game", limit=10))
    lines.append("")
    lines.extend(render_exposure_table("Anchor Exposure", data["exposure"]["anchors"], "name", limit=10))
    lines.append("")
    lines.extend(render_exposure_table("Catalyst Exposure", data["exposure"]["catalysts"], "name", limit=10))

    lines.append("")
    lines.append("## Overlap Matrix")
    lines.extend(render_overlap_highlights(data["pairs"]))
    lines.extend(markdown_table(data["overlap_matrix"]))

    lines.append("")
    lines.append("## Duplication Risk")
    summary = data["duplication"]["summary"]
    if summary["repeated_chalk"]:
        lines.append(
            "- Repeated chalk: "
            + ", ".join(
                f"{item['name']} x{item['portfolio_lineups']}" for item in summary["repeated_chalk"][:5]
            )
            + "."
        )
    else:
        lines.append("- Repeated chalk: none above the portfolio threshold.")
    if summary["repeated_value_bridges"]:
        lines.append(
            "- Common value bridges: "
            + ", ".join(
                f"{item['name']} x{item['portfolio_lineups']}" for item in summary["repeated_value_bridges"][:5]
            )
            + "."
        )
    else:
        lines.append("- Common value bridges: none.")
    if summary["repeated_fragile_unlocks"]:
        lines.append(
            "- Repeated fragile unlocks: "
            + ", ".join(
                f"{item['name']} x{item['portfolio_lineups']}" for item in summary["repeated_fragile_unlocks"][:5]
            )
            + "."
        )
    else:
        lines.append("- Repeated fragile unlocks: none.")
    if summary["repeated_stacks"]:
        lines.append(
            "- Repeated stack structures: "
            + ", ".join(
                f"{item['stack']} x{item['portfolio_lineups']}" for item in summary["repeated_stacks"][:5]
            )
            + "."
        )
    else:
        lines.append("- Repeated stack structures: none.")
    lines.extend(render_duplication_table(data["duplication"]["lineups"]))

    lines.append("")
    lines.append("## Portfolio Diversity")
    for note in data["diversity"]["notes"]:
        lines.append(f"- {note}")
    if data["diversity"]["role_pairs"]:
        lines.append(
            "- Role overlap: "
            + ", ".join(
                f"{item['left']} vs {item['right']} = {item['shared_count']}/{item['shared_core_count']}"
                for item in data["diversity"]["role_pairs"]
            )
            + "."
        )

    if compare_path and compare_data and compare_delta is not None:
        lines.append("")
        lines.append("## What Changed Since Last Run")
        lines.append(f"- Baseline artifact: `{compare_path}`")
        lines.append(
            f"- Lineups {compare_delta['summary']['lineup_count_old']} -> {compare_delta['summary']['lineup_count_new']} | "
            f"avg confidence {compare_delta['summary']['avg_confidence_old']} -> {compare_delta['summary']['avg_confidence_new']} | "
            f"avg fragility {compare_delta['summary']['avg_fragility_old']} -> {compare_delta['summary']['avg_fragility_new']} | "
            f"avg pair overlap {compare_delta['summary']['avg_pair_overlap_old']} -> {compare_delta['summary']['avg_pair_overlap_new']}"
        )
        lines.append(
            f"- Signal quality {compare_delta['quality']['signal_quality_old'] or 'n/a'} -> {compare_delta['quality']['signal_quality_new'] or 'n/a'} | "
            f"projection coverage {compare_delta['quality']['projection_coverage_old']:.1f}% -> {compare_delta['quality']['projection_coverage_new']:.1f}% | "
            f"ownership coverage {compare_delta['quality']['ownership_coverage_old']:.1f}% -> {compare_delta['quality']['ownership_coverage_new']:.1f}% | "
            f"fallback projections {compare_delta['quality']['fallback_projection_pct_old']:.1f}% -> {compare_delta['quality']['fallback_projection_pct_new']:.1f}%"
        )
        lines.append("- Operator impact: " + ", ".join(compare_delta["operatorImpactSummary"]) + ".")
        if compare_delta["added_players"]:
            lines.append(f"- Added players: {compact_list(compare_delta['added_players'], limit=8)}.")
        if compare_delta["removed_players"]:
            lines.append(f"- Removed players: {compact_list(compare_delta['removed_players'], limit=8)}.")
        if compare_delta["added_lineups"]:
            lines.append(
                "- Added lineups: "
                + "; ".join(item["summary"] for item in compare_delta["added_lineups"][:5])
                + "."
            )
        if compare_delta["removed_lineups"]:
            lines.append(
                "- Removed lineups: "
                + "; ".join(item["summary"] for item in compare_delta["removed_lineups"][:5])
                + "."
            )
        if compare_delta["player_exposure_changes"]:
            lines.append("- Biggest player exposure shifts:")
            for row in compare_delta["player_exposure_changes"][:8]:
                lines.append(
                    f"  - {row['name']}: {row['old_lineups']} -> {row['new_lineups']} "
                    f"({format_percent(row['old_pct'])} -> {format_percent(row['new_pct'])}, "
                    f"{row['delta_pct']:+.1f} pts)"
                )
        if compare_delta["team_exposure_changes"]:
            lines.append("- Biggest team exposure shifts:")
            for row in compare_delta["team_exposure_changes"][:5]:
                lines.append(
                    f"  - {row['team']}: {row['old_lineups']} -> {row['new_lineups']} "
                    f"({row['delta_pct']:+.1f} pts)"
                )
        if compare_delta["role_changes"]:
            lines.append("- Role shell shifts:")
            for row in compare_delta["role_changes"]:
                lines.append(render_role_change(row))

    lines.append("")
    return "\n".join(lines)


def resolve_output_path(args: argparse.Namespace, artifact_path: Path) -> Path:
    if args.output.strip():
        return Path(args.output).expanduser()
    return artifact_path.with_name("portfolio_view.md")


def build_json_payload(data: dict, compare_delta: Optional[dict]) -> dict:
    payload = dict(data)
    if compare_delta is not None:
        payload["compare"] = compare_delta
    return json_ready(payload)


def json_ready(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): json_ready(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_ready(item) for item in value]
    if isinstance(value, tuple):
        return [json_ready(item) for item in value]
    if isinstance(value, set):
        return sorted(json_ready(item) for item in value)
    return value


def main() -> int:
    args = parse_args()
    artifact_path = Path(args.artifact).expanduser()
    if not artifact_path.exists():
        raise SystemExit(f"Artifact not found: {artifact_path}")

    payload = load_artifact(artifact_path)
    data = build_portfolio_data(payload, artifact_path=artifact_path)

    compare_path = Path(args.compare).expanduser() if args.compare.strip() else None
    compare_data = None
    compare_delta = None
    if compare_path:
        if not compare_path.exists():
            raise SystemExit(f"Compare artifact not found: {compare_path}")
        baseline_payload = load_artifact(compare_path)
        compare_data = build_portfolio_data(baseline_payload, artifact_path=compare_path)
        compare_delta = compare_portfolios(compare_data, data)

    markdown = render_markdown(
        data,
        artifact_path=artifact_path,
        compare_path=compare_path,
        compare_data=compare_data,
        compare_delta=compare_delta,
        title_override=args.title,
    )

    output_path = resolve_output_path(args, artifact_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown)
    print(f"Portfolio view written: {output_path}")

    if args.json_output.strip():
        json_path = Path(args.json_output).expanduser()
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(build_json_payload(data, compare_delta), indent=2, sort_keys=True))
        print(f"Portfolio JSON written: {json_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
