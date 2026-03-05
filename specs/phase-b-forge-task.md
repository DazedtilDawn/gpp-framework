# Phase B: Wire New Alpha Signals — Forge Task

**Priority**: Immediate (Phase A landed +20.9 FP, Phase B adds the real alpha)
**Depends on**: Phase A commits (397891b, 62845b4, 5b59bca)
**Target file**: `scripts/gpp_auto.py`
**IMPORTANT**: Use real path `/Volumes/ssd-1/gpp_framework/scripts/gpp_auto.py` for edits, OR use `sed -i ''`

## Context
Phase A reorganized signals into four voices. Phase B wires THREE new signals from data already in our database:
- 37,790 L5 momentum records
- 2,212 Vegas game environments
- 10,081 pace differential records

## Three Signals to Wire

### Signal 1: L5 Momentum → HARMONY voice

**Data source**: `player_matchup` table in backtest.db — `l5_fppg` column

**Load step**: In Phase 3.6 area (around `compute_l5_averages`), also load `l5_fppg` from player_matchup for the current slate date. Store as `df["L5_FPPG"]` column.

For LIVE runs (no player_matchup data): use `compute_l5_averages()` which already queries the backtest DB for recent L5 data. If neither source has data, default L5_FPPG = projected (ratio 1.0 = neutral).

**In `compute_voice_harmony()`**: Add `l5_fppg` and `projected` as parameters.
```python
# L5 Momentum: hot and ice beat normal (mean reversion + momentum)
l5_ratio = l5_fppg / np.clip(projected, 1.0, None)
momentum_mult = np.ones_like(l5_ratio)
hot = l5_ratio > 1.3
ice = l5_ratio < 0.7
normal = (l5_ratio >= 0.9) & (l5_ratio <= 1.1)
momentum_mult[hot] = 1.10
momentum_mult[ice] = 1.05
momentum_mult[normal] = 0.95
# Blend into harmony
raw = floor_mult * pac_mult * sieve_mult * momentum_mult
```

### Signal 2: Vegas O/U + Implied Total → MELODY voice

**Data source**: `game_environment` table — `vegas_over_under`, `home_implied_total`, `away_implied_total`

**Load step**: Query game_environment for the slate date. Build lookup: `game_key → (over_under, home_implied, away_implied)`. For each player, look up their game and team to get team-specific implied total.

Store as: `df["VegasOU"]` and `df["TeamImplied"]` columns.

For LIVE runs: if no game_environment data, fall back to existing EnvCeilAdj (no change).

**In `compute_voice_melody()`**: Add `vegas_ou` and `team_implied` as parameters. REPLACE the `env_ceil_adj` usage when Vegas data is available.
```python
# Vegas environment: real O/U replaces projection-based estimate
has_vegas = vegas_ou > 0
env_mult = np.ones_like(vegas_ou)
env_mult[has_vegas] = np.clip(1.0 + (vegas_ou[has_vegas] - 225) / 200.0, 0.90, 1.10)
# Fallback: use env_ceil_adj for players without Vegas data
env_mult[~has_vegas] = np.clip(1.0 + env_ceil_adj[~has_vegas] / 10.0, 0.90, 1.10)

# Team implied total: team-level scoring environment
has_implied = team_implied > 0
impl_mult = np.ones_like(team_implied)
impl_mult[has_implied] = np.clip(1.0 + (team_implied[has_implied] - 112) / 200.0, 0.90, 1.10)
```

### Signal 3: Pace-Down Contrarian → HARMONY voice

**Data source**: `player_matchup` table — `pace_diff_pct` column

**Load step**: Same query as L5 momentum. Store as `df["PaceDiff"]` column.

**In `compute_voice_harmony()`**: Add `pace_diff` parameter.
```python
# Pace differential: pace-down is counterintuitively better
# Concentrated possessions + lower ownership = leverage
pace_mult = np.ones_like(pace_diff)
pace_down = pace_diff < -5.0
pace_up = pace_diff > 5.0
pace_mult[pace_down] = 1.05
pace_mult[pace_up] = 1.02
# Blend into harmony
raw = floor_mult * pac_mult * sieve_mult * momentum_mult * pace_mult
```

## Conductor Rule 4 (activate)

In `conduct_voices()`, Rule 4 is currently a placeholder for Phase B:
```python
# Rule 4: Cascade without momentum confirmation → dampen melody
# NOW ACTIVE: l5_ratio near 1.0 means momentum doesn't confirm cascade
has_cascade_flag = has_cascade  # bool array
l5_neutral = (l5_ratio >= 0.9) & (l5_ratio <= 1.1)
unconfirmed = has_cascade_flag & l5_neutral
melody_adj[unconfirmed] = 1.0 + (melody[unconfirmed] - 1.0) * 0.6
```

Pass `l5_ratio` to `conduct_voices()` for this rule.

## Deliverables

### Commit 1: Data Loading (~50 lines)
- Load L5_FPPG, PaceDiff, VegasOU, TeamImplied from backtest DB
- Store as DataFrame columns
- Graceful fallback when data missing

### Commit 2: Wire into Voice Functions (~40 lines changed)
- Update `compute_voice_harmony()` signature + body (momentum + pace)
- Update `compute_voice_melody()` signature + body (vegas + implied)
- Update `conduct_voices()` with Rule 4 (cascade confirmation)
- Update the call sites in Phase 6 to pass new columns

### Commit 3: Updated Story Cards (~15 lines)
- Story Card output now shows L5 ratio, Vegas O/U, pace context per player

## Testing
```bash
cd /tmp
cp ~/gpp_framework/scripts/gpp_auto.py /tmp/gpp_auto_v3b.py
cp ~/gpp_framework/data/stats/backtest.db /tmp/bt.db

# Phase B v3 test
python3 /tmp/gpp_auto_v3b.py /tmp/bt_20260225.csv --sims 5000 --num-lineups 3 --v3 --db-path /tmp/bt.db 2>&1 | tail -60

# v2 regression (must be identical to before Phase B)
python3 /tmp/gpp_auto_v3b.py /tmp/bt_20260225.csv --sims 5000 --num-lineups 3 --no-v3-shadow --db-path /tmp/bt.db 2>&1 | tail -20
```

## What NOT to Change
- v2 mode behavior (--v3 off) — ZERO regression
- Monte Carlo simulation
- Lineup construction mechanics
- Phase A voice functions (only EXTEND, not replace)
