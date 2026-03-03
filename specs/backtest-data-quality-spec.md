# Backtest & Data Quality Specification
## Created: 2026-03-02 | Authors: Andy + Axiom

---

## Discovery: LineStar Historical Data Access

LineStar Angular scope exposes ALL historical NBA/DK periods back to Oct 2024.
Each period contains per-player: Projection (PP), Actual Scored (PS), Salary (SAL),
Projected Ownership (Owned), Position (POS), Game (GI), PPG, Floor/Ceiling,
VegasImplied, and player status (STAT).

Access: navigate to /Projections/Sport/NBA/Site/DraftKings/PID/{periodId}
Period IDs: 2516=Mar2, 2515=Mar1, 2514=Feb28, continuous daily.

---

## Data Quality Framework

### Quality Flags (per player-game)

| Flag | Detection | ProjWt | OwnWt | SimWt |
|------|-----------|--------|--------|-------|
| clean | Normal minutes, competitive game | 1.0 | 1.0 | 1.0 |
| blowout_win | Team won by 20+ | 0.5 | 1.0 | 0.7 |
| blowout_loss | Team lost by 20+ | 0.5 | 1.0 | 0.7 |
| injury_exit | Minutes <60% of season avg | 0.0 | 1.0 | 0.0 |
| garbage_time | Bench + blowout + min 2x normal | 0.3 | 0.5 | 0.2 |
| minute_cap | Returning from injury restriction | 0.3 | 1.0 | 0.3 |
| status_miss | Projected <1.0 but actual >10 | 0.0 | 0.0 | 0.0 |
| overtime | Game went past regulation | 0.7 | 1.0 | 0.8 |

### Three Models (different weights for each)
1. Projection Accuracy — clean games only
2. Ownership Calibration — all games (ownership set pre-game)
3. Sim/Leverage — clean + blowouts, NOT injuries/status misses

---

## PAC Delta: Pace-Adjusted Ceiling

Core: Don't adjust raw data. Derive a stat capturing the gap between what
happened and what WOULD have happened in a full normal game.

### Calculation
  fp_per_min = actual_fp / minutes_played
  pac = fp_per_min x season_avg_minutes
  pac_delta = pac - actual_fp
  pac_delta_pct = pac_delta / actual_fp

### Stats Per Player-Game
actual_fp, minutes, fp_per_min, pac, pac_delta, pac_delta_pct,
game_margin, quality_flag

### Edge Signals
1. Suppressed Ceiling — rolling 5-game PAC Delta avg. High = underpriced.
2. Inflated Floor — PAC consistently < actual = garbage time beneficiary. Fade.
3. True Production Rate — fp_per_min on clean games only. Purest quality measure.

### Future Blended Projection
  our_proj = (ls_wt x linestar) + (pac_wt x recent_pac) + (trend_wt x rate_trend)

Foundation for Gate 7 (own projection model).

---

## Implementation: 4 Phases
1. Historical Scraper — pull all LineStar periods, store in SQLite
2. Quality Tagging — cross-ref game scores + minutes for flags
3. PAC Calculation — derive stats, build rolling averages
4. Model Training — accuracy analysis, ownership curves, sim tuning

Data volume: ~150 days x ~100 players = ~15K player-game records.
