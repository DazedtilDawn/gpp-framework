# Engine v3 Composer Architecture (Mermaid)

```mermaid
flowchart TD
    A[Input Slate CSV] --> B[Phase 0 Preflight]
    DB[(backtest.db)] --> B
    DK[DK Draftables API] --> PL[Prelock Check T-30/T-10]

    B --> C[Normalize + Parse Game/Team/Name]
    C --> D[Hard Exclusions\nOUT/INACTIVE\nRotation<8\nRecency>14]

    D --> E[Conductor: Slate Narrative State]

    subgraph SNS[Slate Narrative State]
      E1[Game Scripts\nshootout/grind/blowout]
      E2[Injury Opportunity Map]
      E3[Ownership Pressure Map]
      E4[Pace Regime Map]
    end

    E --> E1
    E --> E2
    E --> E3
    E --> E4

    D --> M
    D --> H
    D --> BS
    D --> R

    subgraph Lanes[Voice Lanes]
      M[Melody\nStory/Opportunity\n[0.8..1.2]]
      H[Harmony\nConfirmation\n[0.8..1.2]]
      BS[Bass\nSafety/Floor\n[0.8..1.2]]
      R[Rhythm\nMarket/Leverage\n[0.8..1.2]]
    end

    E1 --> M
    E2 --> M
    E4 --> M

    E4 --> H
    DB --> H

    DB --> BS
    E2 --> BS

    E3 --> R
    DB --> R

    M --> CR
    H --> CR
    BS --> CR
    R --> CR

    CR[Conductor Conflict Resolver\nconfidence + precedence + dampening] --> S

    S[v3_score = base_proj * mM * mH * mB * mR\nGlobal clamp applied] --> O[Candidate Builder + Diversity]
    O --> L[Final Lineups]

    L --> SC[Story Card\nTop reasons + conflicts + lane multipliers]
    L --> ART[Artifacts JSON]

    L --> PL
    PL --> RB[Rebuild with --exclude-players if flagged]
    RB --> L

    classDef db fill:#2d5a27,color:#fff,stroke:#4a9c3f
    classDef gate fill:#7d4e00,color:#fff,stroke:#e67e22
    classDef lane fill:#1a3a5c,color:#fff,stroke:#2980b9
    classDef conductor fill:#5d3a1a,color:#fff,stroke:#d35400

    class DB db
    class D,PL,RB gate
    class M,H,BS,R lane
    class E,CR conductor
```
