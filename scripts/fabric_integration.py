"""Fabric Layer Integration — wires game_script_model + field_simulator into gpp_auto.py

Adds:
  --fabric CLI flag
  compute_fabric_layer() — called after lineup generation
  game_script_projections() — adjusts projections before lineup building
"""
import numpy as np
from collections import Counter
from itertools import combinations
import math


# ── Game Script Probability Model ──────────────────────────────────────

NBA_MARGIN_SIGMA = 12.0

MINUTE_ADJUSTMENTS = {
    "blowout_fav": {"fav_starter": 0.82, "fav_bench": 1.45, "dog_starter": 0.88, "dog_bench": 1.30},
    "blowout_dog": {"fav_starter": 0.88, "fav_bench": 1.30, "dog_starter": 0.85, "dog_bench": 1.40},
    "competitive_high": {"fav_starter": 1.02, "fav_bench": 0.95, "dog_starter": 1.02, "dog_bench": 0.95},
    "competitive_low": {"fav_starter": 1.00, "fav_bench": 1.00, "dog_starter": 1.00, "dog_bench": 1.00},
}


def _norm_cdf(x, mu, sigma):
    return 0.5 * (1 + math.erf((x - mu) / (sigma * math.sqrt(2))))


def game_script_probabilities(spread: float, over_under: float) -> dict:
    """Compute P(blowout_fav/dog, competitive_high/low) from spread + O/U."""
    expected_margin = abs(spread)
    p_fav_blowout = 1 - _norm_cdf(15, expected_margin, NBA_MARGIN_SIGMA)
    p_dog_blowout = _norm_cdf(-10, expected_margin, NBA_MARGIN_SIGMA)
    p_competitive = max(0, 1 - p_fav_blowout - p_dog_blowout)
    ou_lean = np.clip((over_under - 220) / 40, -0.5, 0.5)
    p_comp_high = p_competitive * (0.5 + 0.1 * ou_lean)
    p_comp_low = p_competitive - p_comp_high
    return {
        "blowout_fav": round(p_fav_blowout, 4),
        "blowout_dog": round(p_dog_blowout, 4),
        "competitive_high": round(p_comp_high, 4),
        "competitive_low": round(p_comp_low, 4),
    }


def compute_game_script_multipliers(
    names: np.ndarray, teams: np.ndarray, salaries: np.ndarray,
    game_keys: np.ndarray, spreads: np.ndarray,
    over_unders: np.ndarray, home_teams: dict,
    starter_threshold: int = 5500,
) -> np.ndarray:
    """Compute per-player game-script adjustment multiplier.
    
    Returns array of multipliers (e.g., 0.95 for starters in blowout games,
    1.12 for bench in blowout games).
    """
    n = len(names)
    multipliers = np.ones(n, dtype=float)
    
    # Group by game
    games = {}
    for i in range(n):
        gk = str(game_keys[i])
        if gk not in games:
            games[gk] = {"indices": [], "spread": None, "ou": None}
        games[gk]["indices"].append(i)
    
    # Assign spread/ou per game
    for i in range(n):
        gk = str(game_keys[i])
        if spreads[i] is not None and games[gk]["spread"] is None:
            games[gk]["spread"] = float(spreads[i])
        if over_unders[i] is not None and games[gk]["ou"] is None:
            games[gk]["ou"] = float(over_unders[i])
    
    for gk, gdata in games.items():
        spread = gdata["spread"]
        ou = gdata["ou"]
        if spread is None or ou is None:
            continue
        
        scripts = game_script_probabilities(spread, ou)
        is_home_fav = spread < 0  # negative spread = home favored
        
        for idx in gdata["indices"]:
            team = str(teams[idx])
            sal = float(salaries[idx])
            is_starter = sal >= starter_threshold
            
            # Determine if this player's team is the favorite
            is_home = (team in home_teams and home_teams[team] == gk)
            is_fav = (is_home and is_home_fav) or (not is_home and not is_home_fav)
            
            weighted = 0.0
            for scenario, prob in scripts.items():
                adj = MINUTE_ADJUSTMENTS[scenario]
                if is_fav:
                    mult = adj["fav_starter"] if is_starter else adj["fav_bench"]
                else:
                    mult = adj["dog_starter"] if is_starter else adj["dog_bench"]
                weighted += prob * mult
            
            multipliers[idx] = weighted
    
    return multipliers


# ── Field Construction Simulator ──────────────────────────────────────

POSITION_SLOTS = {
    "PG": ["PG"], "SG": ["SG"], "SF": ["SF"], "PF": ["PF"], "C": ["C"],
    "G": ["PG", "SG"], "F": ["SF", "PF"],
    "UTIL": ["PG", "SG", "SF", "PF", "C"],
}
SLOT_ORDER = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL"]


def _fits_slot(positions, slot):
    allowed = POSITION_SLOTS.get(slot, [])
    return any(p in allowed for p in positions)


def _check_positions(players_data):
    """Greedy position assignment feasibility check."""
    slots = list(SLOT_ORDER)
    available = list(range(len(players_data)))
    for slot in slots:
        filled = False
        for i in available:
            if _fits_slot(players_data[i]["positions"], slot):
                available.remove(i)
                filled = True
                break
        if not filled:
            return False
    return True


def simulate_field_from_df(
    df,  # DataFrame with Name, Team, Position, Salary, ProjOwn columns
    n_sims: int = 20000,
    salary_cap: int = 50000,
    min_salary: int = 49000,
    seed: int = 42,
) -> dict:
    """Simulate opponent lineups from a DataFrame. Returns field analysis."""
    rng = np.random.RandomState(seed)
    
    players = []
    for _, row in df.iterrows():
        positions = [p.strip() for p in str(row["Position"]).split("/")]
        own = max(float(row.get("ProjOwn", 5.0)), 0.5)
        players.append({
            "name": str(row["Name"]),
            "team": str(row["Team"]),
            "positions": positions,
            "salary": int(row["Salary"]),
            "ownership": own,
            "fppg": float(row.get("Projected", 0)),
        })
    
    n = len(players)
    own_weights = np.array([p["ownership"] for p in players])
    own_probs = own_weights / own_weights.sum()
    salaries_arr = np.array([p["salary"] for p in players])
    
    # Stud indices ($8K+)
    stud_mask = salaries_arr >= 8000
    stud_indices = np.where(stud_mask)[0]
    if len(stud_indices) == 0:
        stud_indices = np.where(salaries_arr >= 6000)[0]
    stud_weights = own_weights[stud_indices]
    stud_probs = stud_weights / stud_weights.sum()
    
    player_freq = Counter()
    pair_freq = Counter()
    stack_freq = Counter()
    valid = 0
    
    for _ in range(n_sims):
        # Stud-first sampling
        stud_idx = rng.choice(stud_indices, p=stud_probs)
        stud_team = players[stud_idx]["team"]
        lineup_set = {stud_idx}
        
        # Add 1-2 teammates (stack)
        teammates = [i for i in range(n) if players[i]["team"] == stud_team and i != stud_idx]
        if teammates:
            tm_w = np.array([own_weights[i] for i in teammates])
            tm_p = tm_w / tm_w.sum()
            n_stack = 2 if rng.random() < 0.30 else 1
            n_stack = min(n_stack, len(teammates))
            for si in rng.choice(teammates, size=n_stack, replace=False, p=tm_p):
                lineup_set.add(si)
        
        # Fill remaining
        remaining = 8 - len(lineup_set)
        avail = [i for i in range(n) if i not in lineup_set]
        av_w = np.array([own_weights[i] for i in avail])
        av_p = av_w / av_w.sum()
        try:
            fills = rng.choice(avail, size=remaining, replace=False, p=av_p)
        except ValueError:
            continue
        for fi in fills:
            lineup_set.add(fi)
        
        indices = list(lineup_set)
        total_sal = salaries_arr[indices].sum()
        if total_sal > salary_cap or total_sal < min_salary:
            continue
        
        lineup_data = [players[i] for i in indices]
        if not _check_positions(lineup_data):
            continue
        
        teams_in = set(players[i]["team"] for i in indices)
        if len(teams_in) < 2:
            continue
        
        valid += 1
        for i in indices:
            player_freq[players[i]["name"]] += 1
        
        for i, j in combinations(indices, 2):
            pair = tuple(sorted([players[i]["name"], players[j]["name"]]))
            pair_freq[pair] += 1
        
        tc = Counter(players[i]["team"] for i in indices)
        for team, count in tc.items():
            if count >= 2:
                stack_freq[(team, count)] += 1
    
    return {
        "valid_lineups": valid,
        "player_frequency": dict(player_freq),
        "pair_frequency": dict(pair_freq.most_common(30)),
        "stack_frequency": dict(stack_freq),
    }


def score_lineup_construction(
    lineup_names: list,
    field_result: dict,
) -> dict:
    """Score a lineup's construction leverage against the simulated field."""
    n = max(field_result["valid_lineups"], 1)
    
    # Player-level field frequency
    player_freqs = []
    for name in lineup_names:
        freq = field_result["player_frequency"].get(name, 0) / n * 100
        player_freqs.append(freq)
    
    # Pair overlap
    pair_overlaps = []
    for p1, p2 in combinations(sorted(lineup_names), 2):
        pair = (p1, p2)
        count = field_result["pair_frequency"].get(pair, 0)
        pair_overlaps.append(count / n * 100)
    
    avg_player = float(np.mean(player_freqs))
    max_player = float(np.max(player_freqs))
    avg_pair = float(np.mean(pair_overlaps)) if pair_overlaps else 0
    max_pair = float(np.max(pair_overlaps)) if pair_overlaps else 0
    contrarian = sum(1 for f in player_freqs if f < 10)
    chalk = sum(1 for f in player_freqs if f > 30)
    
    # Construction uniqueness score: lower = more unique = better for GPP
    # Scale: 0-100 where 0 = perfectly unique, 100 = field clone
    uniqueness = min(100, avg_player * 1.5 + max_pair * 0.5)
    leverage_score = max(0, 100 - uniqueness)
    
    return {
        "avg_field_freq": round(avg_player, 1),
        "max_field_freq": round(max_player, 1),
        "avg_pair_overlap": round(avg_pair, 1),
        "max_pair_overlap": round(max_pair, 1),
        "contrarian_players": contrarian,
        "chalk_players": chalk,
        "leverage_score": round(leverage_score, 1),
        "player_freqs": {name: round(f, 1) for name, f in zip(lineup_names, player_freqs)},
    }


def print_fabric_analysis(lineups: list, field_result: dict, game_scripts: dict = None):
    """Print fabric analysis for all lineups."""
    print("\n" + "="*60)
    print("  🧵 FABRIC OF THE SLATE")
    print("="*60)
    
    n = max(field_result["valid_lineups"], 1)
    print(f"  Field simulated: {n:,} valid lineups")
    
    # Top field stacks
    sf = sorted(field_result["stack_frequency"].items(), key=lambda x: -x[1])
    if sf:
        print(f"\n  Field stacks:")
        for (team, size), count in sf[:5]:
            print(f"    {team} {size}-stack: {count/n*100:.1f}%")
    
    # Top field pairs
    pf = sorted(field_result["pair_frequency"].items(), key=lambda x: -x[1])
    if pf:
        print(f"\n  Top field pairs:")
        for pair, count in pf[:5]:
            print(f"    {pair[0]} + {pair[1]}: {count/n*100:.1f}%")
    
    # Per-lineup analysis
    for i, lu in enumerate(lineups):
        names = lu.get("players", [])
        if not names:
            continue
        
        cl = score_lineup_construction(names, field_result)
        arch = lu.get("archetype", "")
        
        print(f"\n  ── LINEUP #{i+1} ({arch}) ──")
        print(f"  Leverage Score: {cl['leverage_score']:.0f}/100 "
              f"({'🟢 UNIQUE' if cl['leverage_score'] > 70 else '🟡 MODERATE' if cl['leverage_score'] > 40 else '🔴 CHALK'})")
        print(f"  Avg Field Freq: {cl['avg_field_freq']:.1f}% | "
              f"Contrarian: {cl['contrarian_players']}/8 | Chalk: {cl['chalk_players']}/8")
        
        # Per-player breakdown
        for name, freq in cl["player_freqs"].items():
            icon = "🔥" if freq > 30 else "📊" if freq > 10 else "✅"
            print(f"    {icon} {name:25s}: {freq:>5.1f}% of field")
    
    # Game script section
    if game_scripts:
        print(f"\n  ── GAME SCRIPTS ──")
        for gk, scripts in game_scripts.items():
            print(f"  {gk}:")
            for s, p in scripts.items():
                bar = "█" * int(p * 40)
                print(f"    {s:20s}: {p*100:>5.1f}% {bar}")
    
    print("="*60)
