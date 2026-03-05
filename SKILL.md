---
name: gpp-engine
description: DFS GPP lineup optimization system for DraftKings NBA. Use when Andy asks to run lineups, analyze slates, research players, or do post-mortems. Covers the full nightly pipeline from slate pull through lock.
---

# GPP Intelligence System — V3 Harmony Engine

## What This System Does

Generates optimized GPP lineups for DraftKings NBA Classic format using a **four-voice multiplicative scoring architecture** backed by 314 slates of historical data.

## Architecture: The Four Voices

Every player is scored by four independent voices that MULTIPLY together:

```
Score = Projection × Melody × Harmony × Bass × Rhythm
```

| Voice | Range | What It Answers | Signals |
|-------|-------|----------------|---------|
| **♩ Melody** | [0.80–1.20] | WHY this player tonight? | Injury cascade, Vegas O/U, team implied total, stack affinity |
| **♩ Harmony** | [0.80–1.20] | Does data CONFIRM it? | L5 momentum (hot/ice/normal), DVP, pace differential, PAC edge, floor reliability |
| **♩ Bass** | [0.00–1.00] | Is it structurally SOUND? | Rotation gate, recency, Q-status, garbage trap |
| **♩ Rhythm** | [0.50–2.00] | Does the field SEE it? | Ownership leverage, salary efficiency, surprise score |

**Key principle**: Signals must AGREE to amplify. 4-signal agreement = 21.6% smash rate (2x baseline). Cascade alone with normal momentum is WORSE than no cascade.

**Conductor rules**:
1. Bass = 0 → dead play, no override
2. Strong melody + chalk → soften chalk penalty (Hot+Chalk = +3.9 surplus)
3. Melody/Harmony disagree → dampen both toward neutral
4. Cascade without momentum confirmation → dampen melody 60%

## Nightly Pipeline

### Step 1: Pull Slate
```bash
# Get DraftKings draftgroup from lobby API
python3 -c "
import urllib.request, json
url = 'https://www.draftkings.com/lobby/getcontests?sport=NBA'
req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
data = json.loads(urllib.request.urlopen(req, timeout=15).read())
for dg in data.get('DraftGroups', []):
    print(f\"DG {dg['DraftGroupId']}: {dg['GameCount']} games, {dg.get('ContestStartTimeSuffix','')} {dg['StartDateEst']}\")
"
```

### Step 2: Build CSV from DK Draftables API
```bash
# Pull draftables for target draftgroup
# https://api.draftkings.com/draftgroups/v1/draftgroups/{DRAFTGROUP_ID}/draftables
# Filter OUT/IR/INR players, enforce $3,500 min salary
# Mark Q/GTD players with HotCold_Flag="cold", HotCold_Pct=-10
# Set game keys: "AWAY@HOME" format
```

### Step 3: Run V3 Harmony Engine
```bash
# Copy files to /tmp for speed (SSD can hang)
cp ~/gpp_framework/scripts/gpp_auto.py /tmp/
cp ~/gpp_framework/data/stats/backtest.db /tmp/bt.db

# Single-entry GPP
python3 /tmp/gpp_auto.py /tmp/slate.csv \
  --sims 10000 --num-lineups 3 --mode gpp --strategy single \
  --v3 --db-path /tmp/bt.db

# Multi-entry: use --num-lineups 5+ for portfolio diversity
```

### Step 4: Research (Edge Agent)
Spawn Edge for:
- Injury cascade quantification (who benefits from OUT players)
- Vegas lines and game environment
- Ownership projections (who's chalk, who's contrarian)
- Player-specific intel (matchups, recent form, role changes)
- Challenges to engine picks

### Step 5: Debate
Cross-reference engine output with Edge research:
- Do Story Card narratives align with research?
- Any CRESCENDO plays that research contradicts?
- Any research finds the engine missed?
- Ownership leverage opportunities

### Step 6: Final Lineup Presentation
**ALWAYS present lineups in DraftKings slot order so Andy can enter them directly:**

```
Slot | Player                  | Team | Pos   | Salary  | FPPG | Why
─────┼─────────────────────────┼──────┼───────┼─────────┼──────┼─────────
 PG  | [player]                | XXX  | PG    | $X,XXX  | XX.X | [reason]
 SG  | [player]                | XXX  | SG/SF | $X,XXX  | XX.X | [reason]
 SF  | [player]                | XXX  | SF    | $X,XXX  | XX.X | [reason]
 PF  | [player]                | XXX  | PF    | $X,XXX  | XX.X | [reason]
  C  | [player]                | XXX  | C     | $X,XXX  | XX.X | [reason]
  G  | [player]                | XXX  | PG/SG | $X,XXX  | XX.X | [reason]
  F  | [player]                | XXX  | SF/PF | $X,XXX  | XX.X | [reason]
UTIL | [player]                | XXX  | any   | $X,XXX  | XX.X | [reason]
```

**Rules:**
- Slot order is ALWAYS: PG → SG → SF → PF → C → G → F → UTIL
- Each player must be eligible for their assigned slot (check DK position tags)
- G slot accepts PG or SG-eligible; F slot accepts SF or PF-eligible; UTIL accepts any
- Show salary total and stack breakdown below the table
- Include V3 voice highlights for key players (composite scores, crescendo flags)
- Include a one-line thesis for the lineup and why each player was selected
- This format maps 1:1 to the DraftKings entry screen for fast copy-in
- Risk factors and fallback options included after lineup table
### Step 7: Pre-Lock Check (T-30 and T-10)
```bash
python3 ~/gpp_framework/scripts/prelock_check.py --draftgroup {ID}
```
Checks DK API for late scratches, recommends swaps.

### Step 8: Post-Mortem (Next Day)
```bash
python3 ~/gpp_framework/scripts/postmortem.py --date YYYY-MM-DD
```
Compare actual vs projected, identify SMASH/BUST, update signal learnings.

## Key Data Sources

| Source | Endpoint | Auth |
|--------|----------|------|
| DK Draftables | `api.draftkings.com/draftgroups/v1/draftgroups/{id}/draftables` | None |
| DK Lobby | `draftkings.com/lobby/getcontests?sport=NBA` | None |
| LineStar | `linestarapp.com/.../GetSalariesV5?periodId={id}&site=1&sport=2` | None (dead for live) |
| Backtest DB | `~/gpp_framework/data/stats/backtest.db` | Local |
| Stats DB | `~/gpp_framework/data/stats/nba_stats.db` | Local |

## Contest Strategy

| Contest Type | Approach | Stack Depth |
|-------------|----------|-------------|
| Single-entry ($3-5K, <1000 entries) | Best single lineup, moderate leverage | 3-2 or 4-2 |
| Multi-entry ($5, 5K+ entries) | Portfolio: Primary + Contrarian + Bridge | 3-2 per lineup |
| 2-game slate | Heavy stack (3-2-2), target best game env | 4-3 or 3-2-2 |
| 7-10 game slate | Light stacks (2-2), more diversification | 2-2 |

## Proven Findings (314-Slate Analysis)

- **4-signal agreement**: 21.6% smash rate, +1.8 FP surplus
- **Hot+Low-own**: 30.5% smash, GPP value 1.74 (10x normal)
- **Cascade alone ≠ signal**: Needs momentum confirmation
- **Pace-down > pace-up**: Concentrated possessions = more smashes
- **DVP is nearly useless**: Don't chase "easy matchups"
- **Salary floor $49K+**: Perfect lineups use 98.7-99.5% of cap
- **C-PG stack anchor**: 60% of winning stacks
- **UTIL = most leverageable position**: Use for stack depth or contrarian break

## File Locations

- Engine: `~/gpp_framework/scripts/gpp_auto.py` (~3000 lines)
- Specs: `~/gpp_framework/specs/` (v3-harmony-engine.md, phase-a/b task specs)
- Backtest DB: `~/gpp_framework/data/stats/backtest.db`
- Slates: `~/gpp_framework/data/slates/`
- Artifacts: `~/gpp_framework/data/artifacts/`
- Memory: `~/gpp_framework/memory/`

## Common Issues

- **SSD hangs**: Copy scripts + DB to `/tmp/` before running
- **`edit` tool fails on symlinks**: Use real path `/Volumes/ssd-1/gpp_framework/` or `sed -i ''`
- **LineStar dead for live slates**: All ownership = 0%. Use DK FPPG as projection fallback.
- **Scout can hallucinate**: Always cross-reference Scout data against DK draftables API.
