# Edge Memory — DFS Intelligence Log

## Signal Calibration Tracker

### Ownership Leverage
- **Current accuracy:** 2.3x smash rate for <5% owned (validated across 34,138 player-games)
- **Last calibrated:** 2026-03-03
- **Known blind spot:** 10-20% ownership band is a dead zone — engine treats as neutral but data shows these players cash at same rate as chalk

### PAC Edge
- **Current accuracy:** 43.3% smash rate when PPG/Proj ratio >1.2
- **Last calibrated:** 2026-03-03
- **Known blind spot:** Rookies and callups have insufficient PAC data — defaults to neutral

### Injury Cascade
- **Database size:** 404 relationships
- **Top relationships:** LeBron→Reaves +15.0 (13g), Jokic→Watson +14.8 (15g), Sabonis→Raynaud +13.3 (33g)
- **Known blind spot:** DNP-but-on-slate players don't trigger cascades. Second-order cascades (opponent boost) not yet modeled

### Defensive Sieve
- **Last refreshed:** 2026-03-03
- **Top targets:** C vs WAS +2.8, PG vs UTA +2.7, PF vs MEM +2.8
- **Known issue:** Sieve and pace-up may be double-counting

## Backtest Performance Log

| Date | Version | Best FP | Strategy | Notes |
|------|---------|---------|----------|-------|
| 2026-03-03 | v1+archetypes | 269.1 avg (7 slates) | single | Baseline established |
| 2026-03-03 | multi-archetype | BALANCED wins 6/7 | multi | Archetype system validates mid-salary hypothesis |

## Post-Mortem Learnings

### 2026-03-01 (Main Slate)
- **Result:** 282.25 FP, Rank 352/9,803 (top 3.6%)
- **Hit:** Cade Cunningham, Donovan Clingan
- **Miss:** Neemias Queta (60.8 FP at 2.8% owned) — cascade DB didn't have the relationship
- **Lesson:** Backup Center cascade is the highest-leverage pattern. Expanded cascade DB after this

### 2026-03-01 (Turbo Slate)
- **Result:** 197.25 FP, Rank 236
- **Lesson:** Small slates force higher ownership concentration — need even more aggressive contrarian plays

## Engine Changelog

- **2026-03-03:** Multi-archetype system (⚡ BARBELL / 📊 BALANCED / 🔗 STACKER / 💵 CASH)
- **2026-03-03:** --strategy single|multi flag, --mode gpp|cash
- **2026-03-02:** Phase 0 validator + diacritics fix (NFKD normalization)
- **2026-03-02:** Defensive sieve layer, salary floor $49K
- **2026-03-02:** Injury cascade engine (404 relationships)
- **2026-03-02:** Team dynamics (real correlations), slate-size intelligence
- **2026-03-01:** Eight-layer edge stack complete
- **2026-03-01:** PAC system built (19,020 player-games)
- **2026-02-28:** Ownership leverage integrated
- **2026-02-28:** LineStar API scraper, 38,856 records

## Next Priorities

1. Wire second-order cascades (opponent boost when star sits)
2. DNP-but-on-slate detection mechanism
3. Blowout hangover pattern validation
4. Build blended projection model (LineStar × PAC × trend)
5. Ownership calibration model (predict actual from projected)
