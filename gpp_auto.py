#!/usr/bin/env python3
"""GPP Auto v2 lineup engine.

Single-file CLI tool that:
- parses LineStar-style CSVs defensively
- generates legal DK NBA lineups with stack-aware differentiation
- applies contextual ownership/chalk handling (no blanket chalk fade)
- runs NumPy Monte Carlo simulations and ranks lineups by GPP-oriented metrics
- writes JSON artifacts with metadata to data/artifacts
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np


DK_SLOTS = ("PG", "SG", "SF", "PF", "C", "G", "F", "UTIL")
PRIMARY_POSITIONS = ("PG", "SG", "SF", "PF", "C")


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def normalize_column(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def to_float(raw: Any, default: float = 0.0) -> float:
    if raw is None:
        return default
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if math.isnan(raw):
            return default
        return float(raw)

    text = str(raw).strip()
    if not text:
        return default

    neg = False
    if text.startswith("(") and text.endswith(")"):
        neg = True
        text = text[1:-1]

    text = text.replace(",", "").replace("$", "").replace("%", "")
    text = text.replace("−", "-")

    match = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text)
    if not match:
        return default

    try:
        value = float(match.group(0))
    except ValueError:
        return default

    return -value if neg else value


def to_int(raw: Any, default: int = 0) -> int:
    return int(round(to_float(raw, float(default))))


def unique_in_order(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return tuple(out)


def normalize_positions(raw: str) -> tuple[str, ...]:
    text = (raw or "").upper()
    found = re.findall(r"PG|SG|SF|PF|C", text)
    return unique_in_order(found)


def eligible_slots_for_positions(positions: tuple[str, ...]) -> tuple[str, ...]:
    slots: set[str] = set()
    pos_set = set(positions)

    slots.update(pos_set.intersection(PRIMARY_POSITIONS))
    if "PG" in pos_set or "SG" in pos_set:
        slots.add("G")
    if "SF" in pos_set or "PF" in pos_set:
        slots.add("F")
    if pos_set:
        slots.add("UTIL")

    return tuple(sorted(slots))


def parse_game_key(game_raw: str, team: str) -> tuple[str, str]:
    team_clean = re.sub(r"[^A-Z]", "", (team or "").upper())
    text = (game_raw or "").upper().strip()

    if not text:
        return f"UNKNOWN_{team_clean or 'TEAM'}", ""

    token = text.split()[0]
    if "@" in token:
        away, home = token.split("@", 1)
    elif "VS" in token:
        away, home = token.split("VS", 1)
    else:
        return f"UNKNOWN_{team_clean or 'TEAM'}", ""

    away = re.sub(r"[^A-Z]", "", away)
    home = re.sub(r"[^A-Z]", "", home)
    if not away or not home:
        return f"UNKNOWN_{team_clean or 'TEAM'}", ""

    game_key = f"{away}@{home}"
    opp = ""
    if team_clean == away:
        opp = home
    elif team_clean == home:
        opp = away

    return game_key, opp


@dataclass(frozen=True)
class Player:
    player_id: int
    name: str
    team: str
    positions: tuple[str, ...]
    eligible_slots: tuple[str, ...]
    salary: int
    projected: float
    floor: float
    ceiling: float
    proj_own: float
    game: str
    game_key: str
    opp_team: str
    hotcold_pct: float
    hotcold_flag: str


@dataclass
class CandidateLineup:
    player_ids: tuple[int, ...]
    slot_to_player: dict[str, int]
    salary: int
    projection: float
    floor: float
    ceiling: float
    ownership_sum: float
    team_counts: dict[str, int]
    game_counts: dict[str, int]
    primary_stack: str
    breaker_count: int


@dataclass
class ScoredLineup:
    candidate: CandidateLineup
    sim_mean: float
    sim_p75: float
    sim_p90: float
    sim_p95: float
    sim_std: float
    win_rate: float
    top1_rate: float
    top10_rate: float
    leverage_sum: float
    chalk_risk: float
    own_ev: float
    gpp_score: float


def resolve_columns(fieldnames: list[str]) -> dict[str, str]:
    if not fieldnames:
        raise ValueError("CSV is missing header row.")

    index = {normalize_column(name): name for name in fieldnames if name is not None}

    aliases = {
        "name": ["name", "player", "playername", "player_name"],
        "team": ["team", "teamabbr", "teamabbrev", "tm"],
        "position": ["position", "pos", "positions"],
        "salary": ["salary", "cost", "dksalary", "draftkingssalary"],
        "projected": ["projected", "proj", "projection", "fptsproj", "fpts"],
        "floor": ["floor", "projfloor", "fptsfloor"],
        "ceiling": ["ceiling", "ceil", "projceiling", "fptsceiling"],
        "proj_own": ["projown", "projectedownership", "own", "ownership", "ownershippct"],
        "game": ["game", "matchup", "gametime", "opponent"],
        "hotcold_pct": ["hotcoldpct", "hotcold", "trendpct", "trend"],
        "hotcold_flag": ["hotcoldflag", "hotcoldlabel", "trendflag", "trendlabel"],
    }

    resolved: dict[str, str] = {}
    required = {"name", "team", "position", "salary", "projected", "floor", "ceiling", "proj_own"}

    for canonical, names in aliases.items():
        for alias in names:
            if alias in index:
                resolved[canonical] = index[alias]
                break

    missing = sorted(required.difference(resolved))
    if missing:
        missing_csv = ", ".join(missing)
        raise ValueError(f"CSV missing required columns: {missing_csv}")

    return resolved


def load_players(csv_path: Path) -> tuple[list[Player], dict[str, int]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = resolve_columns(reader.fieldnames or [])

        skipped = Counter()
        deduped: dict[tuple[str, str, int], Player] = {}
        order: list[tuple[str, str, int]] = []

        next_id = 0
        for row_idx, row in enumerate(reader, start=2):
            name = (row.get(columns["name"], "") or "").strip()
            team = re.sub(r"[^A-Z]", "", (row.get(columns["team"], "") or "").upper())
            positions = normalize_positions((row.get(columns["position"], "") or "").strip())
            salary = to_int(row.get(columns["salary"], ""), 0)
            projected = to_float(row.get(columns["projected"], ""), 0.0)
            floor = to_float(row.get(columns["floor"], ""), 0.0)
            ceiling = to_float(row.get(columns["ceiling"], ""), 0.0)
            proj_own = clamp(to_float(row.get(columns["proj_own"], ""), 0.0), 0.0, 100.0)
            game = (row.get(columns.get("game", ""), "") or "").strip() if "game" in columns else ""
            hotcold_pct = to_float(row.get(columns.get("hotcold_pct", ""), ""), 0.0) if "hotcold_pct" in columns else 0.0
            hotcold_flag = (row.get(columns.get("hotcold_flag", ""), "") or "").strip().lower() if "hotcold_flag" in columns else ""

            if not name:
                skipped["missing_name"] += 1
                continue
            if not team:
                skipped["missing_team"] += 1
                continue
            if not positions:
                skipped["bad_position"] += 1
                continue
            if salary <= 0:
                skipped["bad_salary"] += 1
                continue
            if projected <= 0 and ceiling <= 0:
                skipped["bad_projection"] += 1
                continue

            if projected <= 0:
                projected = max(ceiling * 0.75, floor * 1.2, 1.0)
            if floor <= 0:
                floor = projected * 0.58
            if floor > projected:
                floor = projected * 0.92
            if ceiling <= 0:
                ceiling = projected * 1.25
            if ceiling < projected:
                ceiling = max(projected * 1.08, floor + 3.0)

            eligible_slots = eligible_slots_for_positions(positions)
            if not eligible_slots:
                skipped["ineligible_slots"] += 1
                continue

            game_key, opp_team = parse_game_key(game, team)
            key = (name.lower(), team, salary)

            candidate = Player(
                player_id=next_id,
                name=name,
                team=team,
                positions=positions,
                eligible_slots=eligible_slots,
                salary=salary,
                projected=projected,
                floor=floor,
                ceiling=ceiling,
                proj_own=proj_own,
                game=game,
                game_key=game_key,
                opp_team=opp_team,
                hotcold_pct=hotcold_pct,
                hotcold_flag=hotcold_flag,
            )

            if key in deduped:
                incumbent = deduped[key]
                incumbent_score = incumbent.projected + 0.2 * incumbent.ceiling
                candidate_score = candidate.projected + 0.2 * candidate.ceiling
                if candidate_score > incumbent_score:
                    deduped[key] = candidate
                skipped["duplicate"] += 1
                continue

            deduped[key] = candidate
            order.append(key)
            next_id += 1

    players: list[Player] = []
    for new_id, key in enumerate(order):
        p = deduped[key]
        players.append(
            Player(
                player_id=new_id,
                name=p.name,
                team=p.team,
                positions=p.positions,
                eligible_slots=p.eligible_slots,
                salary=p.salary,
                projected=p.projected,
                floor=p.floor,
                ceiling=p.ceiling,
                proj_own=p.proj_own,
                game=p.game,
                game_key=p.game_key,
                opp_team=p.opp_team,
                hotcold_pct=p.hotcold_pct,
                hotcold_flag=p.hotcold_flag,
            )
        )

    if len(players) < 8:
        raise ValueError(f"Need at least 8 valid players, found {len(players)}")

    return players, dict(skipped)


def compute_player_context(players: list[Player]) -> dict[str, np.ndarray | set[int] | list[int]]:
    n = len(players)
    projected = np.array([p.projected for p in players], dtype=float)
    floor = np.array([p.floor for p in players], dtype=float)
    ceiling = np.array([p.ceiling for p in players], dtype=float)
    salary = np.array([p.salary for p in players], dtype=float)
    own_pct = np.array([p.proj_own for p in players], dtype=float)

    salary_k = np.maximum(salary / 1000.0, 1e-6)
    own_frac = own_pct / 100.0
    upside = np.maximum(ceiling - projected, 0.0)
    downside = np.maximum(projected - floor, 0.0)
    upside_ratio = ceiling / np.maximum(projected, 1e-6)
    value = projected / salary_k
    ceiling_value = ceiling / salary_k

    # Contextual chalk handling: high-owned players are not blindly faded if ceiling/value context is strong.
    context_keep = np.clip(
        0.50 * ((upside_ratio - 1.05) / 0.45)
        + 0.30 * ((ceiling_value - 5.2) / 2.8)
        + 0.20 * ((value - 4.8) / 2.2),
        0.0,
        1.0,
    )
    effective_own = np.clip(own_frac * (1.15 - 0.85 * context_keep), 0.0, 0.95)

    leverage = ((upside + 0.5 * downside) / np.maximum(salary_k, 1e-6)) * (1.0 - effective_own)

    hot_adj = np.zeros(n, dtype=float)
    for idx, p in enumerate(players):
        if p.hotcold_flag == "hot":
            hot_adj[idx] = clamp(p.hotcold_pct / 100.0, 0.0, 0.45)
        elif p.hotcold_flag == "cold":
            hot_adj[idx] = -clamp(abs(p.hotcold_pct) / 100.0, 0.0, 0.45)

    selection_score = (
        0.95 * projected
        + 0.60 * upside
        + 1.35 * leverage
        + 2.40 * (1.0 - effective_own)
        + 0.70 * context_keep
        + hot_adj
    )
    selection_weight = np.maximum(selection_score, 0.05)

    breaker_score = (
        ceiling
        + 0.90 * upside
        + 2.10 * ceiling_value
        + 3.50 * context_keep
        - 8.00 * effective_own
    )

    threshold = float(np.quantile(breaker_score, 0.82))
    breaker_ids = {i for i, score in enumerate(breaker_score) if score >= threshold}
    min_breakers = max(3, int(math.ceil(0.12 * n)))
    if len(breaker_ids) < min_breakers:
        order = np.argsort(breaker_score)[::-1]
        breaker_ids = set(int(i) for i in order[:min_breakers])

    sorted_breakers = [int(i) for i in np.argsort(breaker_score)[::-1]]

    return {
        "projected": projected,
        "floor": floor,
        "ceiling": ceiling,
        "salary": salary,
        "own_pct": own_pct,
        "own_frac": own_frac,
        "upside": upside,
        "downside": downside,
        "context_keep": context_keep,
        "effective_own": effective_own,
        "leverage": leverage,
        "selection_weight": selection_weight,
        "breaker_score": breaker_score,
        "breaker_ids": breaker_ids,
        "breaker_order": sorted_breakers,
    }


def assign_slots(player_ids: tuple[int, ...], players_by_id: dict[int, Player]) -> dict[str, int] | None:
    if len(player_ids) != 8 or len(set(player_ids)) != 8:
        return None

    elig_by_player = {pid: set(players_by_id[pid].eligible_slots) for pid in player_ids}
    slot_candidates: dict[str, list[int]] = {
        slot: [pid for pid in player_ids if slot in elig_by_player[pid]] for slot in DK_SLOTS
    }

    if any(len(cands) == 0 for cands in slot_candidates.values()):
        return None

    assigned: dict[str, int] = {}
    used: set[int] = set()

    def backtrack() -> bool:
        if len(assigned) == len(DK_SLOTS):
            return True

        remaining_slots = [slot for slot in DK_SLOTS if slot not in assigned]

        slot = min(
            remaining_slots,
            key=lambda s: sum(1 for pid in slot_candidates[s] if pid not in used),
        )

        candidates = [pid for pid in slot_candidates[slot] if pid not in used]
        candidates.sort(key=lambda pid: len(elig_by_player[pid]))

        for pid in candidates:
            assigned[slot] = pid
            used.add(pid)
            if backtrack():
                return True
            used.remove(pid)
            del assigned[slot]

        return False

    if backtrack():
        return dict(assigned)
    return None


def validate_lineup(
    player_ids: tuple[int, ...],
    players_by_id: dict[int, Player],
    salary_cap: int,
    min_salary: int,
    max_team: int,
) -> tuple[bool, str, dict[str, Any]]:
    if len(player_ids) != 8:
        return False, "bad_size", {}
    if len(set(player_ids)) != 8:
        return False, "duplicate_player", {}

    lineup_players = [players_by_id[pid] for pid in player_ids]
    salary = sum(p.salary for p in lineup_players)
    if salary > salary_cap:
        return False, "over_cap", {}
    if salary < min_salary:
        return False, "below_min_salary", {}

    team_counts = Counter(p.team for p in lineup_players)
    if team_counts and max(team_counts.values()) > max_team:
        return False, "team_limit", {}

    slot_map = assign_slots(player_ids, players_by_id)
    if slot_map is None:
        return False, "slot_illegal", {}

    game_counts = Counter(p.game_key for p in lineup_players)

    return True, "ok", {
        "salary": salary,
        "team_counts": dict(team_counts),
        "game_counts": dict(game_counts),
        "slot_map": slot_map,
    }


def pick_weighted(
    rng: np.random.Generator,
    candidate_ids: list[int],
    base_weights: np.ndarray,
    boost: dict[int, float] | None = None,
) -> int:
    if not candidate_ids:
        raise ValueError("pick_weighted called with empty candidate_ids")

    weights = np.array([base_weights[idx] for idx in candidate_ids], dtype=float)
    if boost:
        for i, pid in enumerate(candidate_ids):
            weights[i] *= boost.get(pid, 1.0)

    if not np.isfinite(weights).all() or float(weights.sum()) <= 0.0:
        return int(candidate_ids[rng.integers(0, len(candidate_ids))])

    weights = weights / weights.sum()
    return int(rng.choice(candidate_ids, p=weights))


def primary_stack_signature(lineup_players: list[Player]) -> str:
    by_game = Counter(p.game_key for p in lineup_players)
    if not by_game:
        return "NONE"

    top_game, _ = by_game.most_common(1)[0]
    top_game_players = [p for p in lineup_players if p.game_key == top_game]
    by_team = Counter(p.team for p in top_game_players)
    top_team, top_team_count = by_team.most_common(1)[0]
    return f"{top_game}:{top_team}:{top_team_count}"


def generate_candidates(
    players: list[Player],
    context: dict[str, Any],
    candidates_target: int,
    salary_cap: int,
    min_salary: int,
    max_team: int,
    rng: np.random.Generator,
) -> tuple[list[CandidateLineup], dict[str, Any]]:
    players_by_id = {p.player_id: p for p in players}
    by_game: dict[str, list[int]] = defaultdict(list)
    by_team: dict[str, list[int]] = defaultdict(list)

    for p in players:
        by_game[p.game_key].append(p.player_id)
        by_team[p.team].append(p.player_id)

    game_keys = sorted(by_game.keys())
    game_weights = np.array(
        [
            sum(players_by_id[pid].projected + 0.25 * players_by_id[pid].ceiling for pid in by_game[g])
            for g in game_keys
        ],
        dtype=float,
    )
    if game_weights.sum() <= 0:
        game_weights = np.ones_like(game_weights)
    game_weights = game_weights / game_weights.sum()

    base_weights = np.array(context["selection_weight"], dtype=float)
    effective_own = np.array(context["effective_own"], dtype=float)
    context_keep = np.array(context["context_keep"], dtype=float)
    breaker_ids: set[int] = set(context["breaker_ids"])

    min_salary_player = min(p.salary for p in players)
    max_salary_player = max(p.salary for p in players)

    attempts = 0
    max_attempts = max(candidates_target * 250, 10000)
    seen: set[tuple[int, ...]] = set()
    stack_counts: Counter[str] = Counter()
    invalid_reasons: Counter[str] = Counter()
    candidates: list[CandidateLineup] = []

    while len(candidates) < candidates_target and attempts < max_attempts:
        attempts += 1

        focus_game = str(rng.choice(game_keys, p=game_weights))
        focus_game_player_ids = by_game.get(focus_game, [])
        if len(focus_game_player_ids) < 2:
            continue

        stack_size = int(rng.choice(np.array([2, 3, 4]), p=np.array([0.52, 0.33, 0.15])))
        stack_size = min(stack_size, 8)

        selected: list[int] = []
        selected_set: set[int] = set()
        team_counter: Counter[str] = Counter()
        salary_used = 0

        focus_teams = sorted({players_by_id[pid].team for pid in focus_game_player_ids})
        bringback_team = None
        if len(focus_teams) >= 2:
            bringback_team = str(rng.choice(focus_teams))

        def add_player(pid: int) -> bool:
            nonlocal salary_used
            if pid in selected_set:
                return False
            player = players_by_id[pid]
            if team_counter[player.team] >= max_team:
                return False
            new_salary = salary_used + player.salary
            if new_salary > salary_cap:
                return False
            selected.append(pid)
            selected_set.add(pid)
            team_counter[player.team] += 1
            salary_used = new_salary
            return True

        stack_candidates = focus_game_player_ids.copy()
        rng.shuffle(stack_candidates)

        while len(selected) < stack_size and stack_candidates:
            pool = [pid for pid in stack_candidates if pid not in selected_set]
            if not pool:
                break
            boost: dict[int, float] = {}
            for pid in pool:
                p = players_by_id[pid]
                b = 1.08
                if bringback_team and p.team == bringback_team:
                    b *= 1.08
                if p.proj_own > 35.0 and context_keep[pid] < 0.45:
                    b *= 0.78
                elif p.proj_own > 35.0:
                    b *= 1.02
                boost[pid] = b

            picked = pick_weighted(rng, pool, base_weights, boost)
            if not add_player(picked):
                stack_candidates.remove(picked)

        if len(selected) < 2:
            continue

        while len(selected) < 8:
            remaining_slots = 8 - len(selected)
            pool: list[int] = []
            boosts: dict[int, float] = {}

            for pid, player in players_by_id.items():
                if pid in selected_set:
                    continue
                if team_counter[player.team] >= max_team:
                    continue

                new_salary = salary_used + player.salary
                if new_salary > salary_cap:
                    continue

                remaining_after = remaining_slots - 1
                if new_salary + remaining_after * min_salary_player > salary_cap:
                    continue
                if new_salary + remaining_after * max_salary_player < min_salary:
                    continue

                boost = 1.0
                if player.game_key == focus_game:
                    boost *= 1.18
                if bringback_team and player.team == bringback_team:
                    boost *= 1.05
                if player.player_id in breaker_ids:
                    boost *= 1.08

                # Contextual chalk handling instead of blanket fades.
                if player.proj_own > 35.0 and context_keep[player.player_id] < 0.45:
                    boost *= 0.74
                elif player.proj_own > 35.0 and context_keep[player.player_id] >= 0.75:
                    boost *= 1.06

                if effective_own[player.player_id] < 0.14:
                    boost *= 1.06

                pool.append(pid)
                boosts[pid] = boost

            if not pool:
                break

            picked = pick_weighted(rng, pool, base_weights, boosts)
            if not add_player(picked):
                break

        if len(selected) != 8:
            invalid_reasons["incomplete_build"] += 1
            continue

        lineup_ids = tuple(sorted(selected))
        if lineup_ids in seen:
            invalid_reasons["duplicate_lineup"] += 1
            continue

        ok, reason, details = validate_lineup(
            lineup_ids,
            players_by_id,
            salary_cap=salary_cap,
            min_salary=min_salary,
            max_team=max_team,
        )
        if not ok:
            invalid_reasons[reason] += 1
            continue

        lineup_players = [players_by_id[pid] for pid in lineup_ids]
        breaker_count = sum(1 for pid in lineup_ids if pid in breaker_ids)
        if breaker_count == 0:
            invalid_reasons["no_slate_breaker"] += 1
            continue

        stack_sig = primary_stack_signature(lineup_players)
        max_stack_repeat = max(3, candidates_target // max(2, len(game_keys) * 2))
        if stack_counts[stack_sig] >= max_stack_repeat:
            invalid_reasons["stack_repeat_limit"] += 1
            continue

        candidate = CandidateLineup(
            player_ids=lineup_ids,
            slot_to_player=details["slot_map"],
            salary=details["salary"],
            projection=sum(p.projected for p in lineup_players),
            floor=sum(p.floor for p in lineup_players),
            ceiling=sum(p.ceiling for p in lineup_players),
            ownership_sum=sum(p.proj_own for p in lineup_players),
            team_counts=details["team_counts"],
            game_counts=details["game_counts"],
            primary_stack=stack_sig,
            breaker_count=breaker_count,
        )

        candidates.append(candidate)
        stack_counts[stack_sig] += 1
        seen.add(lineup_ids)

    meta = {
        "attempts": attempts,
        "max_attempts": max_attempts,
        "invalid_reasons": dict(invalid_reasons),
        "stack_counts": dict(stack_counts),
    }
    return candidates, meta


def sanity_validate_candidates(
    candidates: list[CandidateLineup],
    players: list[Player],
    salary_cap: int,
    min_salary: int,
    max_team: int,
) -> tuple[list[CandidateLineup], dict[str, Any]]:
    players_by_id = {p.player_id: p for p in players}
    valid: list[CandidateLineup] = []
    reasons: Counter[str] = Counter()
    signatures: set[tuple[int, ...]] = set()

    for lineup in candidates:
        ids = lineup.player_ids
        if ids in signatures:
            reasons["duplicate_signature"] += 1
            continue
        signatures.add(ids)

        ok, reason, details = validate_lineup(
            ids,
            players_by_id,
            salary_cap=salary_cap,
            min_salary=min_salary,
            max_team=max_team,
        )
        if not ok:
            reasons[reason] += 1
            continue

        valid.append(
            CandidateLineup(
                player_ids=ids,
                slot_to_player=details["slot_map"],
                salary=details["salary"],
                projection=lineup.projection,
                floor=lineup.floor,
                ceiling=lineup.ceiling,
                ownership_sum=lineup.ownership_sum,
                team_counts=details["team_counts"],
                game_counts=details["game_counts"],
                primary_stack=lineup.primary_stack,
                breaker_count=lineup.breaker_count,
            )
        )

    return valid, {
        "checked": len(candidates),
        "valid": len(valid),
        "invalid": len(candidates) - len(valid),
        "invalid_reasons": dict(reasons),
    }


def simulate_player_draws(
    players: list[Player],
    context: dict[str, Any],
    sims: int,
    rng: np.random.Generator,
) -> np.ndarray:
    n = len(players)

    projected = np.array(context["projected"], dtype=float)
    floor = np.array(context["floor"], dtype=float)
    ceiling = np.array(context["ceiling"], dtype=float)
    own_frac = np.array(context["own_frac"], dtype=float)
    effective_own = np.array(context["effective_own"], dtype=float)
    context_keep = np.array(context["context_keep"], dtype=float)
    upside = np.array(context["upside"], dtype=float)
    downside = np.array(context["downside"], dtype=float)

    teams = sorted({p.team for p in players})
    games = sorted({p.game_key for p in players})
    team_idx = np.array([teams.index(p.team) for p in players], dtype=int)
    game_idx = np.array([games.index(p.game_key) for p in players], dtype=int)

    sigma = np.maximum((ceiling - floor) / 2.35, 1.35)

    idio = rng.normal(0.0, 1.0, size=(n, sims))
    team_factors = rng.normal(0.0, 1.0, size=(len(teams), sims))[team_idx]
    game_factors = rng.normal(0.0, 1.0, size=(len(games), sims))[game_idx]

    base = projected[:, None] + sigma[:, None] * (
        0.65 * idio + 0.22 * team_factors + 0.13 * game_factors
    )

    chalk_drag = np.clip((own_frac - 0.25) * (1.0 - context_keep), 0.0, 0.22)
    upside_rate = np.clip(0.08 + 0.24 * (upside / np.maximum(projected, 1e-6)) - 0.08 * chalk_drag, 0.03, 0.36)
    downside_rate = np.clip(0.05 + 0.20 * (downside / np.maximum(projected, 1e-6)) + 0.10 * chalk_drag, 0.04, 0.44)

    up_mask = rng.random((n, sims)) < upside_rate[:, None]
    down_mask = rng.random((n, sims)) < downside_rate[:, None]

    up_scale = np.maximum(0.55, upside / 2.75)[:, None]
    down_scale = np.maximum(0.55, downside / 2.45)[:, None]

    upside_bonus = rng.gamma(shape=2.0, scale=up_scale, size=(n, sims)) * up_mask
    downside_penalty = rng.gamma(shape=1.8, scale=down_scale, size=(n, sims)) * down_mask

    draws = np.clip(base + upside_bonus - downside_penalty, 0.0, None)

    hard_cap = ceiling[:, None] * 1.58 + projected[:, None] * 0.34
    draws = np.minimum(draws, hard_cap)

    # Mild ownership context smoothing to avoid unrealistic chalk over-dominance in tails.
    ownership_smooth = 1.0 - np.clip((effective_own - 0.25), 0.0, 0.18)
    draws *= ownership_smooth[:, None] + 0.04 * context_keep[:, None]

    return draws


def score_lineups(
    candidates: list[CandidateLineup],
    players: list[Player],
    context: dict[str, Any],
    draws: np.ndarray,
) -> list[ScoredLineup]:
    if not candidates:
        return []

    lineup_index = np.array([list(c.player_ids) for c in candidates], dtype=int)
    lineup_scores = draws[lineup_index].sum(axis=1)

    sim_mean = lineup_scores.mean(axis=1)
    sim_std = lineup_scores.std(axis=1)
    sim_p75 = np.percentile(lineup_scores, 75, axis=1)
    sim_p90 = np.percentile(lineup_scores, 90, axis=1)
    sim_p95 = np.percentile(lineup_scores, 95, axis=1)

    winners = np.argmax(lineup_scores, axis=0)
    win_rate = np.bincount(winners, minlength=len(candidates)) / lineup_scores.shape[1]

    top1_threshold = np.percentile(lineup_scores, 99, axis=0)
    top10_threshold = np.percentile(lineup_scores, 90, axis=0)
    top1_rate = (lineup_scores >= top1_threshold[None, :]).mean(axis=1)
    top10_rate = (lineup_scores >= top10_threshold[None, :]).mean(axis=1)

    leverage_arr = np.array(context["leverage"], dtype=float)
    context_keep = np.array(context["context_keep"], dtype=float)

    scored: list[ScoredLineup] = []
    for idx, cand in enumerate(candidates):
        ids = np.array(cand.player_ids, dtype=int)
        own_frac = sum(players[pid].proj_own for pid in ids) / 100.0

        leverage_sum = float(leverage_arr[ids].sum())
        chalk_risk = float(
            sum(
                max(0.0, players[pid].proj_own - 25.0) / 100.0 * (1.0 - float(context_keep[pid]))
                for pid in ids
            )
        )

        own_ev = float((win_rate[idx] * 100.0) * (1.0 + leverage_sum / 100.0) / (1.0 + own_frac / 1.6))

        gpp_score = float(
            0.42 * sim_p95[idx]
            + 0.20 * sim_p90[idx]
            + 28.0 * win_rate[idx]
            + 16.0 * top1_rate[idx]
            + 8.0 * top10_rate[idx]
            + 0.40 * leverage_sum
            - 0.35 * chalk_risk
        )

        scored.append(
            ScoredLineup(
                candidate=cand,
                sim_mean=float(sim_mean[idx]),
                sim_p75=float(sim_p75[idx]),
                sim_p90=float(sim_p90[idx]),
                sim_p95=float(sim_p95[idx]),
                sim_std=float(sim_std[idx]),
                win_rate=float(win_rate[idx]),
                top1_rate=float(top1_rate[idx]),
                top10_rate=float(top10_rate[idx]),
                leverage_sum=leverage_sum,
                chalk_risk=chalk_risk,
                own_ev=own_ev,
                gpp_score=gpp_score,
            )
        )

    scored.sort(key=lambda x: x.gpp_score, reverse=True)
    return scored


def serialize_top_lineups(scored: list[ScoredLineup], players: list[Player], top_n: int) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for rank, scored_lineup in enumerate(scored[:top_n], start=1):
        cand = scored_lineup.candidate
        slot_players = {
            slot: players[pid].name for slot, pid in sorted(cand.slot_to_player.items(), key=lambda kv: DK_SLOTS.index(kv[0]))
        }

        players_payload = []
        for pid in cand.player_ids:
            p = players[pid]
            players_payload.append(
                {
                    "id": int(p.player_id),
                    "name": p.name,
                    "team": p.team,
                    "positions": list(p.positions),
                    "salary": int(p.salary),
                    "projected": round(float(p.projected), 4),
                    "ceiling": round(float(p.ceiling), 4),
                    "proj_own": round(float(p.proj_own), 4),
                    "game": p.game,
                }
            )

        output.append(
            {
                "rank": rank,
                "gpp_score": round(scored_lineup.gpp_score, 6),
                "sim_mean": round(scored_lineup.sim_mean, 6),
                "sim_p75": round(scored_lineup.sim_p75, 6),
                "sim_p90": round(scored_lineup.sim_p90, 6),
                "sim_p95": round(scored_lineup.sim_p95, 6),
                "sim_std": round(scored_lineup.sim_std, 6),
                "win_rate": round(scored_lineup.win_rate, 8),
                "top1_rate": round(scored_lineup.top1_rate, 8),
                "top10_rate": round(scored_lineup.top10_rate, 8),
                "own_ev": round(scored_lineup.own_ev, 6),
                "chalk_risk": round(scored_lineup.chalk_risk, 6),
                "leverage_sum": round(scored_lineup.leverage_sum, 6),
                "salary": int(cand.salary),
                "projection": round(float(cand.projection), 6),
                "ceiling": round(float(cand.ceiling), 6),
                "ownership_sum": round(float(cand.ownership_sum), 6),
                "primary_stack": cand.primary_stack,
                "breaker_count": int(cand.breaker_count),
                "team_counts": dict(sorted(cand.team_counts.items())),
                "game_counts": dict(sorted(cand.game_counts.items())),
                "slots": slot_players,
                "players": players_payload,
            }
        )

    return output


def print_console_summary(
    players: list[Player],
    candidates: list[CandidateLineup],
    sanity: dict[str, Any],
    scored: list[ScoredLineup],
    top_n: int,
    generation_meta: dict[str, Any],
    breaker_ids: set[int],
) -> None:
    teams = sorted({p.team for p in players})
    games = sorted({p.game_key for p in players})

    print(f"Loaded {len(players)} players | teams={len(teams)} | games={len(games)}")
    print(
        f"Candidates: requested={generation_meta.get('requested')} generated={len(candidates)} "
        f"attempts={generation_meta.get('attempts')}"
    )
    print(
        f"Sanity: valid={sanity['valid']}/{sanity['checked']} invalid={sanity['invalid']} "
        f"(salary/slots/team/uniqueness checks)"
    )
    print(f"Slate-breakers identified: {len(breaker_ids)}")

    if not scored:
        print("No lineups scored.")
        return

    print("")
    print(f"Top {min(top_n, len(scored))} lineups:")
    for idx, lineup in enumerate(scored[:top_n], start=1):
        cand = lineup.candidate
        slot_text = " | ".join(
            f"{slot}:{players[pid].name}" for slot, pid in sorted(cand.slot_to_player.items(), key=lambda kv: DK_SLOTS.index(kv[0]))
        )
        print(
            f"{idx:>2}. score={lineup.gpp_score:7.2f} mean={lineup.sim_mean:6.2f} p95={lineup.sim_p95:6.2f} "
            f"win={lineup.win_rate * 100:5.2f}% salary=${cand.salary} own={cand.ownership_sum:5.1f}%"
        )
        print(f"    {slot_text}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="GPP Auto v2 - DK NBA lineup simulation engine",
    )
    parser.add_argument("csv_path", help="Path to LineStar-style CSV")

    parser.add_argument("--sims", type=int, default=20000, help="Monte Carlo simulations (default: 20000)")
    parser.add_argument(
        "--candidates",
        type=int,
        default=1200,
        help="Number of legal candidate lineups to generate before simulation (default: 1200)",
    )
    parser.add_argument("--top", type=int, default=None, help="Top lineups to print/save (default: --num-lineups)")
    parser.add_argument("--num-lineups", type=int, default=3, help="Alias default for top lineups (default: 3)")

    parser.add_argument("--salary-cap", type=int, default=50000, help="Salary cap constraint (default: 50000)")
    parser.add_argument("--min-salary", type=int, default=48000, help="Minimum lineup salary (default: 48000)")
    parser.add_argument("--max-team", type=int, default=4, help="Max players per team in lineup (default: 4)")

    parser.add_argument("--seed", type=int, default=None, help="Deterministic seed for candidate generation + sims")
    parser.add_argument(
        "--artifact-dir",
        default="data/artifacts",
        help="Artifact output directory (default: data/artifacts)",
    )

    return parser


def ensure_positive_args(args: argparse.Namespace) -> None:
    if args.sims < 100:
        raise ValueError("--sims must be >= 100")
    if args.candidates < 10:
        raise ValueError("--candidates must be >= 10")
    if args.salary_cap <= 0:
        raise ValueError("--salary-cap must be > 0")
    if args.min_salary <= 0:
        raise ValueError("--min-salary must be > 0")
    if args.min_salary > args.salary_cap:
        raise ValueError("--min-salary must be <= --salary-cap")
    if args.max_team <= 0:
        raise ValueError("--max-team must be > 0")


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    if args.top is None:
        args.top = args.num_lineups

    try:
        ensure_positive_args(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    csv_path = Path(args.csv_path).expanduser().resolve()
    if not csv_path.exists():
        print(f"ERROR: CSV not found: {csv_path}", file=sys.stderr)
        return 2

    seed_used = args.seed
    rng = np.random.default_rng(seed_used)

    try:
        players, skipped_stats = load_players(csv_path)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: failed to parse CSV: {exc}", file=sys.stderr)
        return 2

    context = compute_player_context(players)

    candidates, generation_meta = generate_candidates(
        players=players,
        context=context,
        candidates_target=args.candidates,
        salary_cap=args.salary_cap,
        min_salary=args.min_salary,
        max_team=args.max_team,
        rng=rng,
    )
    generation_meta["requested"] = args.candidates

    if not candidates:
        print(
            "ERROR: no legal lineups were generated. "
            "Try increasing candidate attempts via higher player pool or relaxing constraints.",
            file=sys.stderr,
        )
        return 1

    candidates, sanity = sanity_validate_candidates(
        candidates=candidates,
        players=players,
        salary_cap=args.salary_cap,
        min_salary=args.min_salary,
        max_team=args.max_team,
    )

    if not candidates:
        print("ERROR: candidate sanity validation removed all lineups.", file=sys.stderr)
        return 1

    draws = simulate_player_draws(players=players, context=context, sims=args.sims, rng=rng)
    scored = score_lineups(candidates=candidates, players=players, context=context, draws=draws)

    if not scored:
        print("ERROR: scoring produced no lineups.", file=sys.stderr)
        return 1

    top_n = max(1, min(int(args.top), len(scored)))

    artifact_dir = Path(args.artifact_dir).expanduser().resolve()
    artifact_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    timestamp = now.strftime("%Y%m%d_%H%M%S")
    artifact_path = artifact_dir / f"gpp_auto_{timestamp}.json"
    latest_path = artifact_dir / "latest_gpp_auto.json"

    breaker_ids: set[int] = set(context["breaker_ids"])
    breaker_payload = []
    for pid in list(context["breaker_order"]):
        if pid not in breaker_ids:
            continue
        p = players[int(pid)]
        breaker_payload.append(
            {
                "id": int(p.player_id),
                "name": p.name,
                "team": p.team,
                "salary": int(p.salary),
                "projected": round(float(p.projected), 6),
                "ceiling": round(float(p.ceiling), 6),
                "proj_own": round(float(p.proj_own), 6),
                "breaker_score": round(float(context["breaker_score"][int(pid)]), 6),
            }
        )

    top_payload = serialize_top_lineups(scored=scored, players=players, top_n=top_n)

    payload = {
        "metadata": {
            "version": "gpp_auto_v2",
            "generated_at_utc": now.isoformat(),
            "input_csv": str(csv_path),
            "seed": seed_used,
            "args": {
                "sims": int(args.sims),
                "candidates": int(args.candidates),
                "top": int(top_n),
                "salary_cap": int(args.salary_cap),
                "min_salary": int(args.min_salary),
                "max_team": int(args.max_team),
            },
            "player_count": len(players),
            "candidate_count": len(candidates),
            "skipped_rows": skipped_stats,
            "generation_meta": generation_meta,
            "sanity": sanity,
        },
        "slate_breakers": breaker_payload,
        "top_lineups": top_payload,
    }

    artifact_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    latest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print_console_summary(
        players=players,
        candidates=candidates,
        sanity=sanity,
        scored=scored,
        top_n=top_n,
        generation_meta=generation_meta,
        breaker_ids=breaker_ids,
    )
    print("")
    print(f"Artifacts written: {artifact_path}")
    print(f"Latest artifact: {latest_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
