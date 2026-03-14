#!/usr/bin/env python3
"""Harmony Slate Brief generator.

Primary path:
    Read a Harmony artifact JSON (`latest_research.json`) and emit a deterministic
    markdown war-room brief.

Legacy compatibility:
    If the input is not a Harmony artifact JSON, fall back to the older
    engine-text parsing path so existing habits do not hard-break. The artifact
    JSON path is the intended front door.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from collections import Counter
from lineup_intelligence import annotate_payload_lineups
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARTIFACT = FRAMEWORK_ROOT / "data" / "artifacts" / "latest_research.json"
DEFAULT_ENGINE_SCRIPT = FRAMEWORK_ROOT / "scripts" / "gpp_auto.py"
SLOT_ORDER = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a Harmony slate brief")
    parser.add_argument(
        "input_path",
        nargs="?",
        default="",
        help="Path to Harmony artifact JSON (default: data/artifacts/latest_research.json)",
    )
    parser.add_argument(
        "--output",
        "-o",
        default="",
        help="Markdown output path (default: artifact sibling/slate_brief.md, or stdout with '-')",
    )
    parser.add_argument(
        "--name",
        default="",
        help="Optional title override for the brief",
    )
    parser.add_argument(
        "--slate",
        default="",
        help="Optional slate CSV for legacy text parsing mode only",
    )
    parser.add_argument(
        "--run-slate",
        default="",
        help="Optional slate CSV path. If set, run Harmony first and brief the generated artifact.",
    )
    parser.add_argument(
        "--artifact-dir",
        default="",
        help="Artifact directory for Harmony output or latest_research.json lookup",
    )
    parser.add_argument(
        "--db-path",
        default="",
        help="Optional backtest.db override to pass through when using --run-slate",
    )
    parser.add_argument(
        "--sims",
        type=int,
        default=200,
        help="Simulation count for --run-slate (default: 200)",
    )
    parser.add_argument(
        "--num-lineups",
        type=int,
        default=3,
        help="Lineup count for --run-slate (default: 3)",
    )
    parser.add_argument(
        "--mode",
        choices=["gpp", "cash"],
        default="gpp",
        help="Build mode for --run-slate",
    )
    parser.add_argument(
        "--strategy",
        choices=["single", "multi"],
        default="multi",
        help="Lineup strategy for --run-slate",
    )
    parser.add_argument(
        "--v3",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable Harmony v3 when using --run-slate",
    )
    parser.add_argument(
        "--skip-preflight",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Skip live pre-flight checks when using --run-slate",
    )
    parser.add_argument(
        "--trust-aware",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable trust-aware optimizer scoring when using --run-slate",
    )
    return parser.parse_args()


def safe_float(value: object, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_int(value: object, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def format_percent(value: object, digits: int = 1) -> str:
    return f"{safe_float(value):.{digits}f}%"


def format_salary(value: object) -> str:
    return f"${safe_int(round(safe_float(value))):,}"


def format_points(value: object, digits: int = 1) -> str:
    return f"{safe_float(value):.{digits}f}"


def title_from_artifact(payload: dict, artifact_path: Path, override: str = "") -> str:
    if override.strip():
        return override.strip()
    run_date = str(payload.get("date", "")).strip()
    slate_type = str(payload.get("slate_type", "slate")).strip().title()
    if run_date:
        return f"Slate Brief — {run_date[:10]} {slate_type} Slate"
    return f"Slate Brief — {artifact_path.stem.replace('_', ' ').title()}"


def is_harmony_artifact(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    required = {"lineups", "player_cards", "story_cards", "leverage_plays", "games"}
    return required.issubset(payload.keys())


def load_json_if_possible(path: Path) -> Optional[dict]:
    try:
        payload = json.loads(path.read_text())
    except Exception:
        return None
    return payload if is_harmony_artifact(payload) else None


def resolve_input_path(args: argparse.Namespace) -> Path:
    if args.run_slate.strip():
        if args.input_path.strip():
            raise ValueError("Use either input_path or --run-slate, not both.")
        return run_harmony_and_get_artifact(args)

    if args.input_path.strip():
        return Path(args.input_path).expanduser()

    if args.artifact_dir.strip():
        return Path(args.artifact_dir).expanduser() / "latest_research.json"

    return DEFAULT_ARTIFACT


def resolve_python_bin() -> str:
    venv_python = FRAMEWORK_ROOT / ".venv" / "bin" / "python"
    if venv_python.exists():
        return str(venv_python)

    current = Path(sys.executable)
    if current.exists():
        return str(current)

    return "python3"


def run_harmony_and_get_artifact(args: argparse.Namespace) -> Path:
    slate_path = Path(args.run_slate).expanduser()
    if not slate_path.exists():
        raise ValueError(f"--run-slate path not found: {slate_path}")

    engine_script = DEFAULT_ENGINE_SCRIPT
    if not engine_script.exists():
        raise ValueError(f"Harmony engine not found: {engine_script}")

    artifact_dir = Path(args.artifact_dir).expanduser() if args.artifact_dir.strip() else (FRAMEWORK_ROOT / "data" / "artifacts")
    artifact_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        resolve_python_bin(),
        str(engine_script),
        str(slate_path),
        "--sims",
        str(args.sims),
        "--num-lineups",
        str(args.num_lineups),
        "--mode",
        str(args.mode),
        "--strategy",
        str(args.strategy),
        "--artifact-dir",
        str(artifact_dir),
    ]

    if args.db_path.strip():
        cmd.extend(["--db-path", str(Path(args.db_path).expanduser())])
    if args.skip_preflight:
        cmd.append("--skip-preflight")
    if args.v3:
        cmd.append("--v3")
    if args.trust_aware:
        cmd.append("--trust-aware")
    else:
        cmd.append("--no-trust-aware")

    print("Running Harmony:", " ".join(cmd), file=sys.stderr)
    subprocess.run(cmd, check=True)

    artifact_path = artifact_dir / "latest_research.json"
    if not artifact_path.exists():
        raise ValueError(f"Harmony run completed but artifact was not written: {artifact_path}")
    return artifact_path


def role_for_salary(salary: object) -> str:
    sal = safe_float(salary)
    if sal >= 8500:
        return "anchor"
    if sal >= 5500:
        return "support"
    return "catalyst"


def normalize_reason(text: str) -> str:
    return str(text or "").replace("_", " ").strip()


def parse_slate_csv(csv_path: str) -> dict:
    players = {}
    with open(csv_path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            name = str(row.get("Name") or row.get("name") or "").strip()
            if not name:
                continue
            players[name] = {
                "team": str(row.get("Team") or ""),
                "position": str(row.get("Position") or ""),
                "salary": safe_int(row.get("Salary")),
                "projected": safe_float(row.get("Projected")),
                "floor": safe_float(row.get("Floor")),
                "ceiling": safe_float(row.get("Ceiling")),
                "ownership": safe_float(row.get("ProjOwn")),
                "game": str(row.get("Game") or ""),
                "ppg": safe_float(row.get("PPG")),
            }
    return {"players": players}


def parse_engine_output(text: str) -> List[dict]:
    lineups: List[dict] = []
    current = None

    for line in text.splitlines():
        lineup_match = re.search(r"Lineup\s+(\d+)", line, re.IGNORECASE)
        if lineup_match and any(marker in line for marker in ["═", "─", "---", "==="]):
            current = {"number": int(lineup_match.group(1)), "players": [], "salary": 0, "projected": 0.0}
            lineups.append(current)
            continue

        if current is None:
            continue

        player_match = re.match(
            r"\s*(PG|SG|SF|PF|C|G|F|UTIL)\s+(.+?)\s{2,}([\w]{2,3})\s+\$?([\d,]+)\s+([\d.]+)",
            line,
        )
        if not player_match:
            continue

        slot, name, team, salary, projected = player_match.groups()
        current["players"].append(
            {
                "slot": slot,
                "name": name.strip(),
                "team": team,
                "salary": int(salary.replace(",", "")),
                "projected": float(projected),
            }
        )
        current["salary"] += int(salary.replace(",", ""))
        current["projected"] += float(projected)

    return lineups


def build_legacy_brief(path: Path, slate_csv: str, name: str, output_path: Optional[Path]) -> str:
    text = path.read_text()
    lineups = parse_engine_output(text)
    if not lineups:
        raise ValueError("Could not parse any lineups from legacy engine output.")

    slate = parse_slate_csv(slate_csv) if slate_csv else {"players": {}}
    team_exposure: Counter = Counter()
    risks: List[str] = []
    for lineup in lineups:
        for player in lineup["players"]:
            team_exposure[player["team"]] += 1
            if player["salary"] <= 4000:
                risks.append(f"{player['name']} is a cheap value node at {format_salary(player['salary'])}.")

    title = name.strip() or f"Slate Brief — {path.stem.replace('_', ' ').title()}"
    lines = [f"# {title}", "", "## Slate Thesis"]
    lines.append(f"- Legacy text input detected; artifact-driven mode is preferred.")
    lines.append(f"- Parsed {len(lineups)} lineup candidate(s) from raw engine output.")
    if team_exposure:
        top_teams = ", ".join(f"{team} x{count}" for team, count in team_exposure.most_common(3))
        lines.append(f"- Team exposure concentrates on {top_teams}.")

    lines.append("")
    lines.append("## Primary")
    first = lineups[0]
    lines.append(
        f"- Lineup {first['number']} | {format_salary(first['salary'])} | {format_points(first['projected'])} proj"
    )
    for player in first["players"]:
        lines.append(
            f"- {player['slot']}: {player['name']} ({player['team']}) {format_salary(player['salary'])} | {format_points(player['projected'])} proj"
        )

    lines.append("")
    lines.append("## Top 3 Fragility Risks")
    for risk in risks[:3] or ["- No legacy fragility flags were derived."]:
        lines.append(risk if risk.startswith("-") else f"- {risk}")

    brief = "\n".join(lines) + "\n"
    if output_path:
        output_path.write_text(brief)
    return brief


def build_player_lookup(player_cards: Sequence[dict]) -> Dict[str, dict]:
    return {str(card.get("name", "")).strip(): dict(card) for card in player_cards if str(card.get("name", "")).strip()}


def build_story_lookup(story_cards: Sequence[dict]) -> Dict[int, dict]:
    lookup = {}
    for story in story_cards:
        idx = safe_int(story.get("lineup_index"), 0)
        if idx > 0:
            lookup[idx] = dict(story)
    return lookup


def build_driver_lookup(story_cards: Sequence[dict]) -> Dict[str, dict]:
    lookup: Dict[str, dict] = {}
    for story in story_cards:
        for driver in story.get("top_drivers", []) or []:
            name = str(driver.get("name", "")).strip()
            if not name:
                continue
            current = lookup.get(name)
            boost = safe_float(driver.get("boost_pct"))
            if current is None or boost > safe_float(current.get("boost_pct")):
                lookup[name] = dict(driver)
    return lookup


def build_team_to_game(payload: dict) -> Dict[str, str]:
    mapping = {}
    environment = payload.get("games", {}).get("environment", {}) or {}
    for game_key, details in environment.items():
        for team in details.get("teams", []) or []:
            mapping[str(team)] = str(game_key)
    return mapping


def ownership_signal_quality(player_cards: Sequence[dict]) -> dict:
    owns = [safe_float(card.get("proj_own")) for card in player_cards]
    raws = [safe_float(card.get("proj_own_raw")) for card in player_cards]
    if not owns:
        return {"label": "unknown", "note": "Ownership data missing from artifact."}

    max_own = max(owns)
    mean_own = sum(owns) / len(owns)
    raw_max = max(raws) if raws else 0.0
    if max_own < 5.0:
        return {
            "label": "thin",
            "note": (
                f"Ownership is compressed (max {max_own:.1f}%, raw max {raw_max:.1f}%). "
                "Treat leverage as directional, not contest-grade precise."
            ),
        }
    if mean_own < 3.0:
        return {"label": "soft", "note": f"Ownership is present but shallow (mean {mean_own:.1f}%)."}
    return {"label": "healthy", "note": f"Ownership signal looks usable (max {max_own:.1f}%, mean {mean_own:.1f}%)."}


def build_enriched_lineups(payload: dict) -> List[dict]:
    player_lookup = build_player_lookup(payload.get("player_cards", []) or [])
    story_lookup = build_story_lookup(payload.get("story_cards", []) or [])
    team_to_game = build_team_to_game(payload)

    enriched: List[dict] = []
    for idx, lineup in enumerate(payload.get("lineups", []) or [], start=1):
        story = story_lookup.get(idx, {})
        intelligence = dict(lineup.get("lineup_intelligence", {}) or {})
        components = dict(intelligence.get("components", {}) or {})
        assignment = lineup.get("slot_assignment", {}) or {}
        players: List[dict] = []
        for slot in SLOT_ORDER:
            name = str(assignment.get(slot, "")).strip()
            if not name:
                continue
            card = dict(player_lookup.get(name, {}))
            card.setdefault("name", name)
            card.setdefault("team", "")
            card.setdefault("salary", 0)
            card.setdefault("projected", 0.0)
            card.setdefault("proj_own", 0.0)
            card.setdefault("leverage", 0.0)
            card.setdefault("bust_pct", 0.0)
            card.setdefault("boom_pct", 0.0)
            card.setdefault("optimal_pct", 0.0)
            card.setdefault("chalk_score", 0.0)
            card.setdefault("position", "")
            card["slot"] = slot
            card["role"] = role_for_salary(card.get("salary"))
            card["game_key"] = team_to_game.get(str(card.get("team", "")), "")
            players.append(card)

        if not players:
            for name in lineup.get("players", []) or []:
                fallback = dict(player_lookup.get(str(name).strip(), {}))
                if not fallback:
                    fallback = {"name": name, "team": "", "salary": 0, "projected": 0.0}
                fallback["slot"] = "?"
                fallback["role"] = role_for_salary(fallback.get("salary"))
                fallback["game_key"] = team_to_game.get(str(fallback.get("team", "")), "")
                players.append(fallback)

        ownership_total = sum(safe_float(player.get("proj_own")) for player in players)
        avg_leverage = sum(safe_float(player.get("leverage")) for player in players) / max(len(players), 1)
        avg_bust = sum(safe_float(player.get("bust_pct")) for player in players) / max(len(players), 1)
        avg_boom = sum(safe_float(player.get("boom_pct")) for player in players) / max(len(players), 1)
        p99_sum = sum(safe_float(player.get("p99")) for player in players)

        enriched.append(
            {
                "index": idx,
                "archetype": str(lineup.get("archetype", "")).strip(),
                "salary": safe_int(lineup.get("salary")),
                "salary_left": 50000 - safe_int(lineup.get("salary")),
                "projected": safe_float(lineup.get("projected")),
                "gpp_score": safe_float(lineup.get("gpp_score")),
                "p_gt_300": safe_float(lineup.get("p_gt_300")),
                "p_gt_350": safe_float(lineup.get("p_gt_350")),
                "stack": str(lineup.get("stack", "")).strip(),
                "slot_assignment": assignment,
                "players": players,
                "story": story,
                "intelligence": intelligence,
                "confidence_score": safe_int(intelligence.get("confidence_score")),
                "fragility_score": safe_int(intelligence.get("fragility_score")),
                "strongest_signal": str(intelligence.get("strongest_signal", "")).strip(),
                "weakest_assumption": str(intelligence.get("weakest_assumption", "")).strip(),
                "swap_sensitivity": str(intelligence.get("swap_sensitivity", "")).strip(),
                "components": components,
                "ownership_total": ownership_total,
                "avg_leverage": avg_leverage,
                "avg_bust_pct": avg_bust,
                "avg_boom_pct": avg_boom,
                "p99_sum": p99_sum,
                "ghostWarnCount": safe_int(lineup.get("ghostWarnCount", intelligence.get("ghost_warn_count"))),
                "ghostCoreCount": safe_int(lineup.get("ghostCoreCount", intelligence.get("ghost_core_count"))),
                "trustPenaltyTotal": safe_int(lineup.get("trustPenaltyTotal", intelligence.get("trust_penalty_total"))),
                "trustFragileNames": list(lineup.get("trustFragileNames", intelligence.get("trust_fragile_names", [])) or []),
                "primaryForcedTrustFragile": bool(lineup.get("primaryForcedTrustFragile", False)),
                "confidence_posture": safe_int(intelligence.get("confidence_score"))
                - (safe_int(intelligence.get("fragility_score")) * 0.35),
                "contrarian_posture": safe_int(intelligence.get("confidence_score"))
                - (safe_int(intelligence.get("fragility_score")) * 0.20),
            }
        )

    return enriched


def choose_role(lineups: Sequence[dict], taken: set[int], role_name: str) -> Tuple[dict, bool, bool]:
    available = [lineup for lineup in lineups if lineup["index"] not in taken]
    pool = available or list(lineups)
    reused = not bool(available)
    forced_trust_fragile = False

    if role_name == "primary":
        clean_pool = [lineup for lineup in pool if safe_int(lineup.get("ghostWarnCount")) == 0]
        if clean_pool:
            pool = clean_pool
        else:
            forced_trust_fragile = any(safe_int(lineup.get("ghostWarnCount")) > 0 for lineup in pool)

    if role_name == "primary":
        selected = max(
            pool,
            key=lambda lineup: (
                lineup["confidence_posture"],
                lineup["confidence_score"],
                -lineup["fragility_score"],
                lineup["p_gt_300"],
                lineup["projected"],
                lineup["gpp_score"],
                -lineup["salary_left"],
                -lineup["index"],
            ),
        )
    elif role_name == "contrarian":
        selected = max(
            pool,
            key=lambda lineup: (
                lineup["avg_leverage"],
                lineup["contrarian_posture"],
                -lineup["fragility_score"],
                lineup["p_gt_350"],
                lineup["gpp_score"],
                -lineup["index"],
            ),
        )
    else:
        selected = max(
            pool,
            key=lambda lineup: (
                lineup["fragility_score"],
                lineup["p_gt_350"],
                lineup["p99_sum"],
                lineup["avg_boom_pct"],
                lineup["gpp_score"],
                -lineup["index"],
            ),
        )

    selected = dict(selected)
    if role_name == "primary":
        selected["primaryForcedTrustFragile"] = forced_trust_fragile
    return selected, reused, forced_trust_fragile


def assign_role_lineups(lineups: Sequence[dict]) -> Dict[str, dict]:
    if not lineups:
        return {}

    taken: set[int] = set()
    roles: Dict[str, dict] = {}
    for role_name in ("primary", "contrarian", "chaos"):
        lineup, reused, forced_trust_fragile = choose_role(lineups, taken, role_name)
        if not reused:
            taken.add(lineup["index"])
        roles[role_name] = {
            "lineup": lineup,
            "reused": reused,
            "primaryForcedTrustFragile": forced_trust_fragile if role_name == "primary" else False,
        }
    return roles


def driver_for_player(lineup: dict, player_name: str, global_lookup: Dict[str, dict]) -> dict:
    story = lineup.get("story", {}) or {}
    for driver in story.get("top_drivers", []) or []:
        if str(driver.get("name", "")).strip() == player_name:
            return dict(driver)
    return dict(global_lookup.get(player_name, {}))


def why_now(player: dict, driver: dict) -> str:
    parts: List[str] = []
    if driver:
        reason = normalize_reason(str(driver.get("reason", "")))
        if reason:
            parts.append(reason)
        momentum = str(driver.get("l5_momentum", "")).strip().lower()
        if momentum and momentum != "normal":
            parts.append(f"{momentum} momentum")
        vegas_ou = safe_float(driver.get("vegas_ou"))
        if vegas_ou >= 230:
            parts.append(f"O/U {vegas_ou:.1f}")
        pace = str(driver.get("pace_context", "")).strip().lower()
        if pace and pace != "neutral":
            parts.append(f"pace {pace}")
    if not parts:
        if safe_float(player.get("ceiling_pct")) >= 15:
            parts.append(f"{format_percent(player.get('ceiling_pct'))} ceiling-hit rate")
        if safe_float(player.get("optimal_pct")) >= 15:
            parts.append(f"{format_percent(player.get('optimal_pct'))} optimal rate")
        if not parts:
            parts.append(f"{format_points(player.get('sim_mean'))} sim mean")
    return "; ".join(parts)


def field_wrong(player: dict) -> str:
    return (
        f"optimal {format_percent(player.get('optimal_pct'))} vs own {format_percent(player.get('proj_own'))}"
    )


def break_condition(player: dict) -> str:
    bust = safe_float(player.get("bust_pct"))
    salary = safe_float(player.get("salary"))
    chalk = safe_float(player.get("chalk_score"))
    if player.get("trustFragile") or player.get("trust_fragile"):
        return "live role still needs confirmation"
    if bust >= 20:
        return f"bust rate is {format_percent(bust)}"
    if salary <= 4500:
        return "cheap role can disappear if minutes tighten"
    if chalk >= 20:
        return "chalk pressure leaves little room for a floor game"
    return "needs median-to-ceiling efficiency, not just floor"


def lineup_players_for_display(lineup: dict) -> List[str]:
    lines = []
    for player in lineup.get("players", []):
        lines.append(
            f"- {player['slot']}: {player['name']} ({player.get('team', '')}) "
            f"{format_salary(player.get('salary'))} | {format_points(player.get('projected'))} proj"
        )
    return lines


def lineup_story_bullets(lineup: dict, driver_lookup: Dict[str, dict]) -> List[str]:
    bullets: List[str] = []
    selected_names = set()

    for driver in (lineup.get("story", {}) or {}).get("top_drivers", []) or []:
        name = str(driver.get("name", "")).strip()
        if not name:
            continue
        selected_names.add(name)

    display_candidates = [player for player in lineup.get("players", []) if player.get("name") in selected_names]
    if not display_candidates:
        display_candidates = sorted(
            lineup.get("players", []),
            key=lambda player: safe_float(player.get("leverage")),
            reverse=True,
        )[:3]

    for player in display_candidates[:3]:
        driver = driver_for_player(lineup, player["name"], driver_lookup)
        bullets.append(
            f"- {player['name']} ({player.get('team', '')}) — why now: {why_now(player, driver)} | "
            f"field wrong: {field_wrong(player)} | can break: {break_condition(player)} | role: {player['role']}"
        )
    return bullets


def highest_risk_players(lineup: dict, count: int = 2) -> List[dict]:
    def risk_score(player: dict) -> float:
        return (
            safe_float(player.get("bust_pct"))
            + (12.0 if player.get("trustFragile") or player.get("trust_fragile") else 0.0)
            + (8.0 if safe_float(player.get("salary")) <= 4500 else 0.0)
            + (4.0 if str(player.get("role")) == "catalyst" else 0.0)
            + (safe_float(player.get("chalk_score")) / 10.0)
        )

    return sorted(
        lineup.get("players", []),
        key=risk_score,
        reverse=True,
    )[:count]


def role_intro(role_name: str, lineup: dict, reused: bool) -> List[str]:
    intro = []
    if role_name == "primary":
        intro.append(
            f"- Best overall shell by confidence-adjusted stability + hit-rate balance. Archetype: {lineup.get('archetype') or 'unlabeled'}."
        )
    elif role_name == "contrarian":
        intro.append(
            f"- Best leverage shell after the fragility screen. Archetype: {lineup.get('archetype') or 'unlabeled'}."
        )
    else:
        intro.append(
            f"- Highest fragility-tolerant ceiling shell in the artifact. Archetype: {lineup.get('archetype') or 'unlabeled'}."
        )
    if reused:
        intro.append("- Only one lineup candidate was available, so this role reuses the primary shell.")
    intro.append(
        f"- {format_salary(lineup.get('salary'))} | {format_points(lineup.get('projected'))} proj | "
        f"GPP {format_points(lineup.get('gpp_score'), 2)} | >300 {format_percent(lineup.get('p_gt_300'))} | "
        f">350 {format_percent(lineup.get('p_gt_350'))}"
    )
    intro.append(
        f"- Confidence {safe_int(lineup.get('confidence_score'))}/100 | "
        f"Fragility {safe_int(lineup.get('fragility_score'))}/100 | "
        f"Swap sensitivity: {lineup.get('swap_sensitivity') or 'unknown'}"
    )
    if role_name == "primary" and lineup.get("primaryForcedTrustFragile"):
        intro.append("- Trust risk: primary shell was forced to keep a warned value because every viable shell carried one.")
    if lineup.get("strongest_signal"):
        intro.append(f"- Strongest signal: {lineup['strongest_signal']}")
    if lineup.get("weakest_assumption"):
        intro.append(f"- Weakest assumption: {lineup['weakest_assumption']}")
    if lineup.get("stack"):
        intro.append(f"- Thesis: {lineup['stack']}")
    risky = highest_risk_players(lineup)
    if risky:
        intro.append(
            "- Fragility: " + ", ".join(
                f"{player['name']} ({format_percent(player.get('bust_pct'))} bust)"
                for player in risky
            )
        )
    return intro


def build_fragility_risks(
    payload: dict,
    roles: Dict[str, dict],
    ownership_quality: dict,
) -> List[dict]:
    risks: List[dict] = []
    seen: set[str] = set()

    for role_name, role in roles.items():
        lineup = role["lineup"]
        if safe_int(lineup.get("ghostWarnCount")) > 0:
            detail = (
                f"{role_name.title()} shell carries {safe_int(lineup.get('ghostWarnCount'))} trust-fragile value node(s): "
                f"{', '.join(lineup.get('trustFragileNames', []) or [])}."
            )
            risks.append(
                {
                    "score": 42.0 + safe_int(lineup.get("ghostCoreCount")) * 8.0,
                    "title": f"{role_name.title()} trust fragility",
                    "detail": detail,
                }
            )
        if lineup.get("fragility_score"):
            title = f"{role_name.title()} shell fragility"
            if title not in seen:
                seen.add(title)
                detail = (
                    f"{role_name.title()} rates {safe_int(lineup.get('fragility_score'))}/100 fragile"
                )
                weakest = str(lineup.get("weakest_assumption", "")).strip()
                if weakest:
                    detail += f": {weakest}."
                else:
                    detail += "."
                risks.append(
                    {
                        "score": safe_int(lineup.get("fragility_score")),
                        "title": title,
                        "detail": detail,
                    }
                )
        for player in lineup.get("players", []):
            bust = safe_float(player.get("bust_pct"))
            salary = safe_float(player.get("salary"))
            if player.get("trustFragile") or player.get("trust_fragile"):
                title = f"{player['name']} trust fragility"
                if title in seen:
                    continue
                seen.add(title)
                risks.append(
                    {
                        "score": 38.0,
                        "title": title,
                        "detail": f"{player['name']} ({player.get('team', '')}) is still a trust-fragile value in the {role_name} shell.",
                    }
                )
                continue
            if bust < 18 and salary > 4500:
                continue
            title = f"{player['name']} fragility"
            if title in seen:
                continue
            seen.add(title)
            detail = (
                f"{player['name']} ({player.get('team', '')}) carries {format_percent(bust)} bust risk"
                if bust >= 18
                else f"{player['name']} ({player.get('team', '')}) is a cheap {player['role']} at {format_salary(salary)}"
            )
            detail += f" in the {role_name} shell."
            risks.append({"score": bust + (5.0 if salary <= 4500 else 0.0), "title": title, "detail": detail})

    for trap in payload.get("chalk_traps", []) or []:
        name = str(trap.get("name", "")).strip()
        if not name:
            continue
        title = f"{name} chalk trap"
        if title in seen:
            continue
        seen.add(title)
        risks.append(
            {
                "score": safe_float(trap.get("chalk_score")) / 2.0,
                "title": title,
                "detail": (
                    f"{name} ({trap.get('team', '')}) is serialized as a chalk trap: "
                    f"{format_percent(trap.get('proj_own'))} own, {format_points(trap.get('proj'))} proj, "
                    f"{format_points(trap.get('ceiling'))} ceiling."
                ),
            }
        )

    if ownership_quality.get("label") == "thin":
        risks.append(
            {
                "score": 30.0,
                "title": "Ownership signal is thin",
                "detail": ownership_quality.get("note", ""),
            }
        )

    risks.sort(key=lambda item: item["score"], reverse=True)
    return risks[:3]


def build_swap_watchlist(roles: Dict[str, dict], payload: dict) -> List[str]:
    watch_items: List[Tuple[float, str]] = []
    game_exposure: Counter = Counter()

    for role in roles.values():
        lineup = role["lineup"]
        for player in lineup.get("players", []):
            game_key = str(player.get("game_key", "")).strip()
            if game_key:
                game_exposure[game_key] += 1

            sensitivity = (
                safe_float(player.get("bust_pct"))
                + safe_float(player.get("leverage")) / 4.0
                + (6.0 if safe_float(player.get("salary")) <= 4500 else 0.0)
                + (10.0 if player.get("trustFragile") or player.get("trust_fragile") else 0.0)
            )
            if player.get("trustFragile") or player.get("trust_fragile"):
                detail = (
                    f"{player['name']} ({player.get('team', '')}) — trust-fragile value at "
                    f"{format_salary(player.get('salary'))}; watch for role, lineup, or minutes confirmation."
                )
            else:
                detail = (
                    f"{player['name']} ({player.get('team', '')}) — {player['role']} node at "
                    f"{format_salary(player.get('salary'))}; watch if the role or minutes picture changes."
                )
            watch_items.append((sensitivity, detail))

    for trap in payload.get("chalk_traps", []) or []:
        watch_items.append(
            (
                safe_float(trap.get("chalk_score")) / 2.0,
                f"{trap.get('name')} ({trap.get('team', '')}) — serialized chalk trap; monitor for a field-overreaction fade spot.",
            )
        )

    if game_exposure:
        top_game, count = game_exposure.most_common(1)[0]
        watch_items.append(
            (
                20.0 + count,
                f"{top_game} — highest shell concentration ({count} roster spots across recommended paths); any late shift here matters immediately.",
            )
        )

    out: List[str] = []
    seen: set[str] = set()
    for _, detail in sorted(watch_items, key=lambda item: item[0], reverse=True):
        if detail in seen:
            continue
        seen.add(detail)
        out.append(detail)
        if len(out) >= 5:
            break
    return out


def build_slate_thesis(
    payload: dict,
    roles: Dict[str, dict],
    ownership_quality: dict,
) -> List[str]:
    lines: List[str] = []
    games = payload.get("games", {}) or {}
    count = safe_int(games.get("count"))
    slate_type = str(payload.get("slate_type", "slate")).strip()
    if count:
        lines.append(f"- {count}-game {slate_type} slate. Artifact run captured {safe_int(payload.get('sim_count')):,} sims.")

    exposure = Counter()
    for role in roles.values():
        for player in role["lineup"].get("players", []):
            exposure[str(player.get("team", ""))] += 1
    if exposure:
        top_teams = ", ".join(f"{team} x{ct}" for team, ct in exposure.most_common(3))
        lines.append(f"- Core exposure clusters around {top_teams}.")

    leverage = payload.get("leverage_plays", []) or []
    if leverage:
        top_names = ", ".join(f"{item['name']} ({item['team']})" for item in leverage[:3])
        lines.append(f"- Best leverage cluster in the artifact: {top_names}.")

    primary = roles.get("primary", {}).get("lineup")
    if primary:
        lines.append(
            f"- Primary win condition is {primary.get('stack') or 'a balanced shell'} with "
            f"{format_percent(primary.get('p_gt_300'))} to clear 300 "
            f"(confidence {safe_int(primary.get('confidence_score'))}/100, fragility {safe_int(primary.get('fragility_score'))}/100)."
        )
        if safe_int(primary.get("ghostWarnCount")) > 0:
            lines.append("- Trust risk: suspicious single-source value candidates were filtered or penalized.")

    fragility = build_fragility_risks(payload, roles, ownership_quality)
    fragility_note = next(
        (item["detail"] for item in fragility if item.get("title") != "Ownership signal is thin"),
        "",
    )
    if fragility_note:
        lines.append(f"- Biggest fragility note: {fragility_note}")

    if ownership_quality.get("note") and ownership_quality.get("label") != "healthy":
        lines.append(f"- {ownership_quality['note']}")

    return lines[:6]


def build_top_leverage_section(payload: dict, driver_lookup: Dict[str, dict], player_lookup: Dict[str, dict]) -> List[str]:
    lines: List[str] = []
    for item in (payload.get("leverage_plays", []) or [])[:5]:
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        player = dict(player_lookup.get(name, {}))
        driver = dict(driver_lookup.get(name, {}))
        team = str(item.get("team") or player.get("team") or "").strip()
        salary = format_salary(player.get("salary"))
        angle = f"{format_percent(item.get('optimal_pct'))} opt vs {format_percent(item.get('proj_own'))} own"
        why = why_now(player, driver)
        lines.append(f"- {name} ({team}) {salary} — {angle} — why now: {why}")
    return lines


def render_brief(payload: dict, artifact_path: Path, title_override: str = "") -> str:
    annotate_payload_lineups(payload)
    title = title_from_artifact(payload, artifact_path, title_override)
    player_lookup = build_player_lookup(payload.get("player_cards", []) or [])
    driver_lookup = build_driver_lookup(payload.get("story_cards", []) or [])
    lineups = build_enriched_lineups(payload)
    roles = assign_role_lineups(lineups)
    ownership_quality = ownership_signal_quality(payload.get("player_cards", []) or [])
    fragility = build_fragility_risks(payload, roles, ownership_quality)
    swap_watch = build_swap_watchlist(roles, payload)

    lines: List[str] = [f"# {title}", ""]
    lines.append(f"- Source artifact: `{artifact_path}`")
    lines.append(f"- Artifact timestamp: `{payload.get('date', 'unknown')}`")
    lines.append("")

    lines.append("## Slate Thesis")
    lines.extend(build_slate_thesis(payload, roles, ownership_quality))

    for role_name, heading in (("primary", "Primary"), ("contrarian", "Contrarian"), ("chaos", "Chaos")):
        role = roles.get(role_name)
        if not role:
            continue
        lineup = role["lineup"]
        lines.append("")
        lines.append(f"## {heading}")
        lines.extend(role_intro(role_name, lineup, role["reused"]))
        lines.append("- Slots:")
        lines.extend(lineup_players_for_display(lineup))
        lines.append("- Core story cards:")
        lines.extend(lineup_story_bullets(lineup, driver_lookup))

    lines.append("")
    lines.append("## Top 5 Leverage")
    lines.extend(build_top_leverage_section(payload, driver_lookup, player_lookup))

    lines.append("")
    lines.append("## Top 3 Fragility Risks")
    if fragility:
        for item in fragility:
            lines.append(f"- {item['detail']}")
    else:
        lines.append("- No material fragility flags surfaced from the current artifact.")

    lines.append("")
    lines.append("## Swap Watchlist")
    if swap_watch:
        for item in swap_watch:
            lines.append(f"- {item}")
    else:
        lines.append("- No specific swap watch nodes surfaced from the current artifact.")

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    args = parse_args()
    try:
        input_path = resolve_input_path(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not input_path.exists():
        print(f"ERROR: Input path not found: {input_path}", file=sys.stderr)
        return 1

    artifact = load_json_if_possible(input_path)
    output_path: Optional[Path]
    if args.output == "-":
        output_path = None
    elif args.output.strip():
        output_path = Path(args.output).expanduser()
    elif artifact is not None:
        output_path = input_path.with_name("slate_brief.md")
    else:
        output_path = None

    if artifact is not None:
        brief = render_brief(artifact, input_path, args.name)
    else:
        brief = build_legacy_brief(input_path, args.slate, args.name, None)

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(brief)
        print(f"Brief written to {output_path}")
    else:
        sys.stdout.write(brief)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
