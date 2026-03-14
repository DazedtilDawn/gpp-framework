#!/usr/bin/env python3
"""Strict lock-aware late swap helpers for Harmony artifacts."""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.request
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from lineup_intelligence import (
    annotate_payload_lineups,
    build_player_lookup,
    build_story_lookup,
    build_team_to_game,
    derive_lineup_intelligence,
)

FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARTIFACT = FRAMEWORK_ROOT / "data" / "artifacts" / "latest_research.json"
LOCAL_TZ = ZoneInfo("America/New_York")
DK_LOBBY_URL = "https://www.draftkings.com/lobby/getcontests?sport=NBA"
DK_DRAFTABLES_URL = "https://api.draftkings.com/draftgroups/v1/draftgroups/{}/draftables"
SLOT_ORDER = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL"]
SLOT_POSITION_MAP = {
    "PG": {"PG"},
    "SG": {"SG"},
    "SF": {"SF"},
    "PF": {"PF"},
    "C": {"C"},
    "G": {"PG", "SG"},
    "F": {"SF", "PF"},
    "UTIL": {"PG", "SG", "SF", "PF", "C"},
}
HARD_OUT_STATUSES = {"O", "OUT", "IR", "INR", "IL", "DL", "SUSP", "INACTIVE"}
SOFT_FLAG_STATUSES = {"Q", "QUESTIONABLE", "GTD", "D", "DOUBTFUL", "PROBABLE"}
CLASSIC_ROSTER_SLOT_IDS = {458, 459, 460, 461, 462, 463, 464, 465}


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


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text.lower())
    return " ".join(cleaned.split())


def normalize_game_key(value: str) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    text = text.replace(" VS. ", "@").replace(" VS ", "@").replace(" @ ", "@")
    text = text.replace(" V ", "@").replace("VS", "@")
    parts = [part.strip() for part in text.split("@") if part.strip()]
    if len(parts) == 2:
        return f"{parts[0]}@{parts[1]}"
    return text.replace(" ", "")


def parse_positions(value: object) -> List[str]:
    raw = str(value or "").replace(",", "/")
    parts = [part.strip().upper() for part in raw.split("/") if part.strip()]
    return parts


def ownership_pct(player_card: dict) -> float:
    value = safe_float(player_card.get("proj_own"))
    return value * 100.0 if 0.0 <= value <= 1.0 else value


def parse_timestamp(value: object, *, default_tz: ZoneInfo = LOCAL_TZ) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None

    match = re.match(r"^/Date\((\d+)([+-]\d{4})\)/$", text)
    if match:
        # Legacy DK /Date() values have been inconsistent in archived payloads.
        ms = int(match.group(1))
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)

    iso = text.replace("Z", "+00:00")
    iso = re.sub(r"\.(\d{6})\d+([+-]\d{2}:\d{2}|[+-]\d{4})?$", r".\1\2", iso)
    if re.match(r".*[+-]\d{4}$", iso):
        iso = f"{iso[:-5]}{iso[-5:-2]}:{iso[-2:]}"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(timezone.utc)


def format_et(dt: Optional[datetime]) -> str:
    if not dt:
        return "unknown"
    local = dt.astimezone(LOCAL_TZ)
    return local.strftime("%Y-%m-%d %I:%M %p %Z")


def minutes_to_lock(start_time: Optional[datetime], now_utc: datetime) -> Optional[int]:
    if not start_time:
        return None
    delta = int(round((start_time - now_utc).total_seconds() / 60.0))
    return max(delta, 0)


def lock_window_label(start_time: Optional[datetime], now_utc: datetime, locked: bool) -> str:
    if locked:
        return "locked"
    minutes = minutes_to_lock(start_time, now_utc)
    if minutes is None:
        return "unknown"
    return f"T-{minutes}"


def json_ready(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): json_ready(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_ready(item) for item in value]
    if isinstance(value, tuple):
        return [json_ready(item) for item in value]
    if isinstance(value, set):
        return sorted(json_ready(item) for item in value)
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return value


def parse_participation_trust(value: object) -> dict:
    if isinstance(value, dict):
        return dict(value)
    text = str(value or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except Exception:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def refresh_participation_trust(trust: dict, now_utc: datetime) -> dict:
    updated = dict(trust or {})
    history = list(updated.get("stateHistory", []) or [])
    official = dict(updated.get("officialEvidence") or {})
    snapshots = []
    for snapshot in official.get("snapshots", []) or []:
        item = dict(snapshot)
        fetched_at = parse_timestamp(item.get("fetchedAt")) or parse_timestamp(item.get("asOf"))
        stale_after = safe_int(item.get("staleAfterMinutes"), 60)
        is_stale = False
        if fetched_at:
            is_stale = (now_utc - fetched_at).total_seconds() > (stale_after * 60)
        rank = str(item.get("rank", "missing")).strip() or "missing"
        effective_rank = rank
        if is_stale:
            if rank == "hard_contradiction":
                effective_rank = "strong_confirmation"
            elif rank == "strong_confirmation":
                effective_rank = "soft_confirmation"
            elif rank == "soft_confirmation":
                effective_rank = "missing"
        item["stale"] = is_stale
        item["effectiveRank"] = effective_rank
        snapshots.append(item)
    official["snapshots"] = snapshots
    updated["officialEvidence"] = official

    active_conflict = any(
        str(snapshot.get("status", "")).strip().lower() == "conflict"
        and str(snapshot.get("effectiveRank", "")).strip() in {"hard_contradiction", "strong_confirmation"}
        for snapshot in snapshots
    )
    active_confirmation = any(
        str(snapshot.get("status", "")).strip().lower() == "confirm"
        and str(snapshot.get("effectiveRank", "")).strip() in {"strong_confirmation", "soft_confirmation"}
        for snapshot in snapshots
    )
    context = dict(updated.get("contextEvidence") or {})
    role = dict(updated.get("roleEvidence") or {})
    current_state = str(updated.get("currentState") or updated.get("gateStatus") or "pass").strip().lower() or "pass"
    new_state = current_state
    reason = str(updated.get("transitionReason") or "refresh").strip() or "refresh"

    if active_conflict:
        new_state = "exclude"
        reason = "official_participation_conflict"
    elif current_state == "warn" and active_confirmation:
        new_state = "pass"
        reason = "official_confirmation_refresh"
    elif current_state == "pass" and safe_float(context.get("contextConsistencyScore")) < 0.55 and safe_float(role.get("avgL5Minutes")) < 14.0:
        new_state = "warn"
        reason = "freshness_decay_warn"

    updated["currentState"] = new_state
    updated["gateStatus"] = new_state
    updated["trustFragile"] = new_state == "warn"
    updated["updatedAt"] = now_utc.isoformat().replace("+00:00", "Z")
    updated["transitionReason"] = reason
    if not history:
        history.append(
            {
                "state": str(updated.get("initialState") or current_state),
                "reason": str(updated.get("gateReason") or "initial_state"),
                "updatedAt": str(updated.get("updatedAt") or now_utc.isoformat().replace("+00:00", "Z")),
            }
        )
    if not history or history[-1].get("state") != new_state or history[-1].get("reason") != reason:
        history.append(
            {
                "state": new_state,
                "reason": reason,
                "updatedAt": now_utc.isoformat().replace("+00:00", "Z"),
            }
        )
    updated["stateHistory"] = history[-8:]
    return updated


def refresh_payload_participation(payload: dict, now_utc: datetime) -> dict:
    refreshed = deepcopy(payload)
    cards = []
    for card in refreshed.get("player_cards", []) or []:
        updated_card = dict(card)
        trust = parse_participation_trust(card.get("participationTrust"))
        if trust:
            refreshed_trust = refresh_participation_trust(trust, now_utc)
            updated_card["participationTrust"] = refreshed_trust
            updated_card["trustFragile"] = refreshed_trust.get("currentState") == "warn"
            updated_card["trust_fragile"] = updated_card["trustFragile"]
            updated_card["trustPenaltyPoints"] = 2 if updated_card["trustFragile"] else safe_int(card.get("trustPenaltyPoints", 0))
            updated_card["trustPenaltyReasons"] = list(refreshed_trust.get("gateSubreasons", []) or [])
            updated_card["trust_penalty_points"] = updated_card["trustPenaltyPoints"]
            updated_card["trust_penalty_reasons"] = list(updated_card["trustPenaltyReasons"])
        cards.append(updated_card)
    refreshed["player_cards"] = cards
    return annotate_payload_lineups(refreshed)


def load_artifact(path: Path) -> dict:
    payload = json.loads(path.read_text())
    if any("confidence_score" not in (lineup or {}) for lineup in payload.get("lineups", []) or []):
        payload = annotate_payload_lineups(payload)
    return payload


def build_artifact_card_index(player_cards: Sequence[dict]) -> Dict[Tuple[str, str], dict]:
    index: Dict[Tuple[str, str], dict] = {}
    fallback: Dict[Tuple[str, str], dict] = {}
    for card in player_cards:
        name = str(card.get("name", "")).strip()
        team = str(card.get("team", "")).strip().upper()
        if not name:
            continue
        index[(normalize_name(name), team)] = dict(card)
        fallback[(normalize_name(name), "")] = dict(card)
    return {**fallback, **index}


def build_dk_player_index(players: Sequence[dict]) -> Dict[Tuple[str, str], dict]:
    index: Dict[Tuple[str, str], dict] = {}
    for player in players:
        key = (normalize_name(player.get("name", "")), str(player.get("team", "")).upper())
        if key[0]:
            index[key] = dict(player)
    return index


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def fetch_lobby() -> dict:
    return fetch_json(DK_LOBBY_URL)


def fetch_draftables(draftgroup_id: int) -> dict:
    return fetch_json(DK_DRAFTABLES_URL.format(draftgroup_id))


def normalize_dk_draftables(payload: dict, draftgroup_id: int) -> dict:
    players = []
    game_map: Dict[str, dict] = {}
    seen = set()
    raw_roster_slot_ids = {
        safe_int(raw.get("rosterSlotId"))
        for raw in payload.get("draftables", []) or []
        if safe_int(raw.get("rosterSlotId")) > 0
    }
    for raw in payload.get("draftables", []) or []:
        comp = dict(raw.get("competition") or {})
        if not comp and raw.get("competitions"):
            comp = dict((raw.get("competitions") or [])[0] or {})
        game_key = normalize_game_key(comp.get("name", ""))
        start_time = parse_timestamp(comp.get("startTime"), default_tz=timezone.utc)
        roster_slot_id = safe_int(raw.get("rosterSlotId"))
        name = str(raw.get("displayName", "")).strip()
        team = str(raw.get("teamAbbreviation", "")).strip().upper()
        dedupe_key = (normalize_name(name), team)
        if not name or dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        positions = parse_positions(raw.get("position"))
        game_map[game_key] = {
            "game_key": game_key,
            "start_time": start_time,
            "competition_name": str(comp.get("name", "")).strip(),
        }
        players.append(
            {
                "name": name,
                "team": team,
                "positions": positions,
                "salary": safe_int(raw.get("salary")),
                "game_key": game_key,
                "start_time": start_time,
                "competition_name": str(comp.get("name", "")).strip(),
                "status": str(raw.get("status", "")).strip().upper(),
                "draft_alerts": list(raw.get("draftAlerts", []) or []),
                "is_disabled": bool(raw.get("isDisabled", False)),
                "is_swappable": bool(raw.get("isSwappable", True)),
                "roster_slot_id": roster_slot_id,
                "draftable_id": raw.get("draftableId"),
                "source": "draftables",
                "draftgroup_id": draftgroup_id,
            }
        )

    return {
        "source": "draftables",
        "draftgroup_id": draftgroup_id,
        "salary_cap": 50000,
        "players": players,
        "games": game_map,
        # Count raw roster-slot ids before player dedupe so classic slates stay detectable.
        "is_classic": CLASSIC_ROSTER_SLOT_IDS.issubset(raw_roster_slot_ids) or len(raw_roster_slot_ids) >= 8,
        "slot_count": len(raw_roster_slot_ids),
    }


def choose_salary_container_slate(sc: dict, preferred_name: str = "") -> Optional[dict]:
    slates = list(sc.get("Slates", []) or [])
    if not slates:
        return None
    classic = []
    for slate in slates:
        reqs = slate.get("LineupRequirements") or []
        position_names = {str(req.get("PositionName", "")).strip().upper() for req in reqs}
        is_classic = SLOT_POSITION_MAP.keys() <= position_names or len(reqs) == 8
        if not is_classic:
            continue
        if preferred_name and preferred_name.lower() not in str(slate.get("SlateName", "")).lower():
            continue
        classic.append(slate)
    if not classic and preferred_name:
        return choose_salary_container_slate(sc, preferred_name="")
    if not classic:
        return None
    classic.sort(key=lambda slate: (safe_int(slate.get("Games")), safe_int(slate.get("Players"))), reverse=True)
    return classic[0]


def normalize_salary_container(payload: dict, preferred_slate_name: str = "") -> dict:
    sc = payload
    if "SalaryContainerJson" in payload:
        sc = json.loads(payload["SalaryContainerJson"])

    games_by_id = {}
    for game in sc.get("Games", []) or []:
        away = str(game.get("AwayTeam", "")).strip().upper()
        home = str(game.get("HomeTeam", "")).strip().upper()
        game_key = normalize_game_key(f"{away}@{home}")
        games_by_id[safe_int(game.get("GameId"))] = {
            "game_key": game_key,
            "start_time": parse_timestamp(game.get("DateUtc"), default_tz=timezone.utc),
            "competition_name": f"{away} @ {home}",
            "game_id": safe_int(game.get("GameId")),
        }

    slate = choose_salary_container_slate(sc, preferred_name=preferred_slate_name)
    allowed_game_ids = {
        safe_int(item.get("GameId"))
        for item in (slate.get("SlateGames", []) if slate else [])
        if safe_int(item.get("GameId")) > 0
    }
    if not allowed_game_ids:
        allowed_game_ids = set(games_by_id.keys())

    players = []
    seen = set()
    for raw in sc.get("Salaries", []) or []:
        game_id = safe_int(raw.get("GID"))
        if game_id not in allowed_game_ids or game_id not in games_by_id:
            continue
        name = str(raw.get("Name", "")).strip()
        team = str(raw.get("PTEAM", "")).strip().upper()
        if not name:
            continue
        dedupe_key = (normalize_name(name), team)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        game = games_by_id[game_id]
        players.append(
            {
                "name": name,
                "team": team,
                "positions": parse_positions(raw.get("POS")),
                "salary": safe_int(raw.get("SAL")),
                "game_key": game["game_key"],
                "start_time": game["start_time"],
                "competition_name": game["competition_name"],
                "status": str(raw.get("STAT", "")).strip().upper(),
                "draft_alerts": [],
                "is_disabled": safe_int(raw.get("STAT")) == 4,
                "is_swappable": safe_int(raw.get("Lock")) == 0,
                "roster_slot_id": None,
                "draftable_id": raw.get("DSPID") or raw.get("Id"),
                "source": "salary-container",
                "draftgroup_id": safe_int((slate or {}).get("DfsSlateId")),
            }
        )

    games = {
        value["game_key"]: {
            "game_key": value["game_key"],
            "start_time": value["start_time"],
            "competition_name": value["competition_name"],
        }
        for game_id, value in games_by_id.items()
        if game_id in allowed_game_ids
    }
    return {
        "source": "salary-container",
        "draftgroup_id": safe_int((slate or {}).get("DfsSlateId")),
        "salary_cap": safe_int((slate or {}).get("SalaryCap"), 50000),
        "players": players,
        "games": games,
        "is_classic": True,
        "slot_count": 8,
        "slate_name": str((slate or {}).get("SlateName", "")).strip(),
    }


def load_dk_source(
    *,
    draftgroup_id: int = 0,
    raw_path: Optional[Path] = None,
    preferred_slate_name: str = "",
) -> dict:
    if raw_path:
        payload = json.loads(Path(raw_path).read_text())
        if "draftables" in payload:
            return normalize_dk_draftables(payload, draftgroup_id=safe_int(draftgroup_id))
        return normalize_salary_container(payload, preferred_slate_name=preferred_slate_name)
    if draftgroup_id <= 0:
        raise ValueError("draftgroup_id is required when no DK raw path is supplied")
    payload = fetch_draftables(draftgroup_id)
    return normalize_dk_draftables(payload, draftgroup_id=draftgroup_id)


def infer_draftgroup_from_artifact(payload: dict) -> int:
    target_games = {normalize_game_key(game) for game in (payload.get("games", {}) or {}).get("keys", []) or []}
    if not target_games:
        raise ValueError("Artifact does not expose games.keys for draftgroup inference")

    lobby = fetch_lobby()
    matches = []
    for draftgroup in lobby.get("DraftGroups", []) or []:
        dg_id = safe_int(draftgroup.get("DraftGroupId"))
        game_count = safe_int(draftgroup.get("GameCount"))
        if dg_id <= 0 or game_count != len(target_games):
            continue
        normalized = normalize_dk_draftables(fetch_draftables(dg_id), draftgroup_id=dg_id)
        games = set(normalized.get("games", {}).keys())
        if games != target_games or not normalized.get("is_classic"):
            continue
        matches.append((normalized.get("slot_count", 0), dg_id))
    if not matches:
        raise ValueError("Could not infer a classic DraftKings draftgroup for artifact games")
    matches.sort(reverse=True)
    return matches[0][1]


def player_status_level(player: dict) -> Tuple[str, str]:
    status = str(player.get("status", "")).strip().upper()
    if player.get("is_disabled"):
        return "HARD", "disabled"
    if status in HARD_OUT_STATUSES or status == "4":
        return "HARD", f"status={status or 'out'}"
    if status in SOFT_FLAG_STATUSES:
        return "SOFT", f"status={status.lower()}"
    alerts = [str(alert.get("message", "")).strip() for alert in player.get("draft_alerts", []) if str(alert.get("message", "")).strip()]
    if alerts:
        return "SOFT", alerts[0]
    return "OK", "active"


def slot_can_accept(slot: str, positions: Sequence[str]) -> bool:
    allowed = SLOT_POSITION_MAP.get(str(slot).upper(), set())
    return bool(set(str(pos).upper() for pos in positions) & allowed)


def is_locked(start_time: Optional[datetime], now_utc: datetime, is_swappable: bool = True) -> bool:
    if not start_time:
        return not is_swappable
    return now_utc >= start_time


def build_lineup_inventory(
    payload: dict,
    dk_state: dict,
    lineup_index: int,
    now_utc: datetime,
) -> dict:
    payload = deepcopy(payload)
    if any("confidence_score" not in (lineup or {}) for lineup in payload.get("lineups", []) or []):
        payload = annotate_payload_lineups(payload)

    lineups = payload.get("lineups", []) or []
    if lineup_index < 0 or lineup_index >= len(lineups):
        raise IndexError(f"Lineup index {lineup_index} out of range (0..{len(lineups)-1})")

    lineup = dict(lineups[lineup_index])
    slot_assignment = {
        str(slot).upper(): str(name).strip()
        for slot, name in (lineup.get("slot_assignment", {}) or {}).items()
        if str(name).strip()
    }
    artifact_cards = build_artifact_card_index(payload.get("player_cards", []) or [])
    dk_players = build_dk_player_index(dk_state.get("players", []) or [])

    slots = []
    rostered_names = set()
    locked_slots = []
    unlocked_slots = []
    for slot in SLOT_ORDER:
        name = slot_assignment.get(slot, "")
        if not name:
            continue
        card = dict(artifact_cards.get((normalize_name(name), ""), {}))
        team = str(card.get("team", "")).strip().upper()
        if team:
            card = dict(artifact_cards.get((normalize_name(name), team), card))
        dk_player = dict(dk_players.get((normalize_name(name), team), {}))
        if not dk_player and team:
            for (norm_name, norm_team), candidate in dk_players.items():
                if norm_name == normalize_name(name):
                    dk_player = dict(candidate)
                    break
        status_level, status_reason = player_status_level(dk_player)
        start_time = dk_player.get("start_time")
        locked = is_locked(start_time, now_utc, is_swappable=bool(dk_player.get("is_swappable", True)))
        slot_info = {
            "slot": slot,
            "name": name,
            "team": team,
            "positions": parse_positions(card.get("position") or "/".join(card.get("base_positions", []) or [])),
            "salary": safe_int(card.get("salary") or dk_player.get("salary")),
            "projected": safe_float(card.get("projected")),
            "floor": safe_float(card.get("floor")),
            "ceiling": safe_float(card.get("ceiling")),
            "bust_pct": safe_float(card.get("bust_pct")),
            "optimal_pct": safe_float(card.get("optimal_pct")),
            "leverage": safe_float(card.get("leverage")),
            "proj_own": ownership_pct(card),
            "game_key": str(dk_player.get("game_key", "")),
            "start_time": start_time,
            "gameStartTimeEt": format_et(start_time),
            "locked": locked,
            "isLocked": locked,
            "minutesToLock": minutes_to_lock(start_time, now_utc),
            "lockWindow": lock_window_label(start_time, now_utc, locked),
            "status_level": status_level,
            "status_reason": status_reason,
            "raw_dk": dk_player,
            "raw_card": card,
        }
        slots.append(slot_info)
        rostered_names.add(normalize_name(name))
        if locked:
            locked_slots.append(slot_info)
        else:
            unlocked_slots.append(slot_info)

    legal_addable_pool = []
    for dk_player in dk_state.get("players", []) or []:
        norm_name = normalize_name(dk_player.get("name", ""))
        if not norm_name or norm_name in rostered_names:
            continue
        team = str(dk_player.get("team", "")).upper()
        card = artifact_cards.get((norm_name, team)) or artifact_cards.get((norm_name, ""))
        if not card:
            continue
        status_level, status_reason = player_status_level(dk_player)
        locked = is_locked(dk_player.get("start_time"), now_utc, is_swappable=bool(dk_player.get("is_swappable", True)))
        if locked or status_level == "HARD":
            continue
        eligible_slots = [slot["slot"] for slot in unlocked_slots if slot_can_accept(slot["slot"], dk_player.get("positions", []))]
        if not eligible_slots:
            continue
        legal_addable_pool.append(
            {
                **dict(dk_player),
                "artifact_card": dict(card),
                "eligible_slots": eligible_slots,
                "status_level": status_level,
                "status_reason": status_reason,
                "gameStartTimeEt": format_et(dk_player.get("start_time")),
                "isLocked": locked,
                "minutesToLock": minutes_to_lock(dk_player.get("start_time"), now_utc),
                "lockWindow": lock_window_label(dk_player.get("start_time"), now_utc, locked),
            }
        )

    return {
        "payload": payload,
        "lineup_index": lineup_index,
        "lineup": lineup,
        "slots": slots,
        "locked_slots": locked_slots,
        "unlocked_slots": unlocked_slots,
        "legal_addable_pool": legal_addable_pool,
        "now_utc": now_utc,
        "salary_cap": safe_int(dk_state.get("salary_cap"), 50000),
        "dk_state": dk_state,
    }


def rebuild_lineup_names(slot_assignment: Dict[str, str]) -> List[str]:
    return [slot_assignment[slot] for slot in SLOT_ORDER if str(slot_assignment.get(slot, "")).strip()]


def score_mode_fields(candidate: dict, current_lineup: dict) -> dict:
    delta_conf = candidate["confidence_after"] - candidate["confidence_before"]
    delta_frag = candidate["fragility_after"] - candidate["fragility_before"]
    outgoing_flagged = candidate["outgoing"]["status_level"] != "OK"
    weak_assumption_hit = normalize_name(candidate["outgoing"]["name"]) in normalize_name(
        current_lineup.get("weakest_assumption", "")
    )
    safe_score = (
        (delta_conf * 1.5)
        - (delta_frag * 1.7)
        + (candidate["bust_delta"] * -1.2)
        + (candidate["floor_delta"] * 0.6)
        - (candidate["status_penalty"] * 8.0)
        + (10.0 if outgoing_flagged else 0.0)
        + (8.0 if weak_assumption_hit else 0.0)
    )
    aggressive_score = (
        (candidate["ceiling_delta"] * 1.1)
        + (candidate["leverage_delta"] * 0.8)
        + (candidate["optimal_delta"] * 0.7)
        - (max(delta_frag, 0) * 0.7)
        - (candidate["status_penalty"] * 10.0)
        + (delta_conf * 0.4)
    )
    block_score = (
        (candidate["optimal_delta"] * 0.9)
        + (candidate["ownership_delta"] * 0.7)
        + (candidate["floor_delta"] * 0.6)
        + (delta_conf * 0.6)
        - (max(delta_frag, 0) * 0.9)
        - (candidate["status_penalty"] * 8.0)
    )
    return {
        "safe_score": round(safe_score, 2),
        "aggressive_score": round(aggressive_score, 2),
        "block_score": round(block_score, 2),
    }


def build_candidate_record(
    inventory: dict,
    slot_info: dict,
    addable_player: dict,
) -> dict:
    payload = inventory["payload"]
    lineup = dict(inventory["lineup"])
    player_lookup = build_player_lookup(payload.get("player_cards", []) or [])
    story_lookup = build_story_lookup(payload.get("story_cards", []) or [])
    team_to_game = build_team_to_game(payload)
    story = story_lookup.get(inventory["lineup_index"] + 1, {})

    current_assignment = {
        str(slot).upper(): str(name).strip()
        for slot, name in (lineup.get("slot_assignment", {}) or {}).items()
        if str(name).strip()
    }
    new_assignment = dict(current_assignment)
    new_assignment[slot_info["slot"]] = addable_player["name"]

    candidate_card = dict(addable_player["artifact_card"])
    outgoing_card = dict(slot_info["raw_card"])
    new_lineup = dict(lineup)
    new_lineup["slot_assignment"] = new_assignment
    new_lineup["players"] = rebuild_lineup_names(new_assignment)
    new_lineup["salary"] = safe_int(lineup.get("salary")) - safe_int(slot_info["salary"]) + safe_int(candidate_card.get("salary"))
    new_lineup["projected"] = (
        safe_float(lineup.get("projected"))
        - safe_float(outgoing_card.get("projected"))
        + safe_float(candidate_card.get("projected"))
    )

    intelligence = derive_lineup_intelligence(
        lineup=new_lineup,
        story=story,
        player_lookup=player_lookup,
        team_to_game=team_to_game,
    )
    outgoing_status = slot_info["status_level"]
    incoming_status = addable_player["status_level"]
    status_penalty = 0.0 if incoming_status == "OK" else 0.6
    candidate = {
        "slot": slot_info["slot"],
        "outgoing": slot_info,
        "incoming": {
            "name": addable_player["name"],
            "team": addable_player["team"],
            "positions": list(addable_player.get("positions", []) or []),
            "salary": safe_int(candidate_card.get("salary") or addable_player.get("salary")),
            "projected": safe_float(candidate_card.get("projected")),
            "floor": safe_float(candidate_card.get("floor")),
            "ceiling": safe_float(candidate_card.get("ceiling")),
            "bust_pct": safe_float(candidate_card.get("bust_pct")),
            "optimal_pct": safe_float(candidate_card.get("optimal_pct")),
            "leverage": safe_float(candidate_card.get("leverage")),
            "proj_own": ownership_pct(candidate_card),
            "game_key": str(addable_player.get("game_key", "")),
            "start_time": addable_player.get("start_time"),
            "status_level": incoming_status,
            "status_reason": addable_player.get("status_reason", ""),
        },
        "salary_after": safe_int(new_lineup.get("salary")),
        "salary_delta": safe_int(candidate_card.get("salary")) - safe_int(slot_info.get("salary")),
        "projection_delta": round(
            safe_float(candidate_card.get("projected")) - safe_float(outgoing_card.get("projected")), 2
        ),
        "floor_delta": round(
            safe_float(candidate_card.get("floor")) - safe_float(outgoing_card.get("floor")), 2
        ),
        "ceiling_delta": round(
            safe_float(candidate_card.get("ceiling")) - safe_float(outgoing_card.get("ceiling")), 2
        ),
        "bust_delta": round(
            safe_float(candidate_card.get("bust_pct")) - safe_float(outgoing_card.get("bust_pct")), 2
        ),
        "optimal_delta": round(
            safe_float(candidate_card.get("optimal_pct")) - safe_float(outgoing_card.get("optimal_pct")), 2
        ),
        "leverage_delta": round(
            safe_float(candidate_card.get("leverage")) - safe_float(outgoing_card.get("leverage")), 2
        ),
        "ownership_delta": round(
            ownership_pct(candidate_card) - ownership_pct(outgoing_card), 2
        ),
        "confidence_before": safe_int(lineup.get("confidence_score")),
        "confidence_after": safe_int(intelligence.get("confidence_score")),
        "fragility_before": safe_int(lineup.get("fragility_score")),
        "fragility_after": safe_int(intelligence.get("fragility_score")),
        "strongest_signal_after": str(intelligence.get("strongest_signal", "")).strip(),
        "weakest_assumption_after": str(intelligence.get("weakest_assumption", "")).strip(),
        "swap_sensitivity_after": str(intelligence.get("swap_sensitivity", "")).strip(),
        "status_penalty": status_penalty,
        "outgoing_flagged": outgoing_status != "OK",
    }
    candidate.update(score_mode_fields(candidate, lineup))
    candidate["legal_reason"] = (
        f"{slot_info['slot']} is still open, {slot_info['name']} is unlocked, and "
        f"{addable_player['name']} is from {addable_player['game_key']} starting {format_et(addable_player.get('start_time'))}."
    )
    return candidate


def candidate_passes_mode(mode: str, candidate: dict, lineup: dict) -> bool:
    delta_conf = candidate["confidence_after"] - candidate["confidence_before"]
    delta_frag = candidate["fragility_after"] - candidate["fragility_before"]
    if mode == "safe":
        return (
            candidate["incoming"]["status_level"] == "OK"
            and (
                delta_conf > 0
                or delta_frag < 0
                or candidate["outgoing_flagged"]
                or normalize_name(candidate["outgoing"]["name"]) in normalize_name(lineup.get("weakest_assumption", ""))
            )
        )
    if mode == "aggressive":
        return (
            candidate["ceiling_delta"] > 0.0
            or candidate["leverage_delta"] > 0.0
            or candidate["optimal_delta"] > 0.0
        ) and candidate["fragility_after"] <= min(100, candidate["fragility_before"] + 18)
    if mode == "block":
        return (
            candidate["incoming"]["status_level"] != "HARD"
            and (candidate["ownership_delta"] > 0.0 or candidate["optimal_delta"] > 0.0)
            and candidate["confidence_after"] >= candidate["confidence_before"] - 5
        )
    return False


def summarize_problem(candidate: dict, mode: str, lineup: dict) -> str:
    if candidate["outgoing_flagged"]:
        return f"Removes live status risk from {candidate['outgoing']['name']}."
    if normalize_name(candidate["outgoing"]["name"]) in normalize_name(lineup.get("weakest_assumption", "")):
        return f"Relieves the current weakest assumption tied to {candidate['outgoing']['name']}."
    if mode == "safe":
        return "Cuts lineup fragility in an open slot."
    if mode == "aggressive":
        return "Adds ceiling and leverage without violating lock rules."
    return "Covers a likely field pivot while preserving shell integrity."


def summarize_signal(candidate: dict, mode: str) -> str:
    if mode == "safe":
        parts = [
            f"confidence {candidate['confidence_before']} -> {candidate['confidence_after']}",
            f"fragility {candidate['fragility_before']} -> {candidate['fragility_after']}",
        ]
        if candidate["bust_delta"] < 0:
            parts.append(f"bust {candidate['outgoing']['bust_pct']:.1f}% -> {candidate['incoming']['bust_pct']:.1f}%")
        return "; ".join(parts)
    if mode == "aggressive":
        return (
            f"ceiling {candidate['ceiling_delta']:+.1f}, leverage {candidate['leverage_delta']:+.1f}, "
            f"optimal {candidate['optimal_delta']:+.1f}"
        )
    return (
        f"ownership {candidate['ownership_delta']:+.1f}, optimal {candidate['optimal_delta']:+.1f}, "
        f"confidence {candidate['confidence_before']} -> {candidate['confidence_after']}"
    )


def summarize_risk(candidate: dict, mode: str) -> str:
    if candidate["incoming"]["status_level"] != "OK":
        return f"Adds {candidate['incoming']['status_reason']} status volatility."
    if candidate["bust_delta"] > 0:
        return f"Adds {candidate['bust_delta']:.1f} points of bust exposure."
    if mode == "aggressive" and candidate["fragility_after"] > candidate["fragility_before"]:
        return f"Accepts fragility {candidate['fragility_before']} -> {candidate['fragility_after']}."
    if mode == "block" and candidate["ownership_delta"] > 0:
        return f"Carries {candidate['ownership_delta']:.1f} more projected ownership."
    return "No meaningful new late risk added."


def describe_swap(mode: str, candidate: dict, lineup: dict) -> dict:
    return {
        "mode": mode,
        "slot": candidate["slot"],
        "swap": f"{candidate['slot']} {candidate['outgoing']['name']} -> {candidate['incoming']['name']}",
        "legal_reason": candidate["legal_reason"],
        "problem": summarize_problem(candidate, mode, lineup),
        "signal": summarize_signal(candidate, mode),
        "risk": summarize_risk(candidate, mode),
        "scores": {
            "confidence_before": candidate["confidence_before"],
            "confidence_after": candidate["confidence_after"],
            "fragility_before": candidate["fragility_before"],
            "fragility_after": candidate["fragility_after"],
            "mode_score": candidate[f"{mode}_score"],
        },
        "outgoing": candidate["outgoing"],
        "incoming": candidate["incoming"],
    }


def select_mode_recommendations(candidates: Sequence[dict], lineup: dict) -> Dict[str, dict]:
    selected: Dict[str, dict] = {}
    used_swaps = set()
    for mode in ("safe", "aggressive", "block"):
        ranked = [
            candidate
            for candidate in sorted(candidates, key=lambda item: item[f"{mode}_score"], reverse=True)
            if candidate_passes_mode(mode, candidate, lineup)
        ]
        choice = None
        for candidate in ranked:
            key = (candidate["slot"], candidate["outgoing"]["name"], candidate["incoming"]["name"])
            if key in used_swaps:
                continue
            if candidate[f"{mode}_score"] <= 0:
                continue
            choice = describe_swap(mode, candidate, lineup)
            used_swaps.add(key)
            break
        if choice is None:
            selected[mode] = {
                "mode": mode,
                "swap": "NO SWAP",
                "legal_reason": "No legal unlocked swap improves this mode.",
                "problem": "Current shell should hold as-is under strict lock rules.",
                "signal": "No legal candidate cleared the mode threshold.",
                "risk": "Forcing a pivot would add unnecessary risk or break legality.",
            }
        else:
            selected[mode] = choice
    return selected


def generate_late_swap_report(
    payload: dict,
    dk_state: dict,
    *,
    now_utc: datetime,
    lineup_indices: Optional[Sequence[int]] = None,
) -> dict:
    payload = refresh_payload_participation(deepcopy(payload), now_utc)
    if any("confidence_score" not in (lineup or {}) for lineup in payload.get("lineups", []) or []):
        payload = annotate_payload_lineups(payload)

    all_indices = list(range(len(payload.get("lineups", []) or [])))
    target_indices = list(lineup_indices) if lineup_indices is not None else all_indices
    reports = []
    for lineup_index in target_indices:
        inventory = build_lineup_inventory(payload, dk_state, lineup_index, now_utc)
        lineup = inventory["lineup"]
        candidates = []
        for slot_info in inventory["unlocked_slots"]:
            for addable in inventory["legal_addable_pool"]:
                if slot_info["slot"] not in addable.get("eligible_slots", []):
                    continue
                candidate = build_candidate_record(inventory, slot_info, addable)
                if candidate["salary_after"] > inventory["salary_cap"]:
                    continue
                candidates.append(candidate)

        reports.append(
            {
                "lineup_index": lineup_index,
                "lineup": lineup,
                "inventory": inventory,
                "candidate_count": len(candidates),
                "recommendations": select_mode_recommendations(candidates, lineup),
            }
        )

    return {
        "generated_at": datetime.now(timezone.utc),
        "now_utc": now_utc,
        "draftgroup_id": safe_int(dk_state.get("draftgroup_id")),
        "source": str(dk_state.get("source", "")),
        "reports": reports,
    }


def build_late_swap_inventory_payload(report: dict) -> dict:
    lineups = []
    for entry in report.get("reports", []) or []:
        lineup = dict(entry.get("lineup") or {})
        inventory = dict(entry.get("inventory") or {})
        lineups.append(
            {
                "lineupIndex": safe_int(entry.get("lineup_index")),
                "archetype": str(lineup.get("archetype", "")).strip(),
                "confidenceScore": safe_int(lineup.get("confidence_score")),
                "fragilityScore": safe_int(lineup.get("fragility_score")),
                "weakestAssumption": str(lineup.get("weakest_assumption", "")).strip(),
                "inventory": inventory,
            }
        )
    return json_ready(
        {
            "generatedAt": report.get("generated_at"),
            "evaluationTimeEt": format_et(report.get("now_utc")),
            "draftgroupId": safe_int(report.get("draftgroup_id")),
            "source": str(report.get("source", "")).strip(),
            "lineups": lineups,
        }
    )


def build_late_swap_recommendations_payload(report: dict) -> dict:
    lineups = []
    for entry in report.get("reports", []) or []:
        lineup = dict(entry.get("lineup") or {})
        inventory = dict(entry.get("inventory") or {})
        lineups.append(
            {
                "lineupIndex": safe_int(entry.get("lineup_index")),
                "archetype": str(lineup.get("archetype", "")).strip(),
                "confidenceScore": safe_int(lineup.get("confidence_score")),
                "fragilityScore": safe_int(lineup.get("fragility_score")),
                "weakestAssumption": str(lineup.get("weakest_assumption", "")).strip(),
                "lockedCount": len(inventory.get("locked_slots", []) or []),
                "unlockedCount": len(inventory.get("unlocked_slots", []) or []),
                "legalAddableCount": len(inventory.get("legal_addable_pool", []) or []),
                "recommendations": dict(entry.get("recommendations") or {}),
            }
        )
    return json_ready(
        {
            "generatedAt": report.get("generated_at"),
            "evaluationTimeEt": format_et(report.get("now_utc")),
            "draftgroupId": safe_int(report.get("draftgroup_id")),
            "source": str(report.get("source", "")).strip(),
            "lineups": lineups,
        }
    )


def build_prelock_watch_payload(report: dict) -> dict:
    player_lookup: Dict[str, dict] = {}
    for entry in report.get("reports", []) or []:
        for player in (entry.get("inventory", {}) or {}).get("payload", {}).get("player_cards", []) or []:
            name = str(player.get("name", "")).strip()
            if name:
                player_lookup[name] = dict(player)
    lineups = []
    for entry in report.get("reports", []) or []:
        lineup = dict(entry.get("lineup") or {})
        inventory = dict(entry.get("inventory") or {})
        slots = inventory.get("slots", []) or []
        unlocked_slots = inventory.get("unlocked_slots", []) or []
        trust_fragile_values = []
        for name in lineup.get("trustFragileNames", []) or lineup.get("trust_fragile_names", []) or []:
            card = dict(player_lookup.get(str(name).strip(), {}))
            trust = parse_participation_trust(card.get("participationTrust"))
            trust_fragile_values.append(
                {
                    "name": str(name).strip(),
                    "currentState": str(trust.get("currentState") or trust.get("gateStatus") or "warn"),
                    "transitionReason": str(trust.get("transitionReason", "")).strip(),
                    "tags": ["trust_fragile_value"],
                }
            )
        latest_window = max(
            (safe_int(slot.get("minutesToLock"), default=0) for slot in unlocked_slots if slot.get("minutesToLock") is not None),
            default=0,
        )
        lineups.append(
            {
                "lineupIndex": safe_int(entry.get("lineup_index")),
                "archetype": str(lineup.get("archetype", "")).strip(),
                "salary": safe_int(lineup.get("salary")),
                "confidenceScore": safe_int(lineup.get("confidence_score")),
                "fragilityScore": safe_int(lineup.get("fragility_score")),
                "weakestAssumption": str(lineup.get("weakest_assumption", "")).strip(),
                "lockedCount": len(inventory.get("locked_slots", []) or []),
                "unlockedCount": len(unlocked_slots),
                "lateWindowCount": sum(1 for slot in slots if safe_int(slot.get("minutesToLock"), default=0) >= 30),
                "latestOpenWindowMinutes": latest_window,
                "trustFragileValues": trust_fragile_values,
                "tags": ["trust_fragile_value"] if trust_fragile_values else [],
                "recommendations": dict(entry.get("recommendations") or {}),
            }
        )
    return json_ready(
        {
            "generatedAt": report.get("generated_at"),
            "evaluationTimeEt": format_et(report.get("now_utc")),
            "draftgroupId": safe_int(report.get("draftgroup_id")),
            "source": str(report.get("source", "")).strip(),
            "lineups": lineups,
        }
    )


def render_inventory_markdown(report: dict) -> str:
    lines = []
    lines.append("# Lock Inventory")
    lines.append("")
    lines.append(f"- DraftGroup: `{report['draftgroup_id'] or 'n/a'}`")
    lines.append(f"- Source: `{report['source']}`")
    lines.append(f"- Evaluation time: `{format_et(report['now_utc'])}`")
    lines.append("")
    for entry in report.get("reports", []) or []:
        lineup = entry["lineup"]
        inventory = entry["inventory"]
        lines.append(f"## Lineup {entry['lineup_index'] + 1} — {lineup.get('archetype', 'LINEUP')}")
        lines.append("")
        lines.append(f"- Salary: `${safe_int(lineup.get('salary')):,}`")
        lines.append(f"- Confidence: `{safe_int(lineup.get('confidence_score'))}`")
        lines.append(f"- Fragility: `{safe_int(lineup.get('fragility_score'))}`")
        lines.append(f"- Weakest assumption: {lineup.get('weakest_assumption', 'n/a')}")
        lines.append("")
        lines.append("| Slot | Player | Game | Start | Locked | Status | Eligible addable count |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for slot in inventory.get("slots", []) or []:
            eligible_count = sum(1 for player in inventory.get("legal_addable_pool", []) if slot["slot"] in player.get("eligible_slots", []))
            lines.append(
                f"| {slot['slot']} | {slot['name']} | {slot['game_key']} | {format_et(slot['start_time'])} | "
                f"{'YES' if slot['locked'] else 'NO'} | {slot['status_level']} | {eligible_count} |"
            )
        lines.append("")
        lines.append(f"- Locked players: {', '.join(slot['name'] for slot in inventory.get('locked_slots', [])) or 'none'}")
        lines.append(f"- Unlocked players: {', '.join(slot['name'] for slot in inventory.get('unlocked_slots', [])) or 'none'}")
        lines.append(f"- Legal addable pool: `{len(inventory.get('legal_addable_pool', []))}` players")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def render_report_markdown(report: dict) -> str:
    lines = []
    lines.append("# Late Swap Report")
    lines.append("")
    lines.append(f"- DraftGroup: `{report['draftgroup_id'] or 'n/a'}`")
    lines.append(f"- Source: `{report['source']}`")
    lines.append(f"- Evaluation time: `{format_et(report['now_utc'])}`")
    lines.append("")
    for entry in report.get("reports", []) or []:
        lineup = entry["lineup"]
        inventory = entry["inventory"]
        recommendations = entry["recommendations"]
        lines.append(f"## Lineup {entry['lineup_index'] + 1} — {lineup.get('archetype', 'LINEUP')}")
        lines.append("")
        lines.append(f"- Current confidence: `{safe_int(lineup.get('confidence_score'))}`")
        lines.append(f"- Current fragility: `{safe_int(lineup.get('fragility_score'))}`")
        lines.append(f"- Strongest signal: {lineup.get('strongest_signal', 'n/a')}")
        lines.append(f"- Weakest assumption: {lineup.get('weakest_assumption', 'n/a')}")
        lines.append(f"- Swap sensitivity: {lineup.get('swap_sensitivity', 'n/a')}")
        lines.append(f"- Locked players: {', '.join(slot['name'] for slot in inventory.get('locked_slots', [])) or 'none'}")
        lines.append(f"- Unlocked players: {', '.join(slot['name'] for slot in inventory.get('unlocked_slots', [])) or 'none'}")
        lines.append(f"- Swappable slots: {', '.join(slot['slot'] for slot in inventory.get('unlocked_slots', [])) or 'none'}")
        lines.append(f"- Legal addable pool: `{len(inventory.get('legal_addable_pool', []))}` players")
        lines.append("")
        for mode in ("safe", "aggressive", "block"):
            rec = recommendations[mode]
            lines.append(f"### {mode.title()}")
            lines.append("")
            lines.append(f"- Recommendation: {rec['swap']}")
            lines.append(f"- Legal: {rec['legal_reason']}")
            lines.append(f"- Solves: {rec['problem']}")
            lines.append(f"- Signal: {rec['signal']}")
            lines.append(f"- Risk: {rec['risk']}")
            lines.append("")
    return "\n".join(lines).strip() + "\n"
