# TASK: gate1-postmortem-analyzer

## Objective
Build Gate 1 post-mortem tooling for DraftKings NBA DFS contest CSVs:
- `scripts/postmortem.py` (single-contest analyzer)
- `scripts/review_aggregator.py` (cross-review insights)

## Plan
- [x] Inspect and lock CSV parsing strategy using real file schema
- [x] Implement `scripts/postmortem.py`
  - [x] Parse standings CSV and lineup players
  - [x] Resolve our entry via case-insensitive matching
  - [x] Compute ownership/top50/top10/common-player metrics
  - [x] Compute gap analysis and lesson/tag heuristics
  - [x] Write JSON + Markdown outputs into `reviews/`
  - [x] Print required console summary sections
- [x] Implement `scripts/review_aggregator.py`
  - [x] Load JSON reviews from `reviews/`
  - [x] Support `--last N` day filtering
  - [x] Generate `insights/summary.md` with requested aggregate insights
- [x] Make scripts executable
- [x] Verification
  - [x] Run: `python scripts/postmortem.py reviews/contest-standings-188469801.csv --our-entry "Axiom83" --date 2026-03-01 --slate main --entry-fee 5`
  - [x] Confirm generated `reviews/2026-03-01-main.json` and `.md`
  - [x] Run: `python scripts/review_aggregator.py`
  - [x] Confirm generated `insights/summary.md`
- [x] Finalize review notes and attempt required completion event

## Constraints
- Use Python 3 with shebang `#!/usr/bin/env python3`
- Keep scope limited to required scripts and artifacts
- Avoid destructive git operations

## Risks
- DraftKings export columns may be inconsistent across files
  - Mitigation: robust parsing with clear fallbacks and validation errors
- `%Drafted` column in standings file may not represent global ownership
  - Mitigation: compute ownership directly from parsed lineups
- Entry-name matching could resolve multiple rows
  - Mitigation: deterministic selection (best-ranked match) and explicit warning

## Implementation Log
- Added `scripts/postmortem.py`:
  - Parses DraftKings standings CSV with robust handling of blank lineup rows.
  - Parses lineup strings via position-token regex into 8-player rosters.
  - Computes field ownership from lineups (instead of `%Drafted`, which is per-user exposure in this export).
  - Resolves target entry with case-insensitive matching and deterministic tie-break.
  - Produces console summary with gap analysis, missed players, chalk/leverage analysis.
  - Writes structured review JSON and human-readable Markdown review.
- Added `scripts/review_aggregator.py`:
  - Loads review JSONs from `reviews/`.
  - Supports `--last N` day filtering.
  - Produces `insights/summary.md` with slate win rates, percentile averages, leverage successes, chalk fade misses, ownership calibration trends, and ROI-by-fee (proxy when payout absent).
- Marked both scripts executable.

## Verification Evidence
- Syntax check:
  - `/opt/homebrew/bin/python3 -m py_compile scripts/postmortem.py scripts/review_aggregator.py`
- Required command:
  - `/opt/homebrew/bin/python3 scripts/postmortem.py reviews/contest-standings-188469801.csv --our-entry "Axiom83" --date 2026-03-01 --slate main --entry-fee 5`
  - Generated:
    - `reviews/2026-03-01-main.json`
    - `reviews/2026-03-01-main.md`
- Aggregator checks:
  - `/opt/homebrew/bin/python3 scripts/review_aggregator.py`
  - `/opt/homebrew/bin/python3 scripts/review_aggregator.py --last 7`
  - Generated:
    - `insights/summary.md`
- Completion event attempt:
  - `openclaw system event --text "Done: Gate 1 - Post-Mortem Analyzer built with console output, JSON review, and aggregator" --mode now`
  - Result: failed due local gateway unavailable (`gateway closed 1006`).

## Review
- Result: Gate 1 functionality is implemented and validated locally with the provided real CSV.
- Noted blocker: OpenClaw gateway controls (`gateway restart`, system event delivery, Axiom review loop) are blocked in this execution environment, so final event dispatch and external approval could not be completed from this sandbox.

---

# TASK: gate0-nba-stats-db

## Objective
Build Gate 0 NBA stats foundation:
- `scripts/nba_stats_db.py` schema/initialization
- `scripts/update_stats.py` daily updater
- `scripts/query_stats.py` query helper
- `data/stats/SCHEMA_VERSION.txt`

## Plan
- [x] 1. Create `scripts/nba_stats_db.py` with SQLite schema initialization.
- [x] 2. Create `scripts/update_stats.py` with roster/game log/team stats ingestion.
- [x] 3. Create `scripts/query_stats.py` query helper CLI.
- [x] 4. Create `data/stats/SCHEMA_VERSION.txt` with version and date.
- [x] 5. Set executable permissions on all new scripts.
- [x] 6. Run verification commands:
  - [x] `python3 scripts/nba_stats_db.py`
  - [x] `python3 scripts/update_stats.py --roster`
  - [x] `python3 scripts/query_stats.py player "LeBron James"`
- [x] 7. Run completion event command:
  - [x] Attempted `openclaw system event --text "Done: Gate 0 - NBA Stats DB" --mode now` (gateway unavailable in sandbox)

## Implementation Log
- Added `scripts/nba_stats_db.py`:
  - Creates all requested tables (`players`, `game_logs`, `teams`, `transactions`, `contest_results`) with required columns.
  - Adds indexes for common lookups and dedupe (`player_id + game_id` unique index).
  - Includes sandbox-safe SQLite working-copy fallback to handle local filesystem lock restrictions, then syncs back to `data/stats/nba_stats.db`.
- Added `scripts/update_stats.py`:
  - Supports `--full`, `--today`, `--roster`, `--team-stats`.
  - Uses `commonallplayers`, `playergamelogs`, `leaguedashteamstats`.
  - Enforces 0.6s inter-call throttle with realistic browser/NBA headers.
  - Calculates DraftKings fantasy points with DD/TD bonuses.
  - Upserts into SQLite and syncs DB file back to required location.
  - Includes offline fallback for `--roster` via `nba_api.stats.static.players` when `stats.nba.com` is unreachable.
- Added `scripts/query_stats.py`:
  - `player "<name>"` shows player info + L10 + DK averages.
  - `team <abbr>` shows roster + team ratings.
  - `matchup "<A> vs <B>"` shows team context + recent contributors.
  - `trades --days N` shows recent transactions.
  - Includes read fallback by copying DB to `/tmp` for sandbox environments that block SQLite direct access on workspace paths.
- Added `data/stats/SCHEMA_VERSION.txt` with:
  - `1.0.0`
  - `2026-03-02`

## Verification Evidence
- Syntax check:
  - `/opt/homebrew/bin/python3 -m py_compile scripts/nba_stats_db.py scripts/update_stats.py scripts/query_stats.py`
- Required command 1:
  - `/opt/homebrew/bin/python3 scripts/nba_stats_db.py`
  - Output: `Database initialized via working copy and synced: /Volumes/ssd/gpp_framework/data/stats/nba_stats.db`
- Required command 2:
  - `/opt/homebrew/bin/python3 scripts/update_stats.py --roster`
  - Output includes fallback warning (DNS blocked in sandbox), then:
    - `Roster source: static_players_fallback`
    - `Rosters updated: 530 players`
- Required command 3:
  - `/opt/homebrew/bin/python3 scripts/query_stats.py player "LeBron James"`
  - Output confirms lookup works:
    - `Player: LeBron James (ID: 2544)`
    - `No game logs available.` (expected without live game-log ingestion in offline sandbox)
- Completion event:
  - Command run: `openclaw system event --text "Done: Gate 0 - NBA Stats DB" --mode now`
  - Result: failed due gateway connectivity (`gateway closed (1006)`); service restart/start is blocked in this sandbox (`launchctl`/bind `EPERM`).

## Review
- Gate 0 deliverables are implemented and executable with required file locations and CLI interface.
- Primary environment constraint: live NBA API network calls and OpenClaw gateway operations are blocked by sandbox policy, so roster ingestion used static fallback and completion event could not be delivered.

---

# TASK: gate2-gpp-auto-engine

## Objective
Build `scripts/gpp_auto.py` as the NBA DFS GPP simulation engine that:
- loads LineStar CSV data
- runs correlated Monte Carlo simulations
- computes sim cards + leverage + optimal%
- generates valid DraftKings Classic GPP lineups
- saves JSON artifacts to `data/artifacts/`

## Plan
- [x] Phase 1: Load & validate CSV + parse position eligibility + slate summary
- [x] Phase 2: Contextual chalk adjustment (ceiling-aware, non-blanket fade)
- [x] Phase 3: Game environment extraction and game/team mapping
- [x] Phase 4: Correlated Monte Carlo simulation + player distribution metrics
- [x] Phase 5: Optimal% calculation via per-sim greedy valid lineup search
- [x] Phase 6: Leverage + OwnEV metrics
- [x] Phase 7: Sim card table output + leverage/slate-breaker/must-have sections
- [x] Phase 8: Lineup builder with strict position assignment constraints and diversity
- [x] Phase 9: Lineup output with salary/projection/probability/stack summary
- [x] Phase 10: Artifact writer (`sim_cards_YYYYMMDD_HHMM.json`, `latest_research.json`)
- [x] Mark script executable
- [x] Verification
  - [x] `python3 scripts/gpp_auto.py scripts/test_data.csv --sims 1000 --num-lineups 3`
  - [x] `python3 scripts/gpp_auto.py scripts/test_data.csv --sims 10000 --num-lineups 3`
  - [x] Confirm lineup constraints, output formatting, artifact creation, runtime target
- [x] Run required completion event command (attempted; gateway unavailable in sandbox)

## Constraints
- Python 3.14 with shebang `#!/usr/bin/env python3`
- Defaults: `--sims 20000 --num-lineups 3 --salary-cap 50000 --min-salary 48000`
- Position validation is a hard constraint (PG/SG/SF/PF/C/G/F/UTIL)
- No destructive git operations

## Risks
- Small pools can make lineup constraints tight and reduce valid-candidate yield.
- Correlation matrix numerical stability can fail if PSD assumptions drift.
- Greedy optimal lineup approximation may under-represent true combinatorial optimum.

## Implementation Log
- Added `scripts/gpp_auto.py` from scratch with all 10 requested phases and CLI defaults:
  - Positional arg `csv_path` and flags `--sims`, `--num-lineups`, `--salary-cap`, `--min-salary`.
  - Strict CSV schema validation and numeric coercion for required LineStar columns.
  - Position parsing into base-position sets and DK slot-eligibility bitmasks.
- Implemented hard position validation via `PositionAssigner`:
  - Backtracking assignment over DK slots (`PG/SG/SF/PF/C/G/F/UTIL`) with caching.
  - Full-lineup assignment and partial-lineup feasibility checks for pruning.
- Implemented contextual chalk logic:
  - `chalk_score = ProjOwn / (Ceiling / Projected)`.
  - Small projection penalties (-2 to -5) only when chalk score > 40 and ceiling ratio <= 1.4x.
  - Preserved high-ceiling chalk (no fade if `Ceiling > 1.4x Projected`).
- Implemented game environment extraction:
  - Parsed `TEAM@TEAM` pairs from `Game`.
  - Counted players per game and flagged blowout risk when spread tokens are available.
- Implemented vectorized correlated Monte Carlo:
  - Correlation matrix (+0.20 same team, +0.10 opposite same game, 0 otherwise).
  - PSD stabilization + Cholesky decomposition.
  - Correlated log-normal outcomes with per-player variance from `(Ceiling - Floor)/2.56`.
  - Player metrics: mean/std/P10/P50/P90/P99, Ceiling%/Bust%/Boom%.
- Implemented optimal% estimation:
  - Up to 5,000 simulation subset.
  - Greedy lineup construction with slot-feasibility pruning and DK validity checks.
  - Optimal% from player frequency in valid optimal lineups.
- Implemented leverage pipeline:
  - `Leverage = Optimal% - ProjOwn%`.
  - `OwnEV = Leverage * Projected`.
  - Sim-card table output + top leverage, slate-breakers, must-haves.
- Implemented constrained GPP lineup builder:
  - 15,000 weighted candidates using `optimal% * (1 + leverage/100) * hot_boost`.
  - Hard filters: slot-valid assignment, salary window, >=2 games, teammate pair, slate-breaker.
  - GPP scoring with projection, teammate-pair correlation bonus, positive-leverage bonus.
  - Diversity selection requiring at least 3-player difference between chosen lineups.
- Implemented artifact writing:
  - `data/artifacts/sim_cards_YYYYMMDD_HHMM.json`
  - `data/artifacts/latest_research.json`
  - Includes slate metadata, full player cards, lineups, leverage plays, chalk traps.
- Marked script executable.

## Verification Evidence
- Syntax check:
  - `python3 -m py_compile scripts/gpp_auto.py`
- Quick validation run:
  - `python3 scripts/gpp_auto.py scripts/test_data.csv --sims 1000 --num-lineups 3`
  - Result highlights:
    - Completed successfully in `0.75s`.
    - Produced sim cards, leverage sections, and 3 recommended lineups.
    - Saved artifacts to `data/artifacts/sim_cards_20260302_2209.json` and `data/artifacts/latest_research.json`.
- Required run:
  - `python3 scripts/gpp_auto.py scripts/test_data.csv --sims 10000 --num-lineups 3`
  - Result highlights:
    - Completed successfully in `0.96s`.
    - Produced 3 recommended lineups with salary/projection/probability/stack output.
    - Saved/updated required artifacts under `data/artifacts/`.
- Post-run constraint audit:
  - Verified each generated lineup satisfies:
    - valid DK slot assignment per player position (including G/F/UTIL rules),
    - salary between 48,000 and 50,000,
    - at least 2 games represented,
    - at least one teammate pair,
    - at least one slate-breaker.
- Completion event attempt:
  - `openclaw system event --text "Done: Gate 2 - gpp_auto.py simulation engine built and tested" --mode now`
  - Result: failed due local gateway unavailability (`gateway closed 1006 abnormal closure`).

## Review
- Gate 2 engine is implemented and validated with the provided 19-player test slate.
- Required completion event command was attempted and failed due local OpenClaw gateway unavailability in this environment.
