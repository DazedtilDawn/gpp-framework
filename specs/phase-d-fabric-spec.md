# Phase D: Fabric of the Slate — Spec v1

## The Problem

The V3 Harmony Engine scores individual players brilliantly. But GPP isn't about
individual players — it's about beating 5,000 other humans building lineups against
the same information. We optimize player scores. We should optimize **portfolio
position against the field**.

Three blindspots:

1. **We don't model the field.** We know Giannis is 40% owned. We don't know that
   80% of Giannis lineups pair him with Turner, making Giannis+Rollins+Cam Thomas
   a 3% construction even with a 40% anchor.

2. **We don't model game scripts.** A -7.5 spread means ~35% blowout probability.
   In a blowout, Giannis plays 28 min instead of 36. Bench eats. The field doesn't
   adjust for this — they stack the stud.

3. **We don't compose a narrative.** The best GPP lineups bet on a coherent world
   state. Narrative coherence isn't noise — it's correlated upside.

## Architecture: Two Layers

### Layer 1: Quantified Fabric (Engine Computable)

#### 1A. Game Script Probability Model

Input: Spread, O/U, pace | Output: Per-game scenario distribution

| Scenario | Definition | Derived From |
|----------|-----------|--------------|
| BLOWOUT_FAV | Favorite wins by 15+ | spread, historical ATS |
| BLOWOUT_DOG | Dog wins by 10+ | spread, historical ATS |
| COMPETITIVE_HIGH | Margin <10, total >O/U | spread x O/U |
| COMPETITIVE_LOW | Margin <10, total <O/U | spread x O/U |

Each scenario -> minute adjustments:
- BLOWOUT_FAV: Fav starters -15% min, bench +40%. Dog starters -10%, bench +25%
- COMPETITIVE: Normal minutes

Player impact: `scenario_score[p] = SUM P(scenario) x proj_fp_under(scenario)`

#### 1B. Field Construction Simulator

Method: Monte Carlo (N=10,000 opponent lineups)
1. Sample 8 players using ownership% as probability weights
2. Apply salary + position constraints
3. Aggregate: stack co-occurrence, construction ownership

Output:
- Stack ownership: "MIL 3-stack in 18% of field"
- Construction ownership: "Giannis+Turner+Rollins in 4.2%"
- Structural patterns: "72% of field has 1 IND player"

Key insight: 40% owned player in 3% construction > 10% owned in 25% construction.
Unit of leverage = LINEUP, not player.

#### 1C. Scenario-Conditional Win Probability

For each candidate lineup x each scenario:
1. Adjust our FP for scenario
2. Adjust field FP for scenario
3. P(our > field | scenario)
4. win_prob = SUM P(scenario) x P(beat_field | scenario)

Lineup that wins in MOST LIKELY scenario = chalk (crowded).
Lineup that wins in PLAUSIBLE BUT UNDERWEIGHTED scenario = GPP gold.

#### 1D. Fabric Score

```
fabric_score = win_prob x (1 / construction_ownership)^gpp_strength
final_score = V3_composite x fabric_score
```

### Layer 2: Narrative Intelligence (Edge AI-Reasoned)

#### 2A. Slate Narrative Construction

Edge constructs 2-3 plausible world states:

```
World A (45%): MIL dominates, Giannis 55+, ATL collapses, IND@LAC close
  -> MIL heavy stack + LAC secondary

World B (30%): ATL competitive, JJ 50+, both score 120+, IND grinds
  -> Balanced ATL/MIL + IND punt

World C (25%): IND skeleton crew blown out, value all in ATL@MIL
  -> Heavy ATL@MIL, minimal IND/LAC
```

For each: who SMASHes, who BUSTs, what field builds, contrarian angle.

#### 2B. Meta-Game Reads

Things engine can't compute:
- Day/time context (Tuesday 2-game = casual field, simple stacks)
- News cycle ("Garland debut" narrative the field chases)
- Recency bias (field overweights last game)
- Platform tendencies ($5 vs $20 field behavior)

#### 2C. Narrative Coherence Scoring

For each lineup Edge asks:
- Under which world state does this win?
- Is that world state plausible?
- Is the field ALSO betting on it?
- Does EVERY player make sense under the same story?

Lineup with 6 players needing "shootout" + 2 needing "blowout" = DISSONANCE.

#### 2D. Edge Memory & Learning

Edge maintains memory of:
- Past narratives + which world states materialized
- Field construction patterns by slate size/day/contest
- Which meta-game reads were right/wrong
- Signal accuracy tracking over time

## Integration Pipeline

```
Engine V3 -> Candidate Lineups (existing)
         |
    Fabric Layer 1 (game scripts, field sim, scenario scoring)
         |
    Edge Layer 2 (world states, narrative coherence, meta-game)
         |
    Final Portfolio (Primary + Contrarian + Bridge)
```

## Implementation Sprints

### Sprint 1: Game Script Model
- Calibrate from 2,214 historical games
- Minute-adjustment model from backtest
- Wire as compute_game_script_adjustment()
- Backtest validation

### Sprint 2: Field Simulator
- Monte Carlo field sim (needs ownership backfill)
- Construction-level ownership computation
- Wire fabric_score into scoring
- Backtest: do low-construction lineups outperform?

### Sprint 3: Edge Narrative Protocol
- Research protocol for world state construction
- Structured output format (world states + scores)
- Edge memory schema
- Wire into nightly pipeline

### Sprint 4: Integration
- Full: Engine -> Fabric -> Edge -> Lock
- Calibrate fabric weight vs V3
- 7-slate backtest
- A/B test: V3 vs V3+Fabric

## Data Requirements

| Data | Source | Status |
|------|--------|--------|
| Game outcomes | backtest.db | 2,214 games |
| Player minutes by script | nba_api game logs | Build |
| Projected ownership | linestar_v2.db | Backfilling |
| Actual ownership | linestar_v2.db | Backfilling |
| Field patterns | Derived from sim | Sprint 2 |
| Narrative accuracy | Edge memory | Sprint 3 |

## Success Metrics

1. Construction leverage: low construction-own lineups outperform high at same FP?
2. Game script calibration: predicted scenarios match actuals within 5%?
3. Narrative accuracy: Edge world states align with outcomes >50%?
4. Portfolio: Fabric+Narrative beats V3-only on 7-slate benchmark?
