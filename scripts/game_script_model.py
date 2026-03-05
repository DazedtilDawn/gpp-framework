"""Game Script Probability Model — Phase D Sprint 1

Computes scenario probabilities and player minute adjustments per game.
Integrates into V3 Harmony Engine as a Melody voice modifier.
"""
import math
import numpy as np

NBA_MARGIN_SIGMA = 12.0  # empirical std dev of NBA game margins


def game_script_probabilities(spread: float, over_under: float) -> dict:
    """Compute game script scenario probabilities.
    
    Args:
        spread: Vegas spread (positive = home is underdog, negative = home favored)
        over_under: Vegas over/under total
    
    Returns:
        dict with keys: blowout_fav, blowout_dog, competitive_high, competitive_low
        Values sum to ~1.0
    """
    expected_margin = abs(spread)  # expected winning margin for favorite
    
    def norm_cdf(x, mu, sigma):
        return 0.5 * (1 + math.erf((x - mu) / (sigma * math.sqrt(2))))
    
    # P(favorite wins by 15+)
    p_fav_blowout = 1 - norm_cdf(15, expected_margin, NBA_MARGIN_SIGMA)
    
    # P(underdog wins by 10+) 
    p_dog_blowout = norm_cdf(-10, expected_margin, NBA_MARGIN_SIGMA)
    
    # Competitive = everything else
    p_competitive = max(0, 1 - p_fav_blowout - p_dog_blowout)
    
    # Split competitive by over/under tendency
    # Higher O/U -> lean toward high-scoring competitive
    ou_lean = np.clip((over_under - 220) / 40, -0.5, 0.5)
    p_comp_high = p_competitive * (0.5 + 0.1 * ou_lean)
    p_comp_low = p_competitive - p_comp_high
    
    return {
        "blowout_fav": round(p_fav_blowout, 4),
        "blowout_dog": round(p_dog_blowout, 4),
        "competitive_high": round(p_comp_high, 4),
        "competitive_low": round(p_comp_low, 4),
    }


# Minute adjustments per scenario
# Based on NBA rotation patterns when games are decided early
MINUTE_ADJUSTMENTS = {
    "blowout_fav": {
        "fav_starter": 0.82,    # -18% minutes (sit in 4th)
        "fav_bench":   1.45,    # +45% minutes (garbage time)
        "dog_starter": 0.88,    # -12% (pulled if hopeless)
        "dog_bench":   1.30,    # +30% garbage time
    },
    "blowout_dog": {
        "fav_starter": 0.88,    # unexpected loss, played hard
        "fav_bench":   1.30,
        "dog_starter": 0.85,    # pulled when ahead big
        "dog_bench":   1.40,
    },
    "competitive_high": {
        "fav_starter": 1.02,    # slight bump, close + high scoring
        "fav_bench":   0.95,    # less garbage time
        "dog_starter": 1.02,
        "dog_bench":   0.95,
    },
    "competitive_low": {
        "fav_starter": 1.00,    # normal
        "fav_bench":   1.00,
        "dog_starter": 1.00,
        "dog_bench":   1.00,
    },
}


def scenario_adjusted_projection(
    base_proj: float,
    salary: int,
    team: str,
    is_favorite: bool,
    game_scripts: dict,
    starter_threshold: int = 5500,
) -> float:
    """Compute scenario-weighted projection for a player.
    
    Instead of one projection, weights across 4 game scripts.
    Starters lose value in blowouts. Bench gains.
    
    Args:
        base_proj: Base fantasy point projection
        salary: Player salary (proxy for starter/bench)
        team: Player's team abbreviation
        is_favorite: Whether player's team is the favorite
        game_scripts: Output of game_script_probabilities()
        starter_threshold: Salary above which player is "starter"
    
    Returns:
        Scenario-weighted projection
    """
    is_starter = salary >= starter_threshold
    
    weighted_proj = 0.0
    for scenario, prob in game_scripts.items():
        adj = MINUTE_ADJUSTMENTS[scenario]
        
        if is_favorite:
            mult = adj["fav_starter"] if is_starter else adj["fav_bench"]
        else:
            mult = adj["dog_starter"] if is_starter else adj["dog_bench"]
        
        weighted_proj += prob * base_proj * mult
    
    return weighted_proj


def compute_fabric_game_scripts(games: list, players: list) -> dict:
    """Compute game script adjustments for all players on a slate.
    
    Args:
        games: List of dicts with keys: game_key, spread, over_under, home_team, away_team
        players: List of dicts with keys: name, team, salary, projected
    
    Returns:
        Dict mapping player name -> {scenario_proj, base_proj, adjustment_factor, scripts}
    """
    # Build game lookup
    game_lookup = {}
    for g in games:
        scripts = game_script_probabilities(g["spread"], g["over_under"])
        home = g["home_team"]
        away = g["away_team"]
        is_home_fav = g["spread"] < 0
        
        game_lookup[home] = {"scripts": scripts, "is_fav": is_home_fav}
        game_lookup[away] = {"scripts": scripts, "is_fav": not is_home_fav}
    
    results = {}
    for p in players:
        team = p["team"]
        if team not in game_lookup:
            results[p["name"]] = {
                "scenario_proj": p["projected"],
                "base_proj": p["projected"],
                "adjustment": 1.0,
                "scripts": {},
            }
            continue
        
        gl = game_lookup[team]
        adj_proj = scenario_adjusted_projection(
            base_proj=p["projected"],
            salary=p["salary"],
            team=team,
            is_favorite=gl["is_fav"],
            game_scripts=gl["scripts"],
        )
        
        results[p["name"]] = {
            "scenario_proj": round(adj_proj, 2),
            "base_proj": p["projected"],
            "adjustment": round(adj_proj / max(p["projected"], 0.1), 4),
            "scripts": gl["scripts"],
        }
    
    return results


if __name__ == "__main__":
    # Demo: tonight's slate
    games = [
        {"game_key": "ATL@MIL", "spread": -7.5, "over_under": 233.5,
         "home_team": "MIL", "away_team": "ATL"},
        {"game_key": "IND@LAC", "spread": -4.5, "over_under": 226.5,
         "home_team": "LAC", "away_team": "IND"},
    ]
    
    players = [
        {"name": "Giannis", "team": "MIL", "salary": 10500, "projected": 51.2},
        {"name": "Cam Thomas", "team": "MIL", "salary": 3900, "projected": 21.4},
        {"name": "Kawhi", "team": "LAC", "salary": 9500, "projected": 46.0},
        {"name": "McConnell", "team": "IND", "salary": 3800, "projected": 21.3},
        {"name": "Jalen Johnson", "team": "ATL", "salary": 10000, "projected": 50.7},
        {"name": "Risacher", "team": "ATL", "salary": 4000, "projected": 19.9},
    ]
    
    results = compute_fabric_game_scripts(games, players)
    
    print("=== GAME SCRIPT ADJUSTMENTS ===\n")
    for g in games:
        scripts = game_script_probabilities(g["spread"], g["over_under"])
        print(f"  {g['game_key']} (O/U={g['over_under']}, spread={g['spread']})")
        for s, p in scripts.items():
            print(f"    {s:20s}: {p*100:.1f}%")
        print()
    
    print(f"{'Player':>15s} {'Base':>6s} {'Adjusted':>8s} {'Δ':>6s} {'Role':>8s}")
    for name, r in results.items():
        role = "starter" if any(p["salary"] >= 5500 and p["name"] == name for p in players) else "bench"
        delta = r["adjustment"] - 1.0
        print(f"{name:>15s} {r['base_proj']:>6.1f} {r['scenario_proj']:>8.1f} {delta:>+6.1%} {role:>8s}")
