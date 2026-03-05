"""Field Construction Simulator — Phase D Sprint 2

Monte Carlo simulation of opponent lineup constructions.
Answers: "What does the field look like, and where are we different?"

Usage:
    from field_simulator import simulate_field, construction_leverage
"""
import numpy as np
from collections import Counter, defaultdict
from itertools import combinations

# DK Classic position mapping
POSITION_SLOTS = {
    "PG": ["PG"],
    "SG": ["SG"],
    "SF": ["SF"],
    "PF": ["PF"],
    "C":  ["C"],
    "G":  ["PG", "SG"],
    "F":  ["SF", "PF"],
    "UTIL": ["PG", "SG", "SF", "PF", "C"],
}

SLOT_ORDER = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL"]


def _player_fits_slot(player_positions: list, slot: str) -> bool:
    """Check if a player's positions allow them to fill a given slot."""
    allowed = POSITION_SLOTS.get(slot, [])
    return any(p in allowed for p in player_positions)


def simulate_field(
    players: list,
    n_sims: int = 10000,
    salary_cap: int = 50000,
    min_salary: int = 49000,
    seed: int = 42,
) -> dict:
    """Simulate N opponent lineups using ownership as sampling weights.
    
    Args:
        players: List of dicts with keys: name, team, salary, position, ownership
                 position is a string like "PG" or "SG/SF"
        n_sims: Number of opponent lineups to simulate
        salary_cap: Maximum salary
        min_salary: Minimum salary (to avoid unrealistic builds)
        seed: Random seed
    
    Returns:
        dict with:
            - player_frequency: {name: count out of n_sims}
            - pair_frequency: {(name1, name2): count}
            - stack_frequency: {(team, size): count}
            - construction_ownership: {frozenset(names): count}
            - field_lineups: list of lists (each is a lineup of player names)
    """
    rng = np.random.RandomState(seed)
    
    # Parse positions
    for p in players:
        p["positions"] = [pos.strip() for pos in p["position"].split("/")]
    
    # Ownership weights (normalize to probabilities)
    own = np.array([max(p.get("ownership", 5.0), 1.0) for p in players])
    own_probs = own / own.sum()
    
    salaries = np.array([p["salary"] for p in players])
    names = [p["name"] for p in players]
    teams = [p["team"] for p in players]
    
    player_freq = Counter()
    pair_freq = Counter()
    stack_freq = Counter()
    construction_freq = Counter()
    field_lineups = []
    valid_count = 0
    
    for _ in range(n_sims * 3):  # oversample to get enough valid
        if valid_count >= n_sims:
            break
        
        # Sample 8 players weighted by ownership
        indices = rng.choice(len(players), size=8, replace=False, p=own_probs)
        
        # Check salary constraint
        total_sal = salaries[indices].sum()
        if total_sal > salary_cap or total_sal < min_salary:
            continue
        
        # Check position feasibility (greedy assignment)
        lineup_players = [players[i] for i in indices]
        if not _check_position_feasibility(lineup_players):
            continue
        
        # Check min 2 teams
        lineup_teams = set(teams[i] for i in indices)
        if len(lineup_teams) < 2:
            continue
        
        # Valid lineup
        valid_count += 1
        lineup_names = tuple(sorted(names[i] for i in indices))
        
        for i in indices:
            player_freq[names[i]] += 1
        
        for i, j in combinations(indices, 2):
            pair = tuple(sorted([names[i], names[j]]))
            pair_freq[pair] += 1
        
        # Stack analysis
        team_counts = Counter(teams[i] for i in indices)
        for team, count in team_counts.items():
            if count >= 2:
                stack_freq[(team, count)] += 1
        
        construction_freq[lineup_names] += 1
        field_lineups.append([names[i] for i in indices])
    
    return {
        "valid_lineups": valid_count,
        "player_frequency": dict(player_freq),
        "pair_frequency": dict(pair_freq.most_common(50)),
        "stack_frequency": dict(stack_freq),
        "construction_frequency": dict(construction_freq.most_common(20)),
        "field_lineups": field_lineups,
    }


def _check_position_feasibility(lineup: list) -> bool:
    """Greedy check if 8 players can fill PG/SG/SF/PF/C/G/F/UTIL."""
    slots_needed = list(SLOT_ORDER)
    players_available = list(range(len(lineup)))
    
    # Greedy: assign most constrained slots first
    # PG, SG, SF, PF, C are most constrained, then G, F, UTIL
    for slot in slots_needed:
        filled = False
        for i in players_available:
            if _player_fits_slot(lineup[i]["positions"], slot):
                players_available.remove(i)
                filled = True
                break
        if not filled:
            return False
    return True


def construction_leverage(our_lineup: list, field_result: dict) -> dict:
    """Compute construction-level leverage for our lineup vs the field.
    
    Args:
        our_lineup: List of player name strings in our lineup
        field_result: Output of simulate_field()
    
    Returns:
        dict with leverage metrics
    """
    n = field_result["valid_lineups"]
    our_sorted = tuple(sorted(our_lineup))
    
    # Exact construction match
    exact_matches = field_result["construction_frequency"].get(our_sorted, 0)
    construction_own = exact_matches / max(n, 1) * 100
    
    # Pair overlap distribution
    our_pairs = list(combinations(sorted(our_lineup), 2))
    pair_overlaps = []
    for pair in our_pairs:
        count = field_result["pair_frequency"].get(pair, 0)
        pair_overlaps.append(count / max(n, 1) * 100)
    
    # Player overlap with average field lineup
    player_in_field = []
    for name in our_lineup:
        freq = field_result["player_frequency"].get(name, 0)
        player_in_field.append(freq / max(n, 1) * 100)
    
    # Stack overlap
    our_teams = Counter(our_lineup)  # This won't work — need team data
    
    return {
        "construction_ownership": round(construction_own, 2),
        "avg_player_ownership": round(np.mean(player_in_field), 1),
        "max_player_ownership": round(np.max(player_in_field), 1),
        "avg_pair_overlap": round(np.mean(pair_overlaps), 2),
        "max_pair_overlap": round(np.max(pair_overlaps), 2),
        "unique_pairs": sum(1 for p in pair_overlaps if p < 1.0),
        "total_pairs": len(pair_overlaps),
    }


if __name__ == "__main__":
    # Demo with tonight's slate
    players = [
        {"name": "Giannis", "team": "MIL", "position": "PF", "salary": 10500, "ownership": 40},
        {"name": "Jalen Johnson", "team": "ATL", "position": "PF", "salary": 10000, "ownership": 30},
        {"name": "Kawhi", "team": "LAC", "position": "SG/SF", "salary": 9500, "ownership": 25},
        {"name": "Siakam", "team": "IND", "position": "PF/C", "salary": 8500, "ownership": 15},
        {"name": "Okongwu", "team": "ATL", "position": "C", "salary": 8000, "ownership": 12},
        {"name": "NAW", "team": "ATL", "position": "PG/SG", "salary": 7500, "ownership": 10},
        {"name": "Rollins", "team": "MIL", "position": "PG", "salary": 7200, "ownership": 20},
        {"name": "Nembhard", "team": "IND", "position": "PG", "salary": 7000, "ownership": 12},
        {"name": "Garland", "team": "LAC", "position": "PG", "salary": 6900, "ownership": 18},
        {"name": "McCollum", "team": "ATL", "position": "PG/SG", "salary": 6800, "ownership": 10},
        {"name": "Mathurin", "team": "LAC", "position": "SG/SF", "salary": 6700, "ownership": 12},
        {"name": "Daniels", "team": "ATL", "position": "SG/SF", "salary": 6200, "ownership": 22},
        {"name": "Turner", "team": "MIL", "position": "C", "salary": 5400, "ownership": 25},
        {"name": "Portis", "team": "MIL", "position": "PF/C", "salary": 5200, "ownership": 8},
        {"name": "Kuzma", "team": "MIL", "position": "PF", "salary": 4900, "ownership": 6},
        {"name": "Dunn", "team": "LAC", "position": "PG", "salary": 5500, "ownership": 5},
        {"name": "Landale", "team": "ATL", "position": "C", "salary": 4200, "ownership": 5},
        {"name": "AJ Green", "team": "MIL", "position": "SG/SF", "salary": 4400, "ownership": 8},
        {"name": "Risacher", "team": "ATL", "position": "SF", "salary": 4000, "ownership": 12},
        {"name": "Cam Thomas", "team": "MIL", "position": "PG/SG", "salary": 3900, "ownership": 5},
        {"name": "McConnell", "team": "IND", "position": "PG", "salary": 3800, "ownership": 8},
    ]
    
    print("Simulating 10,000 field lineups...")
    result = simulate_field(players, n_sims=10000, salary_cap=50000, min_salary=49000)
    print(f"Valid lineups: {result['valid_lineups']}")
    
    # Most common players
    print(f"\n=== FIELD PLAYER FREQUENCY ===")
    pf = sorted(result["player_frequency"].items(), key=lambda x: -x[1])
    for name, count in pf[:15]:
        print(f"  {name:20s}: {count/result['valid_lineups']*100:.1f}%")
    
    # Most common stacks
    print(f"\n=== FIELD STACK FREQUENCY ===")
    sf = sorted(result["stack_frequency"].items(), key=lambda x: -x[1])
    for (team, size), count in sf[:10]:
        print(f"  {team} {size}-stack: {count/result['valid_lineups']*100:.1f}%")
    
    # Most common pairs
    print(f"\n=== TOP PLAYER PAIRS ===")
    pf_items = sorted(result["pair_frequency"].items(), key=lambda x: -x[1])
    for pair, count in pf_items[:10]:
        print(f"  {pair[0]:15s} + {pair[1]:15s}: {count/result['valid_lineups']*100:.1f}%")
    
    # Test construction leverage for our lineups
    print(f"\n=== CONSTRUCTION LEVERAGE ===")
    our_a = ["Giannis", "Kawhi", "Garland", "Daniels", "Portis", "Risacher", "Cam Thomas", "McConnell"]
    lev_a = construction_leverage(our_a, result)
    print(f"  LU-A: construction_own={lev_a['construction_ownership']}%, "
          f"avg_player={lev_a['avg_player_ownership']}%, "
          f"unique_pairs={lev_a['unique_pairs']}/{lev_a['total_pairs']}")
    
    our_b = ["Jalen Johnson", "Kawhi", "Garland", "Daniels", "Turner", "Landale", "Risacher", "McConnell"]
    lev_b = construction_leverage(our_b, result)
    print(f"  LU-B: construction_own={lev_b['construction_ownership']}%, "
          f"avg_player={lev_b['avg_player_ownership']}%, "
          f"unique_pairs={lev_b['unique_pairs']}/{lev_b['total_pairs']}")
