# Engine v3 Composer Spec (Bounded Multiplicative)

Date: 2026-03-04  
Owner: Forge / Volt / Edge  
Status: Spec-ready (Step 1), scaffolding-ready (Step 2)

## Objective
Move from additive, competing signal math to a **harmonized scoring architecture** where signals play explicit roles, conflicts are resolved deterministically, and each lineup has an explainable slate narrative.

---

## 1) Core Design

### 1.1 Slate Narrative State (Conductor)
Compute once per slate before player scoring:
- Game scripts: `shootout | neutral | grind | blowout risk`
- Injury opportunity map: team-level and player-level opportunity shifts
- Ownership pressure map: chalk concentration by game/team/salary tier
- Pace regime map: `pace-up | neutral | pace-down`

This state is read-only input to all voice lanes.

### 1.2 Four Voice Lanes
Each player gets four lane outputs, each clamped and confidence-weighted.

- **Melody (Story/Opportunity)**
  - Inputs: cascade, game environment, implied totals, role expansion
  - Role: answers *why this player tonight*

- **Harmony (Confirmation/Quality)**
  - Inputs: momentum, floor reliability, matchup support, pace context
  - Role: answers *is this story confirmed by data*

- **Bass (Safety/Floor)**
  - Inputs: rotation gate, recency gate, status gate, garbage trap
  - Role: answers *can this lineup survive downside*

- **Rhythm (Market/Leverage)**
  - Inputs: ownership leverage, salary efficiency, surprise potential
  - Role: answers *does the field misprice this outcome*

### 1.3 Bounded Multiplicative Scoring
Current additive stack is replaced by bounded multipliers:

```text
v3_score = base_projection
           * m_melody
           * m_harmony
           * m_bass
           * m_rhythm
```

Lane multiplier bounds (initial):
- `m_lane ∈ [0.80, 1.20]`

Global final cap (initial):
- `v3_score / base_projection ∈ [0.60, 1.80]`

Rationale:
- One loud signal cannot hijack selection
- 4-way alignment creates controlled crescendo
- conflicting voices naturally dampen score

---

## 2) Voice Contract (Implementation Interface)

Each lane returns:

```python
VoiceOutput = {
  "lane": "melody|harmony|bass|rhythm",
  "raw_delta": float,        # unbounded intermediate
  "confidence": float,       # 0.0..1.0
  "multiplier": float,       # clamped lane multiplier
  "reasons": list[str],      # top reason strings
  "flags": list[str],        # risk/conflict flags
}
```

Normalization:
- Convert lane raw deltas to shared scale before multiplier transform
- Clamp to lane bounds
- Apply confidence weighting before final multiplier emission

---

## 3) Conductor Conflict Resolver

### 3.1 Conflict examples
- Melody strong up, Bass strong down (great story, bad rotation)
- Rhythm up, Harmony down (market edge, no validation)
- Cascade up, status/Q risk high

### 3.2 Resolution policy (initial)
1. Safety precedence: Bass hard-down can cap all other lanes
2. Confidence precedence: higher-confidence lane wins tie
3. Dissonance dampening: if lane disagreement exceeds threshold, apply dampener

Example dampener:
```text
if max(m_lane) - min(m_lane) > 0.30:
    global_dissonance_mult = 0.95
```

All resolutions must be logged to Story Card.

---

## 4) Story Card Output (Explainability)

For each final lineup and each player, emit:
- Slate script selected by conductor
- Lane multipliers + confidence
- Top 3 reasons (plain language)
- Conflict resolutions applied
- Why selected over nearest alternative

This becomes the human-readable “slate song” narrative.

---

## 5) Guardrails

- Feature flags per new lane signal (default OFF in initial commit)
- Per-lane bounds + global score cap
- Existing hard exclusions remain hard (`OUT/INACTIVE`, rotation/recency gates)
- Unified exclusion mask used in Phase 6 + Phase 8
- Live mode fail-fast if required DB layers unavailable

---

## 6) Rollout Plan

### Step 1 (Spec + Diagram) ✅
- Deliver v3 composer spec and architecture mermaid

### Step 2 (Lane Scaffolding, no behavior change)
- Add lane data structures and conductor hooks
- Current v2 scoring remains source-of-truth
- Story Card framework stub added

### Step 3 (Shadow-mode v3 scorer)
- Run v2 and v3 in parallel on same slates
- Log metric deltas; do not use v3 for lineup selection yet

### Step 4 (A/B Promotion Gate)
Promote only if all pass thresholds on holdout panel:
- Mean FP delta ≥ +0.8
- Top-lineup win-rate ≥ 55%
- Bust amplification ≤ +5pp
- No increase in zero-lineup incidence
- No lane exceeding cap budget consistently

---

## 7) Initial Tier-1 Signal Placement

- L5 Momentum Edge → Harmony
- Vegas/Implied Environment Upgrade → Melody
- Pace-Down Contrarian Edge → Rhythm (with Harmony cross-check)

Each added behind feature flag and lane cap.

---

## 8) Deliverables

- `data/artifacts/engine_v3_composer_spec.md` (this file)
- `data/artifacts/engine_v3_composer_mermaid.md`
- next: non-breaking scaffold commit with lane hooks + conductor state object
