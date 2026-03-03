#!/usr/bin/env python3
"""NBA DFS GPP simulation engine.

Builds correlated Monte Carlo outcomes from a LineStar-style CSV, computes
player simulation cards + leverage metrics, and outputs constrained GPP lineups.
"""

from __future__ import annotations

import argparse
import unicodedata
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

REQUIRED_COLUMNS = [
    "Name",
    "Team",
    "Position",
    "Salary",
    "Projected",
    "Floor",
    "Ceiling",
    "ProjOwn",
    "Game",
    "PPG",
    "L10_FPTS",
    "Season_FPTS",
    "HotCold_Pct",
    "HotCold_Flag",
]


def normalize_name(name: str) -> str:
    """Normalize player name: strip diacritics (ć→c, č→c, ü→u) for cross-source matching."""
    nfkd = unicodedata.normalize('NFKD', name)
    return ''.join(c for c in nfkd if not unicodedata.combining(c))


BASE_POSITIONS = {"PG", "SG", "SF", "PF", "C"}
ROSTER_SLOTS = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL"]
SLOT_ELIGIBLE = {
    "PG": {"PG"},
    "SG": {"SG"},
    "SF": {"SF"},
    "PF": {"PF"},
    "C": {"C"},
    "G": {"PG", "SG"},
    "F": {"SF", "PF"},
    "UTIL": {"PG", "SG", "SF", "PF", "C"},
}

GAME_RE = re.compile(r"([A-Z]{2,3})@([A-Z]{2,3})")
SPREAD_RE = re.compile(r"([+-]\d+(?:\.\d+)?)")


class PositionAssigner:
    """Fast lineup slot feasibility + assignment for DK classic roster slots."""

    def __init__(self, slot_masks: np.ndarray):
        self.slot_masks = slot_masks.astype(np.uint16)
        self._feasible_cache: Dict[Tuple[int, ...], bool] = {}
        self._assignment_cache: Dict[Tuple[int, ...], Optional[Dict[int, int]]] = {}

    def can_assign(self, player_indices: Sequence[int]) -> bool:
        key = tuple(sorted(int(i) for i in player_indices))
        if key in self._feasible_cache:
            return self._feasible_cache[key]
        result = self._search_assignment(key, return_mapping=False) is not None
        self._feasible_cache[key] = result
        return result

    def assignment(self, player_indices: Sequence[int]) -> Optional[Dict[int, int]]:
        key = tuple(sorted(int(i) for i in player_indices))
        if key in self._assignment_cache:
            return self._assignment_cache[key]
        mapping = self._search_assignment(key, return_mapping=True)
        self._assignment_cache[key] = mapping
        if mapping is not None:
            self._feasible_cache[key] = True
        return mapping

    def _search_assignment(
        self,
        key: Tuple[int, ...],
        return_mapping: bool,
    ) -> Optional[Dict[int, int]]:
        if len(key) > len(ROSTER_SLOTS):
            return None

        ordered_players = sorted(key, key=lambda p: int(self.slot_masks[p]).bit_count())

        # Fail fast on impossible player(s) with no available slots.
        if any(self.slot_masks[p] == 0 for p in ordered_players):
            return None

        memo: Dict[Tuple[int, int], bool] = {}

        def dfs(pos: int, used_slots_mask: int, picked: Dict[int, int]) -> Optional[Dict[int, int]]:
            if pos == len(ordered_players):
                return picked.copy() if return_mapping else {}

            memo_key = (pos, used_slots_mask)
            if memo_key in memo and not return_mapping:
                return None

            player_idx = ordered_players[pos]
            available = int(self.slot_masks[player_idx]) & (~used_slots_mask)
            while available:
                bit = available & -available
                slot_idx = bit.bit_length() - 1
                picked[player_idx] = slot_idx
                result = dfs(pos + 1, used_slots_mask | bit, picked)
                if result is not None:
                    return result
                picked.pop(player_idx, None)
                available ^= bit

            if not return_mapping:
                memo[memo_key] = False
            return None

        return dfs(0, 0, {})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="NBA GPP simulation engine")
    parser.add_argument("csv_path", help="LineStar projection CSV path")
    parser.add_argument("--sims", type=int, default=20000, help="Monte Carlo simulation count")
    parser.add_argument("--num-lineups", type=int, default=3, help="Number of recommended lineups")
    parser.add_argument("--salary-cap", type=int, default=50000, help="Salary cap")
    parser.add_argument("--min-salary", type=int, default=48000, help="Minimum lineup salary")
    parser.add_argument("--max-team", type=int, default=4, help="Maximum players per team (default: 4)")
    parser.add_argument("--gpp-strength", type=float, default=0.3,
                        help="Ownership leverage strength 0.0-1.0 (0=off, 0.3=default, 1.0=max)")
    return parser.parse_args()


def parse_base_positions(raw_position: str) -> List[str]:
    parts = [p.strip().upper() for p in str(raw_position).split("/") if p.strip()]
    base = [p for p in parts if p in BASE_POSITIONS]
    if not base:
        raise ValueError(f"Invalid Position value: {raw_position!r}")
    return sorted(set(base))


def compute_slot_mask(base_positions: Sequence[str]) -> int:
    base_set = set(base_positions)
    mask = 0
    for slot_idx, slot in enumerate(ROSTER_SLOTS):
        if base_set & SLOT_ELIGIBLE[slot]:
            mask |= 1 << slot_idx
    return mask


def parse_game_info(game_text: str, team: str) -> Tuple[str, Tuple[str, str], Optional[str], Optional[float], str]:
    text = str(game_text).upper()
    match = GAME_RE.search(text)
    if not match:
        fallback = team.upper() if team else "UNK"
        key = f"{fallback}@UNK"
        return key, (fallback, "UNK"), None, None, str(game_text)

    away, home = match.group(1), match.group(2)
    game_key = f"{away}@{home}"

    opponent = None
    team_upper = str(team).upper()
    if team_upper == away:
        opponent = home
    elif team_upper == home:
        opponent = away

    spread = None
    spread_match = SPREAD_RE.search(text)
    if spread_match:
        try:
            spread = float(spread_match.group(1))
        except ValueError:
            spread = None

    return game_key, (away, home), opponent, spread, str(game_text)


def load_and_validate(csv_path: str) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(missing)}")

    numeric_columns = ["Salary", "Projected", "Floor", "Ceiling", "ProjOwn", "HotCold_Pct"]
    for col in numeric_columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    null_critical = df[["Name", "Team", "Position", "Salary", "Projected", "Floor", "Ceiling", "ProjOwn", "Game"]].isna().any(axis=1)
    if null_critical.any():
        bad_count = int(null_critical.sum())
        raise ValueError(f"Found {bad_count} row(s) with missing critical fields")

    parsed_positions = [parse_base_positions(raw) for raw in df["Position"]]
    slot_masks = np.array([compute_slot_mask(p) for p in parsed_positions], dtype=np.uint16)

    game_keys: List[str] = []
    away_teams: List[str] = []
    home_teams: List[str] = []
    opponents: List[str] = []
    spreads: List[Optional[float]] = []
    for game, team in zip(df["Game"], df["Team"]):
        game_key, (away, home), opponent, spread, _raw = parse_game_info(game, team)
        game_keys.append(game_key)
        away_teams.append(away)
        home_teams.append(home)
        opponents.append(opponent if opponent is not None else "UNK")
        spreads.append(spread)

    df = df.copy()
    df["Team"] = df["Team"].astype(str).str.upper()
    df["HotCold_Flag"] = df["HotCold_Flag"].astype(str).str.lower()
    df["BasePositions"] = parsed_positions
    df["SlotMask"] = slot_masks
    df["GameKey"] = game_keys
    df["AwayTeam"] = away_teams
    df["HomeTeam"] = home_teams
    df["Opponent"] = opponents
    df["Spread"] = spreads

    return df


def detect_slate_type(game_count: int) -> str:
    if game_count == 2:
        return "small"
    if game_count in (3, 4):
        return "medium"
    if game_count >= 5:
        return "full"
    return "mini"


def format_salary_k(salary: float) -> str:
    return f"${salary / 1000:.1f}k"



def compute_ownership_leverage(salaries: np.ndarray, ownership: np.ndarray,
                                gpp_strength: float = 0.3) -> np.ndarray:
    """Compute data-driven GPP leverage bonus per player.

    Based on backtest analysis of 34,138 player-games:
    - $4K-$5K players smash at 13.4% vs 4.5% for $8K-$10K
    - <5% owned players smash at 2.3x the rate of chalk
    - Centers at low salary have highest leverage

    Returns a leverage bonus array (additive, in FP-equivalent units).
    Capped so it nudges lineup selection without overpowering projections.
    """
    n = len(salaries)
    bonus = np.zeros(n, dtype=float)

    for i in range(n):
        sal = salaries[i]
        own = ownership[i]

        # --- Salary-tier smash signal ---
        # Empirical smash rates: $4-5K = 13.4%, $5-6K = 11.1%, $6-7K = 8.6%,
        # $7-8K = 6.5%, $8-10K = 4.5%, $10K+ = 3.4%
        # Normalize relative to average (~8%) so bonus is centered near zero
        if sal < 4000:
            sal_bonus = 0.5   # $3-4K: 9.9% smash, slight positive
        elif sal < 5000:
            sal_bonus = 1.5   # $4-5K: 13.4% smash, strong positive
        elif sal < 6000:
            sal_bonus = 0.8   # $5-6K: 11.1%
        elif sal < 7000:
            sal_bonus = 0.0   # $6-7K: baseline
        elif sal < 8000:
            sal_bonus = -0.3  # $7-8K: below average
        elif sal < 10000:
            sal_bonus = -0.8  # $8-10K: poor smash rate
        else:
            sal_bonus = -1.0  # $10K+: worst smash rate

        # --- Contrarian ownership signal ---
        # <3% own: smash at 23.4% (massive edge)
        # 3-8%: 12.1%, 8-15%: 10.1%, 15-25%: 11.1%, >25%: 10.2%
        if own < 3:
            own_bonus = 2.0
        elif own < 5:
            own_bonus = 1.0
        elif own < 8:
            own_bonus = 0.3
        elif own < 15:
            own_bonus = 0.0
        elif own < 25:
            own_bonus = -0.5
        else:
            own_bonus = -1.5

        # Combined: weighted sum, scaled by gpp_strength
        # At gpp_strength=0.3, max total bonus is about ±1.5 FP
        # At gpp_strength=1.0, max is about ±5 FP
        bonus[i] = gpp_strength * (sal_bonus + own_bonus)

    return bonus



def compute_pac_edge(names: np.ndarray, teams: np.ndarray,
                     gpp_strength: float = 0.3) -> Tuple[np.ndarray, Dict[str, Dict]]:
    """Compute PAC (Pace-Adjusted Ceiling) edge per player.
    
    Based on rolling 5-game PAC delta from pac_data table.
    Players with suppressed ceilings (high PAC delta) get a boost.
    Garbage time beneficiaries (negative PAC delta) get penalized.
    
    Returns (bonus_array, pac_details_dict).
    """
    import sqlite3
    from pathlib import Path
    
    db_path = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
    n = len(names)
    bonus = np.zeros(n, dtype=float)
    details = {}
    
    if not db_path.exists():
        return bonus, details
    
    try:
        db = sqlite3.connect(str(db_path))
        
        # Get rolling 5-game PAC stats per player (most recent data)
        pac_rows = db.execute("""
            WITH ranked AS (
                SELECT player_name, game_date, pac_delta, fp_per_min, minutes,
                       season_avg_min, quality_flag, game_margin,
                       ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY game_date DESC) as rn
                FROM pac_data
                WHERE fp_per_min > 0 AND minutes > 0
            )
            SELECT player_name,
                   AVG(pac_delta) as avg_delta,
                   AVG(fp_per_min) as avg_fppm,
                   AVG(minutes) as avg_mins,
                   AVG(season_avg_min) as avg_season_mins,
                   SUM(CASE WHEN quality_flag = 'blowout' THEN 1 ELSE 0 END) as blowout_ct,
                   COUNT(*) as game_ct
            FROM ranked
            WHERE rn <= 5
            GROUP BY player_name
            HAVING game_ct >= 3
        """).fetchall()
        
        # Build lookup
        pac_lookup = {}
        for r in pac_rows:
            pac_lookup[r[0]] = {
                'delta': r[1], 'fppm': r[2], 'avg_mins': r[3],
                'season_mins': r[4], 'blowout_ct': r[5], 'game_ct': r[6]
            }
        
        # Get team blowout rates
        team_blowout = db.execute("""
            SELECT team,
                   AVG(CASE WHEN ABS(game_margin) > 15 THEN 1.0 ELSE 0.0 END) as blowout_rate,
                   AVG(game_margin) as avg_margin
            FROM pac_data
            WHERE season_avg_min >= 25
            GROUP BY team
        """).fetchall()
        
        team_rates = {r[0]: {'blowout_rate': r[1], 'avg_margin': r[2]} for r in team_blowout}
        
        db.close()
        
        for i in range(n):
            name = str(names[i])
            team = str(teams[i])
            
            pac = pac_lookup.get(name) or pac_lookup.get(normalize_name(name))
            if not pac:
                continue
            
            delta = pac['delta']
            
            # --- PAC Explosion Signal ---
            # High delta = suppressed ceiling, likely to explode in competitive game
            # Scale: +5 delta → +1.5 FP bonus, -5 delta → -1.0 FP penalty
            if delta > 5:
                pac_bonus = 1.5
            elif delta > 3:
                pac_bonus = 1.0
            elif delta > 1.5:
                pac_bonus = 0.5
            elif delta > 0:
                pac_bonus = 0.0
            elif delta > -1.5:
                pac_bonus = 0.0
            elif delta > -3:
                pac_bonus = -0.3
            elif delta > -5:
                pac_bonus = -0.6
            else:
                pac_bonus = -1.0  # heavy garbage time beneficiary
            
            # --- Team Blowout Risk ---
            # Stars on high-blowout teams have structural ceiling suppression
            # BUT this also means they're undervalued by the market
            team_data = team_rates.get(team, {})
            blowout_rate = team_data.get('blowout_rate', 0.3)
            
            # High blowout rate teams: if avg_margin is positive (they're winning),
            # their stars get benched → market undervalues → small boost
            avg_margin = team_data.get('avg_margin', 0)
            if blowout_rate > 0.35 and avg_margin > 5:
                team_bonus = 0.3  # Good team, stars getting benched
            elif blowout_rate > 0.35 and avg_margin < -5:
                team_bonus = -0.3  # Bad team, opponent benches starters
            else:
                team_bonus = 0.0
            
            bonus[i] = gpp_strength * (pac_bonus + team_bonus)
            
            details[name] = {
                'pac_delta': round(delta, 1),
                'fppm': round(pac['fppm'], 2),
                'blowout_games': pac['blowout_ct'],
                'pac_bonus': round(pac_bonus, 1),
                'team_blowout_rate': round(blowout_rate * 100, 1),
                'total_bonus': round(bonus[i], 2),
            }
    
    except Exception as e:
        print(f"  PAC edge computation error: {e}")
    
    # Blowout recovery bonus (Melody insight, validated):
    # Stars after blowout WINS play better next game (+1.2 FP, 27.8% smash)
    # due to less fatigue from fewer minutes played.
    # Query most recent game result for each player
    try:
        import sqlite3
        from pathlib import Path
        db_path = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
        if db_path.exists():
            db2 = sqlite3.connect(str(db_path))
            recent = db2.execute("""
                WITH latest AS (
                    SELECT player_name, game_margin, minutes, season_avg_min,
                           ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY game_date DESC) as rn
                    FROM pac_data WHERE minutes > 0
                )
                SELECT player_name, game_margin, minutes, season_avg_min
                FROM latest WHERE rn = 1
            """).fetchall()
            
            recovery_lookup = {}
            for pname, margin, mins, avg_min in recent:
                if margin and margin > 15 and avg_min >= 25:
                    # Player won by 15+ in their last game → blowout recovery
                    recovery_lookup[pname] = True
            
            db2.close()
            
            for i in range(n):
                name = str(names[i])
                if name in recovery_lookup:
                    bonus[i] += 0.2 * gpp_strength  # small but real recovery edge
                    if name in details:
                        details[name]['blowout_recovery'] = True
    except Exception:
        pass  # non-critical, skip silently
    
    return bonus, details


def compute_spread_adjustment(salaries: np.ndarray, teams: np.ndarray,
                               game_infos: np.ndarray,
                               gpp_strength: float = 0.3) -> np.ndarray:
    """Adjust ceiling/floor expectations based on implied game spread.
    
    Vegas spread → minutes suppression → ceiling adjustment.
    Stars on heavy favorites (-12+) have ~5 FP of ceiling at risk.
    
    Returns a ceiling adjustment array.
    """
    n = len(salaries)
    adj = np.zeros(n, dtype=float)
    
    # Parse implied points from game info to estimate spread
    # Game info format: "TEAM@TEAM HH:MM PM"
    # We don't have direct spread, but can use salary as proxy for starter status
    # Heavy favorites with high-salary starters → ceiling risk
    # This is a simplified version; full version would take Vegas lines as input
    
    # For now, this is a placeholder that flags high-salary players
    # on teams with historically high blowout rates
    # The full implementation will use actual Vegas spreads from LineStar
    
    return adj





def compute_injury_cascade(
    names: np.ndarray, teams: np.ndarray,
    injured_players: Optional[List[str]] = None,
    gpp_strength: float = 0.3,
) -> Tuple[np.ndarray, Dict[str, Dict]]:
    """Look up injury cascade effects for players on this slate.
    
    When a star is OUT, their teammates get a FP boost based on
    historical absence data (404 relationships, 3+ games each).
    
    Args:
        names: player names on slate
        teams: player teams
        injured_players: list of known OUT players (from injury news)
        gpp_strength: scaling factor
    
    Returns (bonus_array, cascade_details).
    """
    import sqlite3
    from pathlib import Path
    
    db_path = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
    n = len(names)
    bonus = np.zeros(n, dtype=float)
    details = {}
    
    if not db_path.exists():
        return bonus, details
    
    try:
        db = sqlite3.connect(str(db_path))
        
        # Check if injury_cascade table exists
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        if 'injury_cascade' not in tables:
            db.close()
            return bonus, details
        
        # Auto-detect injured players from slate:
        # Players listed with status indicating OUT, or
        # Stars missing from the slate who normally play for teams on slate
        slate_teams = set(str(t) for t in np.atleast_1d(np.asarray(teams)))
        slate_names = set(normalize_name(str(n)) for n in np.atleast_1d(np.asarray(names)))
        
        if injured_players is None:
            injured_players = []
        
        # Also check: stars in cascade table whose team is on slate but they aren't
        star_rows = db.execute("""
            SELECT DISTINCT star, team FROM injury_cascade
            WHERE team IN ({})
        """.format(','.join(f"'{t}'" for t in slate_teams))).fetchall()
        
        auto_detected = []
        for star, team in star_rows:
            if normalize_name(star) not in slate_names:
                auto_detected.append(star)
        
        all_injured = set(injured_players) | set(auto_detected)
        
        if not all_injured:
            db.close()
            return bonus, details
        
        # Look up cascade effects for each injured player
        for injured in all_injured:
            cascade_rows = db.execute("""
                SELECT teammate, team, boost, avg_with_star, avg_without_star, 
                       absence_games
                FROM injury_cascade
                WHERE star = ? AND absence_games >= 3
                ORDER BY boost DESC
            """, (injured,)).fetchall()
            
            for teammate, team, boost, avg_with, avg_without, games in cascade_rows:
                # Find this teammate on the slate
                names_arr = np.atleast_1d(np.asarray(names))
                for i in range(n):
                    if normalize_name(str(names_arr[i])) == normalize_name(teammate):
                        # Scale boost by confidence (more games = more confidence)
                        confidence = min(games / 10.0, 1.0)  # caps at 10 games
                        scaled_boost = boost * confidence * gpp_strength * 0.5
                        bonus[i] += scaled_boost
                        
                        details[teammate] = {
                            'star_out': injured,
                            'raw_boost': round(boost, 1),
                            'confidence': round(confidence, 2),
                            'applied_boost': round(scaled_boost, 2),
                            'absence_games': games,
                            'avg_without': round(avg_without, 1),
                        }
        
        db.close()
    
    except Exception as e:
        print(f"  Injury cascade error: {e}")
    
    return bonus, details


def compute_slate_size_multiplier(n_players: int) -> float:
    """Scale GPP strength based on slate size.
    
    Small slates (2-3 games) have 3x more contrarian edge than full slates.
    Ownership concentrates heavily → being different matters MORE.
    
    Returns a multiplier for gpp_strength (1.0 = no change).
    """
    if n_players < 40:
        return 2.5    # 2-3 game slate: massive contrarian edge
    elif n_players < 70:
        return 1.8    # 4-5 game slate
    elif n_players < 100:
        return 1.3    # 6-7 game slate
    elif n_players < 140:
        return 1.0    # standard slate
    else:
        return 0.9    # huge slate: slightly less contrarian value



def compute_defensive_sieve(
    names: np.ndarray, teams: np.ndarray, games: np.ndarray,
    positions: np.ndarray, gpp_strength: float = 0.3,
) -> Tuple[np.ndarray, Dict[str, Dict]]:
    """Compute defensive sieve bonus based on opponent quality.
    
    Uses position-specific defensive weakness data from 38K backtest records.
    Players facing sieve defenses at their specific position get boosted.
    
    Returns (bonus_array, sieve_details).
    """
    import sqlite3
    from pathlib import Path
    
    db_path = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
    n = len(names)
    bonus = np.zeros(n, dtype=float)
    details = {}
    
    if not db_path.exists():
        return bonus, details
    
    try:
        db = sqlite3.connect(str(db_path))
        
        # Build position-specific defensive surplus from backtest
        rows = db.execute("""
            SELECT name, team, game, actual_fp, projected, position
            FROM backtest
            WHERE projected > 0 AND actual_fp > 0 AND game IS NOT NULL AND game != ''
        """).fetchall()
        
        from collections import defaultdict
        pos_def = defaultdict(lambda: defaultdict(list))
        
        for name_r, team_r, game_r, fp, proj, pos in rows:
            if '@' not in game_r:
                continue
            teams_part = game_r.split(' ')[0]
            parts = teams_part.split('@')
            if len(parts) != 2:
                continue
            away, home = parts
            opp = home if team_r == away else (away if team_r == home else None)
            if opp and pos:
                base_pos = pos.split('/')[0] if '/' in pos else pos
                if base_pos in ('PG', 'SG', 'SF', 'PF', 'C'):
                    pos_def[base_pos][opp].append(fp - proj)
        
        # Compute position-specific defensive sieve multipliers
        sieve_map = {}
        for pos in ('PG', 'SG', 'SF', 'PF', 'C'):
            for team, surpluses in pos_def[pos].items():
                if len(surpluses) >= 20:
                    avg_surplus = float(np.mean(surpluses))
                    sieve_map[(pos, team)] = avg_surplus
        
        db.close()
        
        # Apply to slate players
        _names = np.atleast_1d(np.asarray(names))
        _teams = np.atleast_1d(np.asarray(teams))
        _games = np.atleast_1d(np.asarray(games))
        _positions = np.atleast_1d(np.asarray(positions))
        
        for i in range(n):
            game_str = str(_games[i])
            team_str = str(_teams[i])
            pos_str = str(_positions[i]).split('/')[0] if '/' in str(_positions[i]) else str(_positions[i])
            
            # Parse opponent
            if '@' not in game_str:
                continue
            teams_part = game_str.split(' ')[0]
            parts = teams_part.split('@')
            if len(parts) != 2:
                continue
            away, home = parts
            opp = home if team_str == away else (away if team_str == home else None)
            
            if opp and pos_str in ('PG', 'SG', 'SF', 'PF', 'C'):
                surplus = sieve_map.get((pos_str, opp), 0)
                # Scale: +2.5 surplus (worst defense) → +0.75 FP bonus
                # -1.0 surplus (best defense) → -0.30 FP penalty
                scaled = surplus * 0.3 * gpp_strength
                bonus[i] = scaled
                
                if abs(scaled) >= 0.15:
                    details[str(_names[i])] = {
                        'opponent': opp,
                        'position': pos_str,
                        'def_surplus': round(surplus, 1),
                        'bonus': round(scaled, 2),
                        'rating': '🎯 SIEVE' if surplus > 1.5 else ('🛡️ TOUGH' if surplus < -0.5 else '📊 AVG')
                    }
    
    except Exception as e:
        print(f"  Defensive sieve error: {e}")
    
    return bonus, details


def compute_team_dynamics(
    names: np.ndarray, teams: np.ndarray, games: np.ndarray,
    salaries: np.ndarray, projections: np.ndarray,
    gpp_strength: float = 0.3
) -> Dict[str, Dict]:
    """Compute team-level dynamics for intelligent stacking + game environment.
    
    Returns dict with:
      - team_correlations: real same-team correlation coefficients
      - game_environments: per-game scoring environment assessment
      - garbage_traps: known garbage-time beneficiaries to penalize
      - stack_targets: recommended stacking targets
    """
    import sqlite3
    from pathlib import Path
    
    db_path = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
    result = {
        'team_correlations': {},
        'game_environments': {},
        'garbage_traps': set(),
        'garbage_trap_details': {},
        'stack_targets': {},
        'ceiling_adjustments': np.zeros(len(names), dtype=float),
    }
    
    if not db_path.exists():
        return result
    
    try:
        db = sqlite3.connect(str(db_path))
        
        # --- REAL TEAM CORRELATIONS ---
        # Query #1/#2 scorer correlation per team from pac_data
        corr_rows = db.execute("""
            WITH game_ranks AS (
                SELECT player_name, team, game_date, actual_fp, season_avg_min,
                       ROW_NUMBER() OVER (PARTITION BY team, game_date ORDER BY actual_fp DESC) as rank
                FROM pac_data
                WHERE minutes > 0 AND actual_fp > 0 AND season_avg_min >= 20
            )
            SELECT t1.team,
                   GROUP_CONCAT(t1.actual_fp) as p1_fps,
                   GROUP_CONCAT(t2.actual_fp) as p2_fps
            FROM game_ranks t1
            JOIN game_ranks t2 ON t1.team = t2.team AND t1.game_date = t2.game_date
            WHERE t1.rank = 1 AND t2.rank = 2
            GROUP BY t1.team
            HAVING COUNT(*) >= 20
        """).fetchall()
        
        for team, p1_str, p2_str in corr_rows:
            p1 = [float(x) for x in p1_str.split(',')]
            p2 = [float(x) for x in p2_str.split(',')]
            if len(p1) >= 20 and len(p2) >= 20:
                corr_val = float(np.corrcoef(p1, p2)[0][1])
                result['team_correlations'][team] = corr_val
        
        # --- GARBAGE TIME TRAP DETECTION ---
        # Players who feast in blowout wins (reserves getting inflated stats)
        garbage_rows = db.execute("""
            SELECT player_name, team, COUNT(*) as games,
                   AVG(actual_fp) as avg_fp,
                   SUM(CASE WHEN actual_fp >= 30 THEN 1 ELSE 0 END) * 100.0 / COUNT(*) as p30
            FROM pac_data
            WHERE game_margin > 15 AND season_avg_min < 25 AND minutes >= 15
            GROUP BY player_name, team
            HAVING COUNT(*) >= 5 AND AVG(actual_fp) >= 25
        """).fetchall()
        
        for name, team, g_count, avg_fp, p30 in garbage_rows:
            result['garbage_traps'].add(name)
            result['garbage_trap_details'][name] = {
                'team': team, 'blowout_games': g_count,
                'blowout_avg_fp': round(avg_fp, 1), 'p30': round(p30, 1)
            }
        
        # --- GAME ENVIRONMENT: team pace/scoring tendency ---
        pace_rows = db.execute("""
            SELECT team, AVG(actual_fp) as avg_fp,
                   COUNT(DISTINCT game_date) as games
            FROM pac_data
            WHERE season_avg_min >= 20 AND minutes > 0
            GROUP BY team
            HAVING COUNT(DISTINCT game_date) >= 20
        """).fetchall()
        
        team_pace = {}
        for team, avg, g_count in pace_rows:
            team_pace[team] = {'avg_fp': avg, 'games': g_count}
        
        db.close()
        
        # --- COMPUTE GAME ENVIRONMENT SCORES ---
        # Ensure arrays are 1-D numpy arrays for safe indexing
        _names = np.atleast_1d(np.asarray(names))
        _teams = np.atleast_1d(np.asarray(teams))
        _games = np.atleast_1d(np.asarray(games))
        _projs = np.atleast_1d(np.asarray(projections, dtype=float))
        n = int(_names.shape[0])
        
        game_groups = {}
        for i in range(n):
            game_val = str(_games[i]).strip()
            team_val = str(_teams[i])
            proj_val = float(_projs[i])
            gk = game_val if game_val else team_val
            if gk not in game_groups:
                game_groups[gk] = {'teams': set(), 'indices': [], 'total_proj': 0.0}
            game_groups[gk]['teams'].add(team_val)
            game_groups[gk]['indices'].append(i)
            game_groups[gk]['total_proj'] += proj_val
        
        for game_key, gg in game_groups.items():
            total_proj = gg['total_proj']
            
            # Game environment score based on total projected FP
            # Thresholds calibrated to typical NBA game outputs
            if total_proj > 250:
                env = 'shootout'
                ceil_mult = 1.08
            elif total_proj > 220:
                env = 'high'
                ceil_mult = 1.04
            elif total_proj > 190:
                env = 'average'
                ceil_mult = 1.00
            elif total_proj > 160:
                env = 'low'
                ceil_mult = 0.96
            else:
                env = 'grind'
                ceil_mult = 0.92
            
            result['game_environments'][game_key] = {
                'total_proj': round(total_proj, 1),
                'environment': env,
                'ceiling_mult': ceil_mult,
                'teams': sorted(gg['teams']),
            }
            
            # Apply ceiling adjustment to players in this game
            adj = (ceil_mult - 1.0) * gpp_strength * 3.0
            for idx in gg['indices']:
                result['ceiling_adjustments'][idx] += adj
        
        # --- STACK TARGETS ---
        # Best stacking candidates: high correlation + high total proj on this slate
        for game_key, env in result['game_environments'].items():
            for team in env['teams']:
                corr = result['team_correlations'].get(team, 0.40)
                # Stack score = correlation × environment multiplier
                stack_score = corr * env['ceiling_mult']
                # Only add if team is actually on this slate
                if team in set(str(t) for t in _teams):
                    result['stack_targets'][team] = {
                        'correlation': round(corr, 3),
                        'environment': env['environment'],
                        'stack_score': round(stack_score, 3),
                        'game': game_key,
                    }
    
    except Exception as e:
        print(f"  Team dynamics computation error: {e}")
        import traceback; traceback.print_exc()
    
    return result


def apply_contextual_chalk_adjustment(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[Dict[str, float]]]:
    projected = df["Projected"].to_numpy(dtype=float)
    ceiling = df["Ceiling"].to_numpy(dtype=float)
    ownership = df["ProjOwn"].to_numpy(dtype=float)

    safe_projected = np.clip(projected, 1e-6, None)
    ceiling_ratio = ceiling / safe_projected
    chalk_score = ownership / np.clip(ceiling_ratio, 1e-6, None)

    adjustments = np.zeros(len(df), dtype=float)

    for i in range(len(df)):
        if ceiling_ratio[i] > 1.4:
            continue
        score = chalk_score[i]
        if score > 70:
            adjustments[i] = -5.0
        elif score > 60:
            adjustments[i] = -4.0
        elif score > 50:
            adjustments[i] = -3.0
        elif score > 40:
            adjustments[i] = -2.0

    adjusted_projection = np.clip(projected + adjustments, 0.1, None)
    out = df.copy()
    out["CeilingToProj"] = ceiling_ratio
    out["ChalkScore"] = chalk_score
    out["ChalkAdj"] = adjustments
    out["AdjProjected"] = adjusted_projection

    chalk_traps: List[Dict[str, float]] = []
    for i, row in out.iterrows():
        if row["ChalkAdj"] < 0:
            chalk_traps.append(
                {
                    "name": str(row["Name"]),
                    "team": str(row["Team"]),
                    "proj_own": float(row["ProjOwn"]),
                    "proj": float(row["Projected"]),
                    "ceiling": float(row["Ceiling"]),
                    "chalk_score": float(row["ChalkScore"]),
                    "adj_points": float(row["ChalkAdj"]),
                    "adj_projected": float(row["AdjProjected"]),
                }
            )

    return out, chalk_traps


def print_slate_summary(df: pd.DataFrame, slate_type: str) -> None:
    game_count = int(df["GameKey"].nunique())
    player_count = int(len(df))
    salary_min = int(df["Salary"].min())
    salary_max = int(df["Salary"].max())

    print("\n=== PHASE 1: Load & Validate ===")
    print(f"Slate games: {game_count} ({slate_type})")
    print(f"Players: {player_count}")
    print(f"Salary range: ${salary_min:,} - ${salary_max:,}")


def print_chalk_adjustments(chalk_traps: Sequence[Dict[str, float]], total_players: int) -> None:
    print("\n=== PHASE 2: Contextual Chalk Adjustment ===")
    if not chalk_traps:
        print("No high-chalk penalties applied.")
        return

    print(f"Adjusted {len(chalk_traps)}/{total_players} players:")
    for trap in sorted(chalk_traps, key=lambda x: x["chalk_score"], reverse=True):
        print(
            f"  {trap['name']:<22} own={trap['proj_own']:>5.1f}% "
            f"score={trap['chalk_score']:>5.1f} adj={trap['adj_points']:>4.1f} "
            f"new_proj={trap['adj_projected']:>5.2f}"
        )


def summarize_game_environment(df: pd.DataFrame) -> Dict[str, Dict[str, object]]:
    print("\n=== PHASE 3: Game Environment ===")
    out: Dict[str, Dict[str, object]] = {}

    for game_key, game_df in df.groupby("GameKey"):
        parsed_teams = set(game_key.split("@")) if "@" in game_key else set()
        teams = sorted(parsed_teams | {str(t) for t in game_df["Team"]})
        player_count = int(len(game_df))
        spreads = [s for s in game_df["Spread"].tolist() if s is not None]

        blowout_flag = "unknown"
        if spreads:
            max_abs = max(abs(float(s)) for s in spreads)
            if max_abs >= 10:
                blowout_flag = "high"
            elif max_abs >= 7:
                blowout_flag = "moderate"
            else:
                blowout_flag = "low"

        out[game_key] = {
            "teams": teams,
            "players": player_count,
            "blowout_risk": blowout_flag,
        }
        teams_str = " vs ".join(teams) if teams else "UNK"
        print(f"  {game_key:<12} teams={teams_str:<12} players={player_count:<2d} blowout={blowout_flag}")

    return out


def run_team_dynamics_phase(df: pd.DataFrame, game_env: Dict, gpp_strength: float) -> Tuple[pd.DataFrame, Dict]:
    """Phase 3.5: Team Dynamics — real correlations, game environment, garbage traps, injury cascade."""
    print("\n=== PHASE 3.5: Team Dynamics ===")
    
    # Slate size intelligence
    n_players = len(df)
    slate_mult = compute_slate_size_multiplier(n_players)
    effective_strength = gpp_strength * slate_mult
    if slate_mult != 1.0:
        label = {2.5: '2-3 game', 1.8: '4-5 game', 1.3: '6-7 game', 0.9: 'mega'}.get(slate_mult, 'standard')
        print(f"  📐 Slate size: {n_players} players ({label}) → gpp_strength ×{slate_mult:.1f} = {effective_strength:.2f}")
    
    dynamics = compute_team_dynamics(
        names=df["Name"].to_numpy(),
        teams=df["Team"].to_numpy(),
        games=df["GameKey"].to_numpy(),
        salaries=df["Salary"].to_numpy(dtype=float),
        projections=df["Projected"].to_numpy(dtype=float),
        gpp_strength=effective_strength,
    )
    
    # Defensive sieve detection
    sieve_bonus, sieve_details = compute_defensive_sieve(
        names=df["Name"].to_numpy(),
        teams=df["Team"].to_numpy(),
        games=df["GameKey"].to_numpy(),
        positions=df["Position"].to_numpy() if "Position" in df.columns else df["Pos"].to_numpy(),
        gpp_strength=effective_strength,
    )
    df["SieveBonus"] = sieve_bonus
    dynamics['sieve_details'] = sieve_details
    
    sieve_plays = [(n,d) for n,d in sieve_details.items() if d['bonus'] > 0.2]
    sieve_fades = [(n,d) for n,d in sieve_details.items() if d['bonus'] < -0.1]
    if sieve_plays:
        print(f"\n  🎯 Defensive Sieve Targets (top 5):")
        for name, d in sorted(sieve_plays, key=lambda x: x[1]['bonus'], reverse=True)[:5]:
            print(f"    {name:<20s} vs {d['opponent']:<4s} ({d['position']}) surplus={d['def_surplus']:+.1f} → {d['bonus']:+.2f}")
    
    # Injury cascade detection
    cascade_bonus, cascade_details = compute_injury_cascade(
        names=df["Name"].to_numpy(),
        teams=df["Team"].to_numpy(),
        gpp_strength=effective_strength,
    )
    df["CascadeBonus"] = cascade_bonus
    dynamics['cascade_details'] = cascade_details
    
    if cascade_details:
        print(f"\n  💉 Injury Cascade Effects Detected:")
        for teammate, d in sorted(cascade_details.items(), key=lambda x: x[1]['applied_boost'], reverse=True):
            print(f"    {d['star_out']:<20s} OUT → {teammate:<20s} +{d['raw_boost']:.1f} FP "
                  f"({d['absence_games']}g, conf={d['confidence']:.0%}) → bonus: {d['applied_boost']:+.2f}")
    else:
        print(f"\n  💉 No injury cascades detected (all expected stars on slate)")
    
    # Store team correlations on the DataFrame for Phase 4
    df._team_correlations = dynamics['team_correlations']
    
    # Apply ceiling adjustments from game environment
    df["EnvCeilAdj"] = dynamics['ceiling_adjustments']
    
    # Flag garbage time traps
    trap_flags = []
    for name in df["Name"]:
        if str(name) in dynamics['garbage_traps']:
            trap_flags.append(True)
        else:
            trap_flags.append(False)
    df["GarbageTrap"] = trap_flags
    
    # --- NARRATIVE OUTPUT ---
    # Game environments
    envs = dynamics['game_environments']
    if envs:
        for gk, env in sorted(envs.items(), key=lambda x: x[1]['total_proj'], reverse=True):
            emoji = {'shootout': '🔥', 'high': '📈', 'average': '📊', 'low': '📉', 'grind': '🧊'}.get(env['environment'], '📊')
            teams_str = ' vs '.join(env['teams'])
            print(f"  {emoji} {gk:<12s} {teams_str:<12s} proj={env['total_proj']:.0f} FP  env={env['environment']}")
    
    # Stack recommendations
    stacks = dynamics['stack_targets']
    if stacks:
        print(f"\n  Stack Targets (correlation × environment):")
        sorted_stacks = sorted(stacks.items(), key=lambda x: x[1]['stack_score'], reverse=True)
        for team, s in sorted_stacks[:6]:
            bar = '█' * int(s['stack_score'] * 12)
            print(f"    {team:<4s} corr={s['correlation']:+.3f} env={s['environment']:<9s} score={s['stack_score']:.3f} {bar}")
    
    # Garbage time warnings
    traps = [(name, d) for name, d in dynamics['garbage_trap_details'].items() 
             if name in set(str(n) for n in df["Name"])]
    if traps:
        print(f"\n  🚨 Garbage Time Traps on this slate:")
        for name, d in sorted(traps, key=lambda x: x[1]['blowout_avg_fp'], reverse=True):
            print(f"    {name:<22s} {d['blowout_avg_fp']:.1f} avg FP in {d['blowout_games']} blowout wins (inflated)")
    
    # Team correlation spread
    if dynamics['team_correlations']:
        slate_teams = set(str(t) for t in df["Team"])
        corrs = {t: c for t, c in dynamics['team_correlations'].items() if t in slate_teams}
        if corrs:
            best_t = max(corrs.items(), key=lambda x: x[1])
            worst_t = min(corrs.items(), key=lambda x: x[1])
            print(f"\n  Correlation range: {best_t[0]} ({best_t[1]:+.3f}) → {worst_t[0]} ({worst_t[1]:+.3f})")
    
    return df, dynamics


def nearest_psd_correlation(corr: np.ndarray) -> np.ndarray:
    sym = (corr + corr.T) / 2.0
    eigvals, eigvecs = np.linalg.eigh(sym)
    eigvals_clipped = np.clip(eigvals, 1e-8, None)
    psd = (eigvecs * eigvals_clipped) @ eigvecs.T
    diag = np.sqrt(np.clip(np.diag(psd), 1e-12, None))
    psd = psd / np.outer(diag, diag)
    np.fill_diagonal(psd, 1.0)
    return psd


def build_correlation_matrix(teams: np.ndarray, games: np.ndarray,
                            team_correlations: Optional[Dict[str, float]] = None) -> np.ndarray:
    """Build player correlation matrix using real team-specific correlations.
    
    Instead of generic +0.20 for all same-team pairs, uses measured
    #1/#2 scorer correlations per team (e.g. BKN=0.77, DEN=0.30).
    Opposing team (bring-back) correlation is slightly negative (-0.05)
    based on backtest analysis showing -0.13 to -0.18 raw correlation.
    """
    n_players = len(teams)
    corr = np.eye(n_players, dtype=float)
    off_diag = ~np.eye(n_players, dtype=bool)
    
    if team_correlations:
        # Team-specific same-team correlation
        for i in range(n_players):
            for j in range(i + 1, n_players):
                if teams[i] == teams[j]:
                    # Use real correlation, scaled for DFS (raw corr is #1/#2,
                    # we dampen slightly for #1/#3, #1/#4 etc.)
                    team_corr = team_correlations.get(str(teams[i]), 0.40)
                    # Scale: raw correlation → DFS correlation
                    # Raw 0.77 (BKN) → 0.25 DFS, Raw 0.30 (DEN) → 0.10 DFS
                    dfs_corr = 0.05 + (team_corr * 0.28)
                    corr[i, j] = dfs_corr
                    corr[j, i] = dfs_corr
                elif games[i] == games[j]:
                    # Opposing team: slightly negative (bring-back penalty)
                    # Data shows -0.13 to -0.18 raw correlation
                    corr[i, j] = -0.02
                    corr[j, i] = -0.02
    else:
        # Fallback to generic
        same_team = teams[:, None] == teams[None, :]
        same_game = games[:, None] == games[None, :]
        corr += 0.20 * (same_team & off_diag)
        corr += 0.10 * (same_game & (~same_team) & off_diag)
    
    return nearest_psd_correlation(corr)


def run_correlated_simulations(
    df: pd.DataFrame,
    sims: int,
    rng: np.random.Generator,
) -> Tuple[np.ndarray, np.ndarray]:
    print("\n=== PHASE 4: Monte Carlo Simulation ===")
    teams = df["Team"].to_numpy(dtype=str)
    games = df["GameKey"].to_numpy(dtype=str)
    
    # Use real team correlations if available (stored by Phase 3.5)
    team_corr_data = getattr(df, '_team_correlations', None)
    corr = build_correlation_matrix(teams, games, team_corr_data)
    chol = np.linalg.cholesky(corr)

    adjusted_projection = np.clip(df["AdjProjected"].to_numpy(dtype=float), 0.1, None)
    floor = df["Floor"].to_numpy(dtype=float)
    ceiling = df["Ceiling"].to_numpy(dtype=float)

    sigma_fp = np.clip((ceiling - floor) / 2.56, 0.5, None)

    shape = np.sqrt(np.log1p((sigma_fp / adjusted_projection) ** 2))
    loc = np.log(adjusted_projection) - 0.5 * (shape**2)

    z = rng.standard_normal(size=(sims, len(df)))
    correlated_normals = z @ chol.T
    outcomes = np.exp(loc + shape * correlated_normals)

    projected = np.clip(df["Projected"].to_numpy(dtype=float), 0.1, None)
    mean_sim = outcomes.mean(axis=0)
    std_sim = outcomes.std(axis=0)
    p10, p50, p90, p99 = np.percentile(outcomes, [10, 50, 90, 99], axis=0)
    ceil_rate = (outcomes > (1.3 * projected)).mean(axis=0) * 100.0
    bust_rate = (outcomes < floor).mean(axis=0) * 100.0
    boom_rate = (outcomes > ceiling).mean(axis=0) * 100.0

    summary = np.vstack([mean_sim, std_sim, p10, p50, p90, p99, ceil_rate, bust_rate, boom_rate])
    print(f"Simulated {sims:,} correlated outcomes across {len(df)} players.")

    return outcomes, summary


def _lineup_salary_bounds_possible(
    current_salary: float,
    lineup_size_after_pick: int,
    salary_cap: int,
    min_salary: int,
    global_min_salary: float,
    global_max_salary: float,
) -> bool:
    remaining = 8 - lineup_size_after_pick
    min_possible = current_salary + (remaining * global_min_salary)
    max_possible = current_salary + (remaining * global_max_salary)
    if min_possible > salary_cap:
        return False
    if max_possible < min_salary:
        return False
    return True


def is_valid_dk_lineup(
    lineup: Sequence[int],
    assigner: PositionAssigner,
    salaries: np.ndarray,
    team_values: np.ndarray,
    game_keys: np.ndarray,
    salary_cap: int,
    min_salary: int,
    max_team: int,
) -> bool:
    if len(set(lineup)) != 8:
        return False

    salary_total = float(salaries[list(lineup)].sum())
    if salary_total < min_salary or salary_total > salary_cap:
        return False

    if len(set(game_keys[list(lineup)])) < 2:
        return False

    if max_team > 0:
        team_counts = Counter(str(v) for v in team_values[list(lineup)])
        if team_counts and max(team_counts.values()) > max_team:
            return False

    return assigner.can_assign(lineup)


def build_greedy_optimal_lineup(
    sim_scores: np.ndarray,
    assigner: PositionAssigner,
    salaries: np.ndarray,
    team_values: np.ndarray,
    game_keys: np.ndarray,
    salary_cap: int,
    min_salary: int,
    max_team: int,
    rng: np.random.Generator,
) -> Optional[Tuple[int, ...]]:
    n_players = len(sim_scores)
    global_min_salary = float(salaries.min())
    global_max_salary = float(salaries.max())

    orders = [
        np.argsort(sim_scores)[::-1],
        np.argsort(sim_scores / np.clip(salaries, 1.0, None))[::-1],
        np.argsort(sim_scores + rng.normal(0.0, 0.35, size=n_players))[::-1],
    ]

    best_lineup: Optional[Tuple[int, ...]] = None
    best_score = -np.inf

    for order in orders:
        selected: List[int] = []
        used: set[int] = set()
        salary_total = 0.0
        team_counter: Dict[str, int] = {}

        for raw_idx in order:
            idx = int(raw_idx)
            if idx in used:
                continue
            if len(selected) >= 8:
                break

            team = str(team_values[idx])
            if max_team > 0 and team_counter.get(team, 0) >= max_team:
                continue

            candidate_salary = salary_total + float(salaries[idx])
            if candidate_salary > salary_cap:
                continue

            if not _lineup_salary_bounds_possible(
                candidate_salary,
                len(selected) + 1,
                salary_cap,
                min_salary,
                global_min_salary,
                global_max_salary,
            ):
                continue

            tentative = selected + [idx]
            if not assigner.can_assign(tentative):
                continue

            selected.append(idx)
            used.add(idx)
            team_counter[team] = team_counter.get(team, 0) + 1
            salary_total = candidate_salary

        if len(selected) != 8:
            continue

        lineup = tuple(sorted(selected))
        if not is_valid_dk_lineup(lineup, assigner, salaries, team_values, game_keys, salary_cap, min_salary, max_team):
            continue

        lineup_score = float(sim_scores[list(lineup)].sum())
        if lineup_score > best_score:
            best_score = lineup_score
            best_lineup = lineup

    return best_lineup


def calculate_optimal_rates(
    outcomes: np.ndarray,
    assigner: PositionAssigner,
    salaries: np.ndarray,
    team_values: np.ndarray,
    game_keys: np.ndarray,
    salary_cap: int,
    min_salary: int,
    max_team: int,
    rng: np.random.Generator,
    sim_subset: int = 5000,
) -> Tuple[np.ndarray, int]:
    print("\n=== PHASE 5: Optimal% Calculation ===")
    subset = int(min(sim_subset, outcomes.shape[0]))
    counts = np.zeros(outcomes.shape[1], dtype=int)

    valid_sim_lineups = 0
    for sim_idx in range(subset):
        lineup = build_greedy_optimal_lineup(
            sim_scores=outcomes[sim_idx],
            assigner=assigner,
            salaries=salaries,
            team_values=team_values,
            game_keys=game_keys,
            salary_cap=salary_cap,
            min_salary=min_salary,
            max_team=max_team,
            rng=rng,
        )
        if lineup is None:
            continue
        valid_sim_lineups += 1
        counts[list(lineup)] += 1

    if valid_sim_lineups == 0:
        print("No valid optimal lineups found in subset; Optimal% set to 0.")
        return np.zeros(outcomes.shape[1], dtype=float), 0

    optimal_pct = (counts / valid_sim_lineups) * 100.0
    print(f"Optimal-lineup subset sims: {subset:,} | valid={valid_sim_lineups:,}")
    return optimal_pct, valid_sim_lineups


def print_sim_cards(df: pd.DataFrame) -> None:
    print("\n=== PHASE 7: Sim Cards ===")
    header = (
        f"{'Name':<27} {'Tm':<4} {'$Sal':>7} {'Proj':>6} {'Mean':>6} {'Std':>6} "
        f"{'P10':>6} {'P50':>6} {'P90':>6} {'Ceil%':>7} {'Bust%':>7} "
        f"{'Opt%':>6} {'Lev':>7} {'OwnEV':>7}"
    )
    print(header)
    print("-" * len(header))

    rows = df.sort_values(["OwnEV", "OptimalPct"], ascending=[False, False])
    for _, r in rows.iterrows():
        name = str(r["Name"])
        if len(name) > 27:
            name = name[:24] + "..."
        print(
            f"{name:<27} {str(r['Team']):<4} {format_salary_k(r['Salary']):>7} "
            f"{r['Projected']:>6.1f} {r['SimMean']:>6.1f} {r['SimStd']:>6.1f} "
            f"{r['P10']:>6.1f} {r['P50']:>6.1f} {r['P90']:>6.1f} "
            f"{r['CeilingPct']:>6.1f}% {r['BustPct']:>6.1f}% "
            f"{r['OptimalPct']:>5.1f}% {r['Leverage']:>+6.1f}% {r['OwnEV']:>7.1f}"
        )


def print_gpp_sections(df: pd.DataFrame) -> Tuple[List[Dict[str, float]], List[str], List[str]]:
    leverage_top = df.sort_values("Leverage", ascending=False).head(5)
    slate_breakers_df = df[(df["ProjOwn"] < 10.0) & (df["Ceiling"] > (1.2 * df["Projected"]))]
    must_haves_df = df[df["OptimalPct"] > 70.0].sort_values("OptimalPct", ascending=False)

    print("\nTop 5 GPP Leverage Plays:")
    leverage_plays: List[Dict[str, float]] = []
    for _, r in leverage_top.iterrows():
        print(
            f"  {r['Name']:<22} own={r['ProjOwn']:>5.1f}% opt={r['OptimalPct']:>5.1f}% "
            f"lev={r['Leverage']:>+6.1f}% ownEV={r['OwnEV']:>7.1f}"
        )
        leverage_plays.append(
            {
                "name": str(r["Name"]),
                "team": str(r["Team"]),
                "proj_own": float(r["ProjOwn"]),
                "optimal_pct": float(r["OptimalPct"]),
                "leverage": float(r["Leverage"]),
                "own_ev": float(r["OwnEV"]),
            }
        )

    print("\nSlate-breakers (<10% own, ceiling > 1.2x proj):")
    slate_breakers = []
    if slate_breakers_df.empty:
        print("  None")
    else:
        for _, r in slate_breakers_df.sort_values("CeilingToProj", ascending=False).iterrows():
            print(f"  {r['Name']:<22} own={r['ProjOwn']:>5.1f}% ratio={r['CeilingToProj']:.2f}x")
            slate_breakers.append(str(r["Name"]))

    print("\nMust-haves (>70% optimal rate):")
    must_haves = []
    if must_haves_df.empty:
        print("  None")
    else:
        for _, r in must_haves_df.iterrows():
            print(f"  {r['Name']:<22} opt={r['OptimalPct']:>5.1f}%")
            must_haves.append(str(r["Name"]))

    return leverage_plays, slate_breakers, must_haves


def teammate_pairs_count(team_values: Sequence[str]) -> int:
    counts: Dict[str, int] = {}
    for t in team_values:
        counts[t] = counts.get(t, 0) + 1
    pairs = 0
    for c in counts.values():
        if c >= 2:
            pairs += c * (c - 1) // 2
    return pairs


def stack_summary(team_values: Sequence[str]) -> str:
    counts: Dict[str, int] = {}
    for team in team_values:
        counts[team] = counts.get(team, 0) + 1
    parts = [f"{count} {team}" for team, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return " + ".join(parts)


def lineup_to_slot_assignment(
    lineup: Sequence[int],
    mapping: Dict[int, int],
    names: np.ndarray,
) -> Dict[str, str]:
    slot_to_name: Dict[str, str] = {}
    for player_idx in lineup:
        slot_idx = mapping[int(player_idx)]
        slot_to_name[ROSTER_SLOTS[slot_idx]] = str(names[int(player_idx)])
    return {slot: slot_to_name.get(slot, "") for slot in ROSTER_SLOTS}


def build_gpp_lineups(
    df: pd.DataFrame,
    outcomes: np.ndarray,
    assigner: PositionAssigner,
    num_lineups: int,
    salary_cap: int,
    min_salary: int,
    max_team: int,
    rng: np.random.Generator,
    candidate_count: int = 15000,
) -> List[Dict[str, object]]:
    print("\n=== PHASE 8: Lineup Builder ===")
    n_players = len(df)
    if n_players < 8:
        raise ValueError("Need at least 8 players to build lineups")

    names = df["Name"].to_numpy(dtype=str)
    teams = df["Team"].to_numpy(dtype=str)
    game_keys = df["GameKey"].to_numpy(dtype=str)
    salaries = df["Salary"].to_numpy(dtype=float)
    projected = df["Projected"].to_numpy(dtype=float)
    leverage = df["Leverage"].to_numpy(dtype=float)
    optimal_pct = np.clip(df["OptimalPct"].to_numpy(dtype=float), 0.0, None)
    proj_own = df["ProjOwn"].to_numpy(dtype=float)
    ceiling = df["Ceiling"].to_numpy(dtype=float)
    hotcold_flag = df["HotCold_Flag"].to_numpy(dtype=str)
    floor_ratio = np.clip(df["Floor"].to_numpy(dtype=float) / np.clip(projected, 1e-6, None), 0.0, None)
    floor_reliability = np.clip((floor_ratio - 0.45) / 0.45, 0.0, 1.0)

    ceiling_ratio = ceiling / np.clip(projected, 1e-6, None)
    slate_breaker_mask = (proj_own < 10.0) & (ceiling_ratio > 1.2)

    hot_boost = np.ones(n_players, dtype=float)
    hot_boost[hotcold_flag == "hot"] = 1.15
    cold_bounce = (hotcold_flag == "cold") & (ceiling_ratio > 1.25)
    hot_boost[cold_bounce] = 1.05

    leverage_component = np.clip(1.0 + (leverage / 100.0), 0.05, None)
    optimal_component = np.clip(optimal_pct / 100.0, 0.0, None)
    floor_mult = np.clip(1.0 + (0.35 * floor_reliability), 0.75, 1.35)

    weights = optimal_component * leverage_component * hot_boost * floor_mult
    if float(weights.sum()) <= 0:
        weights = np.clip(projected, 0.1, None)
    weights = weights / weights.sum()

    valid_candidates: Dict[Tuple[int, ...], Dict[str, object]] = {}

    for _ in range(candidate_count):
        lineup = tuple(sorted(int(i) for i in rng.choice(n_players, size=8, replace=False, p=weights)))
        if lineup in valid_candidates:
            continue

        lineup_arr = np.array(lineup, dtype=int)

        salary_total = float(salaries[lineup_arr].sum())
        if salary_total < min_salary or salary_total > salary_cap:
            continue

        if len(set(game_keys[lineup_arr])) < 2:
            continue

        lineup_teams = teams[lineup_arr]
        if max_team > 0:
            lineup_team_counts = Counter(str(v) for v in lineup_teams)
            if lineup_team_counts and max(lineup_team_counts.values()) > max_team:
                continue
        pair_count = teammate_pairs_count(lineup_teams)
        if pair_count < 1:
            continue

        if not np.any(slate_breaker_mask[lineup_arr]):
            continue

        assignment = assigner.assignment(lineup)
        if assignment is None:
            continue

        base_projection = float(projected[lineup_arr].sum())
        
        # Deep stack bonus: 4th teammate correlates at +0.730 with stack
        # vs bring-back at only +0.326. Reward deeper same-team stacks.
        lineup_team_list = [str(t) for t in teams[lineup_arr]]
        team_counts_score = Counter(lineup_team_list)
        max_stack_depth = max(team_counts_score.values()) if team_counts_score else 0
        
        # Base correlation bonus from pairs
        correlation_bonus = 1.0 + (0.03 * pair_count)
        
        # Deep stack multiplier: 3-stack = 1.02, 4-stack = 1.05
        # (validated: 4th teammate has 2.2x correlation with stack vs bring-back)
        if max_stack_depth >= 4:
            correlation_bonus *= 1.05
        elif max_stack_depth >= 3:
            correlation_bonus *= 1.02
        
        # Anti-bring-back: count opposing team players in same game
        lineup_games = [str(g) for g in game_keys[lineup_arr]]
        bring_back_count = 0
        for gi in range(len(lineup_arr)):
            for gj in range(gi + 1, len(lineup_arr)):
                if lineup_games[gi] == lineup_games[gj] and lineup_team_list[gi] != lineup_team_list[gj]:
                    bring_back_count += 1
        
        # Small penalty for each bring-back pair (data: negative correlation -0.13)
        bringback_penalty = 1.0 - (0.01 * bring_back_count)
        
        leverage_bonus = 1.0 + (float(np.maximum(leverage[lineup_arr], 0.0).sum()) / 500.0)
        floor_bonus = 1.0 + (0.25 * float(np.clip(floor_reliability[lineup_arr], 0.0, 1.0).mean()))
        gpp_score = base_projection * correlation_bonus * bringback_penalty * leverage_bonus * floor_bonus

        valid_candidates[lineup] = {
            "lineup": lineup,
            "salary": int(round(salary_total)),
            "projected": base_projection,
            "pair_count": int(pair_count),
            "gpp_score": float(gpp_score),
            "assignment": assignment,
        }

    print(f"Generated {candidate_count:,} candidates | valid unique={len(valid_candidates):,}")

    sorted_candidates = sorted(valid_candidates.values(), key=lambda x: float(x["gpp_score"]), reverse=True)

    selected: List[Dict[str, object]] = []
    for cand in sorted_candidates:
        lineup_set = set(cand["lineup"])
        diverse = True
        for chosen in selected:
            overlap = len(lineup_set & set(chosen["lineup"]))
            if overlap > 5:  # differ by at least 3 players.
                diverse = False
                break
        if not diverse:
            continue

        lineup_arr = np.array(cand["lineup"], dtype=int)
        totals = outcomes[:, lineup_arr].sum(axis=1)
        p300 = float((totals > 300).mean() * 100.0)
        p350 = float((totals > 350).mean() * 100.0)
        lineup_names = [str(names[i]) for i in lineup_arr]
        lineup_teams = [str(teams[i]) for i in lineup_arr]

        entry = {
            "lineup": cand["lineup"],
            "players": lineup_names,
            "salary": int(cand["salary"]),
            "projected": float(cand["projected"]),
            "gpp_score": float(cand["gpp_score"]),
            "p_gt_300": p300,
            "p_gt_350": p350,
            "stack": stack_summary(lineup_teams),
            "slot_assignment": lineup_to_slot_assignment(cand["lineup"], cand["assignment"], names),
        }
        selected.append(entry)
        if len(selected) >= num_lineups:
            break

    print(f"Selected lineups after diversity filter: {len(selected)}")
    return selected


def print_lineups(lineups: Sequence[Dict[str, object]]) -> None:
    print("\n=== PHASE 9: Recommended Lineups ===")
    if not lineups:
        print("No lineups met all constraints.")
        return

    for idx, lineup in enumerate(lineups, start=1):
        players = ", ".join(lineup["players"])  # type: ignore[index]
        print(f"\nLINEUP #{idx} - GPP Score: {lineup['gpp_score']:.2f}")
        print(f"  {players}")
        print(f"\n  Salary: ${lineup['salary']:,}")
        print(f"  Projected: {lineup['projected']:.1f} pts")
        print(f"  P(>300): {lineup['p_gt_300']:.2f}%")
        print(f"  P(>350): {lineup['p_gt_350']:.2f}%")
        print(f"  Stack: {lineup['stack']}")


def save_artifacts(
    df: pd.DataFrame,
    lineups: Sequence[Dict[str, object]],
    leverage_plays: Sequence[Dict[str, float]],
    chalk_traps: Sequence[Dict[str, float]],
    slate_type: str,
    game_env: Dict[str, Dict[str, object]],
    sim_count: int,
) -> Tuple[Path, Path]:
    print("\n=== PHASE 10: Save Artifacts ===")
    artifact_dir = Path("data/artifacts")
    artifact_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    dated_path = artifact_dir / f"sim_cards_{timestamp}.json"
    latest_path = artifact_dir / "latest_research.json"

    player_cards = []
    for _, r in df.iterrows():
        player_cards.append(
            {
                "name": str(r["Name"]),
                "team": str(r["Team"]),
                "position": str(r["Position"]),
                "base_positions": list(r["BasePositions"]),
                "salary": int(r["Salary"]),
                "projected": float(r["Projected"]),
                "adjusted_projection": float(r["AdjProjected"]),
                "floor": float(r["Floor"]),
                "ceiling": float(r["Ceiling"]),
                "proj_own": float(r["ProjOwn"]),
                "chalk_score": float(r["ChalkScore"]),
                "chalk_adj": float(r["ChalkAdj"]),
                "sim_mean": float(r["SimMean"]),
                "sim_std": float(r["SimStd"]),
                "p10": float(r["P10"]),
                "p50": float(r["P50"]),
                "p90": float(r["P90"]),
                "p99": float(r["P99"]),
                "ceiling_pct": float(r["CeilingPct"]),
                "bust_pct": float(r["BustPct"]),
                "boom_pct": float(r["BoomPct"]),
                "optimal_pct": float(r["OptimalPct"]),
                "leverage": float(r["Leverage"]),
                "own_ev": float(r["OwnEV"]),
            }
        )

    payload = {
        "date": datetime.now().isoformat(timespec="seconds"),
        "slate_type": slate_type,
        "games": {
            "count": int(df["GameKey"].nunique()),
            "keys": sorted(df["GameKey"].unique().tolist()),
            "environment": game_env,
        },
        "player_count": int(len(df)),
        "sim_count": int(sim_count),
        "player_cards": player_cards,
        "lineups": list(lineups),
        "leverage_plays": list(leverage_plays),
        "chalk_traps": list(chalk_traps),
    }

    with dated_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    with latest_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    print(f"Saved: {dated_path}")
    print(f"Saved: {latest_path}")
    return dated_path, latest_path


def main() -> int:
    args = parse_args()

    if args.sims <= 0:
        raise ValueError("--sims must be > 0")
    if args.num_lineups <= 0:
        raise ValueError("--num-lineups must be > 0")
    if args.min_salary > args.salary_cap:
        raise ValueError("--min-salary cannot exceed --salary-cap")

    start = time.perf_counter()
    rng = np.random.default_rng(42)

    # Phase 0: Roster refresh + Slate coverage validation
    print("\n=== PHASE 0: Pre-Flight Checks ===")
    
    # 0a: Refresh NBA rosters (catches trades, callups, 10-day contracts)
    try:
        from roster_refresh import refresh_rosters
        refresh_rosters(verbose=True)
    except ImportError:
        pass
    except Exception as e:
        print(f"  ⚠️  Roster refresh failed: {e} — using cached data")
    
    # 0b: Validate slate coverage — ensure all players matched in our DBs
    try:
        from slate_validator import validate_slate
        coverage = validate_slate(args.csv_path, verbose=True)
        if coverage['unresolved']:
            print(f"  ⚠️  Continuing with {len(coverage['unresolved'])} unresolved players — "
                  "they'll miss PAC/cascade/sieve signals")
    except ImportError:
        pass
    except Exception as e:
        print(f"  ⚠️  Slate validator error: {e} — continuing without validation")

    df = load_and_validate(args.csv_path)
    slate_type = detect_slate_type(int(df["GameKey"].nunique()))
    game_count = int(df["GameKey"].nunique())
    max_team = int(args.max_team)
    if max_team <= 0:
        raise ValueError("--max-team must be > 0")
    if game_count >= 4 and max_team > 4:
        print("Slate is 4+ games; capping max-team concentration to 4.")
        max_team = 4

    print_slate_summary(df, slate_type)

    df, chalk_traps = apply_contextual_chalk_adjustment(df)
    print_chalk_adjustments(chalk_traps, len(df))

    game_env = summarize_game_environment(df)

    # Phase 3.5: Team dynamics — real correlations, game env, garbage traps
    df, team_dynamics = run_team_dynamics_phase(df, game_env, args.gpp_strength)

    outcomes, summary = run_correlated_simulations(df, args.sims, rng)
    df = df.copy()
    df["SimMean"] = summary[0]
    df["SimStd"] = summary[1]
    df["P10"] = summary[2]
    df["P50"] = summary[3]
    df["P90"] = summary[4]
    df["P99"] = summary[5]
    df["CeilingPct"] = summary[6]
    df["BustPct"] = summary[7]
    df["BoomPct"] = summary[8]

    assigner = PositionAssigner(df["SlotMask"].to_numpy(dtype=np.uint16))

    optimal_pct, valid_optimal_sims = calculate_optimal_rates(
        outcomes=outcomes,
        assigner=assigner,
        salaries=df["Salary"].to_numpy(dtype=float),
        team_values=df["Team"].to_numpy(dtype=str),
        game_keys=df["GameKey"].to_numpy(dtype=str),
        salary_cap=args.salary_cap,
        min_salary=args.min_salary,
        max_team=max_team,
        rng=rng,
        sim_subset=min(5000, args.sims),
    )

    print("\n=== PHASE 6: Leverage ===")
    df["OptimalPct"] = optimal_pct
    floor_ratio = df["Floor"].to_numpy(dtype=float) / np.clip(df["Projected"].to_numpy(dtype=float), 1.0, None)
    floor_reliability = np.clip((floor_ratio - 0.45) / 0.45, 0.0, 1.0)
    # Data-driven ownership leverage from backtest analysis (34K player-games)
    own_leverage = compute_ownership_leverage(
        salaries=df["Salary"].to_numpy(dtype=float),
        ownership=df["ProjOwn"].to_numpy(dtype=float),
        gpp_strength=args.gpp_strength,
    )
    df["OwnershipLeverage"] = own_leverage

    # PAC (Pace-Adjusted Ceiling) edge from game log analysis (19K player-games)
    pac_edge, pac_details = compute_pac_edge(
        names=df["Name"].to_numpy(),
        teams=df["Team"].to_numpy(),
        gpp_strength=args.gpp_strength,
    )
    df["PACEdge"] = pac_edge
    matched_pac = sum(1 for v in pac_edge if v != 0)

    # Garbage time trap penalty: reduce leverage for known garbage time beneficiaries
    garbage_penalty = np.where(df["GarbageTrap"].to_numpy(), -3.0 * args.gpp_strength, 0.0)
    
    # Game environment ceiling adjustment
    env_adj = df["EnvCeilAdj"].to_numpy(dtype=float) if "EnvCeilAdj" in df.columns else np.zeros(len(df))
    
    # Injury cascade bonus
    cascade = df["CascadeBonus"].to_numpy(dtype=float) if "CascadeBonus" in df.columns else np.zeros(len(df))
    
    # Defensive sieve bonus
    sieve = df["SieveBonus"].to_numpy(dtype=float) if "SieveBonus" in df.columns else np.zeros(len(df))
    
    df["GarbagePenalty"] = garbage_penalty
    df["Leverage"] = (df["OptimalPct"] - df["ProjOwn"]) + (18.0 * floor_reliability) + own_leverage + pac_edge + garbage_penalty + env_adj + cascade + sieve
    df["FloorReliability"] = floor_reliability
    df["OwnEV"] = df["Leverage"] * df["Projected"]
    print(f"Computed leverage metrics from {valid_optimal_sims:,} valid optimal lineups.")
    if args.gpp_strength > 0:
        print(f"Ownership leverage: gpp_strength={args.gpp_strength:.1f} "
              f"(range: {own_leverage.min():+.1f} to {own_leverage.max():+.1f} FP)")
        print(f"PAC edge: {matched_pac} players matched "
              f"(range: {pac_edge.min():+.1f} to {pac_edge.max():+.1f} FP)")
        # Print notable PAC signals
        pac_signals = [(name, d) for name, d in pac_details.items() 
                       if abs(d['total_bonus']) >= 0.3]
        if pac_signals:
            pac_signals.sort(key=lambda x: x[1]['total_bonus'], reverse=True)
            print(f"\nPAC Signals:")
            for name, d in pac_signals[:5]:
                emoji = "🔥" if d['total_bonus'] > 0 else "🧊"
                trap = " 🚨TRAP" if name in set(str(n) for n in df["Name"][df["GarbageTrap"]]) else ""
                print(f"  {emoji} {name:<22s} delta={d['pac_delta']:>+5.1f} "
                      f"fppm={d['fppm']:.2f} bonus={d['total_bonus']:>+5.2f}{trap}")
            if len(pac_signals) > 5:
                print(f"  ... and {len(pac_signals)-5} more")
        
        # Print the full edge stack summary
        env_adj = df["EnvCeilAdj"].to_numpy(dtype=float) if "EnvCeilAdj" in df.columns else np.zeros(len(df))
        garb_pen = df["GarbagePenalty"].to_numpy(dtype=float) if "GarbagePenalty" in df.columns else np.zeros(len(df))
        casc = df["CascadeBonus"].to_numpy(dtype=float) if "CascadeBonus" in df.columns else np.zeros(len(df))
        sieve_b = df["SieveBonus"].to_numpy(dtype=float) if "SieveBonus" in df.columns else np.zeros(len(df))
        print(f"\n📊 EDGE STACK SUMMARY:")
        print(f"  Layer 1 — Ownership:    {own_leverage.min():>+5.2f} to {own_leverage.max():>+5.2f} FP")
        print(f"  Layer 2 — PAC Edge:     {pac_edge.min():>+5.2f} to {pac_edge.max():>+5.2f} FP")
        print(f"  Layer 3 — Environment:  {env_adj.min():>+5.2f} to {env_adj.max():>+5.2f} FP")
        print(f"  Layer 4 — Garbage Trap: {garb_pen.min():>+5.2f} to {garb_pen.max():>+5.2f} FP")
        print(f"  Layer 5 — Inj Cascade:  {casc.min():>+5.2f} to {casc.max():>+5.2f} FP")
        print(f"  Layer 6 — Def Sieve:    {sieve_b.min():>+5.2f} to {sieve_b.max():>+5.2f} FP")
        total_edge = own_leverage + pac_edge + env_adj + garb_pen + casc + sieve_b
        print(f"  Combined max swing:     {total_edge.min():>+5.2f} to {total_edge.max():>+5.2f} FP")

    print_sim_cards(df)
    leverage_plays, _slate_breakers, _must_haves = print_gpp_sections(df)

    lineups = build_gpp_lineups(
        df=df,
        outcomes=outcomes,
        assigner=assigner,
        num_lineups=args.num_lineups,
        salary_cap=args.salary_cap,
        min_salary=args.min_salary,
        max_team=max_team,
        rng=rng,
        candidate_count=15000,
    )
    print_lineups(lineups)

    save_artifacts(
        df=df,
        lineups=lineups,
        leverage_plays=leverage_plays,
        chalk_traps=chalk_traps,
        slate_type=slate_type,
        game_env=game_env,
        sim_count=args.sims,
    )

    elapsed = time.perf_counter() - start
    print(f"\nRuntime: {elapsed:.2f}s")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # pragma: no cover
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
