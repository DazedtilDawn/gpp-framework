# DFS GPP Strategy Bible — Edge's Playbook

This is the distilled knowledge of GPP tournament strategy. Every principle is backed by data from our 38,856-record backtest database and 314 days of historical analysis. This isn't theory — it's what actually works.

---

## Core Philosophy: Leverage × Correlation × Ceiling

**GPP tournaments pay the top ~5%.** The other 95% gets nothing. This means:
- Being "right" about a player doesn't matter if everyone else is also right
- Being "wrong" about 4 players doesn't matter if your other 4 go nuclear
- The ONLY thing that matters is: did your lineup outscore 95% of the field?

**The Formula:** `GPP Value = (Actual FP - Field Average FP) × (1 / Ownership%)`

A player who scores 55 FP at 3% ownership generates 18.3x the GPP value of the same score at 30% ownership. This is THE fundamental insight.

---

## The Eight-Layer Edge Stack

### Layer 1: Ownership Leverage (±1.36 FP)
**What:** Bonus for low-owned players, penalty for chalk
**Why:** Backtest of 34,138 player-games shows <5% owned players smash ceilings at 2.3x the rate of chalk
**Key insight:** Don't fade chalk blindly. Cheap punts (<$5K) at high ownership (>15%) still have 29.8% ceiling breach rate — they're correctly priced, not traps
**Sweet spot:** 2-8% ownership is the GPP goldmine

### Layer 2: PAC Edge — Pace-Adjusted Ceiling (±0.58 FP)
**What:** Compares per-minute production rate against projection efficiency
**Why:** PPG/Proj ratio >1.2 yields 43.3% smash rate — the strongest single predictor we have
**Key insight:** PAC catches two things: (1) players whose recent per-minute production suggests they're underpriced, and (2) players whose projections are inflated by garbage time minutes
**Data:** 19,020 player-games in PAC database

### Layer 3: Game Environment (+0.09 FP)
**What:** Vegas-implied total and pace adjustment
**Why:** Game environment is the #1 macro predictor. A 235-total game produces ~15% more FP than a 210-total game
**Key insight:** Stack INTO high-total games. The game environment lifts ALL players, which means your correlated stack gets a tide-lifts-all-boats bonus

### Layer 4: Garbage Time Trap (-1.17 FP)
**What:** Identifies players whose stats are inflated by garbage time minutes
**Why:** Garbage time production doesn't repeat. A player averaging 35 FP but getting 8 of those in 4th-quarter blowouts will underperform in competitive games
**Key insight:** Cross-reference with PAC — if per-minute production is low but total stats are high, that's a garbage time signal

### Layer 5: Injury Cascade (up to +3.59 FP)
**What:** Pre-computed usage boost when a star is absent
**Why:** When LeBron sits, Reaves gets +15.0 FP of additional production (13-game sample). This is the highest-leverage single signal
**Key insight:** The cascade only fires when the star is ABSENT FROM THE SLATE. DNP-but-on-slate is a blind spot we're still working on
**Database:** 404 injury cascade relationships

### Layer 6: Defensive Sieve (variable)
**What:** Position-specific matchup advantage against weak defenses
**Why:** A Center facing Washington's rim defense gets +2.8 FP of expected production boost
**Key insight:** Sieve and pace-up should be negatively correlated (Melody's insight). A team that plays fast AND is bad defensively is double-counted if not careful
**Top targets:** C vs WAS +2.8, PG vs UTA +2.7, PF vs MEM +2.8, C vs CHI +2.6

### Layer 7: Team Correlations (in sim matrix)
**What:** Real teammate correlations from DFS data replace generic assumptions
**Why:** Brooklyn teammates correlate at +0.77 (raw) → +0.27 (DFS-adjusted). Denver at +0.30 → +0.13. Using generic +0.20 for everyone leaves value on the table
**Key insight:** Bring-back correlation (opposing players in same game) is NEGATIVE (-0.02 in DFS matrix). Anti-bring-back is a structural edge

### Layer 8: Slate-Size Multiplier (×1.0-1.3)
**What:** Scales GPP aggressiveness based on number of games
**Why:** Small slates = forced chalk concentration, so contrarian plays have MORE leverage. Large slates = more player options dilute ownership naturally
**Scaling:** 2-game=×1.3 (aggressive), 7-10 game=×1.0 (standard)

---

## Lineup Construction Archetypes

### ⚡ BARBELL (Single-Entry GPP)
- 2-3 premium studs ($10K+) + 3-4 min-salary punts ($3-4K)
- Maximum ownership leverage — chase the ultra-low-owned ceiling plays
- Best for: single-entry contests where you need one lineup to win outright
- Historical: drove our best results (Feb 26 top 1.3%, Feb 23 top 2%)

### 📊 BALANCED (Multi-Entry GPP)
- 2-3 mid-salary core ($6-9K) + 1-2 studs + 1-2 value plays
- Catches the $5.5-9.5K players that BARBELL systematically misses
- Max 2 min-salary punts — forces mid-tier player exploration
- Historical: wins 6/7 backtested slates when combined with other archetypes

### 🔗 STACKER (Correlation-Maximizer)
- Deep 3-4 player team stacks for correlated upside
- Correlation-first scoring: 4th teammate = +0.730 correlation with stack
- Best for: high-total games where an entire team could boom
- 100% of perfect lineups in our data were team-stacked

### 💵 CASH (Double-Ups / 50-50s)
- Zero ownership leverage — chalk is FINE in cash games
- Heavy floor weighting — minimize variance, maximize consistency
- 3+ mid-salary players — solid, reliable production
- No stacking required — independent outcomes reduce variance

---

## Stacking Rules by Slate Size

| Slate Size | Primary Stack | Secondary | Bring-Back |
|------------|--------------|-----------|------------|
| 2 games | 3-2-2 or 4-4 | Required | Never |
| 3-6 games | 3-2 or 2-2-2 | Optional | Avoid |
| 7-10 games | 2-2 | Optional | Avoid |

**Why:** Smaller slates force correlation because fewer game environments exist. On a 2-game slate, you MUST stack heavily because there are only 2 boom scenarios possible.

---

## Salary Construction

**Backtest truth from optimal lineups:**
| Tier | % of Optimal Lineups | Avg FP |
|------|---------------------|--------|
| Stud ($9.5K+) | 27% (~2.2 per lineup) | 57.3 |
| High-Mid ($7.5-9.5K) | 40% (~3.2 per lineup) | 52.2 |
| Mid ($5.5-7.5K) | 24% (~1.9 per lineup) | 50.6 |
| Low-Mid ($4-5.5K) | 7% (~0.6 per lineup) | 48.2 |
| Punt (<$4K) | 2% (~0.1 per lineup) | 48.8 |

**Key insight:** Perfect lineups use 98.7-99.5% of the $50K salary cap. Minimum salary floor = $49,000.
**The high-mid ($7.5-9.5K) tier is the most represented** — this is where the engine's balanced archetype targets.

---

## Pattern Library (Learned from Post-Mortems)

### Patterns That Hit
- **Backup Center Cascade:** When a starting C sits, backup C gets +12-17 FP at <5% ownership. This is the highest-leverage repeatable pattern. (Queta, Ayton, Landale, Gafford all hit in backtests)
- **Pace-Up + Weak Defense Stack:** High vegas total + bottom-5 defense = game environment bonus across the whole team
- **Low-Salary Hot Streak:** Players <$5K on 3+ game hot streaks breach ceilings at 29.8% rate when >15% owned — these are correct chalk, NOT traps

### Patterns That Trap
- **Revenge Game Narrative:** No statistical edge. The "LeBron vs his old team" narrative adds zero predictive value
- **Bring-Back Construction:** Opposing players in the same game correlate NEGATIVELY (-0.02). Never pair bring-backs
- **Garbage Time Producers:** Players with high total stats but low per-minute production in competitive quarters. PAC delta catches this

### Open Questions
- **Blowout Hangover:** Does a team that won by 30+ underperform the next night? Melody flagged this pattern but it's unvalidated
- **Second-Order Cascades:** When a star sits, the opponent's defense gets easier — do OPPOSING players benefit? Untested signal
- **DNP-but-on-Slate:** Players listed on the slate but who end up DNP don't trigger cascades. Need a detection mechanism

---

## Contest Selection Strategy

| Contest | Entry | Strategy | Archetype |
|---------|-------|----------|-----------|
| $5 Single-Entry | $5 | Max leverage, one shot | ⚡ BARBELL |
| $5 Multi/13K | $5-15 (3 entries) | Portfolio coverage | ⚡ + 📊 + 🔗 |
| $18 Multi/13K | $18-54 (3 entries) | Portfolio coverage | ⚡ + 📊 + 🔗 |
| $5 Double-Up | $5 | Floor-first | 💵 CASH |

---

## Engine Reference

**CLI:**
```bash
# GPP single-entry (v1 behavior)
python3 scripts/gpp_auto.py <slate.csv> --sims 20000 --num-lineups 3 --mode gpp --strategy single

# GPP multi-entry (archetype diversity)
python3 scripts/gpp_auto.py <slate.csv> --sims 20000 --num-lineups 3 --mode gpp --strategy multi

# Cash game
python3 scripts/gpp_auto.py <slate.csv> --sims 20000 --num-lineups 3 --mode cash
```

**Key Data:**
- `data/stats/backtest.db` — 38,856 records, 314 days, PAC data (19K), injury cascades (404)
- `data/stats/nba_stats.db` — 5,117 players, 555 aliases
- `data/stats/period_map.json` — LineStar period ID mapping
- `data/slates/` — daily CSV files from LineStar scraper

**LineStar API:** `https://www.linestarapp.com/DesktopModules/DailyFantasyApi/API/Fantasy/GetSalariesV5?periodId={id}&site=1&sport=2` (unauthenticated)
