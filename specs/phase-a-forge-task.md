# Phase A: Lane Extraction — Forge Task

**Priority**: Immediate
**Constraint**: Non-breaking refactor — existing `--v2` behavior must be preserved
**Method**: Add `--v3` CLI flag. When off, engine runs exactly as today. When on, uses four-voice scoring.

## Files to Modify
- `scripts/gpp_auto.py` (primary)

## Files to Read (context)
- `specs/v3-harmony-engine.md` — architecture spec
- `data/artifacts/engine_v3_composer_spec.md` — Forge's own implementation spec
- `data/artifacts/engine_audit_mar4.md` — known bugs reference

## Deliverables (3 commits)

### Commit 1: Voice Functions + CLI Flag (~150 lines new)

Add `--v3` CLI argument (default False).

Add 4 voice functions after the existing signal functions:

```python
def compute_voice_melody(cascade_bonus, env_ceil_adj, stack_target_bonus) -> np.ndarray:
    """Opportunity voice [0.80, 1.20]"""
    # cascade: normalize from FP-additive to multiplier
    cascade_mult = np.clip(1.0 + cascade_bonus / 20.0, 0.90, 1.15)
    # game environment: normalize env_ceil_adj to multiplier
    env_mult = np.clip(1.0 + env_ceil_adj / 10.0, 0.90, 1.10)
    # stack target: already a multiplier, clip
    stack_mult = np.clip(stack_target_bonus, 0.95, 1.10)
    raw = cascade_mult * env_mult * stack_mult
    return np.clip(raw, 0.80, 1.20)

def compute_voice_harmony(floor_reliability, pac_edge, sieve_bonus) -> np.ndarray:
    """Confidence voice [0.80, 1.20]"""
    # floor reliability: single-homed here (removed from Leverage + sampling + scoring)
    floor_mult = np.clip(1.0 + 0.10 * floor_reliability, 0.95, 1.10)
    # PAC edge: normalize to multiplier
    pac_mult = np.clip(1.0 + pac_edge / 15.0, 0.90, 1.10)
    # defensive sieve: normalize to multiplier
    sieve_mult = np.clip(1.0 + sieve_bonus / 8.0, 0.95, 1.10)
    raw = floor_mult * pac_mult * sieve_mult
    return np.clip(raw, 0.80, 1.20)

def compute_voice_bass(dnp_mask, rotation_risk, recency_soft, recency_hard,
                       q_mask, garbage_trap, game_scripts=None) -> np.ndarray:
    """Risk voice [0.00, 1.00]"""
    n = len(dnp_mask)
    bass = np.ones(n, dtype=float)
    bass[dnp_mask] = 0.0
    bass[recency_hard] = 0.0
    # Q-status: 0.5x (not a kill, but significant)
    if q_mask is not None:
        bass[q_mask] *= 0.5
    # Rotation risk: 0.85x
    bass[rotation_risk] *= 0.85
    # Recency soft: 0.7x
    bass[recency_soft] *= 0.7
    # Garbage trap: conditional — only in non-shootout (if game_scripts available)
    if garbage_trap is not None:
        bass[garbage_trap] *= 0.7
    return np.clip(bass, 0.0, 1.0)

def compute_voice_rhythm(own_leverage, salaries, projected, surprise_bonus,
                         gpp_strength) -> np.ndarray:
    """Leverage voice [0.50, 2.00]"""
    # ownership leverage: normalize to multiplier (already scaled by gpp_strength)
    own_mult = np.clip(1.0 + own_leverage / 8.0, 0.70, 1.40)
    # salary efficiency
    eff = projected / np.clip(salaries / 1000.0, 1.0, None)
    eff_mult = np.clip(1.0 + (eff - 4.5) / 20.0, 0.90, 1.10)
    # surprise: normalize to multiplier (single-homed, removed from Leverage column)
    surprise_mult = np.clip(1.0 + surprise_bonus / 3.0, 0.90, 1.15)
    raw = own_mult * eff_mult * surprise_mult
    return np.clip(raw, 0.50, 2.00)

def conduct_voices(melody, harmony, bass, rhythm, 
                   has_cascade, proj_own) -> np.ndarray:
    """Conductor: resolve conflicts between voices."""
    n = len(melody)
    # Rule 1: Bass=0 already kills via multiplication
    
    # Rule 2: Strong melody + chalk penalty → soften
    strong_melody = melody > 1.10
    chalk_penalized = rhythm < 0.95
    soften = strong_melody & chalk_penalized
    rhythm_adj = rhythm.copy()
    rhythm_adj[soften] = np.maximum(rhythm[soften], 0.90)
    
    # Rule 3: Melody/Harmony dissonance → dampen both
    dissonance = ((melody > 1.10) & (harmony < 0.90)) | ((melody < 0.90) & (harmony > 1.10))
    melody_adj = melody.copy()
    harmony_adj = harmony.copy()
    melody_adj[dissonance] = 1.0 + (melody[dissonance] - 1.0) * 0.5
    harmony_adj[dissonance] = 1.0 + (harmony[dissonance] - 1.0) * 0.5
    
    # Rule 4: Cascade without momentum confirmation → dampen melody
    # (For Phase A, we don't have L5 momentum yet, so skip this rule)
    
    composite = melody_adj * harmony_adj * bass * rhythm_adj
    return composite
```

### Commit 2: Wire v3 into Pipeline (~80 lines changed)

When `--v3` is active:

**In Phase 6 (Leverage)**: Compute and store voice columns
```python
if args.v3:
    df["V3_Melody"] = compute_voice_melody(cascade, env_adj, 
                                            df.get("StackTargetBonus", np.ones(len(df))))
    df["V3_Harmony"] = compute_voice_harmony(floor_reliability, pac_edge, sieve)
    df["V3_Bass"] = compute_voice_bass(dnp_mask, rotation_risk, recency_soft, recency_hard,
                                        q_mask, df["GarbageTrap"].to_numpy())
    df["V3_Rhythm"] = compute_voice_rhythm(own_leverage, salaries, projected,
                                            df["SurpriseBonus"].to_numpy(), args.gpp_strength)
    df["V3_Composite"] = conduct_voices(df["V3_Melody"].to_numpy(), 
                                         df["V3_Harmony"].to_numpy(),
                                         df["V3_Bass"].to_numpy(),
                                         df["V3_Rhythm"].to_numpy(),
                                         df.get("CascadeBonus", np.zeros(len(df))) > 0,
                                         df["ProjOwn"].to_numpy())
    
    # V3 Leverage replaces additive soup with single composite
    df["Leverage"] = (df["OptimalPct"] - df["ProjOwn"]) * df["V3_Composite"]
    df["OwnEV"] = df["Leverage"] * df["Projected"]
```

**In Phase 8 (Sampling)**: Replace multi-signal weights
```python
if args.v3:
    v3_comp = df["V3_Composite"].to_numpy(dtype=float)
    weights = optimal_component * v3_comp
    weights[dnp_mask] = 0.0
else:
    # existing weight computation unchanged
    weights = optimal_component * leverage_component * hot_boost * floor_mult
    ...
```

**In Phase 8 (Lineup Scoring)**: Replace multi-signal scoring
```python
if args.v3:
    v3_scores = df["V3_Composite"].to_numpy(dtype=float)
    lineup_v3 = float(np.mean(v3_scores[lineup_arr]))
    gpp_score = lineup_proj * lineup_v3
else:
    # existing gpp_score computation unchanged
    ...
```

### Commit 3: Story Card Output (~60 lines new)

After lineup generation, if `--v3`:
```python
def print_story_card(lineup_dict, df, voice_cols):
    """Print narrative breakdown for each lineup."""
    print("\n📜 STORY CARD")
    for idx in lineup_dict["indices"]:
        row = df.iloc[idx]
        melody = row["V3_Melody"]
        harmony = row["V3_Harmony"]
        bass = row["V3_Bass"]
        rhythm = row["V3_Rhythm"]
        composite = row["V3_Composite"]
        
        # Classify
        crescendo = melody > 1.05 and harmony > 1.05 and rhythm > 1.05
        dissonance = (melody > 1.10 and harmony < 0.90) or vice versa
        
        icon = "🎵" if crescendo else ("⚠️" if dissonance else "🎶")
        print(f"  {icon} {row['Name']:20s} ({row['Team']}) "
              f"M={melody:.2f} H={harmony:.2f} B={bass:.2f} R={rhythm:.2f} "
              f"→ {composite:.2f}x")
    
    # Lineup narrative
    teams = [df.iloc[i]["Team"] for i in lineup_dict["indices"]]
    from collections import Counter
    stack = Counter(teams).most_common(2)
    print(f"\n  Narrative: {stack[0][1]}-{stack[1][1] if len(stack)>1 else 0} "
          f"stack ({stack[0][0]} primary)")
```

## Testing

After all 3 commits:
```bash
# v2 unchanged (regression check)
python3 scripts/gpp_auto.py --csv data/slates/tonight_mar4.csv --sims 5000 --num-lineups 3

# v3 new mode
python3 scripts/gpp_auto.py --csv data/slates/tonight_mar4.csv --sims 5000 --num-lineups 3 --v3

# Compare outputs — v2 must be IDENTICAL to current. v3 should show Story Cards.
```

## What NOT to Change
- Monte Carlo simulation (Phase 4) — untouched
- Lineup construction mechanics (Phase 8 optimizer) — untouched  
- CSV parsing / team filtering / name normalization — untouched
- Any existing function signatures — untouched
- `--v2` default behavior — must be IDENTICAL

## Success Criteria
- `--v3` flag works, produces Story Card output
- No double-counting: floor_reliability appears ONCE (Harmony), SurpriseBonus appears ONCE (Rhythm)
- v2 regression: identical output with and without `--v3` flag when it's off
