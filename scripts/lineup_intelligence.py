#!/usr/bin/env python3
"""Additive lineup-level confidence and fragility metadata for Harmony artifacts."""

from __future__ import annotations

from collections import Counter
from typing import Dict, List, Sequence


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


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def role_for_salary(salary: object) -> str:
    sal = safe_float(salary)
    if sal >= 8500:
        return "anchor"
    if sal >= 5500:
        return "support"
    return "catalyst"


def participation_state(player: dict) -> str:
    trust = dict(player.get("participationTrust", {}) or {})
    return str(
        trust.get("currentState")
        or trust.get("gateStatus")
        or ("warn" if player.get("trustFragile") or player.get("trust_fragile") else "pass")
    ).strip().lower() or "pass"


def trust_penalty(player: dict) -> int:
    return safe_int(player.get("trustPenaltyPoints", player.get("trust_penalty_points", 0)))


def is_unsupported_cheap_value(player: dict) -> bool:
    salary = safe_float(player.get("salary"))
    projected = safe_float(player.get("projected"))
    return participation_state(player) == "warn" and salary <= 5000.0 and projected >= 12.0


def is_unsupported_cheap_core(player: dict) -> bool:
    salary = safe_float(player.get("salary"))
    projected = safe_float(player.get("projected"))
    return participation_state(player) == "warn" and salary <= 5000.0 and projected >= 15.0


def build_player_lookup(player_cards: Sequence[dict]) -> Dict[str, dict]:
    return {
        str(card.get("name", "")).strip(): dict(card)
        for card in player_cards
        if str(card.get("name", "")).strip()
    }


def build_story_lookup(story_cards: Sequence[dict]) -> Dict[int, dict]:
    lookup: Dict[int, dict] = {}
    for story in story_cards:
        idx = safe_int(story.get("lineup_index"), 0)
        if idx > 0:
            lookup[idx] = dict(story)
    return lookup


def build_team_to_game(payload: dict) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    environment = payload.get("games", {}).get("environment", {}) or {}
    for game_key, details in environment.items():
        for team in details.get("teams", []) or []:
            mapping[str(team)] = str(game_key)
    return mapping


def lane_support_score(lane_multipliers: dict) -> float:
    values = [safe_float(v, 1.0) for v in lane_multipliers.values()]
    if not values:
        return 1.0
    return sum(values) / len(values)


def lane_agreement_score(lane_multipliers: dict) -> float:
    values = [safe_float(v, 1.0) for v in lane_multipliers.values()]
    if not values:
        return 1.0
    spread = max(values) - min(values)
    return clamp(1.0 - (spread / 0.12), 0.0, 1.0)


def leverage_gap(player: dict) -> float:
    return safe_float(player.get("optimal_pct")) - safe_float(player.get("proj_own"))


def strongest_signal_label(
    lineup: dict,
    lane_support: float,
    lane_agreement: float,
    bass_mean: float,
    rhythm_mean: float,
    stack_team_max: int,
    stack_game_max: int,
    anchor_count: int,
    elite_anchor_count: int,
    leverage_cluster_count: int,
    avg_leverage: float,
    driver_boost_mean: float,
) -> str:
    candidates = [
        (
            "Leverage cluster",
            leverage_cluster_count * 4.0 + (avg_leverage * 0.15),
        ),
        (
            "Stack coherence",
            max(stack_team_max - 1, 0) * 8.0
            + max(stack_game_max - 2, 0) * 4.0
            + max((rhythm_mean - 1.0) * 100.0, 0.0)
            + (10.0 if stack_team_max >= 3 and rhythm_mean >= 1.07 else 0.0),
        ),
        (
            "Elite anchor ceiling",
            elite_anchor_count * 14.0
            + anchor_count * 5.0
            + safe_float(lineup.get("p_gt_300")),
        ),
        (
            "Lane agreement",
            max((lane_support - 1.0) * 200.0, 0.0)
            + lane_agreement * 15.0
            + driver_boost_mean * 0.30,
        ),
        (
            "Bass stability",
            max((bass_mean - 1.0) * 325.0, 0.0)
            + lane_agreement * 8.0,
        ),
    ]
    return max(candidates, key=lambda item: item[1])[0]


def weakest_assumption_label(
    trust_fragile_players: Sequence[dict],
    high_bust_players: Sequence[dict],
    stack_team_max: int,
    stack_game_max: int,
    conflict_count: int,
    catalyst_count: int,
) -> str:
    if trust_fragile_players:
        player = max(
            trust_fragile_players,
            key=lambda card: (safe_float(card.get("projected")), -safe_float(card.get("salary"))),
        )
        return f"{player['name']} has to prove the trust-fragile value role is real"
    if high_bust_players:
        player = max(high_bust_players, key=lambda card: safe_float(card.get("bust_pct")))
        return (
            f"{player['name']} has to dodge the {safe_float(player.get('bust_pct')):.1f}% bust path"
        )
    if stack_team_max >= 3 or stack_game_max >= 4:
        return "The stack environment stays competitive"
    if conflict_count > 0:
        return "Voice conflicts stay contained"
    if catalyst_count >= 3:
        return "The value layer holds its minutes-sensitive roles"
    return "Median role assumptions hold across the shell"


def swap_sensitivity_label(score: float) -> str:
    if score >= 24.0:
        return "high"
    if score >= 12.0:
        return "medium"
    return "low"


def derive_lineup_intelligence(
    lineup: dict,
    story: dict,
    player_lookup: Dict[str, dict],
    team_to_game: Dict[str, str],
) -> dict:
    names = [str(name).strip() for name in lineup.get("players", []) or [] if str(name).strip()]
    players = []
    for name in names:
        card = dict(player_lookup.get(name, {}))
        if not card:
            continue
        card["name"] = name
        card["role"] = role_for_salary(card.get("salary"))
        card["game_key"] = team_to_game.get(str(card.get("team", "")), "")
        players.append(card)

    lane_multipliers = dict(story.get("lane_multipliers", {}) or {})
    top_drivers = list(story.get("top_drivers", []) or [])
    conflict_count = safe_int(story.get("conflict_count"))

    team_counts = Counter(str(player.get("team", "")) for player in players if str(player.get("team", "")).strip())
    game_counts = Counter(str(player.get("game_key", "")) for player in players if str(player.get("game_key", "")).strip())

    unsupported_cheap_players = [player for player in players if is_unsupported_cheap_value(player)]
    unsupported_core_players = [player for player in players if is_unsupported_cheap_core(player)]
    trust_fragile_players = [player for player in players if participation_state(player) == "warn"]
    catalyst_count = sum(1 for player in players if str(player.get("role")) == "catalyst")
    anchor_count = sum(1 for player in players if str(player.get("role")) == "anchor")
    elite_anchor_count = sum(
        1
        for player in players
        if str(player.get("role")) == "anchor" and safe_float(player.get("optimal_pct")) >= 25.0
    )
    leverage_cluster_count = sum(
        1
        for player in players
        if safe_float(player.get("leverage")) >= 20.0 or leverage_gap(player) >= 15.0
    )

    avg_bust_pct = (
        sum(safe_float(player.get("bust_pct")) for player in players) / len(players)
        if players
        else 0.0
    )
    max_bust_pct = max((safe_float(player.get("bust_pct")) for player in players), default=0.0)
    high_bust_players = [player for player in players if safe_float(player.get("bust_pct")) >= 15.0]
    high_bust_count = len(high_bust_players)
    avg_leverage = (
        sum(safe_float(player.get("leverage")) for player in players) / len(players)
        if players
        else 0.0
    )
    trust_penalty_total = sum(trust_penalty(player) for player in players)
    trust_fragile_names = [str(player.get("name", "")).strip() for player in trust_fragile_players if str(player.get("name", "")).strip()]

    lane_support = lane_support_score(lane_multipliers)
    lane_agreement = lane_agreement_score(lane_multipliers)
    bass_mean = safe_float(lane_multipliers.get("bass"), 1.0)
    rhythm_mean = safe_float(lane_multipliers.get("rhythm"), 1.0)
    driver_boost_mean = (
        sum(safe_float(driver.get("boost_pct")) for driver in top_drivers) / len(top_drivers)
        if top_drivers
        else 0.0
    )

    stack_team_max = max(team_counts.values(), default=0)
    stack_game_max = max(game_counts.values(), default=0)

    confidence_score = (
        52.0
        + (safe_float(lineup.get("p_gt_300")) * 1.10)
        + max((lane_support - 1.0) * 160.0, 0.0)
        + max((bass_mean - 1.0) * 220.0, 0.0)
        + (lane_agreement * 8.0)
        + (elite_anchor_count * 4.0)
        + (anchor_count * 2.0)
        + min(leverage_cluster_count * 1.50, 5.0)
        + (max(stack_team_max - 1, 0) * 1.50)
        - (avg_bust_pct * 0.90)
        - (high_bust_count * 5.0)
        - (len(unsupported_cheap_players) * 4.00)
        - (len(unsupported_core_players) * 5.50)
        - (trust_penalty_total * 1.25)
        - (conflict_count * 8.0)
    )
    confidence_score = int(round(clamp(confidence_score, 0.0, 100.0)))

    fragility_score = (
        18.0
        + (avg_bust_pct * 1.30)
        + (max(max_bust_pct - 10.0, 0.0) * 1.25)
        + (len(unsupported_cheap_players) * 7.0)
        + (len(unsupported_core_players) * 6.0)
        + (high_bust_count * 7.0)
        + (max(catalyst_count - 2, 0) * 4.0)
        + (max(stack_team_max - 2, 0) * 3.0)
        + (max(stack_game_max - 2, 0) * 2.0)
        + (conflict_count * 10.0)
        + (trust_penalty_total * 2.0)
        - (elite_anchor_count * 2.0)
    )
    fragility_score = int(round(clamp(fragility_score, 0.0, 100.0)))

    swap_sensitivity_score = (
        (len(unsupported_core_players) * 5.0)
        + (len(unsupported_cheap_players) * 4.0)
        + (high_bust_count * 4.0)
        + (max(stack_game_max - 2, 0) * 2.0)
        + (max(catalyst_count - 2, 0) * 4.0)
        + (conflict_count * 6.0)
        + (trust_penalty_total * 1.5)
        + (5.0 if max_bust_pct >= 20.0 else 0.0)
    )

    strongest_signal = strongest_signal_label(
        lineup=lineup,
        lane_support=lane_support,
        lane_agreement=lane_agreement,
        bass_mean=bass_mean,
        rhythm_mean=rhythm_mean,
        stack_team_max=stack_team_max,
        stack_game_max=stack_game_max,
        anchor_count=anchor_count,
        elite_anchor_count=elite_anchor_count,
        leverage_cluster_count=leverage_cluster_count,
        avg_leverage=avg_leverage,
        driver_boost_mean=driver_boost_mean,
    )
    weakest_assumption = weakest_assumption_label(
        trust_fragile_players=unsupported_core_players or unsupported_cheap_players,
        high_bust_players=high_bust_players,
        stack_team_max=stack_team_max,
        stack_game_max=stack_game_max,
        conflict_count=conflict_count,
        catalyst_count=catalyst_count,
    )

    return {
        "confidence_score": confidence_score,
        "fragility_score": fragility_score,
        "strongest_signal": strongest_signal,
        "weakest_assumption": weakest_assumption,
        "swap_sensitivity": swap_sensitivity_label(swap_sensitivity_score),
        "ghost_warn_count": len(trust_fragile_players),
        "ghost_core_count": len(unsupported_core_players),
        "trust_penalty_total": trust_penalty_total,
        "trust_fragile_names": trust_fragile_names,
        "components": {
            "lane_support": round(lane_support, 3),
            "lane_agreement": round(lane_agreement, 3),
            "bass_mean": round(bass_mean, 3),
            "rhythm_mean": round(rhythm_mean, 3),
            "conflict_count": conflict_count,
            "unsupported_cheap_value_count": len(unsupported_cheap_players),
            "unsupported_cheap_core_count": len(unsupported_core_players),
            "trust_fragile_count": len(trust_fragile_players),
            "catalyst_count": catalyst_count,
            "anchor_count": anchor_count,
            "elite_anchor_count": elite_anchor_count,
            "high_bust_count": high_bust_count,
            "avg_bust_pct": round(avg_bust_pct, 2),
            "max_bust_pct": round(max_bust_pct, 2),
            "stack_team_max": stack_team_max,
            "stack_game_max": stack_game_max,
            "leverage_cluster_count": leverage_cluster_count,
            "avg_leverage": round(avg_leverage, 2),
            "driver_boost_mean": round(driver_boost_mean, 2),
            "trust_penalty_total": trust_penalty_total,
            "swap_sensitivity_score": round(swap_sensitivity_score, 2),
        },
    }


def annotate_payload_lineups(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return payload

    player_lookup = build_player_lookup(payload.get("player_cards", []) or [])
    story_lookup = build_story_lookup(payload.get("story_cards", []) or [])
    team_to_game = build_team_to_game(payload)

    annotated = []
    for idx, lineup in enumerate(payload.get("lineups", []) or [], start=1):
        story = story_lookup.get(idx, {})
        updated = dict(lineup)
        intelligence = derive_lineup_intelligence(
            lineup=updated,
            story=story,
            player_lookup=player_lookup,
            team_to_game=team_to_game,
        )
        updated["lineup_intelligence"] = intelligence
        updated.update(
            {
                "confidence_score": intelligence["confidence_score"],
                "fragility_score": intelligence["fragility_score"],
                "strongest_signal": intelligence["strongest_signal"],
                "weakest_assumption": intelligence["weakest_assumption"],
                "swap_sensitivity": intelligence["swap_sensitivity"],
                "ghostWarnCount": intelligence["ghost_warn_count"],
                "ghostCoreCount": intelligence["ghost_core_count"],
                "trustPenaltyTotal": intelligence["trust_penalty_total"],
                "trustFragileNames": intelligence["trust_fragile_names"],
                "primaryForcedTrustFragile": bool(updated.get("primaryForcedTrustFragile", False)),
                "ghost_warn_count": intelligence["ghost_warn_count"],
                "ghost_core_count": intelligence["ghost_core_count"],
                "trust_penalty_total": intelligence["trust_penalty_total"],
                "trust_fragile_names": intelligence["trust_fragile_names"],
                "primary_forced_trust_fragile": bool(updated.get("primary_forced_trust_fragile", False)),
            }
        )
        annotated.append(updated)

    payload["lineups"] = annotated
    payload["lineup_intelligence_version"] = 2
    warned_core_names = set()
    for lineup in annotated:
        if safe_int(lineup.get("ghostCoreCount")) > 0:
            for name in lineup.get("trustFragileNames", []) or []:
                warned_core_names.add(str(name).strip())
    payload["ghostPlayerWarnCount"] = int(
        sum(1 for card in payload.get("player_cards", []) or [] if participation_state(card) == "warn")
    )
    payload["ghostPlayerCoreShellCount"] = int(sum(1 for lineup in annotated if safe_int(lineup.get("ghostCoreCount")) > 0))
    payload["singleSourceCheapValueCoreCount"] = int(len([name for name in warned_core_names if name]))
    return payload
