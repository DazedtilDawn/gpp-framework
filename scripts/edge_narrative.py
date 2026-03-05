"""Edge Narrative Protocol — Phase D Sprint 3

The AI reasoning layer that transforms quantified fabric signals into
actionable GPP intelligence. Constructs world states, scores narrative
coherence, and provides meta-game reads.

This module generates structured prompts for Edge (the research agent)
and can also run standalone narrative analysis from engine output.
"""
import json
import os
from datetime import datetime
from pathlib import Path
from collections import Counter


def build_world_states(game_scripts: dict, games_meta: dict) -> list:
    """Construct 2-3 plausible world states from game script probabilities.
    
    Each world state is a coherent scenario where certain games play out
    a specific way. The probabilities come from the game script model.
    
    Args:
        game_scripts: {game_key: {blowout_fav: p, blowout_dog: p, ...}}
        games_meta: {game_key: {spread, ou, home, away, home_implied, away_implied}}
    
    Returns:
        List of world state dicts with scenario, probability, implications
    """
    if not game_scripts:
        return []
    
    worlds = []
    games = list(game_scripts.keys())
    
    # World A: Chalk world — favorites cover, games go as expected
    chalk_prob = 1.0
    chalk_desc = []
    for gk in games:
        scripts = game_scripts[gk]
        meta = games_meta.get(gk, {})
        spread = meta.get("spread", 0)
        ou = meta.get("ou", 225)
        
        # Most likely single outcome
        if abs(spread) >= 7:
            # Big favorite: blowout is the chalk narrative
            chalk_prob *= (scripts["blowout_fav"] + scripts["competitive_low"])
            fav = meta.get("home", gk.split("@")[1]) if spread < 0 else meta.get("away", gk.split("@")[0])
            dog = meta.get("away", gk.split("@")[0]) if spread < 0 else meta.get("home", gk.split("@")[1])
            chalk_desc.append(f"{fav} covers big, {dog} folds early")
        else:
            # Close game: competitive is chalk
            chalk_prob *= (scripts["competitive_high"] + scripts["competitive_low"])
            chalk_desc.append(f"{gk} stays competitive as expected")
    
    worlds.append({
        "name": "CHALK WORLD",
        "emoji": "📋",
        "probability": round(chalk_prob * 100, 1),
        "narrative": "; ".join(chalk_desc),
        "who_wins": "High-owned studs on favorites. Field-heavy lineups.",
        "who_loses": "Contrarian dog stacks, bench plays on favorites.",
        "field_density": "HIGH — most of the field is building for this world",
        "gpp_value": "LOW — even if you're right, you're sharing with everyone",
    })
    
    # World B: Shootout world — games go over, competitive + high scoring
    shootout_prob = 1.0
    shootout_desc = []
    for gk in games:
        scripts = game_scripts[gk]
        meta = games_meta.get(gk, {})
        shootout_prob *= scripts["competitive_high"]
        shootout_desc.append(f"{gk} goes OVER, both teams score")
    
    worlds.append({
        "name": "SHOOTOUT",
        "emoji": "🔥",
        "probability": round(shootout_prob * 100, 1),
        "narrative": "; ".join(shootout_desc),
        "who_wins": "Studs on BOTH sides of close games. Game stacks with bring-backs work here (exception to our rule).",
        "who_loses": "Bench plays, low-minute guys. Value plays that need garbage time.",
        "field_density": "MEDIUM — some of the field builds for this but not dominant",
        "gpp_value": "MEDIUM — differentiation comes from WHICH shootout you target",
    })
    
    # World C: Chaos world — underdogs compete or win, unexpected outcomes
    chaos_prob = 1.0
    chaos_desc = []
    for gk in games:
        scripts = game_scripts[gk]
        meta = games_meta.get(gk, {})
        spread = meta.get("spread", 0)
        
        if abs(spread) >= 5:
            chaos_prob *= (scripts["blowout_dog"] + scripts["competitive_high"] * 0.5)
            dog = meta.get("away", gk.split("@")[0]) if spread < 0 else meta.get("home", gk.split("@")[1])
            chaos_desc.append(f"{dog} pulls the upset or keeps it tight")
        else:
            chaos_prob *= scripts["competitive_high"]
            chaos_desc.append(f"{gk} stays competitive")
    
    worlds.append({
        "name": "CHAOS",
        "emoji": "🌪️",
        "probability": round(chaos_prob * 100, 1),
        "narrative": "; ".join(chaos_desc),
        "who_wins": "Underdog studs, cheap dog stacks. Players the field fades.",
        "who_loses": "Heavy favorite stacks, chalk builds, blowout bench plays.",
        "field_density": "LOW — almost nobody builds for this",
        "gpp_value": "HIGHEST — if you're right and alone, you win the contest",
    })
    
    # Sort by probability descending
    worlds.sort(key=lambda w: -w["probability"])
    return worlds


def score_narrative_coherence(lineup: dict, worlds: list, game_scripts: dict) -> dict:
    """Score how coherent a lineup's narrative is across world states.
    
    A coherent lineup bets on ONE world state. All players should thrive
    under the same scenario. Dissonance = players that need conflicting outcomes.
    
    Returns:
        dict with best_world, coherence_score, dissonance_flags
    """
    players = lineup.get("players", [])
    stack = lineup.get("stack", "")
    
    # Parse stack to understand which teams/games the lineup bets on
    # Stack format: "3 BOS + 2 CHA + 1 PHI + 1 POR"
    team_counts = {}
    if stack:
        parts = stack.split(" + ")
        for part in parts:
            tokens = part.strip().split()
            if len(tokens) == 2:
                try:
                    count = int(tokens[0])
                    team = tokens[1]
                    team_counts[team] = count
                except ValueError:
                    pass
    
    primary_team = max(team_counts, key=team_counts.get) if team_counts else ""
    stack_depth = max(team_counts.values()) if team_counts else 0
    num_teams = len(team_counts)
    
    # Determine which world state this lineup is betting on
    best_world = None
    best_score = 0
    
    for world in worlds:
        score = 0
        wname = world["name"]
        
        if wname == "CHALK WORLD":
            # Chalk world favors heavy favorite stacks
            # If we're stacking a big favorite, this is our world
            score = 50  # baseline
            if stack_depth >= 3:
                score += 20  # stacking is chalk-aligned
            if num_teams <= 3:
                score += 10  # concentrated = chalk
        
        elif wname == "SHOOTOUT":
            # Shootout favors studs on both sides of close games
            if stack_depth <= 2:
                score += 15  # spread out = more shootout-aligned
            if num_teams >= 3:
                score += 15  # exposure to multiple games
            score += 40
        
        elif wname == "CHAOS":
            # Chaos favors contrarian builds, underdog stacks
            contrarian_count = sum(1 for f in lineup.get("player_freqs", {}).values() if f < 10)
            score += contrarian_count * 10
            score += 20
        
        if score > best_score:
            best_score = score
            best_world = world
    
    # Coherence: does every player make sense under the best world?
    coherence = min(100, best_score)
    
    # Dissonance flags
    dissonance = []
    if stack_depth >= 3 and num_teams >= 4:
        dissonance.append("Heavy stack + wide exposure — conflicting strategies")
    if stack_depth == 1 and best_world and best_world["name"] == "CHALK WORLD":
        dissonance.append("No stack in chalk world — need correlation to win")
    
    return {
        "best_world": best_world["name"] if best_world else "UNKNOWN",
        "best_world_emoji": best_world["emoji"] if best_world else "❓",
        "best_world_prob": best_world["probability"] if best_world else 0,
        "coherence_score": coherence,
        "dissonance_flags": dissonance,
        "primary_team": primary_team,
        "stack_depth": stack_depth,
    }


def generate_meta_game_reads(game_count: int, slate_time: str = "") -> list:
    """Generate meta-game context reads the engine can't compute."""
    reads = []
    
    now = datetime.now()
    day = now.strftime("%A")
    hour = now.hour
    
    # Day-of-week patterns
    if day in ("Monday", "Tuesday", "Wednesday"):
        reads.append({
            "signal": "Weeknight slate — casual field, simpler constructions",
            "implication": "Field converges on obvious plays. Even moderate contrarian positions pay off.",
            "confidence": "HIGH",
        })
    elif day in ("Saturday", "Sunday"):
        reads.append({
            "signal": "Weekend slate — mixed field, more sharps in play",
            "implication": "Field is more diverse. Need stronger differentiation.",
            "confidence": "MEDIUM",
        })
    
    # Slate size
    if game_count <= 2:
        reads.append({
            "signal": f"Small slate ({game_count} games) — limited player pool",
            "implication": "Ownership concentrates. Construction uniqueness matters MORE. "
                          "Every roster decision has outsized impact on differentiation.",
            "confidence": "HIGH",
        })
    elif game_count >= 7:
        reads.append({
            "signal": f"Large slate ({game_count} games) — wide player pool",
            "implication": "Ownership disperses. Individual player leverage matters less. "
                          "Stack selection and game targeting drive differentiation.",
            "confidence": "HIGH",
        })
    else:
        reads.append({
            "signal": f"Mid-size slate ({game_count} games) — balanced dynamics",
            "implication": "Mix of concentration and dispersion. Target 2-3 key games, "
                          "fade the rest.",
            "confidence": "MEDIUM",
        })
    
    # Time-based
    if hour >= 21:
        reads.append({
            "signal": "Late lock — news has settled, field has crystallized",
            "implication": "Less late-breaking info to exploit. Field ownership is closer to final. "
                          "Trust the numbers more than the narrative.",
            "confidence": "MEDIUM",
        })
    elif hour <= 15:
        reads.append({
            "signal": "Early in the day — injury news still developing",
            "implication": "Status changes between now and lock can create cascade opportunities. "
                          "Build branches for key Q-status players.",
            "confidence": "HIGH",
        })
    
    return reads


def print_narrative_analysis(
    lineups: list,
    game_scripts: dict,
    games_meta: dict,
    field_result: dict = None,
    game_count: int = 4,
):
    """Print the full Edge narrative analysis."""
    print("\n" + "=" * 64)
    print("  🧠 EDGE NARRATIVE INTELLIGENCE")
    print("=" * 64)
    
    # World States
    worlds = build_world_states(game_scripts, games_meta)
    if worlds:
        print("\n  ── WORLD STATES ──")
        for w in worlds:
            print(f"\n  {w['emoji']} {w['name']} (est. {w['probability']:.0f}% combined)")
            print(f"     {w['narrative']}")
            print(f"     Winners: {w['who_wins']}")
            print(f"     Losers:  {w['who_loses']}")
            print(f"     Field:   {w['field_density']}")
            print(f"     GPP:     {w['gpp_value']}")
    
    # Narrative Coherence per lineup
    if lineups:
        print("\n  ── LINEUP NARRATIVE COHERENCE ──")
        for i, lu in enumerate(lineups):
            nc = score_narrative_coherence(lu, worlds, game_scripts)
            
            # Grade
            if nc["coherence_score"] >= 70:
                grade = "A"
                grade_desc = "Strong narrative — clear world state bet"
            elif nc["coherence_score"] >= 50:
                grade = "B"
                grade_desc = "Decent narrative — some conflicting signals"
            else:
                grade = "C"
                grade_desc = "Weak narrative — players need different outcomes"
            
            arch = lu.get("archetype", "")
            print(f"\n  LINEUP #{i+1} ({arch})")
            print(f"    World Bet: {nc['best_world_emoji']} {nc['best_world']} ({nc['best_world_prob']:.0f}%)")
            print(f"    Coherence: {grade} ({nc['coherence_score']}/100) — {grade_desc}")
            print(f"    Stack: {nc['primary_team']} {nc['stack_depth']}-deep across {lu.get('stack', 'N/A')}")
            
            if nc["dissonance_flags"]:
                for flag in nc["dissonance_flags"]:
                    print(f"    ⚠️  {flag}")
    
    # Meta-Game Reads
    reads = generate_meta_game_reads(game_count)
    if reads:
        print("\n  ── META-GAME READS ──")
        for r in reads:
            conf_icon = "🟢" if r["confidence"] == "HIGH" else "🟡"
            print(f"\n  {conf_icon} {r['signal']}")
            print(f"     → {r['implication']}")
    
    # Portfolio Assessment
    if len(lineups) >= 2:
        print("\n  ── PORTFOLIO ASSESSMENT ──")
        world_bets = []
        for lu in lineups:
            nc = score_narrative_coherence(lu, worlds, game_scripts)
            world_bets.append(nc["best_world"])
        
        unique_worlds = len(set(world_bets))
        if unique_worlds >= 2:
            print("  ✅ Portfolio covers multiple world states — good diversification")
        else:
            print(f"  ⚠️  All lineups bet on {world_bets[0]} — consider a contrarian branch")
        
        # Stack overlap
        primary_teams = []
        for lu in lineups:
            nc = score_narrative_coherence(lu, worlds, game_scripts)
            primary_teams.append(nc["primary_team"])
        
        if len(set(primary_teams)) >= 2:
            print(f"  ✅ Different primary stacks ({', '.join(set(primary_teams))}) — uncorrelated outcomes")
        else:
            print(f"  ⚠️  Same primary stack ({primary_teams[0]}) across lineups — correlated risk")
    
    print("\n" + "=" * 64)


def save_narrative_to_memory(worlds: list, lineups: list, game_scripts: dict, 
                              slate_date: str, memory_dir: str = None):
    """Save narrative analysis to Edge memory for future learning."""
    if memory_dir is None:
        memory_dir = os.path.expanduser("~/gpp_framework/memory")
    
    mem_path = Path(memory_dir) / "edge-narratives.md"
    
    entry = f"\n## {slate_date} Narrative\n"
    for w in worlds:
        entry += f"- {w['emoji']} {w['name']}: {w['probability']:.0f}% — {w['narrative']}\n"
    
    for i, lu in enumerate(lineups):
        nc = score_narrative_coherence(lu, worlds, game_scripts)
        entry += f"- LU#{i+1}: Betting on {nc['best_world']} (coherence {nc['coherence_score']}/100)\n"
    
    entry += f"- Result: [PENDING — update after contest]\n"
    
    try:
        with open(mem_path, "a") as f:
            f.write(entry)
    except Exception:
        pass  # silently fail if memory dir doesn't exist


# Edge research prompt template for spawning the full AI analysis
EDGE_RESEARCH_PROMPT = """You are Edge, the Fabric Analyst for our DFS GPP system.

## Slate Context
{slate_context}

## Game Script Probabilities
{game_scripts_text}

## Field Construction Analysis
{field_analysis_text}

## Engine Lineups
{lineups_text}

## Your Task
1. Construct 2-3 WORLD STATES — coherent scenarios where different game outcomes 
   combine to favor different lineup constructions. Assign probability estimates.

2. For each engine lineup, answer:
   - Which world state does this lineup win under?
   - Is every player coherent under that narrative?
   - What's the field building, and how are we different?
   - What could go WRONG with this bet?

3. Identify META-GAME factors:
   - What's the field narrative tonight? (What story are casual players building for?)
   - Where is the field WRONG?
   - What information asymmetry do we have?

4. Score each lineup's NARRATIVE COHERENCE (0-100):
   - 90+: Every player thrives under the same story
   - 70-89: Minor dissonance, one player needs a different outcome
   - 50-69: Mixed signals, lineup hedges between stories
   - <50: Dissonant — players need conflicting outcomes to all hit

5. Make a PORTFOLIO RECOMMENDATION:
   - Which lineup for single-entry (highest conviction)?
   - Which for multi-entry (best differentiation)?
   - Should we build a third lineup for a different world state?

Output as structured analysis with clear recommendations."""
