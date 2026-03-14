#!/usr/bin/env python3
"""NBA DFS GPP simulation engine.

Builds correlated Monte Carlo outcomes from a LineStar-style CSV, computes
player simulation cards + leverage metrics, and outputs constrained GPP lineups.
"""

from __future__ import annotations

import argparse
import os
import unicodedata
from fabric_integration import (compute_game_script_multipliers, simulate_field_from_df,
                                 print_fabric_analysis, game_script_probabilities)
from edge_narrative import (build_world_states, print_narrative_analysis,
                            save_narrative_to_memory)
from lineup_intelligence import annotate_payload_lineups
from ownership_calibration import (
    apply_to_dataframe as apply_ownership_calibration,
    load_model as load_ownership_model,
)
import json
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, date
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OWNERSHIP_MODEL = FRAMEWORK_ROOT / "data" / "stats" / "ownership_calibration.json"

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



BACKTEST_DB_ENV = "GPP_BACKTEST_DB"


def get_backtest_db_path() -> Path:
    """Return backtest DB path, allowing runtime override via env."""
    env = os.environ.get(BACKTEST_DB_ENV)
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parent.parent / "data" / "stats" / "backtest.db"


def resolve_backtest_db_path(csv_path: str, explicit_db_path: str = "") -> Path:
    """Resolve best backtest DB path for current run.

    Priority:
      1) --db-path explicit
      2) GPP_BACKTEST_DB env
      3) script-relative data/stats/backtest.db
      4) csv-relative ancestor candidates (.../data/stats/backtest.db)
      5) cwd-relative data/stats/backtest.db
    """
    candidates = []

    if explicit_db_path:
        candidates.append(Path(explicit_db_path).expanduser())

    env = os.environ.get(BACKTEST_DB_ENV)
    if env:
        candidates.append(Path(env).expanduser())

    candidates.append(Path(__file__).resolve().parent.parent / "data" / "stats" / "backtest.db")

    try:
        cp = Path(csv_path).expanduser().resolve()
        for parent in [cp.parent, *cp.parents]:
            candidates.append(parent / "data" / "stats" / "backtest.db")
    except Exception:
        pass

    candidates.append(Path.cwd() / "data" / "stats" / "backtest.db")

    # de-duplicate preserving order
    seen = set()
    uniq = []
    for c in candidates:
        key = str(c)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(c)

    for c in uniq:
        if c.exists():
            return c

    return uniq[0] if uniq else get_backtest_db_path()


@lru_cache(maxsize=32)
def _table_columns(db_path: str, table_name: str) -> Tuple[str, ...]:
    """Return SQLite table columns for lightweight schema compatibility checks."""
    import sqlite3

    path = Path(db_path).expanduser()
    if not path.exists():
        return tuple()

    try:
        with sqlite3.connect(str(path)) as conn:
            rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    except Exception:
        return tuple()

    return tuple(str(row[1]) for row in rows if len(row) > 1 and row[1])


def pac_data_date_column(db_path: Path) -> str:
    """Use the best available PAC date column across restored DB variants."""
    cols = set(_table_columns(str(db_path), "pac_data"))
    if "period_date" in cols:
        return "period_date"
    if "game_date" in cols:
        return "game_date"
    return "game_date"


def infer_slate_date(csv_path: str) -> Optional[date]:
    """Infer a slate date from common restored filename patterns."""
    text = str(csv_path or "")
    for pattern in (r"(\d{4}-\d{2}-\d{2})", r"(\d{8})"):
        match = re.search(pattern, text)
        if not match:
            continue
        raw = match.group(1)
        try:
            if "-" in raw:
                return date.fromisoformat(raw)
            return datetime.strptime(raw, "%Y%m%d").date()
        except ValueError:
            continue
    return None


def infer_slate_date_str(csv_path: str) -> Optional[str]:
    slate_date = infer_slate_date(csv_path)
    return slate_date.isoformat() if slate_date else None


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

# Accept both "OKC@NYK" and "OKC @ NYK" formats.
GAME_RE = re.compile(r"([A-Z]{2,3})\s*@\s*([A-Z]{2,3})")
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

        ordered_players = sorted(key, key=lambda p: bin(int(self.slot_masks[p])).count('1'))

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
    parser.add_argument("--mode", type=str, default="gpp",
                        choices=["gpp", "cash"],
                        help="Build mode: gpp (multi-archetype GPP) or cash (floor-first)")
    parser.add_argument("--strategy", type=str, default="multi",
                        choices=["single", "multi"],
                        help="single = v1-style (best N from one pool), multi = archetype diversity")
    parser.add_argument("--min-player-salary", type=int, default=3500,
                        help="Minimum individual player salary (default: $3,500)")
    parser.add_argument("--exclude-players", type=str, default="",
                        help="Comma-separated player names to hard-exclude before optimization")
    parser.add_argument("--db-path", type=str, default="",
                        help="Optional explicit backtest.db path override")
    parser.add_argument("--ownership-calibration", action=argparse.BooleanOptionalAction, default=True,
                        help="Apply historical projected-vs-actual ownership calibration before leverage scoring")
    parser.add_argument("--ownership-model", type=str, default=str(DEFAULT_OWNERSHIP_MODEL),
                        help="Path to ownership_calibration.json (default: framework data/stats)")
    parser.add_argument("--artifact-dir", type=str, default="",
                        help="Directory for JSON artifacts (default: framework data/artifacts)")
    parser.add_argument("--skip-preflight", action="store_true", default=False,
                        help="Skip roster refresh and slate coverage validation (useful for deterministic replay/benchmarks)")
    parser.add_argument("--v3-shadow", action=argparse.BooleanOptionalAction, default=True,
                        help="Enable v3 lane/conductor shadow scoring + story cards (non-blocking)")
    parser.add_argument("--v3", action="store_true", default=False,
                        help="Enable V3 Harmony Engine (four-voice multiplicative scoring, replaces v2 additive)")
    parser.add_argument("--fabric", action="store_true", default=False,
                        help="Enable Fabric of the Slate: game scripts + field construction analysis")
    parser.add_argument("--trust-aware", action=argparse.BooleanOptionalAction, default=False,
                        help="Soft-penalize weak source coverage and gate junk punts before lineup construction")
    return parser.parse_args()


# ============================================================
# LINEUP ARCHETYPES
# Each archetype modifies how candidates are scored/filtered.
# GPP mode builds one lineup per archetype for differentiation.
# Cash mode builds all lineups with cash archetype.
# ============================================================

@dataclass
class LineupArchetype:
    """Configuration for a single lineup construction philosophy."""
    name: str
    label: str

    leverage_weight: float = 1.0
    correlation_weight: float = 1.0
    floor_weight: float = 1.0
    ceiling_weight: float = 1.0

    max_punts: int = 8
    min_mid_salary: int = 0
    min_stack_depth: int = 1
    min_studs: int = 0
    min_hi_mid: int = 0
    max_ownership_avg: float = 100.0
    max_overlap: int = 5


# BARBELL = v1-exact: all weights 1.0, ceiling 0.0, no salary tier constraints
BARBELL_ARCHETYPE = LineupArchetype(
    name="barbell", label="⚡ BARBELL",
    leverage_weight=1.0, correlation_weight=1.0,
    floor_weight=1.0, ceiling_weight=0.0,
    max_punts=8, min_mid_salary=0, min_stack_depth=2, max_overlap=4,
)

GPP_ARCHETYPES = [
    LineupArchetype(
        # THICK_MIDDLE: forces hi-mid salary players ($6.5-9K), max 1 punt.
        # Data: optimal lineups avg 3.4 studs + 3.6 hi-mids + 0.9 mids + 0.1 punts.
        name="thick_middle", label="\U0001f3cb THICK_MIDDLE",
        leverage_weight=0.8, correlation_weight=1.0,
        floor_weight=0.9, ceiling_weight=1.1,
        max_punts=1, min_mid_salary=4, min_stack_depth=2, min_studs=2, min_hi_mid=3, max_overlap=4,
    ),
    LineupArchetype(
        name="balanced", label="\U0001f4ca BALANCED",
        leverage_weight=0.7, correlation_weight=1.0,
        floor_weight=1.2, ceiling_weight=0.9,
        max_punts=2, min_mid_salary=2, min_stack_depth=2, max_overlap=4,
    ),
    LineupArchetype(
        name="stacker", label="\U0001f517 STACKER",
        leverage_weight=0.9, correlation_weight=1.5,
        floor_weight=0.7, ceiling_weight=1.1,
        max_punts=3, min_mid_salary=0, min_stack_depth=3, max_overlap=4,
    ),
]

CASH_ARCHETYPE = LineupArchetype(
    name="cash", label="\U0001f4b5 CASH",
    leverage_weight=0.0, correlation_weight=0.5,
    floor_weight=2.0, ceiling_weight=0.3,
    max_punts=1, min_mid_salary=3, min_stack_depth=0, max_overlap=5,
)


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
    # Fix 2.3: Game format validation — warn if opponents not parsed
    _unk_count = int((df["Opponent"] == "UNK").sum())
    if _unk_count > len(df) * 0.1:
        print(f"  \U0001F6A8 WARNING: {_unk_count}/{len(df)} players have Opponent=UNK.")
        print(f"     Game column format may not match regex. Check CSV Game field.")
        print(f"     Expected: OKC@NYK or OKC @ NYK. Game-dependent signals will be degraded.")
    df["Spread"] = spreads

    return df


def _boolish(value: object) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "y"}


def _source_value(value: object, default: str) -> str:
    text = str(value or "").strip().lower()
    return text or default


def _parse_participation_trust(value: object) -> dict:
    if isinstance(value, dict):
        return dict(value)
    text = str(value or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except Exception:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _trust_state(trust: dict) -> str:
    return str(trust.get("currentState") or trust.get("gateStatus") or "pass").strip().lower() or "pass"


def apply_trust_metadata(df: pd.DataFrame, *, gpp_mode: bool, trust_aware: bool) -> pd.DataFrame:
    out = df.copy()
    projection_sources = [
        _source_value(row.get("ProjectionSource"), "missing")
        for _, row in out.iterrows()
    ]
    ownership_sources = [
        _source_value(row.get("OwnershipSource"), "none")
        for _, row in out.iterrows()
    ]
    status_sources = [
        _source_value(row.get("StatusSource"), "missing")
        for _, row in out.iterrows()
    ]
    participation_trust = [
        _parse_participation_trust(row.get("ParticipationTrust"))
        for _, row in out.iterrows()
    ]
    l5_minutes = out["L5_Minutes"].to_numpy(dtype=float) if "L5_Minutes" in out.columns else np.full(len(out), np.nan, dtype=float)
    status_level = out["StatusLevel"].astype(str).str.upper().to_numpy(dtype=str) if "StatusLevel" in out.columns else np.full(len(out), "", dtype=str)
    admission_reason = out["AdmissionReason"].astype(str).to_numpy(dtype=str) if "AdmissionReason" in out.columns else np.full(len(out), "normal", dtype=str)
    base_adj = np.clip(out["AdjProjected"].to_numpy(dtype=float), 0.1, None)

    trust_points: List[int] = []
    trust_reasons: List[List[str]] = []
    minutes_source: List[str] = []
    resolved_admission: List[str] = []
    adjusted_projection = base_adj.copy()
    trust_fragile_flags: List[bool] = []
    trust_states: List[str] = []

    for idx in range(len(out)):
        reasons: List[str] = []
        canonical_trust = dict(participation_trust[idx] or {})
        trust_state = _trust_state(canonical_trust)
        trust_states.append(trust_state)
        trust_fragile_flags.append(trust_state == "warn")
        canonical_reason = str(canonical_trust.get("gateReason", "")).strip().lower()
        if trust_state == "warn":
            reasons.append("ghost_player_warn")
            reasons.extend(
                str(item).strip()
                for item in canonical_trust.get("gateSubreasons", []) or []
                if str(item).strip()
            )
        if projection_sources[idx] == "fallback":
            reasons.append("fallback_projection")
        if gpp_mode and ownership_sources[idx] == "none":
            reasons.append("missing_ownership")
        has_minutes = not np.isnan(l5_minutes[idx]) and l5_minutes[idx] > 0.0
        minutes_source.append("db" if has_minutes else "missing")
        if not has_minutes:
            reasons.append("missing_minutes")
        if status_level[idx] == "SOFT":
            reasons.append("soft_status_flag")

        if trust_state == "warn":
            points = max(2, min(len(reasons), 4))
        else:
            points = min(len(reasons), 3)
        trust_points.append(points)
        trust_reasons.append(list(dict.fromkeys(reasons)))
        if trust_aware and points > 0:
            adjusted_projection[idx] = max(base_adj[idx] * (1.0 - (0.03 * points)), 0.1)

        current_admission = admission_reason[idx].strip().lower() or "normal"
        if trust_state == "warn":
            resolved_admission.append("ghost_player_warn")
        elif current_admission in {"soft_status_flag", "fallback_projection"}:
            resolved_admission.append(current_admission)
        elif canonical_reason == "official_confirmation":
            resolved_admission.append("official_confirmation")
        elif reasons:
            resolved_admission.append("trust_penalized")
        else:
            resolved_admission.append("normal")

        canonical_trust["currentState"] = trust_state
        canonical_trust["gateStatus"] = trust_state
        canonical_trust["trustFragile"] = trust_state == "warn"
        participation_trust[idx] = canonical_trust

    out["MinutesSource"] = minutes_source
    out["ParticipationTrustObj"] = participation_trust
    out["ParticipationTrustState"] = np.array(trust_states, dtype=str)
    out["TrustFragile"] = np.array(trust_fragile_flags, dtype=bool)
    out["TrustPenaltyPoints"] = np.array(trust_points, dtype=int)
    out["TrustPenaltyReasons"] = trust_reasons
    out["AdmissionReason"] = resolved_admission
    out["AdjProjectedBase"] = base_adj
    out["AdjProjectedTrust"] = adjusted_projection
    if trust_aware:
        out["AdjProjected"] = adjusted_projection
    out.attrs["trust_settings"] = {
        "trustAware": bool(trust_aware),
        "gppMode": bool(gpp_mode),
        "penalizedPlayers": int(sum(1 for points in trust_points if points > 0)),
        "ghostWarnPlayers": int(sum(1 for state in trust_states if state == "warn")),
    }
    single_source_cheap = 0
    for idx, trust in enumerate(participation_trust):
        source = dict(trust.get("sourceEvidence") or {})
        if source.get("isSingleSourcePlayer") and safe_float(out.iloc[idx].get("Salary")) <= 5000:
            single_source_cheap += 1
    out.attrs["participation_trust_summary"] = {
        "ghostPlayerExcludedCount": int(sum(1 for state in trust_states if state == "exclude")),
        "ghostPlayerWarnCount": int(sum(1 for state in trust_states if state == "warn")),
        "singleSourceCheapValueCount": int(single_source_cheap),
    }
    return out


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



def _salary_bucket(salary: float) -> str:
    if salary < 4000:
        return "s0"
    if salary < 5000:
        return "s1"
    if salary < 6500:
        return "s2"
    if salary < 9000:
        return "s3"
    return "s4"


def _own_bucket(own: float) -> str:
    if own < 5:
        return "o0"
    if own < 10:
        return "o1"
    if own < 20:
        return "o2"
    if own < 30:
        return "o3"
    return "o4"


def _ratio_bucket(ratio: float) -> str:
    if ratio < 1.3:
        return "r0"
    if ratio < 1.6:
        return "r1"
    if ratio < 2.0:
        return "r2"
    if ratio < 2.5:
        return "r3"
    return "r4"


# DEPRECATED (Fix 2.5): This function is dead code — replaced by build_surprise_table() + compute_empirical_ceiling().
# Kept for reference only. Do not call.
def compute_surprise_edge(df: pd.DataFrame, gpp_strength: float = 0.3) -> Tuple[np.ndarray, np.ndarray, Dict[str, Dict[str, float]]]:
    """Estimate surprise edge from historical backtest outcomes.

    Surprise = actual_fp >= projected * 1.20
    Bonus ~ P(surprise) * magnitude * uniqueness
    """
    import sqlite3

    db_path = get_backtest_db_path()
    n = len(df)
    if not db_path.exists() or n == 0:
        return np.zeros(n, dtype=float), df["Ceiling"].to_numpy(dtype=float), {}

    by_bin: Dict[Tuple[str, str, str], Dict[str, float]] = {}
    by_bin_fallback: Dict[Tuple[str, str], Dict[str, float]] = {}
    per_player_actuals: Dict[str, List[float]] = {}

    try:
        con = sqlite3.connect(str(db_path))
        rows = con.execute(
            """
            SELECT name, salary, projected, actual_fp, proj_ownership, ceiling
            FROM backtest
            WHERE projected > 0 AND actual_fp IS NOT NULL
            """
        ).fetchall()
        con.close()

        for name, salary, proj, actual, own, ceil in rows:
            name_n = normalize_name(str(name)).strip().lower()
            salary = float(salary or 0)
            proj = float(proj or 0)
            actual = float(actual or 0)
            own = float(own or 0)
            ceil = float(ceil or 0)
            if proj <= 0:
                continue

            sb = _salary_bucket(salary)
            ob = _own_bucket(own)
            rb = _ratio_bucket(ceil / max(proj, 1e-6))
            key = (sb, ob, rb)
            fb = (sb, ob)

            is_surprise = actual >= (proj * 1.20)
            mag = max(actual - proj, 0.0) if is_surprise else 0.0

            d = by_bin.setdefault(key, {"n": 0.0, "surprise": 0.0, "mag_sum": 0.0})
            d["n"] += 1.0
            d["surprise"] += 1.0 if is_surprise else 0.0
            d["mag_sum"] += mag

            d2 = by_bin_fallback.setdefault(fb, {"n": 0.0, "surprise": 0.0, "mag_sum": 0.0})
            d2["n"] += 1.0
            d2["surprise"] += 1.0 if is_surprise else 0.0
            d2["mag_sum"] += mag

            per_player_actuals.setdefault(name_n, []).append(actual)

    except Exception as e:
        print(f"  Surprise edge error: {e}")
        return np.zeros(n, dtype=float), df["Ceiling"].to_numpy(dtype=float), {}

    names = df["Name"].to_numpy(dtype=str)
    salaries = df["Salary"].to_numpy(dtype=float)
    projected = np.clip(df["Projected"].to_numpy(dtype=float), 0.1, None)
    ownership = np.clip(df["ProjOwn"].to_numpy(dtype=float), 0.0, None)
    current_ceiling = np.clip(df["Ceiling"].to_numpy(dtype=float), 0.1, None)

    bonuses = np.zeros(n, dtype=float)
    empirical_ceiling = current_ceiling.copy()
    details: Dict[str, Dict[str, float]] = {}

    for i in range(n):
        sb = _salary_bucket(float(salaries[i]))
        ob = _own_bucket(float(ownership[i]))
        rb = _ratio_bucket(float(current_ceiling[i] / max(projected[i], 1e-6)))

        stat = by_bin.get((sb, ob, rb))
        if not stat or stat["n"] < 40:
            stat = by_bin_fallback.get((sb, ob))

        rate = 0.0
        mag = 0.0
        if stat and stat["n"] > 0:
            rate = float(stat["surprise"] / stat["n"])
            mag = float(stat["mag_sum"] / max(stat["surprise"], 1.0))

        uniq = float(np.clip(10.0 / max(ownership[i], 1.0), 0.25, 4.0))
        raw = rate * mag * uniq
        bonuses[i] = float(np.clip(gpp_strength * raw, -0.5, 4.0))

        name_n = normalize_name(str(names[i])).strip().lower()
        hist = sorted(per_player_actuals.get(name_n, []), reverse=True)
        if hist:
            k = min(3, len(hist))
            emp = float(np.mean(hist[:k]))
            empirical_ceiling[i] = max(current_ceiling[i], emp)

        details[str(names[i])] = {
            "surprise_rate": round(rate, 4),
            "surprise_mag": round(mag, 3),
            "uniqueness": round(uniq, 3),
            "bonus": round(float(bonuses[i]), 3),
        }

    return bonuses, empirical_ceiling, details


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
    
    db_path = get_backtest_db_path()
    n = len(names)
    bonus = np.zeros(n, dtype=float)
    details = {}
    
    if not db_path.exists():
        return bonus, details
    
    try:
        order_col = pac_data_date_column(db_path)
        db = sqlite3.connect(str(db_path))
        
        # Get rolling 5-game PAC stats per player (most recent data)
        pac_rows = db.execute(f"""
            WITH ranked AS (
                SELECT player_name, game_date, pac_delta, fp_per_min, minutes,
                       season_avg_min, quality_flag, game_margin,
                       ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY {order_col} DESC) as rn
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
        db_path = get_backtest_db_path()
        if db_path.exists():
            order_col = pac_data_date_column(db_path)
            db2 = sqlite3.connect(str(db_path))
            recent = db2.execute(f"""
                WITH latest AS (
                    SELECT player_name, game_margin, minutes, season_avg_min,
                           ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY {order_col} DESC) as rn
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


# DEPRECATED (Fix 2.5): This function is a stub that always returns zeros. Never called.
# Kept for reference only. Do not call.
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
    
    db_path = get_backtest_db_path()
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
        slate_teams = set(str(t).upper() for t in np.atleast_1d(np.asarray(teams)))
        slate_names = set(normalize_name(str(n)).lower() for n in np.atleast_1d(np.asarray(names)))

        if injured_players is None:
            injured_players = []

        # Also check: stars in cascade table whose team is on slate but they aren't
        auto_detected = []
        if slate_teams:
            placeholders = ",".join(["?"] * len(slate_teams))
            star_rows = db.execute(
                f"""
                SELECT DISTINCT star, team FROM injury_cascade
                WHERE UPPER(team) IN ({placeholders})
                """,
                tuple(slate_teams),
            ).fetchall()

            for star, team in star_rows:
                if normalize_name(str(star)).lower() not in slate_names:
                    auto_detected.append(str(star))

        # De-duplicate injured names case-insensitively
        all_injured_map = {}
        for _n in list(injured_players) + list(auto_detected):
            key = normalize_name(str(_n)).lower()
            if key and key not in all_injured_map:
                all_injured_map[key] = str(_n)
        all_injured = list(all_injured_map.values())

        if not all_injured:
            db.close()
            return bonus, details

        # Look up cascade effects for each injured player
        for injured in all_injured:
            cascade_rows = db.execute("""
                SELECT teammate, team, boost, avg_with_star, avg_without_star, 
                       absence_games
                FROM injury_cascade
                WHERE LOWER(star) = LOWER(?) AND absence_games >= 3
                ORDER BY boost DESC
            """, (str(injured),)).fetchall()
            
            for teammate, team, boost, avg_with, avg_without, games in cascade_rows:
                # Find this teammate on the slate
                names_arr = np.atleast_1d(np.asarray(names))
                for i in range(n):
                    if normalize_name(str(names_arr[i])).lower() == normalize_name(str(teammate)).lower():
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
    
    db_path = get_backtest_db_path()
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
    gpp_strength: float = 0.3,
    positions: Optional[np.ndarray] = None,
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
    
    db_path = get_backtest_db_path()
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
        _positions = np.atleast_1d(np.asarray(positions)) if positions is not None else np.array([''] * len(_teams))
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
        # MVP Stack Blueprint: Anchor ($9K+) + Support ($6.5-9K) + Catalyst (high SurpriseScore)
        # Best stacking candidates: high correlation × environment multiplier
        # Bring-back removed: r=0.061 correlation (noise), costs 12.8 FP vs best-available
        _slate_teams_set = set(str(t) for t in _teams)
        _positions_by_team: Dict[str, set] = {}
        for idx, team in enumerate(_teams):
            t = str(team)
            pos = str(_positions[idx]) if idx < len(_positions) else ''
            if t not in _positions_by_team:
                _positions_by_team[t] = set()
            _positions_by_team[t].add(pos)

        for game_key, env in result['game_environments'].items():
            for team in env['teams']:
                corr = result['team_correlations'].get(team, 0.40)
                # Stack score = correlation × environment multiplier
                stack_score = corr * env['ceiling_mult']

                # MVP Stack Blueprint: bonus for C-PG pair (anchor+support archetype)
                # +5% bonus when team has both C and PG on slate
                team_positions = _positions_by_team.get(team, set())
                has_c_pg_pair = ('C' in team_positions and 'PG' in team_positions)
                if has_c_pg_pair:
                    stack_score *= 1.05  # +5% bonus for C-PG anchor+support pair

                # Only add if team is actually on this slate
                if team in _slate_teams_set:
                    result['stack_targets'][team] = {
                        'correlation': round(corr, 3),
                        'environment': env['environment'],
                        'stack_score': round(stack_score, 3),
                        'game': game_key,
                        'has_c_pg_pair': has_c_pg_pair,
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
        positions=df["Position"].to_numpy() if "Position" in df.columns else (df["Pos"].to_numpy() if "Pos" in df.columns else None),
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
    
    # Store team correlations on DataFrame metadata for Phase 4
    df.attrs['team_correlations'] = dynamics['team_correlations']
    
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
    sym = np.asarray((corr + corr.T) / 2.0, dtype=np.float64)
    eigvals, eigvecs = np.linalg.eigh(sym)
    eigvals_clipped = np.clip(np.real_if_close(eigvals), 1e-8, None)
    # `np.dot` avoids noisy Accelerate matmul warnings on this Mac build.
    psd = np.dot(eigvecs * eigvals_clipped, eigvecs.T)
    diag = np.sqrt(np.clip(np.diag(psd), 1e-12, None))
    psd = psd / np.outer(diag, diag)
    np.fill_diagonal(psd, 1.0)
    return psd


def build_correlation_matrix(teams: np.ndarray, games: np.ndarray,
                            team_correlations: Optional[Dict[str, float]] = None) -> np.ndarray:
    """Build player correlation matrix using real team-specific correlations.
    
    Instead of generic +0.20 for all same-team pairs, uses measured
    #1/#2 scorer correlations per team (e.g. BKN=0.77, DEN=0.30).
    Bring-back removed: r=0.061 correlation (noise), costs 12.8 FP vs best-available.
    Opposing team players have ZERO correlation (not negative, not positive).
    """
    # Bring-back removed: r=0.061 correlation (noise), costs 12.8 FP vs best-available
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
                # opposing team: 0.0 (bring-back removed, r=0.061 is noise)
    else:
        # Fallback to generic
        same_team = teams[:, None] == teams[None, :]
        corr += 0.20 * (same_team & off_diag)
        # No opposing-team correlation term — bring-back removed (r=0.061, noise)
    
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
    team_corr_data = df.attrs.get('team_correlations')
    corr = build_correlation_matrix(teams, games, team_corr_data)
    chol = np.linalg.cholesky(corr)

    adjusted_projection = np.clip(df["AdjProjected"].to_numpy(dtype=float), 0.1, None)
    floor = df["Floor"].to_numpy(dtype=float)
    ceiling = df["Ceiling"].to_numpy(dtype=float)

    sigma_fp = np.clip((ceiling - floor) / 2.56, 0.5, None)

    shape = np.sqrt(np.log1p((sigma_fp / adjusted_projection) ** 2))
    loc = np.log(adjusted_projection) - 0.5 * (shape**2)

    z = rng.standard_normal(size=(sims, len(df)))
    correlated_normals = np.dot(z, chol.T)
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
    global_min_salary = max(float(salaries.min()), 3500.0)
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




# ============================================================
# SURPRISE SCORE ENGINE (Phase 2)
# Empirical surprise rates from backtest data + archetype lookup
# ============================================================

def get_salary_tier(salary: float) -> str:
    """Classify player into salary tier for surprise lookup."""
    if salary < 4500:
        return 'punt'
    elif salary < 6500:
        return 'mid'
    elif salary < 9000:
        return 'himid'
    else:
        return 'stud'


def get_ceil_proj_ratio_tier(ceil_proj_ratio: float) -> str:
    """Classify ceiling/projection ratio tier for surprise lookup."""
    if ceil_proj_ratio < 1.3:
        return 'tight'
    elif ceil_proj_ratio < 1.8:
        return 'moderate'
    else:
        return 'wide'


def get_archetype_key(salary: float, ceiling: float, projected: float,
                      cascade_active: bool, hotcold_pct: float) -> tuple:
    """Build archetype key for surprise table lookup.

    Returns (salary_tier, ceil_proj_ratio, cascade_active, hot_cold)
    """
    ceil_proj = ceiling / max(projected, 0.1)
    sal_tier = get_salary_tier(salary)
    cpr_tier = get_ceil_proj_ratio_tier(ceil_proj)
    hot_cold = 'hot' if hotcold_pct > 10 else ('cold' if hotcold_pct < -10 else 'neutral')
    return (sal_tier, cpr_tier, bool(cascade_active), hot_cold)


def build_surprise_table(db_path: str) -> Dict[tuple, Tuple[float, float, int]]:
    """Build surprise rate lookup table from backtest data.

    Groups 38K player-games into archetypes and computes:
      - surprise_rate: % of games where actual > projected * 1.3
      - avg_surprise_magnitude: avg (actual - projected) when surprised
      - sample_size: number of observations

    Returns dict keyed by (salary_tier, ceil_proj_ratio, cascade_active, hot_cold)
    -> (surprise_rate, avg_magnitude, n)

    cascade_active and hot_cold are not in the DB; we apply multipliers
    on top of the (salary_tier, ceil_proj_ratio) base rates.
    """
    import sqlite3

    result: Dict[tuple, Tuple[float, float, int]] = {}
    db = Path(db_path)
    if not db.exists():
        return result

    try:
        conn = sqlite3.connect(str(db))
        rows = conn.execute("""
            SELECT
              CASE WHEN salary < 4500 THEN 'punt'
                   WHEN salary < 6500 THEN 'mid'
                   WHEN salary < 9000 THEN 'himid'
                   ELSE 'stud' END as sal_tier,
              CASE WHEN CAST(ceiling AS REAL)/MAX(CAST(projected AS REAL),0.1) < 1.3 THEN 'tight'
                   WHEN CAST(ceiling AS REAL)/MAX(CAST(projected AS REAL),0.1) < 1.8 THEN 'moderate'
                   ELSE 'wide' END as cpr_tier,
              COUNT(*) as n,
              AVG(CASE WHEN actual_fp > projected*1.3 THEN 1.0 ELSE 0.0 END) as surprise_rate,
              AVG(CASE WHEN actual_fp > projected*1.3 THEN actual_fp - projected ELSE NULL END) as avg_surplus
            FROM backtest
            WHERE projected > 0 AND actual_fp IS NOT NULL
            GROUP BY sal_tier, cpr_tier
        """).fetchall()
        conn.close()

        for sal_tier, cpr_tier, n, s_rate, avg_surplus in rows:
            if s_rate is None:
                s_rate = 0.1
            if avg_surplus is None:
                avg_surplus = 5.0
            base_rate = float(s_rate)
            base_mag = float(avg_surplus)

            # Generate all combinations with cascade/hot_cold multipliers
            # Cascade active: injury replacement → ~30% higher surprise rate
            # Hot: momentum → 10% higher rate; Cold: -10% rate
            for cascade in (False, True):
                cascade_mult = 1.3 if cascade else 1.0
                for hot_cold in ('hot', 'neutral', 'cold'):
                    hc_mult = 1.1 if hot_cold == 'hot' else (0.9 if hot_cold == 'cold' else 1.0)
                    final_rate = min(base_rate * cascade_mult * hc_mult, 0.70)
                    result[(sal_tier, cpr_tier, cascade, hot_cold)] = (
                        final_rate, base_mag, n
                    )
    except Exception:
        pass

    return result




def compute_l5_averages(players: list, db_path: str) -> dict:
    """Compute last-5-game average FP for each player from backtest DB.
    
    Returns dict mapping normalized player name -> (l5_avg, proj_l5_ratio) where
    proj_l5_ratio = projected / l5_avg. Used as a pricing-lag signal for Surprise Score.
    
    If a player has no history, defaults to proj_l5_ratio=1.0 (neutral).
    """
    import sqlite3
    from pathlib import Path

    result = {}
    db = Path(db_path)
    if not db.exists():
        return result

    try:
        conn = sqlite3.connect(str(db))
        for player in players:
            name = player.get("name", player) if isinstance(player, dict) else str(player)
            name_norm = name.strip().lower()
            rows = conn.execute("""
                SELECT actual_fp FROM backtest
                WHERE LOWER(TRIM(name)) = ?
                  AND actual_fp IS NOT NULL
                ORDER BY period_date DESC
                LIMIT 5
            """, (name_norm,)).fetchall()
            if rows and len(rows) >= 1:
                l5_avg = float(sum(r[0] for r in rows) / len(rows))
                result[name_norm] = l5_avg
        conn.close()
    except Exception:
        pass

    return result


def compute_l5_minutes(players: list, db_path: str) -> dict:
    """Compute last-5-game average minutes for each player from pac_data DB.

    Returns dict mapping normalized player name -> l5_avg_minutes.
    Used as a rotation safety gate (exclude <8 min avg players).
    """
    import sqlite3
    from pathlib import Path

    result = {}
    db = Path(db_path)
    if not db.exists():
        return result

    try:
        conn = sqlite3.connect(str(db))
        order_col = pac_data_date_column(db)
        for player in players:
            name = player.get("name", player) if isinstance(player, dict) else str(player)
            name_norm = name.strip().lower()
            rows = conn.execute(f"""
                SELECT minutes FROM pac_data
                WHERE LOWER(TRIM(player_name)) = ?
                  AND minutes IS NOT NULL
                ORDER BY {order_col} DESC
                LIMIT 5
            """, (name_norm,)).fetchall()
            if rows and len(rows) >= 1:
                l5_avg = float(sum(r[0] for r in rows) / len(rows))
                result[name_norm] = l5_avg
        conn.close()
    except Exception:
        pass

    return result

def compute_days_since_last_game(players: list, db_path: str, reference_date: Optional[date] = None) -> dict:
    """Compute days since last recorded non-zero fantasy game.

    Uses pac_data first (game_date + actual_fp), then backtest.period_date fallback.
    Returns dict mapping normalized player name -> integer days.
    """
    import sqlite3
    from pathlib import Path

    result = {}
    db = Path(db_path)
    if not db.exists():
        return result

    if reference_date is None:
        reference_date = date.today()

    try:
        conn = sqlite3.connect(str(db))
        order_col = pac_data_date_column(db)
        for player in players:
            name = player.get("name", player) if isinstance(player, dict) else str(player)
            name_norm = name.strip().lower()

            last_date = None
            row = conn.execute(f"""
                SELECT game_date FROM pac_data
                WHERE LOWER(TRIM(player_name)) = ?
                  AND actual_fp IS NOT NULL AND actual_fp > 0
                  AND game_date IS NOT NULL
                ORDER BY {order_col} DESC
                LIMIT 1
            """, (name_norm,)).fetchone()
            if row and row[0]:
                last_date = str(row[0])
            else:
                row2 = conn.execute("""
                    SELECT period_date FROM backtest
                    WHERE LOWER(TRIM(name)) = ?
                      AND actual_fp IS NOT NULL AND actual_fp > 0
                      AND period_date IS NOT NULL
                    ORDER BY period_date DESC
                    LIMIT 1
                """, (name_norm,)).fetchone()
                if row2 and row2[0]:
                    last_date = str(row2[0])

            if not last_date:
                continue
            try:
                dt = datetime.fromisoformat(last_date.replace('Z','')).date()
                result[name_norm] = int((reference_date - dt).days)
            except Exception:
                continue
        conn.close()
    except Exception:
        pass

    return result




def load_matchup_signals(players: list, db_path: str, slate_date: str = None) -> dict:
    """Load L5 FPPG + pace diff from player_matchup table.

    Returns dict of {normalized_name: {l5_fppg, pace_diff_pct}}.
    Graceful: returns empty dict if DB/table/column missing.
    """
    import sqlite3
    from pathlib import Path

    result = {}
    db = Path(db_path)
    if not db.exists():
        return result

    try:
        conn = sqlite3.connect(str(db))
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "player_matchup" not in tables:
            conn.close()
            return result
        cols = {r[1] for r in conn.execute("PRAGMA table_info(player_matchup)").fetchall()}
        has_l5 = "l5_fppg" in cols
        has_pace = "pace_diff_pct" in cols

        for player in players:
            name = player.get("name", player) if isinstance(player, dict) else str(player)
            name_norm = name.strip().lower()
            if slate_date:
                rows = conn.execute(
                    "SELECT l5_fppg, pace_diff_pct FROM player_matchup "
                    "WHERE LOWER(TRIM(name)) = ? AND period_date <= ? "
                    "ORDER BY period_date DESC LIMIT 1",
                    (name_norm, slate_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT l5_fppg, pace_diff_pct FROM player_matchup "
                    "WHERE LOWER(TRIM(name)) = ? "
                    "ORDER BY period_date DESC LIMIT 1",
                    (name_norm,),
                ).fetchall()
            if rows:
                row = rows[0]
                entry: dict = {}
                if has_l5:
                    entry["l5_fppg"] = float(row[0]) if row[0] is not None else None
                if has_pace:
                    entry["pace_diff_pct"] = float(row[1]) if row[1] is not None else None
                result[name_norm] = entry
        conn.close()
    except Exception:
        pass

    return result


def load_vegas_environment(db_path: str, slate_date: str = None) -> dict:
    """Load Vegas O/U + implied totals from game_environment table.

    Returns dict of {game_key: {ou, home_implied, away_implied}}.
    Graceful: returns empty dict if DB/table/column missing.
    """
    import sqlite3
    from pathlib import Path

    result = {}
    db = Path(db_path)
    if not db.exists():
        return result

    try:
        conn = sqlite3.connect(str(db))
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "game_environment" not in tables:
            conn.close()
            return result
        cols = {r[1] for r in conn.execute("PRAGMA table_info(game_environment)").fetchall()}
        ou_col = ("vegas_over_under" if "vegas_over_under" in cols
                  else ("over_under" if "over_under" in cols else None))
        home_col = "home_implied_total" if "home_implied_total" in cols else None
        away_col = "away_implied_total" if "away_implied_total" in cols else None
        key_col = "game_key" if "game_key" in cols else None
        if ou_col is None:
            conn.close()
            return result

        select_parts = [key_col if key_col else "home_team || '@' || away_team",
                        ou_col,
                        home_col if home_col else "NULL",
                        away_col if away_col else "NULL"]

        if slate_date and "period_date" in cols:
            key_expr = key_col if key_col else "home_team || '@' || away_team"
            rows = conn.execute(
                f"""
                WITH dated AS (
                    SELECT {', '.join(select_parts)},
                           ROW_NUMBER() OVER (
                               PARTITION BY {key_expr}
                               ORDER BY period_date DESC
                           ) AS rn
                    FROM game_environment
                    WHERE period_date <= ?
                )
                SELECT * FROM dated WHERE rn = 1
                """,
                (slate_date,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT {', '.join(select_parts)} FROM game_environment",
            ).fetchall()

        for row in rows:
            gk = str(row[0]) if row[0] else ""
            ou = float(row[1]) if row[1] is not None else 0.0
            home_impl = float(row[2]) if row[2] is not None else 0.0
            away_impl = float(row[3]) if row[3] is not None else 0.0
            if gk:
                result[gk.upper()] = {
                    "ou": ou, "home_implied": home_impl, "away_implied": away_impl
                }
        conn.close()
    except Exception:
        pass

    return result


def compute_empirical_ceiling(projected: float, ceiling: float, salary: float,
                               cascade_active: bool, hotcold_pct: float,
                               surprise_table: Dict[tuple, Tuple[float, float, int]]) -> float:
    """Compute empirical ceiling using surprise rate table.

    empirical_ceiling = projected + (surprise_rate * avg_magnitude * 3.0)
    The 3.0 multiplier represents ~97th percentile outcome.
    Floor: never go below LineStar's ceiling.
    """
    ceil_proj = ceiling / max(projected, 0.1)
    sal_tier = get_salary_tier(salary)
    cpr_tier = get_ceil_proj_ratio_tier(ceil_proj)
    hot_cold = 'hot' if hotcold_pct > 10 else ('cold' if hotcold_pct < -10 else 'neutral')
    key = (sal_tier, cpr_tier, bool(cascade_active), hot_cold)

    surprise_rate, avg_magnitude, _ = surprise_table.get(key, (0.15, 8.0, 0))
    empirical = projected + (surprise_rate * avg_magnitude * 3.0)
    return max(empirical, ceiling)  # never go below LineStar ceiling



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
    archetypes: Optional[List[LineupArchetype]] = None,
    prior_lineups: Optional[List[Dict[str, object]]] = None,
    surprise_score_arr: Optional[np.ndarray] = None,
    use_v3: bool = False,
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
    trust_penalty_points = df["TrustPenaltyPoints"].to_numpy(dtype=float) if "TrustPenaltyPoints" in df.columns else np.zeros(n_players, dtype=float)
    trust_states = df["ParticipationTrustState"].astype(str).str.lower().to_numpy(dtype=str) if "ParticipationTrustState" in df.columns else np.full(n_players, "pass", dtype=str)
    trust_fragile = df["TrustFragile"].to_numpy(dtype=bool) if "TrustFragile" in df.columns else np.zeros(n_players, dtype=bool)
    # V3: load composite column if available (computed in Phase 6 when --v3)
    v3_comp = df["V3_Composite"].to_numpy(dtype=float) if (use_v3 and "V3_Composite" in df.columns) else None
    optimal_pct = np.clip(df["OptimalPct"].to_numpy(dtype=float), 0.0, None)
    proj_own = df["ProjOwn"].to_numpy(dtype=float)
    ceiling = df["Ceiling"].to_numpy(dtype=float)
    hotcold_flag = df["HotCold_Flag"].to_numpy(dtype=str)
    stack_target_bonus = df["StackTargetBonus"].to_numpy(dtype=float) if "StackTargetBonus" in df.columns else np.ones(n_players, dtype=float)
    floor_ratio = np.clip(df["Floor"].to_numpy(dtype=float) / np.clip(projected, 1e-6, None), 0.0, None)
    floor_reliability = np.clip((floor_ratio - 0.45) / 0.45, 0.0, 1.0)

    ceiling_ratio = ceiling / np.clip(projected, 1e-6, None)
    slate_breaker_mask = (proj_own < 10.0) & (ceiling_ratio > 1.2)
    ultra_leverage_mask = (proj_own < 5.0) & (ceiling > 35.0)
    dnp_hard_filter = (
        (hotcold_flag == "cold")
        & (df["HotCold_Pct"].to_numpy(dtype=float) <= -40.0)
    )
    trust_exclude_mask = trust_states == "exclude"
    if int(trust_exclude_mask.sum()) > 0:
        dnp_mask = trust_exclude_mask.copy()
    else:
        dnp_mask = np.zeros(n_players, dtype=bool)

    # 1A: DNP Filter — hard exclude cold+cheap players (DNP/injury risk)
    # HotCold_Pct <= -40 AND salary <= $4000 → historically score 0.0 FP
    hotcold_pct_arr = df["HotCold_Pct"].to_numpy(dtype=float)
    # Fix 1.3: Removed salary gate — OUT players at any salary should be excluded
    dnp_mask = dnp_mask | (hotcold_pct_arr <= -40.0)
    dnp_count = int(dnp_mask.sum())
    if dnp_count > 0:
        dnp_names = [str(names[i]) for i in range(n_players) if dnp_mask[i]]
        print(f"  ⛔ DNP Filter: excluding {dnp_count} high-risk players: {', '.join(dnp_names)}")

    # Rotation Safety Gate — exclude non-rotation players (L5 avg < 8 min → deep bench / DNP risk)
    if 'L5_Minutes' in df.columns:
        l5_min = df['L5_Minutes'].to_numpy(dtype=float)
        # Hard exclude: L5 avg < 8 min and > 0 (0.0 = no data, skip)
        rotation_exclude = (l5_min < 8.0) & (l5_min > 0.0)
        rot_count = int(rotation_exclude.sum())
        if rot_count > 0:
            rot_names = [str(names[i]) for i in range(n_players) if rotation_exclude[i]]
            print(f"  ⛔ Rotation Filter: excluding {rot_count} non-rotation players (<8 L5 min): {', '.join(rot_names)}")
        # Soft penalize: L5 avg 8–14 min (limited role, reduced ceiling)
        rotation_risk = (l5_min >= 8.0) & (l5_min < 14.0)
        dnp_mask = dnp_mask | rotation_exclude
    else:
        rotation_risk = np.zeros(n_players, dtype=bool)

    # Recency gate: players who haven't logged FP recently are high zero-risk.
    recency_hard = np.zeros(n_players, dtype=bool)
    recency_soft = np.zeros(n_players, dtype=bool)
    if 'DaysSinceLastGame' in df.columns:
        dslg = df['DaysSinceLastGame'].to_numpy(dtype=float)
        valid = ~np.isnan(dslg)
        recency_hard = valid & (dslg > 14.0)
        recency_soft = valid & (dslg > 7.0) & (dslg <= 14.0)
        hard_n = int(recency_hard.sum())
        soft_n = int(recency_soft.sum())
        if hard_n > 0:
            hard_names = [str(names[i]) for i in range(n_players) if recency_hard[i]]
            print(f"  ⛔ Recency Gate: excluding {hard_n} stale players (>14 days since last game): {', '.join(hard_names)}")
        if soft_n > 0:
            soft_names = [str(names[i]) for i in range(n_players) if recency_soft[i]]
            print(f"  ⚠️  Recency Risk: downweighting {soft_n} players (7–14 days): {', '.join(soft_names)}")
        dnp_mask = dnp_mask | recency_hard

    l5_min = df["L5_Minutes"].to_numpy(dtype=float) if "L5_Minutes" in df.columns else np.full(n_players, np.nan, dtype=float)
    cascade_bonus = df["CascadeBonus"].to_numpy(dtype=float) if "CascadeBonus" in df.columns else np.zeros(n_players, dtype=float)
    missing_l5 = np.isnan(l5_min) | (l5_min <= 0.0)
    no_upside_override = ~(
        (optimal_pct >= 3.0)
        | (cascade_bonus > 0.0)
        | (ceiling_ratio >= 1.45)
    )
    junk_value_gate = (
        (salaries <= 3500.0)
        & (projected < 10.0)
        & (proj_own <= 0.0)
        & (missing_l5 | (l5_min < 8.0))
        & (cascade_bonus <= 0.0)
        & no_upside_override
    )
    junk_count = int(junk_value_gate.sum())
    if junk_count > 0:
        junk_names = [str(names[i]) for i in range(n_players) if junk_value_gate[i]]
        print(f"  ⛔ Junk Value Gate: excluding {junk_count} fake punt candidates: {', '.join(junk_names)}")
        dnp_mask = dnp_mask | junk_value_gate
    if "ExclusionReason" not in df.columns:
        df["ExclusionReason"] = ""
    df.loc[junk_value_gate, "ExclusionReason"] = "junk_value_gate"
    df.attrs["field_filters"] = {
        "junkValueFilteredCount": junk_count,
        "junkValueFilteredPlayers": [str(names[i]) for i in range(n_players) if junk_value_gate[i]],
    }

    # 1C: Low-own + ceiling leverage mask (at least 1 per lineup)
    leverage_play_mask = (proj_own < 5.0) & (ceiling > 35.0)
    n_leverage_plays = int(leverage_play_mask.sum())
    if n_leverage_plays == 0:
        print(f"  ⚠️  No leverage plays qualify (own<5%, ceil>35). Relaxing to own<8%, ceil>30.")
        leverage_play_mask = (proj_own < 8.0) & (ceiling > 30.0)

    hot_boost = np.ones(n_players, dtype=float)
    hot_boost[hotcold_flag == "hot"] = 1.15
    # Fix 2.2: Gate cold-bounce — dont boost players with HotCold_Pct < -20 (likely injured)
    cold_bounce = (hotcold_flag == "cold") & (ceiling_ratio > 1.25) & (hotcold_pct_arr > -20.0)
    hot_boost[cold_bounce] = 1.05

    # Fix 2.2: Q-Status downweight — questionable players get 0.5x sampling weight
    if "Status" in df.columns:
        q_status = df["Status"].to_numpy(dtype=str)
        q_mask = np.isin(q_status, ["Q", "GTD", "QUESTIONABLE"])
        q_count = int(q_mask.sum())
        if q_count > 0:
            hot_boost[q_mask] *= 0.5
            q_names = [str(names[i]) for i in range(n_players) if q_mask[i]]
            print(f"  ⚠️  Q-Status: downweighting {q_count} questionable players: {', '.join(q_names)}")
    leverage_component = np.clip(1.0 + (leverage / 100.0), 0.05, None)
    optimal_component = np.clip(optimal_pct / 100.0, 0.0, None)
    floor_mult = np.clip(1.0 + (0.35 * floor_reliability), 0.75, 1.35)

    if use_v3 and v3_comp is not None:
        # V3: replace additive soup with multiplicative composite
        # Bass voice already encodes dnp/rotation/recency/q-status
        # Melody already encodes stack target affinity
        # Harmony already encodes floor_reliability
        weights = optimal_component * v3_comp
        cheap_punt_mask = salaries < 3500.0
        weights[cheap_punt_mask] *= 0.5
        weights[dnp_mask] = 0.0  # Belt-and-suspenders: Bass=0 already does this
    else:
        weights = optimal_component * leverage_component * hot_boost * floor_mult
        # Rotation risk: soft penalty for players with L5 avg 8–14 minutes (0.7x weight)
        # Fix 2.6: Variables always initialized — no guard needed
        weights[rotation_risk] *= 0.7
        # Fix 2.6: Variables always initialized — no guard needed
        weights[recency_soft] *= 0.5
        # Salary floor soft penalty: players under $3,500 get 0.5x sampling weight
        cheap_punt_mask = salaries < 3500.0
        weights[cheap_punt_mask] *= 0.5
        # P0: Inject stack target affinity into sampling — ensures top target teams
        # are adequately represented in the candidate pool (Forge/Catalyst consensus)
        if "StackTargetBonus" in df.columns:
            weights = weights * df["StackTargetBonus"].to_numpy(dtype=float)
        # 1A: Zero out DNP candidates entirely from candidate pool
        weights[dnp_mask] = 0.0
    # Fix 2.1: Zero out sim outcomes for ALL excluded players (unified mask)
    outcomes[:, dnp_mask] = 0.0
    optimal_pct[dnp_mask] = 0.0
    if float(weights.sum()) <= 0:
        weights = np.clip(projected, 0.1, None)
        weights[dnp_mask] = 0.0
    weights = weights / weights.sum()

    # ---- PHASE 1: Generate shared candidate pool ----
    raw_candidates: List[Dict[str, object]] = []

    def _build_candidate(lineup_tuple, lineup_arr, salary_total, pair_count, assignment):
        """Build candidate dict with all scoring components."""
        base_proj = float(projected[lineup_arr].sum())
        _lt = [str(t) for t in teams[lineup_arr]]
        _tc = Counter(_lt)
        _pt = max(_tc, key=_tc.get) if _tc else None
        if _pt and _tc[_pt] >= 2:
            _si = [lineup_arr[j] for j, t in enumerate(_lt) if t == _pt]
            stk_mult = float(stack_target_bonus[_si].mean())
        else:
            stk_mult = 1.0
        team_counts_c = Counter(_lt)
        msd = max(team_counts_c.values()) if team_counts_c else 0
        corr_base = 1.0 + (0.03 * pair_count)
        if msd >= 4: corr_base *= 1.05
        elif msd >= 3: corr_base *= 1.02
        lev_bonus = 1.0 + (float(np.maximum(leverage[lineup_arr], 0.0).sum()) / 500.0)
        fl_bonus = 1.0 + (0.25 * float(np.clip(floor_reliability[lineup_arr], 0.0, 1.0).mean()))
        cr_avg = float(np.mean(ceiling[lineup_arr] / np.clip(projected[lineup_arr], 1e-6, None)))
        ceil_bonus = 1.0 + (0.15 * (cr_avg - 1.0))
        a_own = float(proj_own[lineup_arr].mean())
        l_sals = salaries[lineup_arr]
        warn_mask = trust_states[lineup_arr] == "warn"
        warned_names = [str(names[lineup_arr[j]]) for j in range(len(lineup_arr)) if warn_mask[j]]
        cheap_core_mask = warn_mask & (l_sals <= 5000.0) & (projected[lineup_arr] >= 15.0)
        return {
            "lineup": lineup_tuple,
            "salary": int(round(salary_total)),
            "projected": base_proj,
            "pair_count": int(pair_count),
            "assignment": assignment,
            "correlation_base": corr_base,
            "bringback_penalty": 1.0,
            "leverage_bonus": lev_bonus,
            "floor_bonus": fl_bonus,
            "ceiling_bonus": ceil_bonus,
            "max_stack_depth": msd,
            "punt_count": int(np.sum(l_sals < 4000)),
            "mid_count": int(np.sum((l_sals >= 5500) & (l_sals < 9500))),
            "stud_count": int(np.sum(l_sals >= 9000)),
            "hi_mid_count": int(np.sum((l_sals >= 6500) & (l_sals < 9000))),
            "avg_own": a_own,
            "has_leverage_play": bool(np.any(leverage_play_mask[lineup_arr])),
            "has_slate_breaker": bool(np.any(slate_breaker_mask[lineup_arr])),
            "has_ultra_leverage": bool(np.any(ultra_leverage_mask[lineup_arr])),
            "surprise_component": float(np.mean(surprise_score_arr[lineup_arr])) if surprise_score_arr is not None else 0.5,
            "stack_target_mult": stk_mult,
            "v3_composite_mean": float(v3_comp[lineup_arr].mean()) if (use_v3 and v3_comp is not None) else 1.0,
            "ghost_warn_count": int(np.sum(warn_mask)),
            "ghost_core_count": int(np.sum(cheap_core_mask)),
            "trust_penalty_total": int(np.sum(trust_penalty_points[lineup_arr])),
            "trust_fragile_names": warned_names,
            "trust_fragile": bool(np.any(warn_mask)),
        }

    for _ in range(candidate_count):
        lineup = tuple(sorted(int(i) for i in rng.choice(n_players, size=8, replace=False, p=weights)))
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
        if np.any(dnp_hard_filter[lineup_arr]):
            continue
        assignment = assigner.assignment(lineup)
        if assignment is None:
            continue
        raw_candidates.append(_build_candidate(lineup, lineup_arr, salary_total, pair_count, assignment))

    # Deduplicate
    seen = set()
    candidates = []
    for c in raw_candidates:
        if c["lineup"] not in seen:
            seen.add(c["lineup"])
            candidates.append(c)

    print(f"Generated {candidate_count:,} candidates | valid unique={len(candidates):,}")

    # ---- PHASE 2: Score and select per archetype ----
    if not archetypes:
        archetypes = [LineupArchetype(name="default", label="DEFAULT")]

    all_selected: List[Dict[str, object]] = list(prior_lineups or [])
    result_lineups: List[Dict[str, object]] = []
    warned_shell_count = sum(1 for lineup in all_selected if safe_int(lineup.get("ghostWarnCount") or lineup.get("ghost_warn_count")) > 0)

    for arch in archetypes:
        # Filter candidates by archetype constraints
        arch_pool = []
        for c in candidates:
            if c["punt_count"] > arch.max_punts:
                continue
            if c["mid_count"] < arch.min_mid_salary:
                continue
            if c["max_stack_depth"] < arch.min_stack_depth:
                continue
            if c["stud_count"] < arch.min_studs:
                continue
            if c["hi_mid_count"] < arch.min_hi_mid:
                continue
            if c["avg_own"] > arch.max_ownership_avg:
                continue
            # 1C: Min Ownership Guarantee — lineup must have ≥1 player: own<5%, ceil>35
            if not c.get("has_leverage_play", True):
                continue
            if c.get("ghost_warn_count", 0) > 1:
                continue

            # Score with archetype weights
            lw = arch.leverage_weight
            cw = arch.correlation_weight
            fw = arch.floor_weight
            cew = arch.ceiling_weight

            if use_v3:
                # V3: clean composite replaces multi-signal additive scoring
                # floor_reliability: ONLY in Harmony voice (not fl_bonus here)
                # SurpriseBonus: ONLY in Rhythm voice (not surprise_mult here)
                # hot_boost/cold_bounce: replaced by Bass voice
                lineup_v3_mean = c.get("v3_composite_mean", 1.0)
                gpp_score = c["projected"] * lineup_v3_mean
            else:
                gpp_score = (c["projected"]
                             * (c["correlation_base"] ** cw)
                             * c["bringback_penalty"]
                             * (c["leverage_bonus"] ** lw)
                             * (c["floor_bonus"] ** fw)
                             * (c["ceiling_bonus"] ** cew))

                # 2C: Surprise Score blend
                # Players with high surprise rate × magnitude × low ownership get a boost
                # Neutral surprise = 0.5 (rate=0.1, mag=5, uniqueness=1.0)
                lineup_surprise = c.get("surprise_component", 0.5)
                surprise_weight = 0.3
                # Normalize: scores above 0.5 (neutral) boost, below 0.5 reduce
                surprise_mult = 1.0 + surprise_weight * (lineup_surprise / 0.5 - 1.0)
                surprise_mult = max(0.7, min(1.5, surprise_mult))  # cap swing at ±30%/+50%
                gpp_score = gpp_score * surprise_mult

                # Stack target affinity: boost lineups with top stack targets
                gpp_score = gpp_score * c.get("stack_target_mult", 1.0)

                # Soft bonuses: use max() to prevent co-fire double-bonus
                _ultra = 1.08 if c.get("has_ultra_leverage", False) else 1.0
                _breaker = 1.05 if c.get("has_slate_breaker", False) else 1.0
                gpp_score *= max(_ultra, _breaker)  # best of, not compound

            trust_mult = max(0.70, 1.0 - (0.035 * safe_float(c.get("trust_penalty_total"))))
            gpp_score *= trust_mult
            arch_pool.append({**c, "gpp_score": float(gpp_score)})

        if (not arch_pool) and arch.name == "thick_middle":
            # Fallback: keep THICK_MIDDLE intent but relax hard gates for feasibility.
            # Prevents zero-lineup failure on tight slates.
            for c in candidates:
                if c["punt_count"] > 2:
                    continue
                if c["mid_count"] < 3:
                    continue
                if c["max_stack_depth"] < 1:
                    continue
                if c["avg_own"] > arch.max_ownership_avg:
                    continue
                if not c.get("has_leverage_play", True):
                    continue
                if c.get("ghost_warn_count", 0) > 1:
                    continue

                lw = arch.leverage_weight
                cw = arch.correlation_weight
                fw = arch.floor_weight
                cew = arch.ceiling_weight

                if use_v3:
                    lineup_v3_mean = c.get("v3_composite_mean", 1.0)
                    gpp_score = c["projected"] * lineup_v3_mean
                else:
                    gpp_score = (c["projected"]
                                 * (c["correlation_base"] ** cw)
                                 * c["bringback_penalty"]
                                 * (c["leverage_bonus"] ** lw)
                                 * (c["floor_bonus"] ** fw)
                                 * (c["ceiling_bonus"] ** cew))

                    lineup_surprise = c.get("surprise_component", 0.5)
                    surprise_weight = 0.3
                    surprise_mult = 1.0 + surprise_weight * (lineup_surprise / 0.5 - 1.0)
                    surprise_mult = max(0.7, min(1.5, surprise_mult))
                    gpp_score = gpp_score * surprise_mult

                    # Stack target affinity
                    gpp_score = gpp_score * c.get("stack_target_mult", 1.0)

                    # Soft bonuses (same as main path)
                    _ultra = 1.08 if c.get("has_ultra_leverage", False) else 1.0
                    _breaker = 1.05 if c.get("has_slate_breaker", False) else 1.0
                    gpp_score *= max(_ultra, _breaker)

                trust_mult = max(0.70, 1.0 - (0.035 * safe_float(c.get("trust_penalty_total"))))
                gpp_score *= trust_mult
                arch_pool.append({**c, "gpp_score": float(gpp_score)})

            print(f"  {arch.label}: strict=0 → fallback={len(arch_pool):,} candidates")

        arch_pool.sort(key=lambda x: float(x["gpp_score"]), reverse=True)
        print(f"  {arch.label}: {len(arch_pool):,} candidates pass constraints")

        # Select best lineup with diversity against all prior selections
        for cand in arch_pool:
            lineup_set = set(cand["lineup"])
            diverse = True
            for prior in all_selected:
                overlap = len(lineup_set & set(prior["lineup"]))
                if overlap > arch.max_overlap:
                    diverse = False
                    break
            if not diverse:
                continue
            if cand.get("ghost_warn_count", 0) >= 1 and warned_shell_count >= 1:
                continue

            lineup_arr = np.array(cand["lineup"], dtype=int)
            totals = outcomes[:, lineup_arr].sum(axis=1)
            p300 = float((totals > 300).mean() * 100.0)
            p350 = float((totals > 350).mean() * 100.0)
            lineup_names = [str(names[i]) for i in lineup_arr]
            lineup_teams_out = [str(teams[i]) for i in lineup_arr]

            entry = {
                "lineup": cand["lineup"],
                "players": lineup_names,
                "salary": int(cand["salary"]),
                "projected": float(cand["projected"]),
                "gpp_score": float(cand["gpp_score"]),
                "p_gt_300": p300,
                "p_gt_350": p350,
                "stack": stack_summary(lineup_teams_out),
                "slot_assignment": lineup_to_slot_assignment(cand["lineup"], cand["assignment"], names),
                "archetype": arch.label,
                "ghostWarnCount": int(cand.get("ghost_warn_count", 0)),
                "ghostCoreCount": int(cand.get("ghost_core_count", 0)),
                "trustPenaltyTotal": int(cand.get("trust_penalty_total", 0)),
                "trustFragileNames": list(cand.get("trust_fragile_names", []) or []),
                "primaryForcedTrustFragile": False,
                "ghost_warn_count": int(cand.get("ghost_warn_count", 0)),
                "ghost_core_count": int(cand.get("ghost_core_count", 0)),
                "trust_penalty_total": int(cand.get("trust_penalty_total", 0)),
                "trust_fragile_names": list(cand.get("trust_fragile_names", []) or []),
                "primary_forced_trust_fragile": False,
            }
            all_selected.append(entry)
            result_lineups.append(entry)
            if entry["ghostWarnCount"] > 0:
                warned_shell_count += 1
            break  # One lineup per archetype

    print(f"Selected lineups after diversity filter: {len(result_lineups)}")
    return result_lineups



def print_v3_story_cards(lineups: Sequence[Dict[str, object]], df: pd.DataFrame) -> None:
    """Print V3 Harmony Engine Story Cards for each lineup.

    Each player gets: icon + name (team) M=x.xx H=x.xx B=x.xx R=x.xx -> composite
    Classification: CRESCENDO (all voices >1.05), DISSONANCE (melody/harmony conflict), normal
    Lineup narrative: stack structure + top crescendo plays.
    """
    if not lineups:
        return

    # Build name->row index lookup
    name_to_idx: Dict[str, int] = {}
    for i, row_name in enumerate(df["Name"].astype(str).tolist()):
        name_to_idx[row_name] = i

    has_voices = all(c in df.columns for c in ["V3_Melody", "V3_Harmony", "V3_Bass", "V3_Rhythm", "V3_Composite"])
    if not has_voices:
        print("\n  (V3 Story Cards: voice columns missing -- skipped)")
        return

    v3_melody = df["V3_Melody"].to_numpy(dtype=float)
    v3_harmony = df["V3_Harmony"].to_numpy(dtype=float)
    v3_bass = df["V3_Bass"].to_numpy(dtype=float)
    v3_rhythm = df["V3_Rhythm"].to_numpy(dtype=float)
    v3_composite = df["V3_Composite"].to_numpy(dtype=float)
    teams_arr = df["Team"].astype(str).to_numpy()

    print("\n" + "=" * 60)
    print("STORY CARDS - V3 HARMONY ENGINE")
    print("=" * 60)

    for li, lineup in enumerate(lineups, start=1):
        players = [str(p) for p in lineup.get("players", [])]
        arch_label = lineup.get("archetype", "")
        arch_str = f" [{arch_label}]" if arch_label else ""
        print(f"\n  LINEUP #{li}{arch_str}")
        print(f"   {'Player':<24} {'Team':>4}  {'M':>5} {'H':>5} {'B':>5} {'R':>5}  {'Comp':>5}  Class")
        print(f"   {'-'*70}")

        crescendo_plays = []
        team_list = []

        for pname in players:
            idx = name_to_idx.get(pname)
            if idx is None:
                print(f"   {pname:<24} (data unavailable)")
                continue
            m = float(v3_melody[idx])
            h = float(v3_harmony[idx])
            b = float(v3_bass[idx])
            r = float(v3_rhythm[idx])
            comp = float(v3_composite[idx])
            team = str(teams_arr[idx])
            team_list.append(team)

            # Classify
            crescendo = (m > 1.05) and (h > 1.05) and (r > 1.05)
            dissonance = ((m > 1.10) and (h < 0.90)) or ((m < 0.90) and (h > 1.10))
            if crescendo:
                icon = "CRESCENDO"
                crescendo_plays.append(pname)
            elif dissonance:
                icon = "DISSONANCE"
            else:
                icon = ""

            print(f"   {pname:<24} ({team:>3})  "
                  f"{m:>5.2f} {h:>5.2f} {b:>5.2f} {r:>5.2f}  {comp:>5.2f}x  {icon}")

        # Lineup narrative
        if team_list:
            from collections import Counter as _Counter
            tc = _Counter(team_list).most_common(3)
            stack_str = "-".join(str(cnt) for _, cnt in tc[:2])
            primary = tc[0][0] if tc else "?"
            secondary = tc[1][0] if len(tc) > 1 else ""
            stack_label = f"{stack_str} stack ({primary}"
            if secondary:
                stack_label += f" + {secondary}"
            stack_label += ")"
            print(f"   Narrative: {stack_label}")
            if crescendo_plays:
                print(f"   Top crescendo: {', '.join(crescendo_plays[:3])}")
            print(f"   GPP Score: {lineup.get('gpp_score', 0.0):.2f} | "
                  f"Proj: {lineup.get('projected', 0.0):.1f} | "
                  f"Salary: ${lineup.get('salary', 0):,}")

    print("\n" + "=" * 60)

def print_lineups(lineups: Sequence[Dict[str, object]]) -> None:
    print("\n=== PHASE 9: Recommended Lineups ===")
    if not lineups:
        print("No lineups met all constraints.")
        return

    for idx, lineup in enumerate(lineups, start=1):
        players = ", ".join(lineup["players"])  # type: ignore[index]
        arch_label = lineup.get("archetype", "")
        arch_str = f" [{arch_label}]" if arch_label else ""
        print(f"\nLINEUP #{idx}{arch_str} - GPP Score: {lineup['gpp_score']:.2f}")
        print(f"  {players}")
        print(f"\n  Salary: ${lineup['salary']:,}")
        print(f"  Projected: {lineup['projected']:.1f} pts")
        print(f"  P(>300): {lineup['p_gt_300']:.2f}%")
        print(f"  P(>350): {lineup['p_gt_350']:.2f}%")
        print(f"  Stack: {lineup['stack']}")




def _col(df: pd.DataFrame, key: str, default: float = 0.0) -> np.ndarray:
    if key in df.columns:
        return pd.to_numeric(df[key], errors="coerce").fillna(default).to_numpy(dtype=float)
    return np.full(len(df), default, dtype=float)


def _v3_mult(raw: np.ndarray, scale: float = 1.0, lo: float = 0.8, hi: float = 1.2) -> np.ndarray:
    z = np.tanh(np.clip(raw / max(scale, 1e-6), -4.0, 4.0))
    return np.clip(1.0 + (0.2 * z), lo, hi)



# =============================================================================
# V3 HARMONY ENGINE — Voice Functions (Phase A Lane Extraction)
# =============================================================================

def compute_voice_melody(cascade_bonus: np.ndarray,
                         env_ceil_adj: np.ndarray,
                         stack_target_bonus: np.ndarray,
                         vegas_ou: np.ndarray = None,
                         team_implied: np.ndarray = None) -> np.ndarray:
    """Opportunity voice [0.80, 1.20].

    Answers: WHY does this player have upside TONIGHT?
    Inputs: Injury cascade + Game environment + Stack target affinity.
    Phase B: upgrades env_mult with real Vegas O/U + team implied totals.
    """
    # Cascade: normalize FP-additive to multiplier (20 FP ≈ full 1.15)
    cascade_mult = np.clip(1.0 + cascade_bonus / 20.0, 0.90, 1.15)

    # Phase B Signal 2: Vegas O/U replaces projection-based env estimate
    if vegas_ou is not None:
        has_vegas = vegas_ou > 0
        env_mult = np.ones(len(cascade_bonus), dtype=float)
        # Real O/U for players with Vegas data (225 = baseline NBA total)
        env_mult[has_vegas] = np.clip(
            1.0 + (vegas_ou[has_vegas] - 225) / 400.0, 0.95, 1.05
        )
        # Fallback to projection-based estimate for players without Vegas data
        env_mult[~has_vegas] = np.clip(
            1.0 + env_ceil_adj[~has_vegas] / 10.0, 0.90, 1.10
        )
    else:
        env_mult = np.clip(1.0 + env_ceil_adj / 10.0, 0.90, 1.10)

    # Team implied total: team-level scoring environment (112 = baseline half-total)
    if team_implied is not None:
        has_implied = team_implied > 0
        impl_mult = np.ones(len(cascade_bonus), dtype=float)
        impl_mult[has_implied] = np.clip(
            1.0 + (team_implied[has_implied] - 112) / 400.0, 0.95, 1.05
        )
    else:
        impl_mult = np.ones(len(cascade_bonus), dtype=float)

    # Stack target: already a multiplier, clip to range
    stack_mult = np.clip(stack_target_bonus, 0.95, 1.10)
    raw = cascade_mult * env_mult * impl_mult * stack_mult
    return np.clip(raw, 0.80, 1.20)


def compute_voice_harmony(floor_reliability: np.ndarray,
                          pac_edge: np.ndarray,
                          sieve_bonus: np.ndarray,
                          l5_fppg: np.ndarray = None,
                          projected: np.ndarray = None,
                          pace_diff: np.ndarray = None):
    """Confidence voice [0.80, 1.20].

    Answers: Does the DATA confirm this opportunity?
    floor_reliability is SINGLE-HOMED here — removed from Leverage additive stack
    and from sampling floor_mult in v3 mode.
    Phase B: adds L5 momentum + pace differential signals.
    Returns: (voice_array, l5_ratio_array)
    """
    # Floor reliability: single-homed (not in Leverage or sampling when v3)
    floor_mult = np.clip(1.0 + 0.10 * floor_reliability, 0.95, 1.10)
    # PAC edge: normalize to multiplier (15 FP ≈ full 1.10)
    pac_mult = np.clip(1.0 + pac_edge / 15.0, 0.90, 1.10)
    # Defensive sieve: normalize to multiplier (8 FP ≈ full 1.10)
    sieve_mult = np.clip(1.0 + sieve_bonus / 8.0, 0.95, 1.10)

    # Phase B Signal 1: L5 Momentum -- hot and ice both beat normal
    if l5_fppg is not None and projected is not None:
        l5_ratio = l5_fppg / np.clip(projected, 1.0, None)
        momentum_mult = np.ones_like(l5_ratio)
        hot = l5_ratio > 1.3
        ice = l5_ratio < 0.7
        normal = (l5_ratio >= 0.9) & (l5_ratio <= 1.1)
        momentum_mult[hot] = 1.10
        momentum_mult[ice] = 1.05
        momentum_mult[normal] = 0.98
    else:
        momentum_mult = np.ones(len(floor_reliability), dtype=float)
        l5_ratio = np.ones(len(floor_reliability), dtype=float)

    # Phase B Signal 3: Pace-Down Contrarian -- concentrated possessions = leverage
    if pace_diff is not None:
        pace_mult = np.ones_like(pace_diff)
        pace_down = pace_diff < -5.0
        pace_up = pace_diff > 5.0
        pace_mult[pace_down] = 1.02
        pace_mult[pace_up] = 1.01
    else:
        pace_mult = np.ones(len(floor_reliability), dtype=float)

    raw = floor_mult * pac_mult * sieve_mult * momentum_mult * pace_mult
    return np.clip(raw, 0.80, 1.20), l5_ratio


def compute_voice_bass(dnp_mask: np.ndarray,
                       rotation_risk: np.ndarray,
                       recency_soft: np.ndarray,
                       recency_hard: np.ndarray,
                       q_mask: Optional[np.ndarray],
                       garbage_trap: Optional[np.ndarray]) -> np.ndarray:
    """Risk voice [0.00, 1.00].

    Answers: Is this structurally sound?
    Can KILL a play (0.0). Never amplifies.
    """
    n = len(dnp_mask)
    bass = np.ones(n, dtype=float)
    # Hard kills — DNP, recency hard gate
    bass[dnp_mask] = 0.0
    bass[recency_hard] = 0.0
    # Q-status: 0.5x (significant downweight, not a kill)
    if q_mask is not None:
        bass[q_mask] = np.where(bass[q_mask] > 0.0, bass[q_mask] * 0.5, 0.0)
    # Rotation risk: 0.85x
    bass[rotation_risk] = np.where(bass[rotation_risk] > 0.0, bass[rotation_risk] * 0.85, 0.0)
    # Recency soft: 0.7x
    bass[recency_soft] = np.where(bass[recency_soft] > 0.0, bass[recency_soft] * 0.7, 0.0)
    # Garbage trap: 0.7x penalty (conditional — full in all Phase A games)
    if garbage_trap is not None:
        bass[garbage_trap] = np.where(bass[garbage_trap] > 0.0, bass[garbage_trap] * 0.7, 0.0)
    return np.clip(bass, 0.0, 1.0)


def compute_voice_rhythm(own_leverage: np.ndarray,
                         salaries: np.ndarray,
                         projected: np.ndarray,
                         surprise_bonus: np.ndarray,
                         gpp_strength: float) -> np.ndarray:
    """Leverage voice [0.50, 2.00].

    Answers: Does the field misprice this outcome?
    SurpriseBonus is SINGLE-HOMED here — removed from Leverage additive stack
    and from surprise_mult in scoring in v3 mode.
    """
    # Ownership leverage: normalize to multiplier (8 FP ≈ full 1.40)
    own_mult = np.clip(1.0 + own_leverage / 8.0, 0.70, 1.40)
    # Salary efficiency: FP per $1K
    eff = projected / np.clip(salaries / 1000.0, 1.0, None)
    eff_mult = np.clip(1.0 + (eff - 4.5) / 20.0, 0.90, 1.10)
    # Surprise: single-homed (not in Leverage additive stack when v3)
    surprise_mult = np.clip(1.0 + surprise_bonus / 3.0, 0.90, 1.15)
    raw = own_mult * eff_mult * surprise_mult
    return np.clip(raw, 0.50, 2.00)


def conduct_voices(melody: np.ndarray,
                   harmony: np.ndarray,
                   bass: np.ndarray,
                   rhythm: np.ndarray,
                   has_cascade: np.ndarray,
                   proj_own: np.ndarray,
                   l5_ratio: np.ndarray = None) -> np.ndarray:
    """Conductor: resolve conflicts between voices, return composite multiplier.

    Rule 1: Bass=0 kills via multiplication (no override needed).
    Rule 2: Strong melody + chalk penalty → soften rhythm penalty (floor 0.90).
    Rule 3: Melody/Harmony dissonance → dampen both toward neutral.
    Rule 4 (Phase B): Cascade without momentum confirmation → dampen melody 60%.
    """
    # Work on copies to avoid mutating inputs
    melody_adj = melody.copy()
    harmony_adj = harmony.copy()
    rhythm_adj = rhythm.copy()

    # Rule 2: Strong melody + chalk penalty → soften rhythm downside
    strong_melody = melody > 1.10
    chalk_penalized = rhythm < 0.95
    soften = strong_melody & chalk_penalized
    rhythm_adj[soften] = np.maximum(rhythm[soften], 0.90)

    # Rule 3: Melody/Harmony dissonance → dampen both toward 1.0
    dissonance = (
        ((melody > 1.10) & (harmony < 0.90)) |
        ((melody < 0.90) & (harmony > 1.10))
    )
    melody_adj[dissonance] = 1.0 + (melody[dissonance] - 1.0) * 0.5
    harmony_adj[dissonance] = 1.0 + (harmony[dissonance] - 1.0) * 0.5

    # Rule 4 (Phase B active): Cascade + normal momentum → dampen melody to 60% effect
    # Normal momentum = L5 ratio 0.9-1.1 (neither hot nor ice)
    if l5_ratio is not None:
        has_cascade_flag = has_cascade.astype(bool)
        l5_neutral = (l5_ratio >= 0.9) & (l5_ratio <= 1.1)
        unconfirmed = has_cascade_flag & l5_neutral
        melody_adj[unconfirmed] = 1.0 + (melody[unconfirmed] - 1.0) * 0.6

    composite = melody_adj * harmony_adj * bass * rhythm_adj
    return composite


def compute_v3_voice_shadow(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[Dict[str, object]]]:
    """Compute non-blocking v3 voice lanes + conflict logs.

    Shadow-only: does NOT affect lineup selection in Phase A.
    """
    out = df.copy()

    projected = _col(out, "Projected")
    proj_own = _col(out, "ProjOwn")
    optimal = _col(out, "OptimalPct")
    own_lev = _col(out, "OwnershipLeverage")
    surprise = _col(out, "SurpriseBonus")
    pac = _col(out, "PACEdge")
    sieve = _col(out, "SieveBonus")
    cascade = _col(out, "CascadeBonus")
    env = _col(out, "EnvCeilAdj")
    floor_rel = _col(out, "FloorReliability")
    stack_bonus = _col(out, "StackTargetBonus", default=1.0)

    dnp = _col(out, "DNPHardFilter")
    l5_min = _col(out, "L5_Minutes")
    days_since = _col(out, "DaysSinceLastGame")

    rotation_risk = ((l5_min >= 8.0) & (l5_min < 14.0)).astype(float)
    recency_soft = ((days_since > 7.0) & (days_since <= 14.0)).astype(float)

    # Voice raws (bounded in transform step)
    proj_std = max(float(np.std(projected)), 1.0)
    melody_raw = (
        0.35 * cascade
        + 0.25 * env
        + 0.20 * ((stack_bonus - 1.0) * 10.0)
        + 0.20 * ((projected - projected.mean()) / proj_std)
    )

    harmony_raw = (
        0.45 * pac
        + 0.35 * sieve
        + 0.20 * ((floor_rel - 0.5) * 4.0)
    )

    bass_raw = (
        -1.20 * dnp
        -0.60 * rotation_risk
        -0.50 * recency_soft
        +0.20 * floor_rel
    )

    rhythm_raw = (
        0.45 * own_lev
        + 0.35 * surprise
        + 0.20 * ((optimal - proj_own) / 10.0)
    )

    m_mel = _v3_mult(melody_raw, scale=2.0)
    m_har = _v3_mult(harmony_raw, scale=2.0)
    m_bas = _v3_mult(bass_raw, scale=2.0)
    m_rhy = _v3_mult(rhythm_raw, scale=2.0)

    score_shadow = projected * m_mel * m_har * m_bas * m_rhy
    boost_pct = ((score_shadow / np.clip(projected, 1e-6, None)) - 1.0) * 100.0

    out["V3_MelodyMult"] = m_mel
    out["V3_HarmonyMult"] = m_har
    out["V3_BassMult"] = m_bas
    out["V3_RhythmMult"] = m_rhy
    out["V3_ShadowScore"] = score_shadow
    out["V3_ShadowBoostPct"] = boost_pct

    conflicts: List[Dict[str, object]] = []
    names = out["Name"].astype(str).tolist()
    for i, n in enumerate(names):
        reasons = []
        if m_mel[i] > 1.08 and m_bas[i] < 0.95:
            reasons.append("story_up_vs_safety_down")
        if m_rhy[i] > 1.08 and m_har[i] < 0.95:
            reasons.append("market_up_vs_confirmation_down")
        if m_mel[i] > 1.08 and m_har[i] < 0.95:
            reasons.append("opportunity_without_confirmation")
        if reasons:
            conflicts.append({
                "name": n,
                "reasons": reasons,
                "melody": float(m_mel[i]),
                "harmony": float(m_har[i]),
                "bass": float(m_bas[i]),
                "rhythm": float(m_rhy[i]),
            })

    return out, conflicts


def _top_voice_reason(row: pd.Series) -> str:
    pairs = {
        "melody": float(row.get("V3_MelodyMult", 1.0)),
        "harmony": float(row.get("V3_HarmonyMult", 1.0)),
        "bass": float(row.get("V3_BassMult", 1.0)),
        "rhythm": float(row.get("V3_RhythmMult", 1.0)),
    }
    lane = max(pairs, key=pairs.get)
    return f"{lane}+ ({pairs[lane]:.2f}x)"


def build_story_cards(
    lineups: Sequence[Dict[str, object]],
    df: pd.DataFrame,
    conflicts: Sequence[Dict[str, object]],
) -> List[Dict[str, object]]:
    if not lineups:
        return []

    c_lookup = {str(c.get("name")): c.get("reasons", []) for c in conflicts}
    idx = {str(r["Name"]): r for _, r in df.iterrows()}
    cards: List[Dict[str, object]] = []

    for li, lu in enumerate(lineups, start=1):
        players = [str(p) for p in lu.get("players", [])]
        rows = [idx[p] for p in players if p in idx]
        if not rows:
            continue

        melody_avg = float(np.mean([float(r.get("V3_MelodyMult", 1.0)) for r in rows]))
        harmony_avg = float(np.mean([float(r.get("V3_HarmonyMult", 1.0)) for r in rows]))
        bass_avg = float(np.mean([float(r.get("V3_BassMult", 1.0)) for r in rows]))
        rhythm_avg = float(np.mean([float(r.get("V3_RhythmMult", 1.0)) for r in rows]))

        ranked = sorted(
            rows,
            key=lambda r: float(r.get("V3_ShadowBoostPct", 0.0)),
            reverse=True,
        )[:3]
        top_drivers = []
        for r in ranked:
            _l5r = float(r.get("L5_Ratio", 1.0))
            _vou = float(r.get("VegasOU", 0.0))
            _pdiff = float(r.get("PaceDiff", 0.0))
            _l5_label = ("hot" if _l5r > 1.3 else ("ice" if _l5r < 0.7 else "normal"))
            _pace_label = ("down" if _pdiff < -5.0 else ("up" if _pdiff > 5.0 else "neutral"))
            top_drivers.append({
                "name": str(r["Name"]),
                "boost_pct": round(float(r.get("V3_ShadowBoostPct", 0.0)), 2),
                "reason": _top_voice_reason(r),
                "conflicts": c_lookup.get(str(r["Name"]), []),
                "l5_ratio": round(_l5r, 3),
                "l5_momentum": _l5_label,
                "vegas_ou": round(_vou, 1) if _vou > 0 else None,
                "pace_context": _pace_label,
            })

        cards.append(
            {
                "lineup_index": li,
                "archetype": lu.get("archetype", ""),
                "lane_multipliers": {
                    "melody": round(melody_avg, 3),
                    "harmony": round(harmony_avg, 3),
                    "bass": round(bass_avg, 3),
                    "rhythm": round(rhythm_avg, 3),
                },
                "top_drivers": top_drivers,
                "conflict_count": int(sum(1 for p in players if c_lookup.get(p))),
            }
        )

    return cards


def save_artifacts(
    df: pd.DataFrame,
    lineups: Sequence[Dict[str, object]],
    leverage_plays: Sequence[Dict[str, float]],
    chalk_traps: Sequence[Dict[str, float]],
    slate_type: str,
    game_env: Dict[str, Dict[str, object]],
    sim_count: int,
    story_cards: Optional[Sequence[Dict[str, object]]] = None,
    conflict_logs: Optional[Sequence[Dict[str, object]]] = None,
    artifact_dir: Optional[Path] = None,
    slate_path: str = "",
    db_path: str = "",
) -> Tuple[Path, Path]:
    print("\n=== PHASE 10: Save Artifacts ===")
    artifact_dir = artifact_dir or (FRAMEWORK_ROOT / "data" / "artifacts")
    artifact_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    dated_path = artifact_dir / f"sim_cards_{timestamp}.json"
    latest_path = artifact_dir / "latest_research.json"

    player_cards = []
    for _, r in df.iterrows():
        trust_reasons = r.get("TrustPenaltyReasons", [])
        if not isinstance(trust_reasons, list):
            trust_reasons = [str(trust_reasons)] if str(trust_reasons).strip() else []
        participation_trust = dict(r.get("ParticipationTrustObj") or _parse_participation_trust(r.get("ParticipationTrust")))
        trust_fragile = bool(r.get("TrustFragile", False))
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
                "proj_own_raw": float(r.get("RawProjOwn", r["ProjOwn"])),
                "own_calib_ratio": float(r.get("OwnCalibRatio", 1.0)),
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
                "sources": {
                    "projection": str(r.get("ProjectionSource", "missing")).strip().lower() or "missing",
                    "ownership": str(r.get("OwnershipSource", "none")).strip().lower() or "none",
                    "status": str(r.get("StatusSource", "missing")).strip().lower() or "missing",
                    "minutes": str(r.get("MinutesSource", "missing")).strip().lower() or "missing",
                },
                "projection_fallback_flag": _boolish(r.get("ProjectionFallbackFlag", False)),
                "ownership_missing_flag": _boolish(r.get("OwnershipMissingFlag", False)),
                "status_fallback_flag": _boolish(r.get("StatusFallbackFlag", False)),
                "status": str(r.get("Status", "NONE")).strip().upper() or "NONE",
                "status_level": str(r.get("StatusLevel", "")).strip().upper(),
                "minutes_source": str(r.get("MinutesSource", "missing")).strip().lower() or "missing",
                "participationTrust": participation_trust,
                "trustFragile": trust_fragile,
                "trustPenaltyPoints": int(r.get("TrustPenaltyPoints", 0) or 0),
                "trustPenaltyReasons": [str(item) for item in trust_reasons if str(item).strip()],
                "trust_penalty_points": int(r.get("TrustPenaltyPoints", 0) or 0),
                "trust_penalty_reasons": [str(item) for item in trust_reasons if str(item).strip()],
                "trust_fragile": trust_fragile,
                "admission_reason": str(r.get("AdmissionReason", "normal")).strip().lower() or "normal",
                "exclusion_reason": str(r.get("ExclusionReason", "")).strip().lower() or None,
            }
        )

    payload = {
        "date": datetime.now().isoformat(timespec="seconds"),
        "slate_date": infer_slate_date_str(slate_path),
        "slate_path": str(slate_path or ""),
        "db_path": str(db_path or ""),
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
        "story_cards": list(story_cards or []),
        "v3_conflicts": list(conflict_logs or []),
        "field_filters": dict(df.attrs.get("field_filters") or {}),
        "trust_settings": dict(df.attrs.get("trust_settings") or {}),
        "participationTrustSummary": dict(df.attrs.get("participation_trust_summary") or {}),
    }
    annotate_payload_lineups(payload)
    payload["ghostPlayerWarnCount"] = safe_int(payload.get("participationTrustSummary", {}).get("ghostPlayerWarnCount"))
    payload["ghostPlayerExcludedCount"] = safe_int(payload.get("participationTrustSummary", {}).get("ghostPlayerExcludedCount"))
    payload["singleSourceCheapValueCount"] = safe_int(payload.get("participationTrustSummary", {}).get("singleSourceCheapValueCount"))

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

    # Resolve DB path once for this run (prevents /tmp path drift)
    if getattr(args, "db_path", ""):
        explicit = Path(str(args.db_path)).expanduser()
        if not explicit.exists():
            raise RuntimeError(f"Explicit --db-path does not exist: {explicit}")
    resolved_db_path = resolve_backtest_db_path(args.csv_path, getattr(args, "db_path", ""))
    os.environ[BACKTEST_DB_ENV] = str(resolved_db_path)
    is_backtest_replay = "backtest" in str(args.csv_path).lower()

    if resolved_db_path.exists():
        print(f"Backtest DB: {resolved_db_path}")
        try:
            import sqlite3
            con = sqlite3.connect(str(resolved_db_path), timeout=10)
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            need = {"backtest", "pac_data"}
            missing = sorted(list(need - tables))
            bcount = con.execute("SELECT COUNT(*) FROM backtest").fetchone()[0] if "backtest" in tables else 0
            pcount = con.execute("SELECT COUNT(*) FROM pac_data").fetchone()[0] if "pac_data" in tables else 0
            con.close()
            print(f"DB health: backtest={bcount:,}, pac_data={pcount:,}, injury_cascade={'yes' if 'injury_cascade' in tables else 'no'}")
            if missing and not is_backtest_replay:
                raise RuntimeError(f"Missing required DB tables for live run: {', '.join(missing)}")
        except Exception as e:
            if not is_backtest_replay:
                raise RuntimeError(f"Live run blocked: DB health check failed ({e})")
            print(f"⚠️  DB health warning (backtest replay mode): {e}")
    else:
        msg = f"Backtest DB not found at {resolved_db_path}"
        if not is_backtest_replay:
            raise RuntimeError(f"Live run blocked: {msg}")
        print(f"⚠️  {msg} — DB-driven signals will be degraded in replay")

    # Phase 0: Roster refresh + Slate coverage validation
    print("\n=== PHASE 0: Pre-Flight Checks ===")

    skip_preflight = bool(getattr(args, "skip_preflight", False) or is_backtest_replay)
    if skip_preflight:
        reason = "--skip-preflight" if getattr(args, "skip_preflight", False) else "backtest replay"
        print(f"  ℹ️  Skipping live pre-flight checks ({reason})")
    else:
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

    # Optional hard exclusions (late news / coaching decisions / manual fades)
    if getattr(args, "exclude_players", ""):
        raw_excludes = [x.strip() for x in str(args.exclude_players).split(",") if x.strip()]
        if raw_excludes:
            exclude_norm = {normalize_name(x).strip().lower() for x in raw_excludes}
            name_norm = df["Name"].astype(str).map(lambda x: normalize_name(x).strip().lower())
            mask_ex = name_norm.isin(exclude_norm)
            n_ex = int(mask_ex.sum())
            if n_ex > 0:
                ex_names = df.loc[mask_ex, "Name"].astype(str).tolist()
                print(f"  🚫 Manual Exclusions: removing {n_ex} players: {', '.join(ex_names)}")
                df = df.loc[~mask_ex].reset_index(drop=True)
            else:
                print("  ℹ️  Manual Exclusions: no matching names found in slate")

    game_count = int(df["GameKey"].nunique())
    if getattr(args, "ownership_calibration", True):
        model_path = Path(str(args.ownership_model)).expanduser()
        if model_path.exists():
            try:
                ownership_model = load_ownership_model(model_path)
                df, own_summary = apply_ownership_calibration(df, ownership_model, game_count)
                if own_summary.get("applied"):
                    validation = own_summary.get("validation", {})
                    source_bits = ", ".join(
                        f"{name}={count}"
                        for name, count in own_summary.get("sources", {}).items()
                    )
                    print(
                        "  🎯 Ownership Calibration: "
                        f"holdout MAE {validation.get('baseline_mae', 0.0):.3f}"
                        f" -> {validation.get('calibrated_mae', 0.0):.3f} "
                        f"({validation.get('improvement_pct', 0.0):+.2f}%)"
                    )
                    print(
                        "     "
                        f"mean own {own_summary.get('before_mean', 0.0):.2f}%"
                        f" -> {own_summary.get('after_mean', 0.0):.2f}%"
                        f" | sources: {source_bits or 'identity'}"
                    )
            except Exception as exc:
                print(f"  ⚠️  Ownership calibration skipped: {exc}")
        else:
            print(f"  ℹ️  Ownership calibration model not found at {model_path} — using raw ProjOwn")

    slate_type = detect_slate_type(game_count)
    max_team = int(args.max_team)
    if max_team <= 0:
        raise ValueError("--max-team must be > 0")
    if game_count >= 4 and max_team > 4:
        print("Slate is 4+ games; capping max-team concentration to 4.")
        max_team = 4

    print_slate_summary(df, slate_type)

    # Fix 3: Hard filter — exclude players below --min-player-salary
    min_player_salary = getattr(args, 'min_player_salary', 3500)
    if min_player_salary > 0:
        below_floor = df["Salary"] < min_player_salary
        n_below = int(below_floor.sum())
        if n_below > 0:
            below_names = df.loc[below_floor, "Name"].tolist()
            print(f"  💸 Salary Floor: excluding {n_below} players below ${min_player_salary:,}: {', '.join(str(n) for n in below_names)}")
            df = df[~below_floor].reset_index(drop=True)

    df, chalk_traps = apply_contextual_chalk_adjustment(df)
    print_chalk_adjustments(chalk_traps, len(df))

    game_env = summarize_game_environment(df)

    # Phase 3.5: Team dynamics — real correlations, game env, garbage traps
    df, team_dynamics = run_team_dynamics_phase(df, game_env, args.gpp_strength)

    # Phase 3.6: Surprise Score Engine — build empirical ceilings + per-player surprise scores
    _db_path = str(get_backtest_db_path())
    _surprise_table = build_surprise_table(_db_path)
    if _surprise_table:
        print(f"\n=== PHASE 3.6: Surprise Score Engine ===")
        print(f"  Loaded {len(_surprise_table)} archetype buckets from backtest DB")
        # 2B: Compute empirical ceilings (replaces LineStar ceiling for Monte Carlo)
        _cascade_bonus = df["CascadeBonus"].to_numpy(dtype=float) if "CascadeBonus" in df.columns else np.zeros(len(df))
        _hotcold_pct = df["HotCold_Pct"].to_numpy(dtype=float)
        _emp_ceilings = np.array([
            compute_empirical_ceiling(
                float(df["Projected"].iloc[i]),
                float(df["Ceiling"].iloc[i]),
                float(df["Salary"].iloc[i]),
                bool(_cascade_bonus[i] > 0),
                float(_hotcold_pct[i]),
                _surprise_table,
            )
            for i in range(len(df))
        ])
        df["EmpiricalCeiling"] = _emp_ceilings
        avg_boost = float((_emp_ceilings - df["Ceiling"].to_numpy(dtype=float)).mean())
        print(f"  Empirical ceiling avg boost: +{avg_boost:.1f} FP above LineStar")

        # 2C: Per-player surprise scores for lineup scoring
        _proj_own = df["ProjOwn"].to_numpy(dtype=float)
        _projected = df["Projected"].to_numpy(dtype=float)
        _surprise_scores = np.zeros(len(df), dtype=float)

        # Projection/L5 pricing-lag signal: load L5 averages from backtest DB
        _db_path = str(get_backtest_db_path())
        _l5_avgs = compute_l5_averages(list(df["Name"]), _db_path)

        # Phase 3.6b: L5 Minutes — rotation safety gate data
        _l5_mins = compute_l5_minutes(list(df["Name"]), _db_path)
        _l5_min_arr = np.array([
            _l5_mins.get(str(df["Name"].iloc[i]).strip().lower(), 0.0)
            for i in range(len(df))
        ], dtype=float)
        df["L5_Minutes"] = _l5_min_arr

        # Recency gate source metric (live slates only; skip historical backtest replay)
        _reference_slate_date = infer_slate_date(getattr(args, "csv_path", ""))
        if 'backtest' not in str(args.csv_path).lower():
            _days_since = compute_days_since_last_game(
                list(df["Name"]),
                _db_path,
                reference_date=_reference_slate_date,
            )
            _days_since_arr = np.array([
                _days_since.get(str(df["Name"].iloc[i]).strip().lower(), np.nan)
                for i in range(len(df))
            ], dtype=float)
            df["DaysSinceLastGame"] = _days_since_arr
        else:
            df["DaysSinceLastGame"] = np.full(len(df), np.nan, dtype=float)

        df = apply_trust_metadata(
            df,
            gpp_mode=str(args.mode).lower() == "gpp",
            trust_aware=bool(getattr(args, "trust_aware", False)),
        )

        for i in range(len(df)):
            _key = get_archetype_key(
                float(df["Salary"].iloc[i]),
                float(df["Ceiling"].iloc[i]),
                float(_projected[i]),
                bool(_cascade_bonus[i] > 0),
                float(_hotcold_pct[i]),
            )
            _s_rate, _s_mag, _ = _surprise_table.get(_key, (0.1, 5.0, 0))
            _uniqueness = max(0.5, 15.0 / max(float(_proj_own[i]), 0.5))
            _raw_surprise = _s_rate * _s_mag * _uniqueness

            # Projection/L5 pricing lag multiplier (LineStar lag signal)
            _player_name_norm = str(df["Name"].iloc[i]).strip().lower()
            _l5_avg = _l5_avgs.get(_player_name_norm, None)
            if _l5_avg is not None and _l5_avg > 0.1:
                _proj_l5_ratio = float(_projected[i]) / _l5_avg
                if _proj_l5_ratio < 0.70:
                    pricing_lag_mult = 1.40  # 40% boost — LineStar way behind
                elif _proj_l5_ratio < 0.85:
                    pricing_lag_mult = 1.20  # 20% boost — LineStar behind
                elif _proj_l5_ratio > 1.15:
                    pricing_lag_mult = 0.85  # 15% reduction — LineStar is ahead
                else:
                    pricing_lag_mult = 1.00  # neutral
            else:
                pricing_lag_mult = 1.00  # no L5 history — default neutral

            # Apply pricing lag multiplier to surprise score
            _surprise_scores[i] = _raw_surprise * pricing_lag_mult

        df["SurpriseScore"] = _surprise_scores
        # Convert raw surprise score into bounded FP-equivalent leverage bonus
        _s_norm = np.maximum(np.percentile(_surprise_scores, 75), 1e-6)
        df["SurpriseBonus"] = np.clip((_surprise_scores / _s_norm), 0.0, 2.0) * args.gpp_strength
        print(f"  Surprise scores: min={_surprise_scores.min():.2f} max={_surprise_scores.max():.2f} "
              f"mean={_surprise_scores.mean():.2f}")
        # Replace df Ceiling with empirical for Monte Carlo
        df["Ceiling"] = _emp_ceilings
    else:
        print("  ⚠️  Surprise table empty — DB not found, using LineStar ceilings")
        _surprise_scores = None
        df["SurpriseScore"] = np.zeros(len(df), dtype=float)
        df["SurpriseBonus"] = np.zeros(len(df), dtype=float)

    if "L5_Minutes" not in df.columns:
        _l5_mins = compute_l5_minutes(list(df["Name"]), _db_path)
        df["L5_Minutes"] = np.array([
            _l5_mins.get(str(df["Name"].iloc[i]).strip().lower(), 0.0)
            for i in range(len(df))
        ], dtype=float)
    if "DaysSinceLastGame" not in df.columns:
        _reference_slate_date = infer_slate_date(getattr(args, "csv_path", ""))
        if 'backtest' not in str(args.csv_path).lower():
            _days_since = compute_days_since_last_game(
                list(df["Name"]),
                _db_path,
                reference_date=_reference_slate_date,
            )
            df["DaysSinceLastGame"] = np.array([
                _days_since.get(str(df["Name"].iloc[i]).strip().lower(), np.nan)
                for i in range(len(df))
            ], dtype=float)
        else:
            df["DaysSinceLastGame"] = np.full(len(df), np.nan, dtype=float)

    if "TrustPenaltyPoints" not in df.columns:
        df = apply_trust_metadata(
            df,
            gpp_mode=str(args.mode).lower() == "gpp",
            trust_aware=bool(getattr(args, "trust_aware", False)),
        )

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
    dnp_hard_filter = (
        (df["HotCold_Flag"].to_numpy(dtype=str) == "cold")
        & (df["HotCold_Pct"].to_numpy(dtype=float) <= -40.0)
    )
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

    # Garbage time trap penalty: reduce leverage weight by 50% (1B: conditional, not full suppress).
    # This prevents the Queta problem — player stays available for lineup construction,
    # ceiling access is intact, but leverage bonus is halved.
    # P4: Conditional garbage trap — halved for #1 stack target team in shootout/high games
    _gt_base = np.where(df["GarbageTrap"].to_numpy(), -1.5 * args.gpp_strength, 0.0)
    _st = team_dynamics.get('stack_targets', {})
    if _st:
        _st_sorted = sorted(_st.items(), key=lambda x: x[1]['stack_score'], reverse=True)
        _top_t = _st_sorted[0][0] if _st_sorted else None
        _top_env = _st_sorted[0][1].get('environment', '') if _st_sorted else ''
        if _top_t and _top_env in ('shootout', 'high'):
            _on_t = (df["Team"].to_numpy(dtype=str) == _top_t)
            _gt_mult = np.where(_on_t, 0.5, 1.0)
            _gt_base = _gt_base * _gt_mult
            _n = int((_on_t & df["GarbageTrap"].to_numpy()).sum())
            if _n > 0:
                print(f"  🎯 Garbage trap softened for {_n} {_top_t} player(s) in {_top_env} game")
    garbage_penalty = _gt_base
    
    # Game environment ceiling adjustment
    env_adj = df["EnvCeilAdj"].to_numpy(dtype=float) if "EnvCeilAdj" in df.columns else np.zeros(len(df))
    
    # Injury cascade bonus
    cascade = df["CascadeBonus"].to_numpy(dtype=float) if "CascadeBonus" in df.columns else np.zeros(len(df))
    
    # Defensive sieve bonus
    sieve = df["SieveBonus"].to_numpy(dtype=float) if "SieveBonus" in df.columns else np.zeros(len(df))
    
    if np.any(dnp_hard_filter):
        outcomes[:, dnp_hard_filter] = 0.0
        optimal_pct[dnp_hard_filter] = 0.0

    df["GarbagePenalty"] = garbage_penalty
    df["DNPHardFilter"] = dnp_hard_filter
    df["Leverage"] = (
        (df["OptimalPct"] - df["ProjOwn"])
        + (18.0 * floor_reliability)
        + own_leverage
        + pac_edge
        + garbage_penalty
        + env_adj
        + cascade
        + sieve
        + df["SurpriseBonus"]
    )
    df["FloorReliability"] = floor_reliability
    df["OwnEV"] = df["Leverage"] * df["Projected"]

    # V3 Harmony Engine: compute voice columns + replace Leverage when --v3
    if getattr(args, "v3", False):
        _n = len(df)
        _hcf = df["HotCold_Flag"].to_numpy(dtype=str)
        _hcp = df["HotCold_Pct"].to_numpy(dtype=float)
        # Bass: DNP mask (same logic as Phase 8)
        _dnp_v3 = (_hcp <= -40.0)
        if "L5_Minutes" in df.columns:
            _l5m = df["L5_Minutes"].to_numpy(dtype=float)
            _rot_excl = (_l5m < 8.0) & (_l5m > 0.0)
            _rot_risk = (_l5m >= 8.0) & (_l5m < 14.0)
            _dnp_v3 = _dnp_v3 | _rot_excl
        else:
            _rot_risk = np.zeros(_n, dtype=bool)
        if "DaysSinceLastGame" in df.columns:
            _dslg = df["DaysSinceLastGame"].to_numpy(dtype=float)
            _valid_d = ~np.isnan(_dslg)
            _rec_hard = _valid_d & (_dslg > 14.0)
            _rec_soft = _valid_d & (_dslg > 7.0) & (_dslg <= 14.0)
            _dnp_v3 = _dnp_v3 | _rec_hard
        else:
            _rec_hard = np.zeros(_n, dtype=bool)
            _rec_soft = np.zeros(_n, dtype=bool)
        if "Status" in df.columns:
            _q_st = df["Status"].to_numpy(dtype=str)
            _q_msk = np.isin(_q_st, ["Q", "GTD", "QUESTIONABLE"])
        else:
            _q_msk = None
        _garb = df["GarbageTrap"].to_numpy(dtype=bool) if "GarbageTrap" in df.columns else None
        _stk = df["StackTargetBonus"].to_numpy(dtype=float) if "StackTargetBonus" in df.columns else np.ones(_n, dtype=float)

        # Phase B: load matchup signals (L5 FPPG + pace diff) and Vegas environment
        _db_path_v3 = str(get_backtest_db_path())
        _slate_date_v3 = infer_slate_date_str(getattr(args, "csv_path", ""))

        _matchup_sigs = load_matchup_signals(list(df["Name"]), _db_path_v3, _slate_date_v3)
        _vegas_env = load_vegas_environment(_db_path_v3, _slate_date_v3)

        # Build L5_FPPG column (default to projected = neutral ratio 1.0)
        _proj_arr = df["Projected"].to_numpy(dtype=float)
        _l5_fppg_arr = np.array([
            _matchup_sigs.get(str(df["Name"].iloc[i]).strip().lower(), {}).get("l5_fppg", None)
            for i in range(_n)
        ], dtype=object)
        _l5_fppg_arr = np.array([
            _proj_arr[i] if v is None else float(v)
            for i, v in enumerate(_l5_fppg_arr)
        ], dtype=float)

        # Build PaceDiff column (default 0 = neutral)
        _pace_diff_arr = np.array([
            _matchup_sigs.get(str(df["Name"].iloc[i]).strip().lower(), {}).get("pace_diff_pct", None)
            for i in range(_n)
        ], dtype=object)
        _pace_diff_arr = np.array([
            0.0 if v is None else float(v)
            for v in _pace_diff_arr
        ], dtype=float)

        # Build VegasOU and TeamImplied columns (default 0 = use fallback)
        _vegas_ou_arr = np.zeros(_n, dtype=float)
        _team_implied_arr = np.zeros(_n, dtype=float)
        if _vegas_env:
            _game_keys_arr = df["GameKey"].to_numpy(dtype=str)
            _team_arr = df["Team"].to_numpy(dtype=str) if "Team" in df.columns else None
            _home_team_arr = df["HomeTeam"].to_numpy(dtype=str) if "HomeTeam" in df.columns else None
            for _i in range(_n):
                _gk = str(_game_keys_arr[_i]).upper()
                if _gk in _vegas_env:
                    _ve = _vegas_env[_gk]
                    _vegas_ou_arr[_i] = _ve["ou"]
                    if _home_team_arr is not None and _team_arr is not None:
                        if str(_team_arr[_i]).upper() == str(_home_team_arr[_i]).upper():
                            _team_implied_arr[_i] = _ve["home_implied"]
                        else:
                            _team_implied_arr[_i] = _ve["away_implied"]
                    else:
                        _team_implied_arr[_i] = (
                            (_ve["home_implied"] + _ve["away_implied"]) / 2.0
                            if _ve["home_implied"] > 0 and _ve["away_implied"] > 0
                            else 0.0
                        )

        df["L5_FPPG"] = _l5_fppg_arr
        df["PaceDiff"] = _pace_diff_arr
        df["VegasOU"] = _vegas_ou_arr
        df["TeamImplied"] = _team_implied_arr

        _has_matchup = int((_l5_fppg_arr != _proj_arr).sum())
        _has_vegas = int((_vegas_ou_arr > 0).sum())
        print(f"  Phase B signals: matchup={_has_matchup}/{_n} players, "
              f"vegas={_has_vegas}/{_n} players")

        df["V3_Melody"] = compute_voice_melody(
            cascade, env_adj, _stk,
            vegas_ou=_vegas_ou_arr,
            team_implied=_team_implied_arr,
        )
        df["V3_Harmony"], _l5_ratio_arr = compute_voice_harmony(
            floor_reliability, pac_edge, sieve,
            l5_fppg=_l5_fppg_arr,
            projected=_proj_arr,
            pace_diff=_pace_diff_arr,
        )
        df["L5_Ratio"] = _l5_ratio_arr
        df["V3_Bass"] = compute_voice_bass(_dnp_v3, _rot_risk, _rec_soft, _rec_hard, _q_msk, _garb)
        df["V3_Rhythm"] = compute_voice_rhythm(
            own_leverage,
            df["Salary"].to_numpy(dtype=float),
            df["Projected"].to_numpy(dtype=float),
            df["SurpriseBonus"].to_numpy(dtype=float),
            args.gpp_strength,
        )
        df["V3_Composite"] = conduct_voices(
            df["V3_Melody"].to_numpy(),
            df["V3_Harmony"].to_numpy(),
            df["V3_Bass"].to_numpy(),
            df["V3_Rhythm"].to_numpy(),
            cascade > 0,
            df["ProjOwn"].to_numpy(),
            l5_ratio=_l5_ratio_arr,
        )
        # V3 Leverage: single formula (OptimalPct - ProjOwn) × composite
        df["Leverage"] = (df["OptimalPct"] - df["ProjOwn"]) * df["V3_Composite"]
        df["OwnEV"] = df["Leverage"] * df["Projected"]
        print(
            f"  🎼 V3 Harmony Engine: voices computed "
            f"(M={df['V3_Melody'].mean():.3f} H={df['V3_Harmony'].mean():.3f} "
            f"B={df['V3_Bass'].mean():.3f} R={df['V3_Rhythm'].mean():.3f} "
            f"→ composite mean={df['V3_Composite'].mean():.3f})"
        )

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

    # Determine archetypes based on mode + strategy
    if args.mode == "cash":
        arch_list = [CASH_ARCHETYPE] * args.num_lineups
        print(f"\n  Mode: CASH — building {args.num_lineups} floor-first lineups")
    elif args.strategy == "single":
        # v1 behavior: all lineups use BARBELL (v1-exact), diversity from overlap filter
        v1_arch = BARBELL_ARCHETYPE
        arch_list = [v1_arch] * args.num_lineups
        print(f"\n  Mode: GPP | Strategy: SINGLE — {args.num_lineups} lineups, v1-style (best from one pool)")
    else:
        # Multi-archetype: cycle through for genuine diversity
        arch_list = []
        for i in range(args.num_lineups):
            arch_list.append(GPP_ARCHETYPES[i % len(GPP_ARCHETYPES)])
        arch_names = [a.label for a in arch_list]
        print(f"\n  Mode: GPP | Strategy: MULTI — archetypes: {', '.join(arch_names)}")

    # Stack target affinity: boost players on top-2 stack target teams
    # This ensures the lineup builder actually BUILDS stacks from the teams
    # that the game environment analysis identified as best
    stacks = team_dynamics.get('stack_targets', {})
    if stacks:
        sorted_targets = sorted(stacks.items(), key=lambda x: x[1]['stack_score'], reverse=True)
        top_teams = [t for t, _ in sorted_targets[:2]]
        stack_bonus = np.ones(len(df), dtype=float)
        for i, team in enumerate(df["Team"]):
            if str(team) == top_teams[0]:
                stack_bonus[i] = 1.12  # +12% for #1 stack target
            elif len(top_teams) > 1 and str(team) == top_teams[1]:
                stack_bonus[i] = 1.06  # +6% for #2 stack target
        df["StackTargetBonus"] = stack_bonus
        print(f"  Stack target affinity: {top_teams[0]} +12%, {top_teams[1] if len(top_teams) > 1 else 'N/A'} +6%")
    else:
        df["StackTargetBonus"] = np.ones(len(df), dtype=float)

    # Phase A scaffold: v3 lane/conductor shadow pass (non-blocking)
    v3_conflicts: List[Dict[str, object]] = []
    story_cards: List[Dict[str, object]] = []
    if getattr(args, "v3_shadow", True):
        df, v3_conflicts = compute_v3_voice_shadow(df)
        if len(df):
            print("\n=== V3 SHADOW: Voice Lanes ===")
            print(
                "  Lane means: "
                f"Melody={df['V3_MelodyMult'].mean():.3f} "
                f"Harmony={df['V3_HarmonyMult'].mean():.3f} "
                f"Bass={df['V3_BassMult'].mean():.3f} "
                f"Rhythm={df['V3_RhythmMult'].mean():.3f}"
            )
            if v3_conflicts:
                print(f"  Conductor conflicts logged: {len(v3_conflicts)}")


    # ── FABRIC: Game Script Adjustments ──
    _fabric_game_scripts = {}
    if getattr(args, "fabric", False):
        print("\n=== FABRIC: Game Script Analysis ===")
        import sqlite3 as _fb_sqlite
        _game_keys_col = "GameKey" if "GameKey" in df.columns else "Game"
        _game_keys_arr = df[_game_keys_col].to_numpy()
        _teams_arr = df["Team"].to_numpy()
        _sals_arr = df["Salary"].to_numpy(dtype=float)
        _projs_arr = df["Projected"].to_numpy(dtype=float)

        # Pull Vegas lines from game_environment DB
        _vegas = {}
        _home_teams = {}
        _db_path = resolve_backtest_db_path(args.csv_path, getattr(args, "db_path", ""))
        if _db_path.exists():
            try:
                _fdb = _fb_sqlite.connect(str(_db_path), timeout=5)
                _today_rows = _fdb.execute(
                    "SELECT game_key, vegas_over_under, vegas_line_home, home_team, away_team "
                    "FROM game_environment ORDER BY period_id DESC"
                ).fetchall()
                for gk, ou, spread, home, away in _today_rows:
                    if gk not in _vegas and ou and ou > 0:
                        _vegas[gk] = {"ou": float(ou), "spread": float(spread or 0), "home": home, "away": away}
                        _home_teams[home] = gk
                _fdb.close()
                print(f"  Vegas data: {len(_vegas)} games from DB")
            except Exception as _e:
                print(f"  ⚠️  Vegas DB read failed: {_e}")

        # Match games on slate to Vegas data
        _game_groups = {}
        for i in range(len(df)):
            gk_raw = str(_game_keys_arr[i]).strip()
            team = str(_teams_arr[i])
            if gk_raw not in _game_groups:
                _game_groups[gk_raw] = {"indices": [], "teams": set()}
            _game_groups[gk_raw]["indices"].append(i)
            _game_groups[gk_raw]["teams"].add(team)

        # Build spread/ou arrays
        _spread_arr = np.zeros(len(df), dtype=float)
        _ou_arr = np.full(len(df), 225.0)

        for gk_raw, gg in _game_groups.items():
            # Try to find Vegas match: "OKC @ NYK" -> "OKC@NYK"
            gk_clean = gk_raw.replace(" ", "")
            vegas = _vegas.get(gk_clean, None)
            if vegas is None:
                # Try reversed: "NYK@OKC"
                parts = gk_clean.split("@")
                if len(parts) == 2:
                    vegas = _vegas.get(f"{parts[1]}@{parts[0]}", None)
            if vegas:
                for idx in gg["indices"]:
                    _spread_arr[idx] = vegas["spread"]
                    _ou_arr[idx] = vegas["ou"]
                    _home_teams[vegas["home"]] = gk_raw
                scripts = game_script_probabilities(vegas["spread"], vegas["ou"])
                _fabric_game_scripts[gk_raw] = scripts
                teams_in = "+".join(sorted(gg["teams"]))
                print(f"  {gk_raw} ({teams_in}): spread={vegas['spread']:+.1f} O/U={vegas['ou']:.1f}")
                for s, p in scripts.items():
                    bar = "\u2588" * int(p * 30)
                    print(f"    {s:20s}: {p*100:>5.1f}% {bar}")
            else:
                print(f"  {gk_raw}: no Vegas data found")

        # Apply game script multipliers
        gs_mults = compute_game_script_multipliers(
            names=df["Name"].to_numpy(), teams=_teams_arr, salaries=_sals_arr,
            game_keys=_game_keys_arr, spreads=_spread_arr, over_unders=_ou_arr,
            home_teams=_home_teams,
        )
        orig_proj = df["Projected"].to_numpy(dtype=float).copy()
        df["Projected"] = orig_proj * gs_mults
        df["FabricMult"] = gs_mults
        deltas = gs_mults - 1.0
        top_boost = np.argsort(-deltas)[:5]
        top_cut = np.argsort(deltas)[:5]
        print(f"\n  Top boosts (bench in blowout-prone games):")
        for i in top_boost:
            if deltas[i] > 0.001:
                nm = str(df.iloc[i]["Name"])
                pr = float(df.iloc[i]["Projected"])
                print(f"    \u2b06\ufe0f  {nm:25s} {deltas[i]:>+5.1%} ({orig_proj[i]:.1f} \u2192 {pr:.1f})")
        print(f"  Top cuts (starters in blowout-prone games):")
        for i in top_cut:
            if deltas[i] < -0.001:
                nm = str(df.iloc[i]["Name"])
                pr = float(df.iloc[i]["Projected"])
                print(f"    \u2b07\ufe0f  {nm:25s} {deltas[i]:>+5.1%} ({orig_proj[i]:.1f} \u2192 {pr:.1f})")

    # Build all lineups from a shared candidate pool
    # Each archetype scores/filters the same pool differently
    lineups = build_gpp_lineups(
        df=df,
        outcomes=outcomes,
        assigner=assigner,
        num_lineups=args.num_lineups,
        salary_cap=args.salary_cap,
        min_salary=args.min_salary,
        max_team=max_team,
        rng=rng,
        candidate_count=20000,  # larger pool shared across archetypes
        archetypes=arch_list,
        surprise_score_arr=_surprise_scores,
        use_v3=getattr(args, "v3", False),
    )
    print_lineups(lineups)

    # ── FABRIC: Field Construction Analysis ──
    if getattr(args, "fabric", False) and lineups:
        print("\n  Simulating field constructions...")
        _field = simulate_field_from_df(df, n_sims=30000, salary_cap=args.salary_cap,
                                         min_salary=args.min_salary)
        print_fabric_analysis(lineups, _field, _fabric_game_scripts)

        # ── FABRIC: Edge Narrative Intelligence ──
        # Build games metadata from DB results for world state construction
        _games_meta = {}
        for gk_raw, gdata in _game_groups.items():
            gk_clean = gk_raw.replace(" ", "")
            if gk_clean in _vegas:
                v = _vegas[gk_clean]
                _games_meta[gk_raw] = {
                    "spread": v["spread"], "ou": v["ou"],
                    "home": v.get("home", ""), "away": v.get("away", ""),
                }
            else:
                parts = gk_clean.split("@")
                if len(parts) == 2:
                    rev = f"{parts[1]}@{parts[0]}"
                    if rev in _vegas:
                        v = _vegas[rev]
                        _games_meta[gk_raw] = {
                            "spread": v["spread"], "ou": v["ou"],
                            "home": v.get("home", ""), "away": v.get("away", ""),
                        }

        # Enrich lineups with field frequency data for coherence scoring
        if _field:
            n_valid = max(_field["valid_lineups"], 1)
            for lu in lineups:
                pf = {}
                for name in lu.get("players", []):
                    freq = _field["player_frequency"].get(name, 0) / n_valid * 100
                    pf[name] = round(freq, 1)
                lu["player_freqs"] = pf

        _game_count = len(_fabric_game_scripts)
        print_narrative_analysis(lineups, _fabric_game_scripts, _games_meta,
                                 _field, _game_count)
        save_narrative_to_memory(
            build_world_states(_fabric_game_scripts, _games_meta),
            lineups, _fabric_game_scripts,
            datetime.now().strftime("%Y-%m-%d"),
        )

    if getattr(args, "v3", False):
        print_v3_story_cards(lineups, df)

    if getattr(args, "v3_shadow", True):
        story_cards = build_story_cards(lineups, df, v3_conflicts)
        if story_cards:
            print(f"  Story cards generated: {len(story_cards)}")

    artifact_dir = Path(str(args.artifact_dir)).expanduser() if getattr(args, "artifact_dir", "") else None

    save_artifacts(
        df=df,
        lineups=lineups,
        leverage_plays=leverage_plays,
        chalk_traps=chalk_traps,
        slate_type=slate_type,
        game_env=game_env,
        sim_count=args.sims,
        story_cards=story_cards,
        conflict_logs=v3_conflicts,
        artifact_dir=artifact_dir,
        slate_path=str(args.csv_path),
        db_path=str(resolved_db_path),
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
