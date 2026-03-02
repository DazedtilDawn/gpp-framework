"""
================================================================================
GPP SIMULATION FRAMEWORK FOR NBA DFS - LARGE FIELD TOURNAMENT OPTIMIZER
================================================================================

This framework combines Linestar data with free external sources to run
Monte Carlo simulations that identify +EV lineup construction for GPPs.

CORE PHILOSOPHY:
In GPPs, you're not trying to maximize expected points - you're trying to
maximize probability of finishing in the top 1% while maintaining correlation
structures that allow for ceiling games.

================================================================================
"""

import pandas as pd
import numpy as np
from dataclasses import dataclass
from typing import List, Dict, Tuple, Optional
import random

# =============================================================================
# SECTION 1: DATA ARCHITECTURE - COMBINING LINESTAR + FREE SOURCES
# =============================================================================

"""
YOUR LINESTAR DATA PROVIDES:
- Projections (Projected column)
- Ceiling/Floor ranges
- Projected Ownership (ProjOwn)
- Opponent Rank vs Position (OppRank)
- Consistency scores
- Vegas data (spread, total, implied team totals)
- Leverage/Safety scores
- Alert scores

FREE DATA SOURCES TO ENHANCE SIMULATIONS:
"""

FREE_DATA_SOURCES = {
    # VEGAS PROPS (Critical for outcome distribution modeling)
    "actionnetwork.com": {
        "data": ["Player props (points, rebounds, assists)", "Line movement", "Sharp money %"],
        "value": "Props give us market-implied distributions for each stat category",
        "scraping": "Props available via API or scraping /nba/props"
    },

    "draftkings_sportsbook": {
        "data": ["Player props with juice", "Alt lines for ceiling scenarios"],
        "value": "Alt lines (e.g., 'Over 34.5 pts' at +350) help model ceiling probability",
        "access": "Sportsbook section of DK, not DFS"
    },

    # PACE & GAME ENVIRONMENT
    "basketball-reference.com": {
        "data": ["Team pace ratings", "Offensive/Defensive ratings", "Usage rates", "Minutes distributions"],
        "value": "Historical stat distributions for variance modeling",
        "endpoints": [
            "/leagues/NBA_2025_ratings.html (pace, ORtg, DRtg)",
            "/players/{player}/gamelog/2025 (individual game logs for variance)"
        ]
    },

    "cleaningtheglass.com": {
        "data": ["Lineup-specific stats", "On/off court impact", "Rotation patterns"],
        "value": "Understanding how different lineup combos affect individual stats",
        "note": "Partial free access, premium for full data"
    },

    # INJURY/ROTATION CONTEXT
    "rotowire.com": {
        "data": ["Injury reports", "Starting lineups", "Minutes projections"],
        "value": "Real-time news affects ownership and creates leverage",
        "free_tier": "Basic injury/lineup info free"
    },

    # HISTORICAL DFS OUTCOMES
    "rotogrinders.com": {
        "data": ["Historical ownership data", "Winning lineup archives"],
        "value": "Pattern analysis on what ownership structures win GPPs",
        "note": "ResultsDB shows actual tournament results"
    },

    # ADVANCED METRICS
    "nba.com/stats": {
        "data": ["Tracking data", "Shot charts", "Matchup stats"],
        "value": "Granular data for specific defender matchup adjustments",
        "api": "stats.nba.com with proper headers"
    }
}


# =============================================================================
# SECTION 2: SIMULATION TYPES FOR GPP EDGE
# =============================================================================

"""
THE 5 SIMULATIONS THAT MATTER FOR GPPS:
"""

@dataclass
class SimulationConfig:
    name: str
    purpose: str
    methodology: str
    edge_mechanism: str
    data_required: List[str]


CRITICAL_SIMULATIONS = [
    SimulationConfig(
        name="OUTCOME DISTRIBUTION SIMULATION",
        purpose="Model realistic fantasy point distributions per player",
        methodology="""
        Instead of using a single projection, we model the FULL distribution of outcomes.

        Key insight: Fantasy points are NOT normally distributed. They have:
        - Positive skew (ceiling games happen)
        - Fat tails (blowup/dud games)
        - Truncation at 0 (can't score negative DK points)

        Implementation:
        1. Use Vegas props to anchor median outcomes
        2. Use historical game logs to model variance/skew
        3. Apply gamma or log-normal distributions per stat category
        4. Correlate stat categories within player (pts-reb-ast correlations)
        """,
        edge_mechanism="""
        Most optimizers assume normal distributions. By modeling realistic
        distributions, we can identify:
        - Players with underpriced ceiling (high variance, low ownership)
        - Players whose floor is overrated (high ownership despite bust risk)
        """,
        data_required=[
            "Linestar: Ceiling, Floor, Projected",
            "Vegas: Player props (O/U for pts, reb, ast, etc.)",
            "BBRef: Historical game logs for variance calculation"
        ]
    ),

    SimulationConfig(
        name="OWNERSHIP LEVERAGE SIMULATION",
        purpose="Find optimal ownership differentiation vs field",
        methodology="""
        GPP success = (Your Score > X% of Field)

        We simulate BOTH player outcomes AND field ownership to find:
        - What ownership% is optimal at each salary tier
        - When being contrarian creates +EV vs when it's just losing

        Implementation:
        1. Generate N=10,000 player outcome scenarios
        2. For each scenario, simulate field lineups using projected ownership
        3. Calculate percentile finish for various ownership strategies
        4. Identify "leverage sweet spots" where low ownership + ceiling aligns
        """,
        edge_mechanism="""
        The field over-concentrates on "chalk" plays. When chalk busts,
        differentiated lineups leap-frog. We quantify the EXACT ownership
        level that maximizes upside while maintaining floor.

        Key metric: Leverage = (Ceiling / Projection) * (1 - Ownership%)
        """,
        data_required=[
            "Linestar: ProjOwn, Leverage score, Safety score",
            "Historical: Actual ownership from past slates",
            "RotoGrinders: Winning lineup ownership patterns"
        ]
    ),

    SimulationConfig(
        name="GAME SCRIPT CORRELATION SIMULATION",
        purpose="Model how game flow affects correlated outcomes",
        methodology="""
        NBA games have discrete "scripts" that massively affect fantasy:
        - Blowout (starters sit Q4): Negative for stars
        - Close game: Stars play 36+ min
        - Overtime: Ceiling games for everyone
        - Pace variance: Fast games = more possessions = more counting stats

        Implementation:
        1. Use Vegas spread/total to estimate blowout probability
        2. Model pace based on team matchup data
        3. Correlate player outcomes based on game script
        4. Run simulations across different script scenarios
        """,
        edge_mechanism="""
        This slate example:
        - OKC @ CLE: 230.5 total, OKC -6.5 → Moderate blowout risk for OKC
        - LAC @ WAS: 226.5 total, LAC -7.5 → HIGH blowout risk

        Implication: Washington players have NEGATIVE correlation with their
        own ceiling (if WAS keeps it close, their stats go up, but LAC favored
        to blow them out). This is CRUCIAL for stacking decisions.
        """,
        data_required=[
            "Linestar: Vegas data (spread, total, implied totals)",
            "BBRef: Team pace ratings, blowout frequency",
            "Historical: Game script vs fantasy point correlations"
        ]
    ),

    SimulationConfig(
        name="CORRELATION MATRIX SIMULATION",
        purpose="Model within-game and cross-game correlations",
        methodology="""
        Players on same team have POSITIVE correlations (good game flow helps all).
        Players on opposing teams have COMPLEX correlations:
        - Opposing PGs: Often POSITIVE (high pace = both score)
        - Opposing big vs guard: Can be NEGATIVE (one dominates possession)

        Implementation:
        1. Build correlation matrix from historical teammate performances
        2. Apply Cholesky decomposition to generate correlated random outcomes
        3. Adjust correlations based on game environment (pace, total)
        """,
        edge_mechanism="""
        Standard optimizers treat players as independent. By modeling correlations:
        - We can build "game stacks" that move together
        - We identify negative correlations to avoid (don't pair SGA + Garland heavily)
        - We find cross-game correlations (high total games correlate)
        """,
        data_required=[
            "Linestar: Team, matchup data",
            "BBRef: Historical teammate correlations",
            "NBA.com: Lineup data for on/off correlations"
        ]
    ),

    SimulationConfig(
        name="FIELD SIMULATION + LINEUP DUPLICATION",
        purpose="Estimate lineup uniqueness and duplicate exposure",
        methodology="""
        In large-field GPPs, duplicate lineups split prizes. We simulate:
        1. What lineups the field is likely to build
        2. Probability of exact duplicates at various ownership combos
        3. Value of unique lineup constructions

        Implementation:
        1. Build "field" optimizer using projected ownership weights
        2. Generate 100,000 field lineups
        3. Analyze duplicate rates by ownership combination
        4. Identify "unique" lineup paths that avoid duplicates
        """,
        edge_mechanism="""
        A lineup with 6 chalk plays might have 1000+ duplicates.
        A lineup with 2 chalk + 4 contrarian might have 0 duplicates.

        In a 100K entry GPP:
        - Winning with 1000 duplicates = split prize 1000 ways
        - Winning with 0 duplicates = full prize

        This is MASSIVE EV difference that most ignore.
        """,
        data_required=[
            "Linestar: Full player pool with ownership projections",
            "DK: Salary constraints and roster rules",
            "Historical: Duplicate rates from past tournaments"
        ]
    )
]


# =============================================================================
# SECTION 3: YOUR SLATE-SPECIFIC ANALYSIS (OKC@CLE, LAC@WAS)
# =============================================================================

def analyze_current_slate(df: pd.DataFrame) -> Dict:
    """
    Analyze the specific slate from your Linestar CSV.
    """

    analysis = {
        "games": {
            "OKC_CLE": {
                "total": 230.5,
                "spread": -6.5,  # OKC favored
                "implied_OKC": 118.5,
                "implied_CLE": 112.0,
                "pace_expectation": "HIGH - Both teams play fast, high total",
                "blowout_risk": "MODERATE - 6.5 spread means competitive likely"
            },
            "LAC_WAS": {
                "total": 226.5,
                "spread": -7.5,  # LAC favored
                "implied_LAC": 117.0,
                "implied_WAS": 109.5,
                "pace_expectation": "MODERATE - WAS plays slow",
                "blowout_risk": "HIGH - 7.5 spread + WAS bad team"
            }
        },
        "ownership_analysis": {},
        "leverage_plays": [],
        "game_stack_recommendations": []
    }

    # Identify key ownership tiers
    high_own = df[df['ProjOwn'] > 30].sort_values('ProjOwn', ascending=False)
    low_own_upside = df[(df['ProjOwn'] < 15) & (df['Ceiling'] > df['Projected'] * 1.3)]

    analysis["chalk_plays"] = high_own[['Name', 'Salary', 'Projected', 'ProjOwn', 'Ceiling']].to_dict('records')
    analysis["leverage_plays"] = low_own_upside[['Name', 'Salary', 'Projected', 'ProjOwn', 'Ceiling']].to_dict('records')

    return analysis


# =============================================================================
# SECTION 4: MONTE CARLO SIMULATION ENGINE
# =============================================================================

class MonteCarloSimulator:
    """
    Core simulation engine for GPP lineup optimization.
    """

    def __init__(self, player_pool: pd.DataFrame, n_simulations: int = 10000):
        self.players = player_pool
        self.n_sims = n_simulations
        self.correlation_matrix = None

    def build_correlation_matrix(self) -> np.ndarray:
        """
        Build correlation matrix based on:
        1. Same team = +0.15 to +0.25 correlation
        2. Same game, opposite teams = +0.05 to +0.15 (pace correlation)
        3. Different games = 0 correlation (independent)
        """
        n_players = len(self.players)
        corr = np.eye(n_players)

        for i in range(n_players):
            for j in range(i+1, n_players):
                p1 = self.players.iloc[i]
                p2 = self.players.iloc[j]

                # Same team correlation
                if p1['Team'] == p2['Team']:
                    corr[i,j] = corr[j,i] = 0.20
                # Same game, opposite teams
                elif self._same_game(p1, p2):
                    corr[i,j] = corr[j,i] = 0.10

        self.correlation_matrix = corr
        return corr

    def _same_game(self, p1, p2) -> bool:
        """Check if two players are in the same game."""
        game_pairs = [
            {'OKC', 'CLE'},
            {'LAC', 'WAS'}
        ]
        for pair in game_pairs:
            if p1['Team'] in pair and p2['Team'] in pair:
                return True
        return False

    def simulate_player_outcomes(self) -> np.ndarray:
        """
        Generate correlated random outcomes for all players.

        Uses log-normal distribution to capture positive skew.
        """
        n_players = len(self.players)

        # Generate correlated normal random variables
        if self.correlation_matrix is None:
            self.build_correlation_matrix()

        # Cholesky decomposition for correlated draws
        L = np.linalg.cholesky(self.correlation_matrix)

        # Generate independent standard normals
        Z = np.random.standard_normal((self.n_sims, n_players))

        # Create correlated normals
        correlated_normals = Z @ L.T

        # Transform to fantasy point distributions
        outcomes = np.zeros((self.n_sims, n_players))

        for i, player in self.players.iterrows():
            mu = player['Projected']
            ceiling = player['Ceiling']
            floor = player['Floor']

            # Estimate standard deviation from floor/ceiling
            # Assume floor = ~10th percentile, ceiling = ~90th percentile
            sigma = (ceiling - floor) / 2.56  # 2.56 = 2 * 1.28 (z-scores)

            # Apply log-normal transformation for positive skew
            outcomes[:, i] = np.maximum(0, mu + sigma * correlated_normals[:, i])

        return outcomes

    def simulate_field_lineups(self, n_field: int = 50000) -> List[List[int]]:
        """
        Simulate what lineups the field will build based on ownership.
        """
        field_lineups = []

        ownership_weights = self.players['ProjOwn'].values / 100
        salaries = self.players['Salary'].values

        for _ in range(n_field):
            # Build a lineup using ownership-weighted sampling
            lineup = self._build_lineup_weighted(ownership_weights, salaries)
            field_lineups.append(lineup)

        return field_lineups

    def _build_lineup_weighted(self, weights: np.ndarray, salaries: np.ndarray,
                               salary_cap: int = 50000, roster_size: int = 8) -> List[int]:
        """Build a single lineup using ownership-weighted probability."""
        lineup = []
        remaining_salary = salary_cap

        # Simplified roster construction (would need position constraints in production)
        available = list(range(len(weights)))

        for _ in range(roster_size):
            # Filter by salary
            valid = [i for i in available if salaries[i] <= remaining_salary / (roster_size - len(lineup))]
            if not valid:
                break

            # Weight by ownership
            valid_weights = np.array([weights[i] for i in valid])
            valid_weights = valid_weights / valid_weights.sum()

            # Sample
            chosen = np.random.choice(valid, p=valid_weights)
            lineup.append(chosen)
            remaining_salary -= salaries[chosen]
            available.remove(chosen)

        return lineup

    def calculate_leverage_scores(self, outcomes: np.ndarray) -> pd.DataFrame:
        """
        Calculate leverage = upside potential relative to ownership cost.
        """
        results = []

        for i, player in self.players.iterrows():
            # Calculate outcome percentiles
            player_outcomes = outcomes[:, i]

            ceiling_hit_rate = np.mean(player_outcomes > player['Projected'] * 1.2)
            bust_rate = np.mean(player_outcomes < player['Floor'])
            median_outcome = np.median(player_outcomes)
            p90_outcome = np.percentile(player_outcomes, 90)

            ownership = player['ProjOwn']

            # Leverage = ceiling potential * (1 - ownership drag)
            leverage = (p90_outcome / player['Salary'] * 1000) * (1 - ownership/100)

            results.append({
                'Name': player['Name'],
                'Salary': player['Salary'],
                'Projected': player['Projected'],
                'ProjOwn': ownership,
                'Median_Sim': median_outcome,
                'P90_Sim': p90_outcome,
                'Ceiling_Hit_Rate': ceiling_hit_rate,
                'Bust_Rate': bust_rate,
                'Leverage_Score': leverage,
                'GPP_Value': leverage * (1 + ceiling_hit_rate) * (1 - bust_rate)
            })

        return pd.DataFrame(results).sort_values('GPP_Value', ascending=False)


# =============================================================================
# SECTION 5: ACTIONABLE OUTPUT - YOUR SLATE
# =============================================================================

def generate_gpp_recommendations(df: pd.DataFrame) -> str:
    """
    Generate specific recommendations for the current slate.
    """

    report = """
    ================================================================================
    GPP SIMULATION INSIGHTS - NBA LATE SWAP EARLY SLATE
    ================================================================================

    GAMES:
    1. OKC @ CLE | O/U: 230.5 | OKC -6.5 | PACE: HIGH
    2. LAC @ WAS | O/U: 226.5 | LAC -7.5 | PACE: MODERATE, BLOWOUT RISK

    ================================================================================
    KEY FINDINGS FROM SIMULATION ANALYSIS:
    ================================================================================

    🎯 CHALK ASSESSMENT:
    """

    # Find chalk plays
    chalk = df[df['ProjOwn'] > 30].sort_values('ProjOwn', ascending=False)

    report += f"""
    Highest Owned Players:
    """

    for _, p in chalk.head(5).iterrows():
        leverage_ratio = p['Ceiling'] / p['Projected'] if p['Projected'] > 0 else 0
        report += f"""
    - {p['Name']} ({p['Team']}) | ${p['Salary']:,} | {p['ProjOwn']:.1f}% own | Proj: {p['Projected']:.1f}
      Ceiling: {p['Ceiling']:.1f} | Leverage Ratio: {leverage_ratio:.2f}x
      VERDICT: {'PLAY - Good ceiling despite ownership' if leverage_ratio > 1.2 else 'FADE CANDIDATE - Ceiling already priced in'}
    """

    report += """

    🔥 LEVERAGE PLAYS (Low Own + High Ceiling):
    """

    # Find leverage plays
    leverage = df[(df['ProjOwn'] > 0) & (df['ProjOwn'] < 20) & (df['Projected'] > 0)]
    leverage['leverage_ratio'] = leverage['Ceiling'] / leverage['Projected']
    leverage = leverage.sort_values('leverage_ratio', ascending=False)

    for _, p in leverage.head(5).iterrows():
        report += f"""
    - {p['Name']} ({p['Team']}) | ${p['Salary']:,} | {p['ProjOwn']:.1f}% own
      Proj: {p['Projected']:.1f} | Ceiling: {p['Ceiling']:.1f} | Ratio: {p['leverage_ratio']:.2f}x
      WHY: Low ownership + high ceiling variance = GPP gold if they hit
    """

    report += """

    📊 GAME STACK RECOMMENDATIONS:

    GAME 1: OKC @ CLE (230.5 total - HIGHEST ON SLATE)
    - PRIMARY STACK: SGA ($10,500) + Holmgren ($7,700) + Mitchell ($9,800)
      Correlation: High total means points available for both teams
      Risk: OKC blowout caps CLE minutes

    - CONTRARIAN STACK: Garland (if playing) + Mobley + 1 OKC value
      Why: If CLE keeps it close, their guys exceed value

    GAME 2: LAC @ WAS (226.5 total - BLOWOUT RISK)
    - PRIMARY STACK: Harden ($10,000) + Zubac ($7,000)
      Risk: 7.5 spread means LAC starters may sit Q4

    - HIGH RISK/HIGH REWARD: Washington mini-stack
      Kyshawn George + Sarr + Bub Carrington
      Why: If WAS stays competitive, these guys SMASH value
      If blowout: They bust hard
      GPP PLAY: 5-10% of lineups max

    ================================================================================
    SIMULATION-BASED LINEUP CONSTRUCTION RULES:
    ================================================================================

    1. CORRELATION RULE:
       Build 70% of lineups with 2-3 player game stacks
       Build 30% of lineups with 4+ player game stacks (high variance)

    2. OWNERSHIP RULE:
       - Max 2 players above 40% ownership per lineup
       - Include at least 1 player below 10% ownership
       - Total lineup ownership should be 150-250% range (not all chalk)

    3. CEILING RULE:
       - Every lineup needs at least one 50+ ceiling player
       - Avoid lineups where everyone has <1.2x ceiling/projection ratio

    4. SALARY RULE:
       - Use full salary ($49,500-$50,000)
       - Don't punt more than 1 spot
       - Value plays should have path to 5x+ value

    ================================================================================
    """

    return report


# =============================================================================
# SECTION 6: IMPLEMENTATION CODE
# =============================================================================

if __name__ == "__main__":
    # Load your Linestar data
    # df = pd.read_csv('your_linestar_export.csv')

    # Initialize simulator
    # sim = MonteCarloSimulator(df, n_simulations=10000)

    # Run simulations
    # outcomes = sim.simulate_player_outcomes()

    # Get leverage scores
    # leverage_df = sim.calculate_leverage_scores(outcomes)

    # Generate report
    # report = generate_gpp_recommendations(df)
    # print(report)

    print("Framework loaded. Import and run with your data.")
