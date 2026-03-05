# V3 Harmony Engine — Spec

**Status**: Draft
**Authors**: Axiom (architecture) + Forge (implementation constraints)
**Date**: 2026-03-04
**Goal**: Replace additive signal stacking with a four-voice narrative scoring model

---

## 1. Problem Statement

The current engine (v2.1) computes 12+ signals independently and adds them to a base projection. Signals don't know about each other. This creates:

- **Double-counting**: SurpriseScore flows into Leverage AND sampling weights
- **Floor reliability triple-counted**: 18.0x floor in Leverage + floor_mult in sampling + floor_bonus in scoring
- **Contradictions**: Player boosted by cascade AND penalized by garbage trap without awareness
- **No confirmation**: Cascade with normal momentum = WORSE than no cascade (+0.2 vs +0.6 surplus)
- **No story**: Engine can't explain WHY it likes a player

### Data Evidence (46,694 player-games)

| Signals Agreeing | Surplus | Smash Rate | Notes |
|:---:|:---:|:---:|---|
| 0 | +0.0 | 10.7% | Baseline |
| 1 | +0.5 | 13.7% | Single signal |
| 2 | +0.7 | 15.3% | Moderate |
| 3 | +0.8 | 17.4% | Good |
| 4 | +1.8 | 21.6% | **Inflection** — 3→4 jump > 0→3 |

## 2. Architecture: The Four Voices

### Pre-Scoring: Slate Narrative State (The Conductor)

Computed ONCE per slate, BEFORE player scoring:

```python
class SlateNarrative:
    target_games: List[GameNarrative]     # Ranked by game env quality
    injury_map: Dict[str, List[Cascade]]  # Star → beneficiaries
    ownership_pressure: Dict[str, float]  # Team → chalk concentration
    game_scripts: Dict[str, str]          # Game → shootout|grind|blowout
    pace_regime: Dict[str, float]         # Team → pace differential
    stack_targets: List[StackTarget]      # Ordered by narrative strength
```

### Voice 1: MELODY — The Story (Opportunity) [0.80–1.20]

**Question**: "WHY does this player have upside TONIGHT?"

Inputs: Injury cascade + Game environment (O/U) + Team implied total

Each component bounded [0.90, 1.15]. Product bounded [0.80, 1.20].
Single responsibility: Only answers "does tonight create extra opportunity?"

### Voice 2: HARMONY — The Confirmation (Confidence) [0.80–1.20]

**Question**: "Does the DATA confirm this opportunity?"

Inputs: L5 Momentum + DVP/Pace + Floor Reliability + PAC Edge

Key insight: Both HOT and ICE beat NORMAL:
- Hot (L5 > 1.3x proj): +2.5 surplus, 29.3% smash — ride the streak
- Ice (L5 < 0.7x proj): +1.5 surplus, 25.4% smash — buy the dip
- Normal (0.9-1.1x): +0.3 surplus, 12.0% smash — dead money

Pace-down is counterintuitively BETTER: +1.2 surplus vs +0.5 neutral.
DVP is nearly useless as primary signal — use as light confirmation only.

### Voice 3: BASS — The Foundation (Risk) [0.00–1.00]

**Question**: "Is this structurally sound?"

Inputs: Rotation gate + Recency + Q-Status + Garbage trap

Can KILL a play (0.0). Never amplifies. Uses min() for worst risk factor.
Garbage trap is CONDITIONAL on game script (suppressed in shootouts).

### Voice 4: RHYTHM — The Timing (Leverage) [0.50–2.00]

**Question**: "Does the field see this?"

Inputs: Ownership leverage + Salary efficiency + Surprise score

Widest range — ownership is #1 GPP differentiator.
CRITICAL: Don't penalize chalk when melody is strong (Hot+Chalk = +3.9 surplus).

## 3. The Conductor: Conflict Resolution

```python
def conduct(melody, harmony, bass, rhythm, player):
    # Rule 1: Bass=0 → dead. No override.
    # Rule 2: Strong melody + chalk → soften chalk penalty (floor 0.90)
    # Rule 3: Melody/Harmony disagree → reduce both toward neutral
    # Rule 4: Cascade without momentum confirmation → dampen melody 0.6x
    return melody * harmony * bass * rhythm
```

## 4. Story Card Output

Every player gets a Story Card explaining each voice.
Every lineup gets a Narrative Card explaining the thesis.
If we can't explain it, we don't trust it.

## 5. Migration Path

**Phase A**: Lane assignment (refactor only, no new signals)
- Assign signals to voices, remove double-counts, bound ranges
- Backtest v2.1 vs v3-A on 7 holdout slates

**Phase B**: Wire new signals (L5 Momentum, Vegas, Pace-Down)
- Backtest v3-A vs v3-B

**Phase C**: Conductor + Portfolio archetypes
- Conflict resolution, cascade confirmation, chalk override
- Backtest full v3 vs v2.1

## 6. Signal Budget

| Voice | Range | Max Impact | Budget |
|:---|:---:|:---:|:---|
| Melody | [0.80, 1.20] | ±20% | Opportunity story |
| Harmony | [0.80, 1.20] | ±20% | Data confirmation |
| Bass | [0.00, 1.00] | -100% to 0% | Risk floor |
| Rhythm | [0.50, 2.00] | -50% to +100% | Ownership leverage |

Combined range: 0.00 to 2.88x. Practical: 0.50 to 1.73x.
Crescendo (all voices above neutral): 1.40x+

## 7. Success Criteria

| Metric | v2.1 | v3 Target |
|:---|:---:|:---:|
| Avg FP (7-slate) | 276.2 | 290+ |
| Capture rate | 62.5% | 66%+ |
| P(>300) per lineup | ~13% | 18%+ |
| Double-count bugs | 3 known | 0 |
| Explainability | None | Story Card |

## 8. Signal → Voice Mapping

| Signal | Voice | Status |
|:---|:---|:---|
| Injury Cascade | Melody | Existing |
| Game Environment → Vegas O/U | Melody | UPGRADE |
| Stack Target Affinity | Melody | Existing |
| L5 Momentum | Harmony | NEW |
| DVP/Defensive Sieve | Harmony | Existing (demoted) |
| Pace Differential | Harmony | NEW |
| Floor Reliability | Harmony | Existing (single-homed) |
| PAC Edge | Harmony | Existing |
| Rotation Gate | Bass | Existing |
| Recency Gate | Bass | Existing |
| Q-Status | Bass | Existing |
| Garbage Trap | Bass | Existing (conditional) |
| Ownership Leverage | Rhythm | Existing |
| Salary Efficiency | Rhythm | Existing |
| Surprise Score | Rhythm | Existing (single-homed) |

**Removed (double-counts)**: floor_reliability from Leverage, SurpriseBonus from Leverage, cold_bounce hot_boost (replaced by L5 Momentum)
