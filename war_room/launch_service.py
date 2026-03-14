from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import statistics
import subprocess
import threading
import unicodedata
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from .contracts import (
    LaunchProgressRecord,
    LaunchProgressStep,
    LaunchReadinessCheck,
    LaunchReadinessGate,
    LaunchRunRecord,
    LaunchRunRequest,
    LaunchSlateRecord,
    RunManifestV1,
    utc_now_iso,
)
from .indexer import ArtifactIndexer
from .registry import Registry
from .settings import WarRoomSettings


LOCAL_TZ = ZoneInfo("America/New_York")
DK_LOBBY_URL = "https://www.draftkings.com/lobby/getcontests?sport=NBA"
DK_DRAFTABLES_URL = "https://api.draftkings.com/draftgroups/v1/draftgroups/{}/draftables"
LINESTAR_URL = (
    "https://www.linestarapp.com/DesktopModules/DailyFantasyApi/API/Fantasy/"
    "GetSalariesV5?periodId={}&site=1&sport=2"
)
CLASSIC_ROSTER_SLOT_IDS = {458, 459, 460, 461, 462, 463, 464, 465}
HARD_OUT_STATUSES = {"O", "OUT", "IR", "INR", "IL", "DL", "SUSP", "INACTIVE", "4"}
SOFT_FLAG_STATUSES = {"Q", "QUESTIONABLE", "GTD", "D", "DOUBTFUL", "PROBABLE"}
BRIDGE_COLUMNS = [
    "Name",
    "Team",
    "Position",
    "Salary",
    "Projected",
    "Floor",
    "Ceiling",
    "ProjOwn",
    "Status",
    "StatusLevel",
    "ProjectionSource",
    "OwnershipSource",
    "StatusSource",
    "ProjectionFallbackFlag",
    "OwnershipMissingFlag",
    "StatusFallbackFlag",
    "AdmissionReason",
    "ExclusionReason",
    "GateStatus",
    "GateReason",
    "TrustScore",
    "TrustFragile",
    "ContextConsistencyScore",
    "RecentMinutesSampleCount",
    "AvgL5Minutes",
    "AvgL10Minutes",
    "DaysSinceLastGame",
    "HasInjuryBoost",
    "HasLineStarRow",
    "HasOfficialConflict",
    "ParticipationTrust",
    "Game",
    "PPG",
    "L10_FPTS",
    "Season_FPTS",
    "HotCold_Pct",
    "HotCold_Flag",
]
LAUNCH_STATUS_NAME = "launch_status.json"
LAUNCH_PROVENANCE_NAME = "launch_provenance.json"
PARTICIPATION_TRUST_OVERRIDES = "participation_trust_overrides.json"
OFFICIAL_SOURCE_SPECS = {
    "nba_injury_report": {
        "label": "NBA injury report",
        "url": "https://www.nba.com/news/category/injury-report",
        "rank": "hard_contradiction",
        "staleAfterMinutes": 90,
    },
    "nba_transactions": {
        "label": "NBA transactions",
        "url": "https://www.nba.com/players/transactions",
        "rank": "hard_contradiction",
        "staleAfterMinutes": 1440,
    },
    "gleague_news": {
        "label": "NBA G League assignments",
        "url": "https://gleague.nba.com/news",
        "rank": "hard_contradiction",
        "staleAfterMinutes": 1440,
    },
    "nba_lineups": {
        "label": "NBA lineups",
        "url": "https://www.nba.com/lineups",
        "rank": "soft_confirmation",
        "staleAfterMinutes": 30,
    },
}
OFFICIAL_RANK_ORDER = {
    "hard_contradiction": 3,
    "strong_confirmation": 2,
    "soft_confirmation": 1,
    "missing": 0,
}
PHASE_LABELS = {
    "discover": "Discover live slate",
    "bridge": "Build active-player bridge",
    "harmony": "Run Harmony V3",
    "portfolio": "Build portfolio view",
    "validate": "Validate entry-safe output",
    "complete": "Launch complete",
}
PHASE_ORDER = ("discover", "bridge", "harmony", "portfolio", "validate", "complete")
PHASE_TOKENS = {
    "discover": ("[discover]",),
    "bridge": ("[bridge]",),
    "harmony": ("[run]", "[harmony]", "[slate_intelligence]", "[fake-front-door]"),
    "portfolio": ("[portfolio]", "[portfolio_view]", "[fake-portfolio]"),
    "validate": ("[validate]", "[entry_status_validation]"),
    "complete": ("[complete]",),
    "error": ("[error]",),
}


class LaunchServiceError(RuntimeError):
    """Raised when the launch path cannot proceed safely."""


def safe_int(value: object, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def safe_float(value: object, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "y"}


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text.lower())
    return " ".join(cleaned.split())


def parse_timestamp(value: object) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    match = re.match(r"^/Date\((\d+)([+-]\d{4})\)/$", text)
    if match:
        return datetime.fromtimestamp(int(match.group(1)) / 1000.0, tz=timezone.utc)
    iso = text.replace("Z", "+00:00")
    if re.match(r".*[+-]\d{4}$", iso):
        iso = f"{iso[:-5]}{iso[-5:-2]}:{iso[-2:]}"
    iso = re.sub(r"\.(\d{6})\d+([+-]\d{2}:\d{2})$", r".\1\2", iso)
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=LOCAL_TZ)
    return parsed.astimezone(timezone.utc)


def format_et(value: Optional[datetime]) -> str:
    if not value:
        return "unknown"
    return value.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %I:%M %p %Z")


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read())


def fetch_text(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        return response.read().decode("utf-8", errors="ignore")


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def classify_bucket(name: str) -> str:
    text = str(name or "").strip().lower()
    for bucket in ("main", "night", "turbo", "early", "afternoon"):
        if bucket in text:
            return bucket
    return "classic"


def positions_text(value: object) -> str:
    raw = str(value or "").replace(",", "/")
    parts = [piece.strip().upper() for piece in raw.split("/") if piece.strip()]
    return "/".join(parts)


def dk_projection(raw: dict) -> float:
    for attribute in raw.get("draftStatAttributes", []) or []:
        value = safe_float(attribute.get("value"), default=-1.0)
        if value > 0:
            return round(value, 2)
    return 0.0


def dk_status_level(raw: dict) -> Tuple[str, str]:
    status = str(raw.get("status", "")).strip().upper()
    if raw.get("isDisabled"):
        return "HARD", "disabled"
    if status in HARD_OUT_STATUSES:
        return "HARD", f"status={status.lower()}"
    if status in SOFT_FLAG_STATUSES:
        return "SOFT", f"status={status.lower()}"
    alerts = [
        str(alert.get("message", "")).strip()
        for alert in raw.get("draftAlerts", []) or []
        if str(alert.get("message", "")).strip()
    ]
    if alerts:
        return "SOFT", alerts[0]
    return "OK", "active"


def floor_fallback(projected: float) -> float:
    if projected <= 0:
        return 0.0
    return round(max(projected * 0.72, projected - 12.0), 2)


def ceiling_fallback(projected: float) -> float:
    if projected <= 0:
        return 0.0
    return round(max(projected * 1.28, projected + 10.0), 2)


def parse_period_date(name: str) -> Optional[date]:
    text = str(name or "").strip()
    if not text:
        return None
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def compact_json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def read_json(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def parse_json_object(value: object) -> dict:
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


def source_mix_payload(counts: Counter, allowed: Sequence[str], denominator: int) -> dict:
    total = max(int(denominator), 1)
    return {
        key: {
            "count": int(counts.get(key, 0)),
            "pct": round((int(counts.get(key, 0)) / total) * 100.0, 1),
        }
        for key in allowed
    }


def summarize_filtered_examples(filtered_rows: Sequence[dict], *, limit_per_reason: int = 3) -> dict:
    grouped: Dict[str, List[str]] = {}
    for row in filtered_rows:
        reason = str(row.get("exclusionReason") or row.get("reason") or "other").strip() or "other"
        grouped.setdefault(reason, [])
        name = str(row.get("name") or row.get("Name") or "").strip()
        team = str(row.get("team") or row.get("Team") or "").strip()
        label = f"{name} ({team})" if name and team else (name or team)
        if label and len(grouped[reason]) < limit_per_reason:
            grouped[reason].append(label)
    return grouped


def _table_columns(db_path: Path, table_name: str) -> Tuple[str, ...]:
    if not db_path.exists():
        return tuple()
    try:
        with sqlite3.connect(str(db_path)) as conn:
            rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    except Exception:
        return tuple()
    return tuple(str(row[1]) for row in rows if len(row) > 1 and row[1])


def pac_data_date_column(db_path: Path) -> str:
    cols = set(_table_columns(db_path, "pac_data"))
    if "period_date" in cols:
        return "period_date"
    if "game_date" in cols:
        return "game_date"
    return "game_date"


@dataclass
class LaunchCandidate:
    draftgroup_id: int
    period_id: Optional[int]
    label: str
    slate_bucket: str
    game_count: int
    player_count: int
    start_time: datetime
    slate_date: date
    dk_state: dict
    linestar_period_name: str = ""
    linestar_slate_name: str = ""
    linestar_matched: bool = False
    warnings: List[str] | None = None
    issues: List[str] | None = None

    def to_record(self) -> LaunchSlateRecord:
        warnings = list(self.warnings or [])
        issues = list(self.issues or [])
        return LaunchSlateRecord(
            id=f"launch-slate-{self.draftgroup_id}",
            draftgroupId=self.draftgroup_id,
            periodId=self.period_id,
            label=self.label,
            slateBucket=self.slate_bucket,
            gameCount=self.game_count,
            playerCount=self.player_count,
            startTime=self.start_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            startTimeEt=format_et(self.start_time),
            slateDate=self.slate_date.isoformat(),
            launchable=True,
            issues=issues,
            warnings=warnings,
            metadata={
                "linestarMatched": self.linestar_matched,
                "linestarPeriodName": self.linestar_period_name,
                "linestarSlateName": self.linestar_slate_name,
            },
        )


class LiveSlateClient:
    """Fetch DK and LineStar slate metadata for launch discovery."""

    def __init__(self, settings: WarRoomSettings):
        self.settings = settings
        self._period_cache: Dict[int, dict] = {}
        self._period_date_cache: Dict[date, Optional[Tuple[int, dict]]] = {}

    def discover_slates(self, now_utc: Optional[datetime] = None) -> List[LaunchSlateRecord]:
        now_utc = now_utc or datetime.now(timezone.utc)
        lobby = fetch_json(DK_LOBBY_URL)
        records: List[LaunchSlateRecord] = []
        for draftgroup in lobby.get("DraftGroups", []) or []:
            game_count = safe_int(draftgroup.get("GameCount"))
            draftgroup_id = safe_int(draftgroup.get("DraftGroupId"))
            if draftgroup_id <= 0 or game_count < 2:
                continue
            start_time = parse_timestamp(draftgroup.get("StartDate") or draftgroup.get("StartDateEst"))
            if not start_time:
                continue
            if start_time < (now_utc - timedelta(hours=2)) or start_time > (now_utc + timedelta(hours=36)):
                continue
            dk_state = self.fetch_dk_state(draftgroup_id)
            if not dk_state.get("is_classic"):
                continue
            slate_date = start_time.astimezone(LOCAL_TZ).date()
            period_id, period_payload = self.discover_period_for_date(slate_date)
            warnings: List[str] = []
            linestar_slate_name = ""
            linestar_matched = False
            linestar_period_name = ""
            if period_id and period_payload:
                linestar_period_name = str((period_payload.get("_period") or {}).get("Name", "")).strip()
                slate = self.select_linestar_slate(period_payload, draftgroup_id)
                if slate:
                    linestar_slate_name = str(slate.get("SlateName", "")).strip()
                    linestar_matched = True
                else:
                    warnings.append("No matching LineStar slate found for draftgroup.")
            else:
                warnings.append("No LineStar period found for slate date.")

            label = linestar_slate_name or f"DraftKings {game_count}-game classic"
            candidate = LaunchCandidate(
                draftgroup_id=draftgroup_id,
                period_id=period_id,
                label=label,
                slate_bucket=classify_bucket(label),
                game_count=game_count,
                player_count=safe_int(dk_state.get("player_count")),
                start_time=start_time,
                slate_date=slate_date,
                dk_state=dk_state,
                linestar_period_name=linestar_period_name,
                linestar_slate_name=linestar_slate_name,
                linestar_matched=linestar_matched,
                warnings=warnings,
                issues=[],
            )
            records.append(candidate.to_record())
        records.sort(key=lambda item: (item.start_time, item.draftgroup_id))
        return records

    def load_candidate(self, draftgroup_id: int, period_id: Optional[int] = None) -> LaunchCandidate:
        dk_state = self.fetch_dk_state(draftgroup_id)
        if not dk_state.get("is_classic"):
            raise LaunchServiceError(f"Draftgroup {draftgroup_id} is not a DraftKings classic slate.")
        start_time = dk_state["start_time"]
        slate_date = start_time.astimezone(LOCAL_TZ).date()
        resolved_period_id = period_id
        period_payload = None
        if resolved_period_id:
            period_payload = self.fetch_linestar_period(resolved_period_id)
        else:
            resolved_period_id, period_payload = self.discover_period_for_date(slate_date)
        warnings: List[str] = []
        linestar_period_name = ""
        linestar_slate_name = ""
        linestar_matched = False
        if period_payload:
            linestar_period_name = str((period_payload.get("_period") or {}).get("Name", "")).strip()
            slate = self.select_linestar_slate(period_payload, draftgroup_id)
            if slate:
                linestar_slate_name = str(slate.get("SlateName", "")).strip()
                linestar_matched = True
            else:
                warnings.append("No matching LineStar slate found for draftgroup.")
        else:
            warnings.append("No LineStar period found for slate date.")
        label = linestar_slate_name or f"DraftKings {safe_int(dk_state.get('game_count'))}-game classic"
        return LaunchCandidate(
            draftgroup_id=draftgroup_id,
            period_id=resolved_period_id,
            label=label,
            slate_bucket=classify_bucket(label),
            game_count=safe_int(dk_state.get("game_count")),
            player_count=safe_int(dk_state.get("player_count")),
            start_time=start_time,
            slate_date=slate_date,
            dk_state=dk_state,
            linestar_period_name=linestar_period_name,
            linestar_slate_name=linestar_slate_name,
            linestar_matched=linestar_matched,
            warnings=warnings,
            issues=[],
        )

    def fetch_dk_state(self, draftgroup_id: int) -> dict:
        payload = fetch_json(DK_DRAFTABLES_URL.format(draftgroup_id))
        players: List[dict] = []
        seen = set()
        roster_slot_ids = set()
        start_times: List[datetime] = []
        games: Dict[str, dict] = {}
        for raw in payload.get("draftables", []) or []:
            comp = dict(raw.get("competition") or {})
            if not comp and raw.get("competitions"):
                comp = dict((raw.get("competitions") or [])[0] or {})
            roster_slot_id = safe_int(raw.get("rosterSlotId"))
            if roster_slot_id:
                roster_slot_ids.add(roster_slot_id)
            name = str(raw.get("displayName", "")).strip()
            team = str(raw.get("teamAbbreviation", "")).strip().upper()
            if not name or not team:
                continue
            dedupe_key = (normalize_name(name), team)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            start_time = parse_timestamp(comp.get("startTime"))
            if start_time:
                start_times.append(start_time)
            game_name = str(comp.get("name", "")).strip()
            games[game_name] = {
                "name": game_name,
                "startTime": start_time.isoformat().replace("+00:00", "Z") if start_time else "",
            }
            players.append(
                {
                    "name": name,
                    "team": team,
                    "position": positions_text(raw.get("position")),
                    "salary": safe_int(raw.get("salary")),
                    "status": str(raw.get("status", "")).strip().upper(),
                    "isDisabled": bool(raw.get("isDisabled", False)),
                    "draftAlerts": list(raw.get("draftAlerts", []) or []),
                    "projection": dk_projection(raw),
                    "game": game_name,
                    "startTime": start_time.isoformat().replace("+00:00", "Z") if start_time else "",
                }
            )
        start_time = min(start_times) if start_times else datetime.now(timezone.utc)
        return {
            "draftgroup_id": draftgroup_id,
            "raw": payload,
            "players": players,
            "games": games,
            "game_count": len(games),
            "player_count": len(players),
            "slot_count": len({slot for slot in roster_slot_ids if slot}),
            "is_classic": CLASSIC_ROSTER_SLOT_IDS.issubset({slot for slot in roster_slot_ids if slot}),
            "start_time": start_time,
            "fetched_at": utc_now_iso(),
        }

    def discover_period_for_date(self, target_date: date) -> Tuple[Optional[int], Optional[dict]]:
        if target_date in self._period_date_cache:
            cached = self._period_date_cache[target_date]
            if cached is None:
                return None, None
            return cached

        seed = self._seed_period_id()
        visited: set[int] = set()
        search_ranges = [
            (max(seed - 5, 1), seed + 7),
            (max(seed - 30, 1), seed + 45),
        ]
        for lower, upper in search_ranges:
            for period_id in range(lower, upper + 1):
                if period_id in visited:
                    continue
                visited.add(period_id)
                payload = self.fetch_linestar_period(period_id, allow_missing=True)
                if not payload:
                    continue
                period_name = str((payload.get("_period") or {}).get("Name", "")).strip()
                period_date = parse_period_date(period_name)
                if period_date != target_date:
                    continue
                self._period_date_cache[target_date] = (period_id, payload)
                return period_id, payload
        self._period_date_cache[target_date] = None
        return None, None

    def fetch_linestar_period(self, period_id: int, *, allow_missing: bool = False) -> Optional[dict]:
        if period_id in self._period_cache:
            return self._period_cache[period_id]
        try:
            payload = fetch_json(LINESTAR_URL.format(period_id))
        except Exception:
            if allow_missing:
                return None
            raise
        scj_raw = payload.get("SalaryContainerJson", "")
        if not scj_raw:
            if allow_missing:
                return None
            raise LaunchServiceError(f"LineStar period {period_id} returned no SalaryContainerJson.")
        try:
            salary_container = json.loads(scj_raw)
        except json.JSONDecodeError as exc:
            if allow_missing:
                return None
            raise LaunchServiceError(f"LineStar period {period_id} returned invalid SalaryContainerJson.") from exc
        payload = dict(payload)
        payload["_salaryContainer"] = salary_container
        payload["_period"] = dict(salary_container.get("Period") or {})
        payload["_fetchedAt"] = utc_now_iso()
        self._period_cache[period_id] = payload
        return payload

    def select_linestar_slate(self, period_payload: dict, draftgroup_id: int) -> Optional[dict]:
        sc = period_payload.get("_salaryContainer") or {}
        for slate in sc.get("Slates", []) or []:
            if safe_int(slate.get("DfsSlateId")) != draftgroup_id:
                continue
            if safe_int(slate.get("Mode")) != 0:
                continue
            if safe_int(slate.get("Games")) < 2:
                continue
            return dict(slate)
        return None

    def build_linestar_overlay(self, period_payload: Optional[dict], draftgroup_id: int) -> dict:
        if not period_payload:
            return {
                "period_id": None,
                "period_name": "",
                "slate_name": "",
                "fetched_at": "",
                "players_by_key": {},
                "players_by_name": {},
                "ownership_by_salary_id": {},
                "matched": False,
            }
        slate = self.select_linestar_slate(period_payload, draftgroup_id)
        sc = period_payload.get("_salaryContainer") or {}
        if not slate:
            return {
                "period_id": safe_int((period_payload.get("_period") or {}).get("Id")),
                "period_name": str((period_payload.get("_period") or {}).get("Name", "")).strip(),
                "slate_name": "",
                "fetched_at": str(period_payload.get("_fetchedAt", "")),
                "players_by_key": {},
                "players_by_name": {},
                "ownership_by_salary_id": {},
                "matched": False,
            }
        allowed_game_ids = {
            safe_int(item.get("GameId"))
            for item in (slate.get("SlateGames", []) or [])
            if safe_int(item.get("GameId")) > 0
        }
        ownership_rows = (
            (((period_payload.get("Ownership") or {}).get("Projected") or {}).get(str(safe_int(slate.get("Id")))))
            or []
        )
        ownership_by_salary_id = {
            safe_int(item.get("SalaryId")): round(safe_float(item.get("Owned")), 2)
            for item in ownership_rows
            if safe_int(item.get("SalaryId")) > 0
        }
        players_by_key: Dict[Tuple[str, str], dict] = {}
        players_by_name: Dict[str, List[dict]] = {}
        for raw in sc.get("Salaries", []) or []:
            game_id = safe_int(raw.get("GID"))
            if allowed_game_ids and game_id not in allowed_game_ids:
                continue
            name = str(raw.get("Name", "")).strip()
            team = str(raw.get("PTEAM", "")).strip().upper()
            if not name or not team:
                continue
            salary_id = safe_int(raw.get("Id"))
            overlay = {
                "name": name,
                "team": team,
                "position": positions_text(raw.get("POS")),
                "salary_id": salary_id,
                "projection": round(safe_float(raw.get("AggProj") or raw.get("PPG")), 2),
                "floor": round(safe_float(raw.get("Floor")), 2),
                "ceiling": round(safe_float(raw.get("Ceil")), 2),
                "ppg": round(safe_float(raw.get("PPG")), 2),
                "ownership": ownership_by_salary_id.get(salary_id, 0.0),
                "status": safe_int(raw.get("STAT")),
                "notes": raw.get("Notes"),
                "game": str(raw.get("GI", "")).strip(),
            }
            players_by_key[(normalize_name(name), team)] = overlay
            players_by_name.setdefault(normalize_name(name), []).append(overlay)
        unique_name_lookup = {
            name: items[0]
            for name, items in players_by_name.items()
            if len(items) == 1
        }
        return {
            "period_id": safe_int((period_payload.get("_period") or {}).get("Id")),
            "period_name": str((period_payload.get("_period") or {}).get("Name", "")).strip(),
            "slate_name": str(slate.get("SlateName", "")).strip(),
            "fetched_at": str(period_payload.get("_fetchedAt", "")),
            "players_by_key": players_by_key,
            "players_by_name": unique_name_lookup,
            "ownership_by_salary_id": ownership_by_salary_id,
            "matched": True,
        }

    def _seed_period_id(self) -> int:
        candidates = []
        for path in (self.settings.linestar_db_path, self.settings.backtest_db_path):
            if not path.exists():
                continue
            try:
                with sqlite3.connect(str(path)) as conn:
                    for table, column in (("linestar_players", "period_id"), ("backtest", "period_id")):
                        row = conn.execute(f"SELECT MAX({column}) FROM {table}").fetchone()
                        if row and row[0]:
                            candidates.append(int(row[0]))
            except Exception:
                continue
        return max(candidates or [2520])


class LaunchService:
    """Backend-owned DFS run launch pipeline for War Room."""

    def __init__(
        self,
        settings: WarRoomSettings,
        registry: Registry,
        indexer: ArtifactIndexer,
        *,
        slate_client: Optional[LiveSlateClient] = None,
        background_launch: bool = True,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self.indexer = indexer
        self.slate_client = slate_client or LiveSlateClient(settings)
        self.background_launch = background_launch
        self._launches: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def _load_participation_overrides(self) -> dict:
        path = self.settings.data_root / PARTICIPATION_TRUST_OVERRIDES
        payload = read_json(path) or {}
        manual_allow = {
            normalize_name(item)
            for item in payload.get("manualAllow", []) or []
            if str(item).strip()
        }
        force_allow_conflict = {
            normalize_name(item)
            for item in payload.get("forceAllowOfficialConflict", []) or []
            if str(item).strip()
        }
        return {
            "path": str(path),
            "manualAllow": manual_allow,
            "forceAllowOfficialConflict": force_allow_conflict,
        }

    def _fetch_official_source_health(self) -> dict:
        results = []
        for key, spec in OFFICIAL_SOURCE_SPECS.items():
            fetched_at = utc_now_iso()
            try:
                text = fetch_text(spec["url"])
                normalized = re.sub(r"\s+", " ", text).lower()
                status = "available" if len(normalized) >= 200 else "missing"
                detail = "fetched" if status == "available" else "empty response"
            except Exception as exc:
                normalized = ""
                status = "error"
                detail = str(exc)
            results.append(
                {
                    "source": key,
                    "label": spec["label"],
                    "url": spec["url"],
                    "rank": spec["rank"],
                    "status": status,
                    "detail": detail,
                    "fetchedAt": fetched_at,
                    "staleAfterMinutes": safe_int(spec.get("staleAfterMinutes"), 60),
                    "contentBytes": len(normalized),
                }
            )
        available = sum(1 for item in results if item["status"] == "available")
        return {
            "generatedAt": utc_now_iso(),
            "sources": results,
            "availableCount": available,
            "missingCount": sum(1 for item in results if item["status"] == "missing"),
            "errorCount": sum(1 for item in results if item["status"] == "error"),
            "allUnavailable": available == 0,
        }

    def _load_recent_role_evidence(self, players: Sequence[dict], reference_date: date) -> Dict[str, dict]:
        db_path = self.settings.backtest_db_path
        result: Dict[str, dict] = {}
        if not db_path.exists():
            return result

        try:
            with sqlite3.connect(str(db_path)) as conn:
                order_col = pac_data_date_column(db_path)
                for player in players:
                    name = str(player.get("name", "")).strip()
                    norm = normalize_name(name)
                    if not norm:
                        continue
                    rows = conn.execute(
                        f"""
                        SELECT minutes, game_date, actual_fp
                        FROM pac_data
                        WHERE LOWER(TRIM(player_name)) = ?
                          AND minutes IS NOT NULL
                        ORDER BY {order_col} DESC
                        LIMIT 10
                        """,
                        (norm,),
                    ).fetchall()
                    minutes = [safe_float(row[0]) for row in rows if row and row[0] is not None]
                    l5 = minutes[:5]
                    l10 = minutes[:10]
                    last_date = str(rows[0][1]) if rows and rows[0][1] else ""
                    if not last_date:
                        fallback = conn.execute(
                            """
                            SELECT period_date
                            FROM backtest
                            WHERE LOWER(TRIM(name)) = ?
                              AND actual_fp IS NOT NULL AND actual_fp > 0
                              AND period_date IS NOT NULL
                            ORDER BY period_date DESC
                            LIMIT 1
                            """,
                            (norm,),
                        ).fetchone()
                        last_date = str(fallback[0]) if fallback and fallback[0] else ""
                    days_since = None
                    if last_date:
                        try:
                            days_since = int((reference_date - datetime.fromisoformat(last_date.replace("Z", "")).date()).days)
                        except Exception:
                            days_since = None
                    result[norm] = {
                        "hasRecentGameLog": bool(rows) or days_since is not None,
                        "daysSinceLastGame": days_since,
                        "recentMinutesSampleCount": len(l5),
                        "avgL5Minutes": round(sum(l5) / len(l5), 2) if l5 else None,
                        "avgL10Minutes": round(sum(l10) / len(l10), 2) if l10 else None,
                    }
        except Exception:
            return {}
        return result

    def _load_cascade_support(
        self,
        players: Sequence[dict],
        hard_out_players: Sequence[dict],
    ) -> Dict[str, dict]:
        db_path = self.settings.backtest_db_path
        result: Dict[str, dict] = {}
        if not db_path.exists():
            return result

        try:
            with sqlite3.connect(str(db_path)) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "injury_cascade" not in tables:
                    return result
                injured = [str(player.get("name", "")).strip() for player in hard_out_players if str(player.get("name", "")).strip()]
                if not injured:
                    return result
                by_name = {normalize_name(str(player.get("name", ""))): dict(player) for player in players}
                for injured_name in injured:
                    rows = conn.execute(
                        """
                        SELECT teammate, team, boost, absence_games
                        FROM injury_cascade
                        WHERE LOWER(star) = LOWER(?)
                          AND absence_games >= 3
                        ORDER BY boost DESC
                        """,
                        (injured_name,),
                    ).fetchall()
                    for teammate, team, boost, games in rows:
                        norm = normalize_name(teammate)
                        player = by_name.get(norm)
                        if not player:
                            continue
                        confidence = min(safe_float(games) / 10.0, 1.0)
                        scaled_boost = round(safe_float(boost) * confidence * 0.15, 2)
                        current = result.setdefault(
                            norm,
                            {
                                "hasInjuryBoost": False,
                                "cascadeBoost": 0.0,
                                "triggerPlayers": [],
                            },
                        )
                        if scaled_boost > current["cascadeBoost"]:
                            current["cascadeBoost"] = scaled_boost
                        current["hasInjuryBoost"] = current["hasInjuryBoost"] or scaled_boost > 0
                        if injured_name not in current["triggerPlayers"]:
                            current["triggerPlayers"].append(injured_name)
        except Exception:
            return {}
        return result

    def _age_official_snapshot(self, snapshot: dict, now_utc: datetime) -> dict:
        updated = dict(snapshot)
        fetched_at = parse_timestamp(updated.get("fetchedAt")) or parse_timestamp(updated.get("asOf"))
        stale_after = safe_int(updated.get("staleAfterMinutes"), 60)
        is_stale = False
        if fetched_at:
            is_stale = (now_utc - fetched_at).total_seconds() > (stale_after * 60)
        rank = str(updated.get("rank", "missing")).strip() or "missing"
        effective_rank = rank
        if is_stale:
            if rank == "hard_contradiction":
                effective_rank = "strong_confirmation"
            elif rank == "strong_confirmation":
                effective_rank = "soft_confirmation"
            elif rank == "soft_confirmation":
                effective_rank = "missing"
        updated["stale"] = is_stale
        updated["effectiveRank"] = effective_rank
        return updated

    def _transition_participation_state(
        self,
        trust: dict,
        new_state: str,
        reason: str,
        now_utc: datetime,
    ) -> dict:
        updated = dict(trust)
        current = str(updated.get("currentState") or updated.get("gateStatus") or "pass").strip() or "pass"
        history = list(updated.get("stateHistory", []) or [])
        if not history:
            history.append(
                {
                    "state": str(updated.get("initialState") or current),
                    "reason": str(updated.get("gateReason") or "initial_state"),
                    "updatedAt": str(updated.get("updatedAt") or now_utc.isoformat().replace("+00:00", "Z")),
                }
            )
        if current != new_state or str(updated.get("transitionReason", "")).strip() != reason:
            history.append(
                {
                    "state": new_state,
                    "reason": reason,
                    "updatedAt": now_utc.isoformat().replace("+00:00", "Z"),
                }
            )
        updated["currentState"] = new_state
        updated["gateStatus"] = new_state
        updated["transitionReason"] = reason
        updated["updatedAt"] = now_utc.isoformat().replace("+00:00", "Z")
        updated["stateHistory"] = history[-8:]
        updated["trustFragile"] = new_state == "warn"
        return updated

    def _refresh_participation_trust(self, trust: dict, *, now_utc: Optional[datetime] = None) -> dict:
        now_utc = now_utc or datetime.now(timezone.utc)
        updated = dict(trust or {})
        official = dict(updated.get("officialEvidence") or {})
        snapshots = [self._age_official_snapshot(snapshot, now_utc) for snapshot in official.get("snapshots", []) or []]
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
        gate_reason = str(updated.get("gateReason") or "normal").strip() or "normal"
        current_state = str(updated.get("currentState") or updated.get("gateStatus") or "pass").strip() or "pass"
        if active_conflict:
            return self._transition_participation_state(
                updated,
                "exclude",
                "official_participation_conflict",
                now_utc,
            )
        weak_context = safe_float(context.get("contextConsistencyScore")) < 0.55
        thin_minutes = safe_float(role.get("avgL5Minutes"), 0.0) < 14.0
        if current_state == "warn" and active_confirmation:
            return self._transition_participation_state(updated, "pass", "official_confirmation_refresh", now_utc)
        if current_state == "pass" and weak_context and thin_minutes and gate_reason != "official_participation_conflict":
            return self._transition_participation_state(updated, "warn", "freshness_decay_warn", now_utc)
        if current_state not in {"pass", "warn", "exclude"}:
            current_state = "pass"
        updated["currentState"] = current_state
        updated["gateStatus"] = current_state
        updated["updatedAt"] = now_utc.isoformat().replace("+00:00", "Z")
        updated["trustFragile"] = current_state == "warn"
        return updated

    def _summarize_participation_trust(self, bridge: dict, research_payload: Optional[dict] = None) -> dict:
        counts = dict(bridge.get("participationTrustSummary", {}) or {})
        summary = {
            "ghostPlayerExcludedCount": safe_int(counts.get("ghostPlayerExcludedCount")),
            "ghostPlayerWarnCount": safe_int(counts.get("ghostPlayerWarnCount")),
            "singleSourceCheapValueCount": safe_int(counts.get("singleSourceCheapValueCount")),
            "singleSourceCheapValueCoreCount": 0,
            "ghostPlayerCoreShellCount": 0,
        }
        if not research_payload:
            return summary
        lineups = list(research_payload.get("lineups", []) or [])
        warned_core_names = set()
        shell_count = 0
        for lineup in lineups:
            ghost_core_count = safe_int(lineup.get("ghostCoreCount") or lineup.get("ghost_core_count"))
            if ghost_core_count > 0:
                shell_count += 1
            for name in lineup.get("trustFragileNames", []) or lineup.get("trust_fragile_names", []) or []:
                name_text = str(name).strip()
                if name_text:
                    warned_core_names.add(name_text)
        summary["singleSourceCheapValueCoreCount"] = len(warned_core_names)
        summary["ghostPlayerCoreShellCount"] = shell_count
        return summary

    def _source_health_shadow(self, bridge: dict) -> dict:
        metrics = []
        for provenance_path in sorted(self.settings.runs_root.glob("*/launch_provenance.json"))[-10:]:
            payload = read_json(provenance_path)
            if not payload:
                continue
            bridge_metrics = dict(payload.get("bridgeMetrics") or {})
            if not bridge_metrics:
                continue
            metrics.append(bridge_metrics)
        if len(metrics) < 3:
            return {"historySampleCount": len(metrics), "status": "insufficient_history", "anomalies": []}

        anomalies = []
        projection_values = [safe_float(item.get("projectionCoveragePct")) for item in metrics]
        ownership_values = [safe_float(item.get("ownershipCoveragePct")) for item in metrics]
        row_values = [safe_float(item.get("rowCount")) for item in metrics]

        current_projection = safe_float(bridge.get("projectionCoveragePct"))
        current_ownership = safe_float(bridge.get("ownershipCoveragePct"))
        current_rows = safe_float(bridge.get("rowCount"))

        if current_projection < statistics.median(projection_values) - 15.0:
            anomalies.append("projection_coverage_drift")
        if current_ownership < statistics.median(ownership_values) - 20.0:
            anomalies.append("ownership_coverage_drift")
        if current_rows < statistics.median(row_values) * 0.8:
            anomalies.append("active_player_volume_drift")

        return {
            "historySampleCount": len(metrics),
            "status": "anomaly" if anomalies else "healthy",
            "anomalies": anomalies,
        }

    def _player_official_snapshots(
        self,
        candidate: LaunchCandidate,
        overlay: dict,
        name: str,
        team: str,
        official_source_health: dict,
    ) -> dict:
        sources = (
            overlay.get("official_participation")
            or candidate.dk_state.get("official_participation")
            or {}
        )
        norm = normalize_name(name)
        raw = {}
        if isinstance(sources, dict):
            raw = (
                sources.get((norm, team))
                or sources.get(norm)
                or sources.get(name)
                or {}
            )
        snapshots = raw if isinstance(raw, list) else raw.get("snapshots", []) if isinstance(raw, dict) else []
        normalized_snapshots = []
        for snapshot in snapshots or []:
            item = dict(snapshot)
            source = str(item.get("source", "")).strip()
            spec = OFFICIAL_SOURCE_SPECS.get(source, {})
            item.setdefault("rank", spec.get("rank", "soft_confirmation"))
            item.setdefault("fetchedAt", item.get("asOf") or utc_now_iso())
            item.setdefault("staleAfterMinutes", spec.get("staleAfterMinutes", 60))
            normalized_snapshots.append(item)
        return {
            "snapshots": normalized_snapshots,
            "missingSources": [
                item["source"]
                for item in official_source_health.get("sources", []) or []
                if item.get("status") != "available"
            ],
            "sourceHealth": {
                "availableCount": safe_int(official_source_health.get("availableCount")),
                "missingCount": safe_int(official_source_health.get("missingCount")),
                "errorCount": safe_int(official_source_health.get("errorCount")),
                "allUnavailable": bool(official_source_health.get("allUnavailable")),
            },
        }

    def _evaluate_player_participation_trust(
        self,
        *,
        player: dict,
        overlay_row: Optional[dict],
        projected: float,
        ownership: float,
        projection_source: str,
        ownership_source: str,
        status_level: str,
        role_evidence: dict,
        cascade_support: dict,
        teammate_hard_out_count: int,
        official_data: dict,
        overrides: dict,
    ) -> dict:
        name = str(player.get("name", "")).strip()
        team = str(player.get("team", "")).strip().upper()
        salary = safe_int(player.get("salary"))
        norm = normalize_name(name)
        has_linestar_row = bool(overlay_row)
        days_since_last_game = role_evidence.get("daysSinceLastGame")
        avg_l5_minutes = safe_float(role_evidence.get("avgL5Minutes"), 0.0)
        avg_l10_minutes = safe_float(role_evidence.get("avgL10Minutes"), 0.0)
        recent_minutes_sample_count = safe_int(role_evidence.get("recentMinutesSampleCount"))
        has_recent_game_log = bool(role_evidence.get("hasRecentGameLog"))
        has_injury_boost = bool(cascade_support.get("hasInjuryBoost")) or teammate_hard_out_count > 0
        cascade_boost = safe_float(cascade_support.get("cascadeBoost"))
        has_soft_status_flag = status_level == "SOFT"
        has_recent_projection_support = projected > 0 and projection_source != "missing"
        has_ownership_support = ownership > 0 and ownership_source == "linestar"
        official_snapshots = list(official_data.get("snapshots", []) or [])
        aged_snapshots = [
            self._age_official_snapshot(snapshot, datetime.now(timezone.utc))
            for snapshot in official_snapshots
        ]
        official_conflict = any(
            str(snapshot.get("status", "")).strip().lower() == "conflict"
            and str(snapshot.get("effectiveRank", "")).strip() in {"hard_contradiction", "strong_confirmation"}
            for snapshot in aged_snapshots
        )
        official_confirmation = any(
            str(snapshot.get("status", "")).strip().lower() == "confirm"
            and str(snapshot.get("effectiveRank", "")).strip() in {"strong_confirmation", "soft_confirmation"}
            for snapshot in aged_snapshots
        )
        official_missing = bool(official_data.get("sourceHealth", {}).get("allUnavailable")) or not aged_snapshots
        manual_allow = norm in set(overrides.get("manualAllow", set()))
        force_allow_official_conflict = norm in set(overrides.get("forceAllowOfficialConflict", set()))

        same_team_absence_plausibility = 1.0 if has_injury_boost else 0.0
        role_jump_explained = 1.0 if (has_injury_boost or avg_l5_minutes >= 16.0 or recent_minutes_sample_count >= 3) else 0.0
        recent_minutes_plausibility = clamp(avg_l5_minutes / 24.0, 0.0, 1.0) if recent_minutes_sample_count else 0.0
        projection_context_supported = 1.0 if (has_linestar_row or has_ownership_support or official_confirmation) else 0.0
        context_consistency_score = round(
            (0.35 * same_team_absence_plausibility)
            + (0.30 * role_jump_explained)
            + (0.20 * recent_minutes_plausibility)
            + (0.15 * projection_context_supported),
            2,
        )

        gate_subreasons: List[str] = []
        gate_status = "pass"
        gate_reason = "normal"
        trust_score = 1.0
        high_severity_override = False

        suspicious_hard = (
            salary <= 4000
            and projected >= 15.0
            and not has_linestar_row
            and ((not has_recent_game_log) or (days_since_last_game is not None and safe_int(days_since_last_game) > 14))
            and (recent_minutes_sample_count == 0 or avg_l5_minutes < 8.0)
            and not has_injury_boost
            and not has_soft_status_flag
        )
        suspicious_warn = (
            salary <= 5000
            and projected >= 12.0
            and not has_linestar_row
            and (
                (not has_recent_game_log)
                or (days_since_last_game is not None and safe_int(days_since_last_game) > 7)
                or avg_l5_minutes < 14.0
                or context_consistency_score < 0.55
            )
        )

        if official_conflict:
            if force_allow_official_conflict:
                gate_status = "warn"
                gate_reason = "official_participation_conflict"
                gate_subreasons.append("force_allow_official_conflict")
                high_severity_override = True
                trust_score = 0.25
            else:
                gate_status = "exclude"
                gate_reason = "official_participation_conflict"
                gate_subreasons.append("official_conflict")
                trust_score = 0.0
        elif suspicious_hard and not manual_allow:
            gate_status = "exclude"
            gate_reason = "ghost_player_gate"
            gate_subreasons.extend(
                [
                    "single_source_cheap_value",
                    "thin_recent_minutes",
                    "stale_participation_truth",
                ]
            )
            trust_score = 0.0
        elif suspicious_warn:
            gate_status = "warn"
            gate_reason = "ghost_player_warn"
            trust_score = clamp(0.35 + context_consistency_score, 0.2, 0.85)
            if not has_recent_game_log:
                gate_subreasons.append("no_recent_game_log")
            if avg_l5_minutes < 14.0:
                gate_subreasons.append("thin_minutes")
            if context_consistency_score < 0.55:
                gate_subreasons.append("weak_context_consistency")
        elif official_confirmation:
            gate_status = "pass"
            gate_reason = "official_confirmation"
            trust_score = max(0.9, trust_score)
        elif manual_allow:
            gate_status = "pass"
            gate_reason = "manual_allow"
            gate_subreasons.append("manual_allow")
            trust_score = max(0.85, trust_score)

        if official_missing:
            gate_subreasons.append("official_participation_missing")

        current_time = utc_now_iso()
        participation_trust = {
            "gateStatus": gate_status,
            "gateReason": gate_reason,
            "gateSubreasons": list(dict.fromkeys(gate_subreasons)),
            "trustScore": round(trust_score, 2),
            "trustFragile": gate_status == "warn",
            "initialState": gate_status,
            "currentState": gate_status,
            "transitionReason": "initial_classification",
            "updatedAt": current_time,
            "stateHistory": [
                {
                    "state": gate_status,
                    "reason": gate_reason,
                    "updatedAt": current_time,
                }
            ],
            "sourceEvidence": {
                "hasDKRow": True,
                "hasLineStarRow": has_linestar_row,
                "projectionSource": projection_source,
                "ownershipSource": ownership_source,
                "isSingleSourceProjection": projection_source == "dk",
                "isSingleSourcePlayer": not has_linestar_row,
                "isCheapValue": salary <= 4500,
                "isVeryCheapValue": salary <= 3800,
                "isCoreRiskByProjection": projected >= 18.0,
            },
            "roleEvidence": {
                "hasRecentGameLog": has_recent_game_log,
                "daysSinceLastGame": days_since_last_game,
                "recentMinutesSampleCount": recent_minutes_sample_count,
                "avgL5Minutes": role_evidence.get("avgL5Minutes"),
                "avgL10Minutes": role_evidence.get("avgL10Minutes"),
            },
            "contextEvidence": {
                "contextConsistencyScore": context_consistency_score,
                "sameTeamInjurySupport": has_injury_boost,
                "sameTeamHardOutCount": teammate_hard_out_count,
                "roleJumpExplained": bool(role_jump_explained),
                "projectionContextSupported": has_recent_projection_support and (has_ownership_support or has_linestar_row),
                "cascadeBoost": cascade_boost,
                "triggerPlayers": list(cascade_support.get("triggerPlayers", []) or []),
            },
            "officialEvidence": {
                "snapshots": aged_snapshots,
                "missingSources": list(official_data.get("missingSources", []) or []),
                "sourceHealth": dict(official_data.get("sourceHealth") or {}),
                "hasConflict": official_conflict,
                "hasConfirmation": official_confirmation,
                "missing": official_missing,
            },
            "overrideEvidence": {
                "manualAllow": manual_allow,
                "forceAllowOfficialConflict": force_allow_official_conflict,
                "highSeverityOverride": high_severity_override,
            },
        }
        return participation_trust

    def status(self) -> dict:
        with self._lock:
            active = [item for item in self._launches.values() if item.get("status") in {"discovered", "sources_ready", "bridge_built", "running"}]
        return {
            "activeLaunchCount": len(active),
            "activeLaunchIds": [item["id"] for item in active],
        }

    def list_slates(self) -> dict:
        slates = [record.model_dump(mode="json", by_alias=True) for record in self.slate_client.discover_slates()]
        return {
            "slates": slates,
            "fetchedAt": utc_now_iso(),
        }

    def get_launch(self, run_id: str) -> dict:
        with self._lock:
            payload = dict(self._launches.get(run_id, {}))
        if not payload:
            status_path = self.settings.runs_root / run_id / LAUNCH_STATUS_NAME
            if status_path.exists():
                payload = json.loads(status_path.read_text(encoding="utf-8"))
        if not payload:
            raise LaunchServiceError(f"Launch not found: {run_id}")
        payload = self._with_progress(payload)
        run = self.registry.get_run(run_id)
        return {
            "launch": payload,
            "run": run,
        }

    def launch_run(self, request: LaunchRunRequest) -> dict:
        candidate = self.slate_client.load_candidate(request.draftgroup_id, period_id=request.period_id)
        created_at = utc_now_iso()
        run_id = self._build_run_id(candidate, created_at)
        run_dir = self.settings.runs_root / run_id
        label = request.label or self._label_for_candidate(candidate)
        manifest = RunManifestV1(
            manifestVersion="v1",
            id=run_id,
            label=label,
            createdAt=created_at,
            artifactDir=str(run_dir),
            slatePath=None,
            dbPath=str(self.settings.backtest_db_path),
            draftgroupId=str(candidate.draftgroup_id),
            status="discovered",
            entrySafe=None,
            quarantineReasons=[],
            launchBucket=request.slate_bucket or candidate.slate_bucket,
            options=request.options,
        )
        self.indexer.provision_gui_run(manifest)
        self.indexer.refresh_registry(self.registry)
        launch = self._build_launch_record(
            manifest,
            status="discovered",
            artifact_dir=run_dir,
            draftgroup_id=candidate.draftgroup_id,
            period_id=candidate.period_id,
            slate_bucket=request.slate_bucket or candidate.slate_bucket,
            slate_date=candidate.slate_date.isoformat(),
            warnings=list(candidate.warnings or []),
            readiness=None,
            entry_safe=None,
            error=None,
            bridge_path=None,
            provenance_path=None,
        )
        self._persist_launch(launch, manifest)
        worker = threading.Thread(
            target=self._run_launch,
            args=(launch["id"], candidate, request),
            daemon=True,
        )
        if self.background_launch:
            worker.start()
        else:
            self._run_launch(launch["id"], candidate, request)
        return self.get_launch(run_id)

    def _run_launch(self, run_id: str, candidate: LaunchCandidate, request: LaunchRunRequest) -> None:
        run_dir = self.settings.runs_root / run_id
        log_path = run_dir / "run.log"
        status_path = run_dir / LAUNCH_STATUS_NAME
        provenance_path = run_dir / LAUNCH_PROVENANCE_NAME
        bridge_audit_path = run_dir / "bridge_audit.json"
        try:
            self._append_log(log_path, f"[discover] Draftgroup {candidate.draftgroup_id} | bucket={candidate.slate_bucket}")
            overlay = self.slate_client.build_linestar_overlay(
                self.slate_client.fetch_linestar_period(candidate.period_id, allow_missing=True) if candidate.period_id else None,
                candidate.draftgroup_id,
            )
            bridge = self._build_bridge(candidate, overlay, run_dir)
            write_json(bridge_audit_path, self._build_bridge_audit(bridge))
            prelaunch_gate = self._evaluate_prelaunch(candidate, overlay, bridge)
            if any(check["status"] == "fail" and check["severity"] == "hard" for check in prelaunch_gate["checks"]):
                self._append_log(log_path, "[failed] Prelaunch readiness failed.")
                manifest = self._update_manifest(
                    run_dir,
                    status="failed",
                    entry_safe=False,
                    quarantine_reasons=prelaunch_gate["reasonCodes"],
                    slate_path=str(bridge["runBridgePath"]),
                )
                launch = self._build_launch_record(
                    manifest,
                    status="failed",
                    artifact_dir=run_dir,
                    draftgroup_id=candidate.draftgroup_id,
                    period_id=candidate.period_id,
                    slate_bucket=candidate.slate_bucket,
                    slate_date=candidate.slate_date.isoformat(),
                    warnings=prelaunch_gate["warnings"],
                    readiness=prelaunch_gate,
                    entry_safe=False,
                    error="Prelaunch readiness gate failed.",
                    bridge_path=str(bridge["runBridgePath"]),
                    provenance_path=str(provenance_path),
                )
                write_json(
                    provenance_path,
                    self._build_provenance(
                        candidate,
                        overlay,
                        bridge,
                        prelaunch_gate,
                        bridge_audit_path=bridge_audit_path,
                    ),
                )
                self._persist_launch(launch, manifest)
                self.indexer.refresh_registry(self.registry)
                return

            self._append_log(log_path, f"[bridge] Wrote {bridge['rowCount']} rows to {bridge['runBridgePath'].name}")
            manifest = self._update_manifest(
                run_dir,
                status="bridge_built",
                entry_safe=None,
                quarantine_reasons=[],
                slate_path=str(bridge["runBridgePath"]),
            )
            launch = self._build_launch_record(
                manifest,
                status="bridge_built",
                artifact_dir=run_dir,
                draftgroup_id=candidate.draftgroup_id,
                period_id=candidate.period_id,
                slate_bucket=candidate.slate_bucket,
                slate_date=candidate.slate_date.isoformat(),
                warnings=prelaunch_gate["warnings"],
                readiness=prelaunch_gate,
                entry_safe=None,
                error=None,
                bridge_path=str(bridge["runBridgePath"]),
                provenance_path=str(provenance_path),
            )
            write_json(
                provenance_path,
                self._build_provenance(
                    candidate,
                    overlay,
                    bridge,
                    prelaunch_gate,
                    bridge_audit_path=bridge_audit_path,
                ),
            )
            self._persist_launch(launch, manifest)

            self._append_log(log_path, "[harmony] Launching Harmony front door.")
            manifest = self._update_manifest(
                run_dir,
                status="running",
                entry_safe=None,
                quarantine_reasons=[],
                slate_path=str(bridge["runBridgePath"]),
            )
            launch = self._build_launch_record(
                manifest,
                status="running",
                artifact_dir=run_dir,
                draftgroup_id=candidate.draftgroup_id,
                period_id=candidate.period_id,
                slate_bucket=candidate.slate_bucket,
                slate_date=candidate.slate_date.isoformat(),
                warnings=prelaunch_gate["warnings"],
                readiness=prelaunch_gate,
                entry_safe=None,
                error=None,
                bridge_path=str(bridge["runBridgePath"]),
                provenance_path=str(provenance_path),
            )
            self._persist_launch(launch, manifest)

            self._execute_front_door(run_dir, bridge["runBridgePath"], request.options, log_path)
            refreshed_payload = self._refresh_research_payload_participation(run_dir, bridge)
            self._append_log(log_path, "[harmony] Harmony front door completed.")
            self._append_log(log_path, "[portfolio] Building portfolio view.")
            artifact_warnings = self._execute_portfolio(run_dir, log_path, candidate)
            self._append_log(log_path, "[portfolio] Portfolio view completed.")
            self._append_log(log_path, "[portfolio] Building operational artifacts.")
            artifact_warnings.extend(self._execute_supporting_artifacts(run_dir, candidate, log_path))
            self._append_log(log_path, "[portfolio] Operational artifacts completed.")
            self._append_log(log_path, "[validate] Running entry-safe validation.")

            postrun_gate = self._evaluate_postrun(candidate, overlay, bridge, prelaunch_gate, run_dir)
            postrun_gate["warnings"] = list(dict.fromkeys(list(postrun_gate.get("warnings", []) or []) + artifact_warnings))
            entry_safe = postrun_gate["entrySafe"]
            status = "completed_entry_safe" if entry_safe else "completed_but_quarantined"
            self._append_log(log_path, f"[complete] status={status}")
            manifest = self._update_manifest(
                run_dir,
                status=status,
                entry_safe=entry_safe,
                quarantine_reasons=postrun_gate["reasonCodes"],
                slate_path=str(bridge["runBridgePath"]),
            )
            launch = self._build_launch_record(
                manifest,
                status=status,
                artifact_dir=run_dir,
                draftgroup_id=candidate.draftgroup_id,
                period_id=candidate.period_id,
                slate_bucket=candidate.slate_bucket,
                slate_date=candidate.slate_date.isoformat(),
                warnings=postrun_gate["warnings"],
                readiness=postrun_gate,
                entry_safe=entry_safe,
                error=None,
                bridge_path=str(bridge["runBridgePath"]),
                provenance_path=str(provenance_path),
            )
            self._persist_launch(launch, manifest)
            compare_warnings = self._execute_run_compare(run_dir, log_path, candidate)
            if compare_warnings:
                postrun_gate["warnings"] = list(dict.fromkeys(list(postrun_gate.get("warnings", []) or []) + compare_warnings))
            research_payload = refreshed_payload or read_json(run_dir / "latest_research.json")
            write_json(bridge_audit_path, self._build_bridge_audit(bridge, research_payload))
            write_json(
                provenance_path,
                self._build_provenance(
                    candidate,
                    overlay,
                    bridge,
                    postrun_gate,
                    artifact_warnings=artifact_warnings,
                    bridge_audit_path=bridge_audit_path,
                ),
            )
            launch = self._build_launch_record(
                manifest,
                status=status,
                artifact_dir=run_dir,
                draftgroup_id=candidate.draftgroup_id,
                period_id=candidate.period_id,
                slate_bucket=candidate.slate_bucket,
                slate_date=candidate.slate_date.isoformat(),
                warnings=postrun_gate["warnings"],
                readiness=postrun_gate,
                entry_safe=entry_safe,
                error=None,
                bridge_path=str(bridge["runBridgePath"]),
                provenance_path=str(provenance_path),
            )
            self._persist_launch(launch, manifest)
            self.indexer.refresh_registry(self.registry)
        except Exception as exc:
            self._append_log(log_path, f"[error] {exc}")
            manifest = self._update_manifest(
                run_dir,
                status="failed",
                entry_safe=False,
                quarantine_reasons=[],
                slate_path=None,
            )
            launch = self._build_launch_record(
                manifest,
                status="failed",
                artifact_dir=run_dir,
                draftgroup_id=candidate.draftgroup_id,
                period_id=candidate.period_id,
                slate_bucket=candidate.slate_bucket,
                slate_date=candidate.slate_date.isoformat(),
                warnings=list(candidate.warnings or []),
                readiness=None,
                entry_safe=False,
                error=str(exc),
                bridge_path=None,
                provenance_path=str(provenance_path) if provenance_path.exists() else None,
            )
            self._persist_launch(launch, manifest)
            self.indexer.refresh_registry(self.registry)

    def _build_bridge(self, candidate: LaunchCandidate, overlay: dict, run_dir: Path) -> dict:
        rows: List[dict] = []
        filtered_out_players: List[dict] = []
        warnings: List[str] = list(candidate.warnings or [])
        post_status_raw_count = 0
        hard_out_rows = 0
        zero_projection_rows = 0
        zero_projection_in_bridge_rows = 0
        linestar_rows = 0
        projection_coverage_rows = 0
        projection_source_counts: Counter = Counter()
        ownership_source_counts: Counter = Counter()
        status_source_counts: Counter = Counter()
        hard_out_players: List[dict] = []

        overrides = self._load_participation_overrides()
        official_source_health = self._fetch_official_source_health()
        active_players = []
        for player in candidate.dk_state.get("players", []) or []:
            status_level, status_reason = dk_status_level(player)
            dk_status = str(player.get("status", "")).strip().upper()
            if status_level == "HARD":
                hard_out_rows += 1
                hard_out_players.append(dict(player))
                filtered_out_players.append(
                    {
                        "name": player["name"],
                        "team": player["team"],
                        "status": dk_status or "NONE",
                        "statusLevel": status_level,
                        "statusReason": status_reason,
                        "statusSource": "dk",
                        "admissionReason": "",
                        "exclusionReason": "hard_out",
                        "reason": status_reason,
                    }
                )
                continue
            active_players.append(dict(player))

        role_evidence_by_name = self._load_recent_role_evidence(active_players, candidate.slate_date)
        cascade_support_by_name = self._load_cascade_support(active_players, hard_out_players)
        teammate_hard_out_counts = Counter(str(player.get("team", "")).strip().upper() for player in hard_out_players)
        participation_summary = {
            "ghostPlayerExcludedCount": 0,
            "ghostPlayerWarnCount": 0,
            "singleSourceCheapValueCount": 0,
            "singleSourceCheapValueCoreCount": 0,
            "officialMissingPlayerCount": 0,
            "officialConflictPlayerCount": 0,
            "trustTransitionLog": [],
        }

        for player in active_players:
            status_level, status_reason = dk_status_level(player)
            dk_status = str(player.get("status", "")).strip().upper()
            post_status_raw_count += 1
            overlay_row = overlay.get("players_by_key", {}).get((normalize_name(player["name"]), player["team"]))
            if not overlay_row:
                overlay_row = overlay.get("players_by_name", {}).get(normalize_name(player["name"]))
            if overlay_row:
                linestar_rows += 1
            overlay_projection = safe_float((overlay_row or {}).get("projection"), default=0.0)
            dk_projection_value = safe_float(player.get("projection"), default=0.0)
            if overlay_projection > 0:
                projection_source = "linestar"
                projected = round(overlay_projection, 2)
            elif dk_projection_value > 0:
                projection_source = "dk"
                projected = round(dk_projection_value, 2)
            else:
                projection_source = "missing"
                projected = 0.0
            floor = round(safe_float((overlay_row or {}).get("floor"), default=floor_fallback(projected)), 2)
            ceiling = round(safe_float((overlay_row or {}).get("ceiling"), default=ceiling_fallback(projected)), 2)
            ownership = round(safe_float((overlay_row or {}).get("ownership")), 2)
            ownership_source = "linestar" if ownership > 0 else "none"
            status_source = "dk"
            projection_source_counts[projection_source] += 1
            ownership_source_counts[ownership_source] += 1
            status_source_counts[status_source] += 1
            if projection_source != "missing" and projected > 0:
                projection_coverage_rows += 1
            participation_trust = self._evaluate_player_participation_trust(
                player=player,
                overlay_row=overlay_row,
                projected=projected,
                ownership=ownership,
                projection_source=projection_source,
                ownership_source=ownership_source,
                status_level=status_level,
                role_evidence=role_evidence_by_name.get(normalize_name(player["name"]), {}),
                cascade_support=cascade_support_by_name.get(normalize_name(player["name"]), {}),
                teammate_hard_out_count=safe_int(teammate_hard_out_counts.get(player["team"], 0)),
                official_data=self._player_official_snapshots(
                    candidate,
                    overlay,
                    str(player["name"]),
                    str(player["team"]),
                    official_source_health,
                ),
                overrides=overrides,
            )
            participation_trust = self._refresh_participation_trust(participation_trust)
            trust_state = str(participation_trust.get("currentState") or participation_trust.get("gateStatus") or "pass")
            trust_reason = str(participation_trust.get("gateReason") or "normal")
            trust_fragile = bool(participation_trust.get("trustFragile"))
            source_evidence = dict(participation_trust.get("sourceEvidence") or {})
            role_evidence = dict(participation_trust.get("roleEvidence") or {})
            context_evidence = dict(participation_trust.get("contextEvidence") or {})
            official_evidence = dict(participation_trust.get("officialEvidence") or {})
            if source_evidence.get("isSingleSourcePlayer") and safe_int(player.get("salary")) <= 5000:
                participation_summary["singleSourceCheapValueCount"] += 1
            if official_evidence.get("missing"):
                participation_summary["officialMissingPlayerCount"] += 1
            if official_evidence.get("hasConflict"):
                participation_summary["officialConflictPlayerCount"] += 1

            if trust_state == "warn":
                participation_summary["ghostPlayerWarnCount"] += 1
                if source_evidence.get("isCheapValue") and source_evidence.get("isCoreRiskByProjection"):
                    participation_summary["singleSourceCheapValueCoreCount"] += 1
            if trust_state == "exclude":
                participation_summary["ghostPlayerExcludedCount"] += 1
                if source_evidence.get("isCheapValue") and source_evidence.get("isCoreRiskByProjection"):
                    participation_summary["singleSourceCheapValueCoreCount"] += 1

            admission_reason = (
                "ghost_player_warn"
                if trust_state == "warn"
                else ("soft_status_flag" if status_level == "SOFT" else "normal")
            )
            if projected <= 0 or floor <= 0 or ceiling <= 0:
                zero_projection_rows += 1
                filtered_out_players.append(
                    {
                        "name": player["name"],
                        "team": player["team"],
                        "status": dk_status or "NONE",
                        "statusLevel": status_level,
                        "statusReason": status_reason,
                        "projectionSource": projection_source,
                        "ownershipSource": ownership_source,
                        "statusSource": status_source,
                        "projectionFallbackFlag": projection_source == "fallback",
                        "ownershipMissingFlag": ownership_source == "none",
                        "statusFallbackFlag": status_source == "fallback",
                        "admissionReason": admission_reason,
                        "exclusionReason": "zero_projection",
                        "reason": "zero_projection",
                        "participationTrust": participation_trust,
                    }
                )
                continue
            if trust_state == "exclude":
                filtered_out_players.append(
                    {
                        "name": player["name"],
                        "team": player["team"],
                        "status": dk_status or "NONE",
                        "statusLevel": status_level,
                        "statusReason": status_reason,
                        "projectionSource": projection_source,
                        "ownershipSource": ownership_source,
                        "statusSource": status_source,
                        "projectionFallbackFlag": projection_source == "fallback",
                        "ownershipMissingFlag": ownership_source == "none",
                        "statusFallbackFlag": status_source == "fallback",
                        "admissionReason": admission_reason,
                        "exclusionReason": trust_reason,
                        "reason": trust_reason,
                        "participationTrust": participation_trust,
                    }
                )
                continue
            hotcold_flag = "cold" if status_level == "SOFT" else "neutral"
            hotcold_pct = -10.0 if status_level == "SOFT" else 0.0
            ppg = round(safe_float((overlay_row or {}).get("ppg"), default=projected), 2)
            row = {
                "Name": player["name"],
                "Team": player["team"],
                "Position": positions_text((overlay_row or {}).get("position") or player.get("position")),
                "Salary": safe_int(player.get("salary")),
                "Projected": projected,
                "Floor": floor,
                "Ceiling": ceiling,
                "ProjOwn": ownership,
                "Status": dk_status or "NONE",
                "StatusLevel": status_level,
                "ProjectionSource": projection_source,
                "OwnershipSource": ownership_source,
                "StatusSource": status_source,
                "ProjectionFallbackFlag": projection_source == "fallback",
                "OwnershipMissingFlag": ownership_source == "none",
                "StatusFallbackFlag": status_source == "fallback",
                "AdmissionReason": admission_reason,
                "ExclusionReason": "",
                "GateStatus": trust_state,
                "GateReason": trust_reason,
                "TrustScore": round(safe_float(participation_trust.get("trustScore"), 1.0), 2),
                "TrustFragile": trust_fragile,
                "ContextConsistencyScore": safe_float(context_evidence.get("contextConsistencyScore")),
                "RecentMinutesSampleCount": safe_int(role_evidence.get("recentMinutesSampleCount")),
                "AvgL5Minutes": role_evidence.get("avgL5Minutes"),
                "AvgL10Minutes": role_evidence.get("avgL10Minutes"),
                "DaysSinceLastGame": role_evidence.get("daysSinceLastGame"),
                "HasInjuryBoost": safe_bool(context_evidence.get("sameTeamInjurySupport")),
                "HasLineStarRow": safe_bool(source_evidence.get("hasLineStarRow")),
                "HasOfficialConflict": safe_bool(official_evidence.get("hasConflict")),
                "ParticipationTrust": compact_json(participation_trust),
                "Game": str((overlay_row or {}).get("game") or player.get("game") or "").strip(),
                "PPG": ppg,
                "L10_FPTS": ppg,
                "Season_FPTS": ppg,
                "HotCold_Pct": hotcold_pct,
                "HotCold_Flag": hotcold_flag,
            }
            if projected <= 0:
                zero_projection_in_bridge_rows += 1
            rows.append(row)
        rows.sort(key=lambda row: (-safe_int(row["Salary"]), row["Name"]))
        run_bridge_path = run_dir / f"launch_bridge_{candidate.slate_date.isoformat()}_{candidate.slate_bucket}_dk_{candidate.draftgroup_id}.csv"
        canonical_bridge_path = (
            self.settings.slates_root
            / f"tonight_{candidate.slate_date.isoformat()}_{candidate.slate_bucket}_dk_{candidate.draftgroup_id}.csv"
        )
        self._write_bridge_csv(run_bridge_path, rows)
        self._write_bridge_csv(canonical_bridge_path, rows)
        bridge_hash = sha256_path(run_bridge_path)
        if not overlay.get("matched"):
            warnings.append("LineStar overlay unavailable; DK projection fallback in use.")
        if official_source_health.get("allUnavailable"):
            warnings.append("Official participation corroboration unavailable; trust layer is running without fresh official confirmation.")
        projection_source_mix = source_mix_payload(
            projection_source_counts,
            ("linestar", "dk", "fallback", "missing"),
            post_status_raw_count,
        )
        ownership_source_mix = source_mix_payload(
            ownership_source_counts,
            ("linestar", "none"),
            post_status_raw_count,
        )
        status_source_mix = source_mix_payload(
            status_source_counts,
            ("dk", "linestar", "fallback", "missing"),
            post_status_raw_count,
        )
        return {
            "rows": rows,
            "rowCount": len(rows),
            "eligibleActiveCount": len(rows),
            "postStatusRawCount": post_status_raw_count,
            "hardOutFilteredCount": hard_out_rows,
            "filteredOutPlayers": filtered_out_players,
            "runBridgePath": run_bridge_path,
            "canonicalBridgePath": canonical_bridge_path,
            "bridgeHash": bridge_hash,
            "overlayCoveragePct": round((linestar_rows / max(post_status_raw_count, 1)) * 100.0, 1),
            "projectionCoveragePct": round((projection_coverage_rows / max(post_status_raw_count, 1)) * 100.0, 1),
            "ownershipCoveragePct": round((int(ownership_source_counts.get("linestar", 0)) / max(post_status_raw_count, 1)) * 100.0, 1),
            "zeroProjectionFilteredCount": zero_projection_rows,
            "zeroProjectionFilteredPctRaw": round((zero_projection_rows / max(post_status_raw_count, 1)) * 100.0, 1),
            "zeroProjectionInBridgePct": round((zero_projection_in_bridge_rows / max(len(rows), 1)) * 100.0, 1) if rows else 0.0,
            "projectionSourceMix": projection_source_mix,
            "ownershipSourceMix": ownership_source_mix,
            "statusSourceMix": status_source_mix,
            "fallbackProjectionPct": projection_source_mix["fallback"]["pct"],
            "participationTrustSummary": participation_summary,
            "officialEvidenceFetchSummary": official_source_health,
            "sourceHealthShadow": self._source_health_shadow(
                {
                    "projectionCoveragePct": round((projection_coverage_rows / max(post_status_raw_count, 1)) * 100.0, 1),
                    "ownershipCoveragePct": round((int(ownership_source_counts.get("linestar", 0)) / max(post_status_raw_count, 1)) * 100.0, 1),
                    "rowCount": len(rows),
                }
            ),
            "warnings": warnings,
        }

    def _evaluate_prelaunch(self, candidate: LaunchCandidate, overlay: dict, bridge: dict) -> dict:
        checks = [
            self._check(
                code="dk_source_freshness",
                label="DraftKings source freshness",
                phase="prelaunch",
                severity="hard",
                status="pass",
                message="DraftKings draftables fetched live for launch.",
                details={"fetchedAt": candidate.dk_state.get("fetched_at")},
            ),
            self._check(
                code="linestar_overlay_match",
                label="LineStar overlay match",
                phase="prelaunch",
                severity="warn",
                status="pass" if overlay.get("matched") else "warn",
                message="Matched LineStar slate to DraftKings draftgroup." if overlay.get("matched") else "No matching LineStar slate found; launch will use DK fallbacks.",
                details={
                    "periodId": overlay.get("period_id"),
                    "periodName": overlay.get("period_name"),
                    "slateName": overlay.get("slate_name"),
                },
            ),
            self._check(
                code="bridge_completeness",
                label="Bridge completeness",
                phase="prelaunch",
                severity="hard",
                status="pass" if bridge["rowCount"] > 0 else "fail",
                message=f"Bridge contains {bridge['rowCount']} active players." if bridge["rowCount"] > 0 else "Bridge contains no active players.",
                details={"rowCount": bridge["rowCount"]},
            ),
            self._check(
                code="ownership_coverage",
                label="Ownership coverage",
                phase="prelaunch",
                severity="warn",
                status="pass" if bridge["ownershipCoveragePct"] >= 20.0 else "warn",
                message=f"Ownership coverage {bridge['ownershipCoveragePct']:.1f}%." if bridge["ownershipCoveragePct"] >= 20.0 else f"Ownership coverage only {bridge['ownershipCoveragePct']:.1f}%.",
                details={"ownershipCoveragePct": bridge["ownershipCoveragePct"]},
            ),
            self._check(
                code="projection_zero_rate",
                label="Projection filter rate",
                phase="prelaunch",
                severity="hard",
                status=(
                    "pass"
                    if bridge["zeroProjectionFilteredPctRaw"] <= 2.0
                    else ("warn" if bridge["zeroProjectionFilteredPctRaw"] <= 10.0 else "fail")
                ),
                message=(
                    f"Filtered {bridge['zeroProjectionFilteredCount']} zero-projection players "
                    f"({bridge['zeroProjectionFilteredPctRaw']:.1f}% raw, {bridge['zeroProjectionInBridgePct']:.1f}% in bridge)."
                ),
                details={
                    "zeroProjectionFilteredCount": bridge["zeroProjectionFilteredCount"],
                    "zeroProjectionFilteredPctRaw": bridge["zeroProjectionFilteredPctRaw"],
                    "zeroProjectionInBridgePct": bridge["zeroProjectionInBridgePct"],
                },
            ),
            self._check(
                code="out_leakage",
                label="OUT leakage",
                phase="prelaunch",
                severity="hard",
                status="pass",
                message=f"Filtered {bridge['hardOutFilteredCount']} hard-out players before optimization.",
                details={"filteredOutCount": bridge["hardOutFilteredCount"]},
            ),
        ]
        return self._attach_signal_quality(self._finalize_gate(checks), bridge, overlay)

    def _evaluate_postrun(
        self,
        candidate: LaunchCandidate,
        overlay: dict,
        bridge: dict,
        prelaunch_gate: dict,
        run_dir: Path,
    ) -> dict:
        checks = list(prelaunch_gate["checks"])
        artifact_presence = {
            "latest_research": (run_dir / "latest_research.json").exists(),
            "slate_brief": (run_dir / "slate_brief.md").exists(),
            "portfolio_view_md": (run_dir / "portfolio_view.md").exists(),
            "portfolio_view_json": (run_dir / "portfolio_view.json").exists(),
        }
        required_ok = artifact_presence["latest_research"] and artifact_presence["slate_brief"]
        checks.append(
            self._check(
                code="artifact_presence",
                label="Required artifacts",
                phase="postrun",
                severity="hard",
                status="pass" if required_ok else "fail",
                message="Required launch artifacts were written." if required_ok else "Required launch artifacts are missing.",
                details=artifact_presence,
            )
        )
        if required_ok:
            entry_check = self._validate_entry_ready(run_dir, candidate.dk_state)
        else:
            entry_check = {"status": "fail", "message": "Entry validation skipped because artifacts are missing.", "details": {}}
        checks.append(
            self._check(
                code="entry_status_validation",
                label="Entry-safe lineup validation",
                phase="postrun",
                severity="hard",
                status=entry_check["status"],
                message=entry_check["message"],
                details=entry_check["details"],
            )
        )
        return self._attach_signal_quality(
            self._finalize_gate(checks),
            bridge,
            overlay,
            read_json(run_dir / "latest_research.json"),
        )

    def _validate_entry_ready(self, run_dir: Path, dk_state: dict) -> dict:
        payload = json.loads((run_dir / "latest_research.json").read_text(encoding="utf-8"))
        dk_by_name = {(normalize_name(player["name"]), player["team"]): player for player in dk_state.get("players", []) or []}
        fallback_by_name = {
            normalize_name(player["name"]): player
            for player in dk_state.get("players", []) or []
        }
        violations = []
        lineup_count = 0
        for lineup in payload.get("lineups", []) or []:
            lineup_count += 1
            players = lineup.get("players", []) or []
            for raw_name in players:
                name = str(raw_name).strip()
                if not name:
                    continue
                player = None
                for (norm_name, _team), candidate in dk_by_name.items():
                    if norm_name == normalize_name(name):
                        player = candidate
                        break
                if not player:
                    player = fallback_by_name.get(normalize_name(name))
                if not player:
                    violations.append({"name": name, "reason": "missing_from_dk_pool"})
                    continue
                status_level, status_reason = dk_status_level(player)
                if status_level == "HARD":
                    violations.append({"name": name, "reason": status_reason})
        if violations:
            return {
                "status": "fail",
                "message": f"Found {len(violations)} entry validation violation(s).",
                "details": {"violations": violations, "lineupCount": lineup_count},
            }
        return {
            "status": "pass",
            "message": f"Validated {lineup_count} lineup shell(s) against live DraftKings status.",
            "details": {"lineupCount": lineup_count, "violations": []},
        }

    def _execute_front_door(self, run_dir: Path, bridge_path: Path, options, log_path: Path) -> None:
        python_bin = self._python_bin()
        cmd = [
            python_bin,
            str(self.settings.project_root / "scripts" / "slate_intelligence.py"),
            "--run-slate",
            str(bridge_path),
            "--artifact-dir",
            str(run_dir),
            "--db-path",
            str(self.settings.backtest_db_path),
            "--sims",
            str(options.sims),
            "--num-lineups",
            str(options.num_lineups),
            "--mode",
            str(options.mode),
            "--strategy",
            str(options.strategy),
            "--output",
            str(run_dir / "slate_brief.md"),
        ]
        if options.features.v3:
            cmd.append("--v3")
        cmd.append("--trust-aware")
        completed = subprocess.run(
            cmd,
            cwd=str(self.settings.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self._append_subprocess_log(log_path, "slate_intelligence", completed)
        if completed.returncode != 0:
            raise LaunchServiceError("Harmony front-door run failed.")

    def _execute_portfolio(self, run_dir: Path, log_path: Path, candidate: LaunchCandidate) -> List[str]:
        python_bin = self._python_bin()
        artifact_path = run_dir / "latest_research.json"
        cmd = [
            python_bin,
            str(self.settings.project_root / "scripts" / "portfolio_view.py"),
            str(artifact_path),
            "--output",
            str(run_dir / "portfolio_view.md"),
            "--json-output",
            str(run_dir / "portfolio_view.json"),
        ]
        completed = subprocess.run(
            cmd,
            cwd=str(self.settings.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self._append_subprocess_log(log_path, "portfolio_view", completed)
        if completed.returncode != 0:
            raise LaunchServiceError("Portfolio view generation failed.")
        return []

    def _execute_run_compare(self, run_dir: Path, log_path: Path, candidate: LaunchCandidate) -> List[str]:
        python_bin = self._python_bin()
        artifact_path = run_dir / "latest_research.json"
        compare_artifact = self._find_compare_artifact(
            current_run_dir=run_dir,
            draftgroup_id=candidate.draftgroup_id,
            slate_bucket=candidate.slate_bucket,
            slate_date=candidate.slate_date.isoformat(),
        )
        if not compare_artifact:
            return []
        compare_cmd = [
            python_bin,
            str(self.settings.project_root / "scripts" / "portfolio_view.py"),
            str(artifact_path),
            "--compare",
            str(compare_artifact),
            "--title",
            "Run Compare",
            "--output",
            str(run_dir / "run_compare.md"),
            "--json-output",
            str(run_dir / "run_compare.json"),
        ]
        compare_completed = subprocess.run(
            compare_cmd,
            cwd=str(self.settings.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self._append_subprocess_log(log_path, "run_compare", compare_completed)
        if compare_completed.returncode != 0:
            return ["Run compare artifact generation failed."]
        return []

    def _execute_supporting_artifacts(
        self,
        run_dir: Path,
        candidate: LaunchCandidate,
        log_path: Path,
    ) -> List[str]:
        python_bin = self._python_bin()
        artifact_path = run_dir / "latest_research.json"
        warnings: List[str] = []

        prelock_cmd = [
            python_bin,
            str(self.settings.project_root / "scripts" / "prelock_status_check.py"),
            "--lineup-artifact",
            str(artifact_path),
            "--period-id",
            str(candidate.period_id or 0),
            "--draftgroup-id",
            str(candidate.draftgroup_id),
            "--db-path",
            str(self.settings.backtest_db_path),
            "--json-output",
            str(run_dir / "prelock_status.json"),
        ]
        prelock_completed = subprocess.run(
            prelock_cmd,
            cwd=str(self.settings.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self._append_subprocess_log(log_path, "prelock_status", prelock_completed)
        if prelock_completed.returncode not in {0, 2}:
            warnings.append("Pre-lock status artifact generation failed.")

        late_swap_cmd = [
            python_bin,
            str(self.settings.project_root / "scripts" / "late_swap_brain.py"),
            "--artifact",
            str(artifact_path),
            "--draftgroup",
            str(candidate.draftgroup_id),
            "--output",
            str(run_dir / "late_swap_report.md"),
            "--inventory-output",
            str(run_dir / "late_swap_inventory.md"),
            "--json-inventory-output",
            str(run_dir / "late_swap_inventory.json"),
            "--json-recommendations-output",
            str(run_dir / "late_swap_recommendations.json"),
            "--prelock-watch-output",
            str(run_dir / "prelock_swap_watch.json"),
        ]
        late_swap_completed = subprocess.run(
            late_swap_cmd,
            cwd=str(self.settings.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self._append_subprocess_log(log_path, "late_swap", late_swap_completed)
        if late_swap_completed.returncode != 0:
            warnings.append("Late-swap artifact generation failed.")
        return warnings

    def _refresh_research_payload_participation(self, run_dir: Path, bridge: dict) -> Optional[dict]:
        artifact_path = run_dir / "latest_research.json"
        payload = read_json(artifact_path)
        if not payload:
            return None

        bridge_by_key = {}
        bridge_by_name = {}
        for row in bridge.get("rows", []) or []:
            name = str(row.get("Name", "")).strip()
            team = str(row.get("Team", "")).strip().upper()
            if not name:
                continue
            trust = parse_json_object(row.get("ParticipationTrust"))
            if not trust:
                continue
            bridge_by_key[(normalize_name(name), team)] = trust
            bridge_by_name[normalize_name(name)] = trust

        transition_log = list((bridge.get("participationTrustSummary") or {}).get("trustTransitionLog", []) or [])
        refreshed_cards = []
        for card in payload.get("player_cards", []) or []:
            updated_card = dict(card)
            name = str(card.get("name", "")).strip()
            team = str(card.get("team", "")).strip().upper()
            trust = bridge_by_key.get((normalize_name(name), team)) or bridge_by_name.get(normalize_name(name)) or {}
            if trust:
                refreshed = self._refresh_participation_trust(trust)
                if refreshed.get("currentState") != trust.get("currentState"):
                    transition_log.append(
                        {
                            "name": name,
                            "team": team,
                            "from": trust.get("currentState"),
                            "to": refreshed.get("currentState"),
                            "reason": refreshed.get("transitionReason"),
                            "updatedAt": refreshed.get("updatedAt"),
                        }
                    )
                reasons = list(refreshed.get("gateSubreasons", []) or [])
                if str(refreshed.get("gateReason", "")) == "ghost_player_warn" and "ghost_player_warn" not in reasons:
                    reasons.insert(0, "ghost_player_warn")
                updated_card["participationTrust"] = refreshed
                updated_card["trustFragile"] = refreshed.get("currentState") == "warn"
                updated_card["trustPenaltyPoints"] = 2 if refreshed.get("currentState") == "warn" else 0
                updated_card["trustPenaltyReasons"] = reasons
                updated_card["trust_fragile"] = updated_card["trustFragile"]
                updated_card["trust_penalty_points"] = updated_card["trustPenaltyPoints"]
                updated_card["trust_penalty_reasons"] = list(updated_card["trustPenaltyReasons"])
            refreshed_cards.append(updated_card)
        payload["player_cards"] = refreshed_cards

        trust_summary = self._summarize_participation_trust(bridge, payload)
        bridge_summary = dict(bridge.get("participationTrustSummary") or {})
        bridge_summary["trustTransitionLog"] = transition_log
        bridge["participationTrustSummary"] = bridge_summary

        payload["participationTrustSummary"] = trust_summary
        payload["officialEvidenceFetchSummary"] = dict(bridge.get("officialEvidenceFetchSummary") or {})
        payload["sourceHealthShadow"] = dict(bridge.get("sourceHealthShadow") or {})
        payload["ghostPlayerExcludedCount"] = trust_summary["ghostPlayerExcludedCount"]
        payload["ghostPlayerWarnCount"] = trust_summary["ghostPlayerWarnCount"]
        payload["singleSourceCheapValueCount"] = trust_summary["singleSourceCheapValueCount"]
        payload["singleSourceCheapValueCoreCount"] = trust_summary["singleSourceCheapValueCoreCount"]
        payload["ghostPlayerCoreShellCount"] = trust_summary["ghostPlayerCoreShellCount"]
        write_json(artifact_path, payload)
        return payload

    def _find_compare_artifact(
        self,
        *,
        current_run_dir: Path,
        draftgroup_id: int,
        slate_bucket: str,
        slate_date: str,
    ) -> Optional[Path]:
        candidates: List[Tuple[str, Path]] = []
        for run in self.registry.list_runs():
            run_dir = Path(str(run.get("artifactDir") or "")).expanduser()
            if not run_dir or run_dir == current_run_dir:
                continue
            artifact_path = run_dir / "latest_research.json"
            if not artifact_path.exists():
                continue
            launch_status = read_json(run_dir / LAUNCH_STATUS_NAME) or {}
            run_manifest = read_json(run_dir / "run.json") or {}
            run_draftgroup = safe_int(launch_status.get("draftgroupId") or run_manifest.get("draftgroupId"))
            run_bucket = str(launch_status.get("slateBucket") or run_manifest.get("launchBucket") or "").strip()
            run_slate_date = str(launch_status.get("slateDate") or "").strip()
            if run_draftgroup != draftgroup_id or run_bucket != slate_bucket or run_slate_date != slate_date:
                continue
            candidates.append((str(run.get("createdAt") or ""), artifact_path))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _build_provenance(
        self,
        candidate: LaunchCandidate,
        overlay: dict,
        bridge: dict,
        readiness: dict,
        *,
        artifact_warnings: Optional[Sequence[str]] = None,
        bridge_audit_path: Optional[Path] = None,
    ) -> dict:
        return {
            "generatedAt": utc_now_iso(),
            "draftgroupId": candidate.draftgroup_id,
            "slateDate": candidate.slate_date.isoformat(),
            "slateBucket": candidate.slate_bucket,
            "dkFetchTimestamp": candidate.dk_state.get("fetched_at"),
            "lineStarPeriodId": overlay.get("period_id"),
            "lineStarPeriodName": overlay.get("period_name"),
            "lineStarFetchTimestamp": overlay.get("fetched_at"),
            "lineStarSlateName": overlay.get("slate_name"),
            "bridgePath": str(bridge["runBridgePath"]),
            "canonicalSlatePath": str(bridge["canonicalBridgePath"]),
            "bridgeHash": bridge["bridgeHash"],
            "bridgeAuditPath": str(bridge_audit_path) if bridge_audit_path else "",
            "filteredOutPlayers": bridge["filteredOutPlayers"],
            "bridgePlayers": {
                "included": list(bridge.get("rows", []) or []),
                "excluded": list(bridge.get("filteredOutPlayers", []) or []),
            },
            "bridgeMetrics": {
                "rowCount": bridge.get("rowCount"),
                "postStatusRawCount": bridge.get("postStatusRawCount"),
                "hardOutFilteredCount": bridge.get("hardOutFilteredCount"),
                "projectionCoveragePct": bridge.get("projectionCoveragePct"),
                "ownershipCoveragePct": bridge.get("ownershipCoveragePct"),
                "zeroProjectionFilteredCount": bridge.get("zeroProjectionFilteredCount"),
                "zeroProjectionFilteredPctRaw": bridge.get("zeroProjectionFilteredPctRaw"),
                "zeroProjectionInBridgePct": bridge.get("zeroProjectionInBridgePct"),
                "projectionSourceMix": bridge.get("projectionSourceMix"),
                "ownershipSourceMix": bridge.get("ownershipSourceMix"),
                "statusSourceMix": bridge.get("statusSourceMix"),
                "fallbackProjectionPct": bridge.get("fallbackProjectionPct"),
                "participationTrustSummary": bridge.get("participationTrustSummary"),
                "sourceHealthShadow": bridge.get("sourceHealthShadow"),
            },
            "participationTrustSummary": bridge.get("participationTrustSummary"),
            "trustTransitionLog": list((bridge.get("participationTrustSummary") or {}).get("trustTransitionLog", []) or []),
            "officialEvidenceFetchSummary": bridge.get("officialEvidenceFetchSummary"),
            "bridgeWarnings": bridge["warnings"],
            "artifactWarnings": list(artifact_warnings or []),
            "readiness": readiness,
        }

    def _with_progress(self, launch: dict) -> dict:
        enriched = dict(launch)
        progress = self._build_progress(enriched)
        if progress:
            enriched["progress"] = LaunchProgressRecord.model_validate(progress).model_dump(mode="json", by_alias=True)
        return enriched

    def _build_progress(self, launch: dict) -> dict:
        log_tail, phase_hits = self._read_launch_log(Path(launch.get("logPath", "")))
        status = str(launch.get("status", "")).strip()
        failed = status == "failed"
        terminal = status in {"completed_entry_safe", "completed_but_quarantined", "failed"}
        entry_safe = launch.get("entrySafe")
        phase, message = self._current_phase_for(status, phase_hits, launch)
        current_index = PHASE_ORDER.index(phase)
        steps = []
        for index, key in enumerate(PHASE_ORDER):
            state = "pending"
            if terminal and not failed:
                state = "complete"
            elif failed:
                if index < current_index:
                    state = "complete"
                elif index == current_index:
                    state = "failed"
            else:
                if index < current_index:
                    state = "complete"
                elif index == current_index:
                    state = "current"
            detail = phase_hits.get(key)
            if key == "complete" and terminal and not failed:
                detail = "Launch completed and indexed."
            steps.append(
                LaunchProgressStep(
                    key=key,
                    label=PHASE_LABELS[key],
                    state=state,
                    detail=detail,
                ).model_dump(mode="json")
            )
        current_label = PHASE_LABELS[phase]
        if terminal and entry_safe is True:
            message = "Launch completed and the lineup shells are entry-safe."
        elif terminal and entry_safe is False and status == "completed_but_quarantined":
            message = "Launch completed, but the output is quarantined and not safe for entry."
        elif failed and launch.get("error"):
            message = str(launch.get("error"))
        return {
            "currentPhase": phase,
            "currentLabel": current_label,
            "currentMessage": message,
            "active": not terminal,
            "terminal": terminal,
            "steps": steps,
            "logTail": log_tail,
        }

    def _current_phase_for(self, status: str, phase_hits: Dict[str, str], launch: dict) -> Tuple[str, str]:
        if status == "failed":
            for key in ("validate", "portfolio", "harmony", "bridge", "discover"):
                if phase_hits.get(key):
                    return key, phase_hits.get("error") or "Launch failed."
            return "discover", phase_hits.get("error") or "Launch failed."
        if status in {"completed_entry_safe", "completed_but_quarantined"}:
            return "complete", phase_hits.get("complete") or "Launch finished."
        if phase_hits.get("validate"):
            return "validate", phase_hits["validate"]
        if phase_hits.get("portfolio"):
            return "portfolio", phase_hits["portfolio"]
        if status == "running":
            return "harmony", phase_hits.get("harmony") or "Harmony V3 is running."
        if status == "bridge_built":
            return "harmony", "Bridge is ready. Harmony V3 is next."
        return "discover", phase_hits.get("discover") or "Preparing live slate inputs."

    def _read_launch_log(self, log_path: Path, *, max_lines: int = 10) -> Tuple[List[str], Dict[str, str]]:
        if not log_path.exists() or not log_path.is_file():
            return [], {}
        try:
            lines = [line.rstrip() for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            return [], {}
        phase_hits: Dict[str, str] = {}
        for line in lines:
            for phase, tokens in PHASE_TOKENS.items():
                if any(token in line for token in tokens):
                    phase_hits[phase] = line
        return lines[-max_lines:], phase_hits

    def _build_launch_record(
        self,
        manifest: RunManifestV1,
        *,
        status: str,
        artifact_dir: Path,
        draftgroup_id: int,
        period_id: Optional[int],
        slate_bucket: str,
        slate_date: str,
        warnings: List[str],
        readiness: Optional[dict],
        entry_safe: Optional[bool],
        error: Optional[str],
        bridge_path: Optional[str],
        provenance_path: Optional[str],
    ) -> dict:
        launch = LaunchRunRecord(
            id=manifest.id,
            runId=manifest.id,
            status=status,
            label=manifest.label,
            createdAt=manifest.created_at,
            updatedAt=utc_now_iso(),
            draftgroupId=draftgroup_id,
            periodId=period_id,
            slateBucket=slate_bucket,
            slateDate=slate_date,
            artifactDir=str(artifact_dir),
            manifestPath=str(artifact_dir / "run.json"),
            logPath=str(artifact_dir / "run.log"),
            bridgePath=bridge_path,
            provenancePath=provenance_path,
            launchable=True,
            entrySafe=entry_safe,
            error=error,
            warnings=warnings,
            readiness=LaunchReadinessGate.model_validate(readiness) if readiness else None,
        )
        return launch.model_dump(mode="json", by_alias=True)

    def _persist_launch(self, launch: dict, manifest: RunManifestV1) -> None:
        with self._lock:
            self._launches[launch["id"]] = dict(launch)
        launch_path = Path(launch["artifactDir"]) / LAUNCH_STATUS_NAME
        write_json(launch_path, launch)
        self._write_manifest(manifest)

    def _write_manifest(self, manifest: RunManifestV1) -> None:
        manifest_path = Path(manifest.artifact_dir) / "run.json"
        write_json(manifest_path, manifest.model_dump(mode="json", by_alias=True))

    def _update_manifest(
        self,
        run_dir: Path,
        *,
        status: str,
        entry_safe: Optional[bool],
        quarantine_reasons: Sequence[str],
        slate_path: Optional[str],
    ) -> RunManifestV1:
        manifest_path = run_dir / "run.json"
        manifest = RunManifestV1.model_validate_json(manifest_path.read_text(encoding="utf-8"))
        manifest.status = status
        manifest.entry_safe = entry_safe
        manifest.quarantine_reasons = list(quarantine_reasons)
        if slate_path:
            manifest.slate_path = slate_path
        self._write_manifest(manifest)
        return manifest

    def _build_run_id(self, candidate: LaunchCandidate, created_at: str) -> str:
        stamp = created_at.replace("-", "").replace(":", "").replace("T", "-").replace("Z", "")[:15]
        return f"run-{stamp}-live-{candidate.slate_bucket}-dk-{candidate.draftgroup_id}"

    def _label_for_candidate(self, candidate: LaunchCandidate) -> str:
        bucket = candidate.slate_bucket.capitalize()
        return f"{bucket} slate live {candidate.game_count}-game"

    def _python_bin(self) -> str:
        venv_python = self.settings.project_root / ".venv" / "bin" / "python"
        if venv_python.exists():
            return str(venv_python)
        return "python3"

    def _write_bridge_csv(self, path: Path, rows: Sequence[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=BRIDGE_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)

    def _append_log(self, log_path: Path, message: str) -> None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{utc_now_iso()} {message}\n")

    def _append_subprocess_log(self, log_path: Path, name: str, completed: subprocess.CompletedProcess[str]) -> None:
        self._append_log(log_path, f"[{name}] command exited {completed.returncode}")
        if completed.stdout:
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(f"\n[{name}] stdout\n{completed.stdout}\n")
        if completed.stderr:
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(f"\n[{name}] stderr\n{completed.stderr}\n")

    def _check(
        self,
        *,
        code: str,
        label: str,
        phase: str,
        severity: str,
        status: str,
        message: str,
        details: Dict[str, Any],
    ) -> dict:
        check = LaunchReadinessCheck(
            code=code,
            label=label,
            phase=phase,
            severity=severity,
            status=status,
            message=message,
            details=details,
        )
        return check.model_dump(mode="json")

    def _derive_signal_quality(self, bridge: dict, overlay: dict, research_payload: Optional[dict] = None) -> dict:
        projection_coverage = safe_float(bridge.get("projectionCoveragePct"))
        ownership_coverage = safe_float(bridge.get("ownershipCoveragePct"))
        fallback_projection_pct = safe_float(bridge.get("fallbackProjectionPct"))
        zero_projection_filtered_pct_raw = safe_float(bridge.get("zeroProjectionFilteredPctRaw"))
        official_summary = dict(bridge.get("officialEvidenceFetchSummary") or {})
        source_health_shadow = dict(bridge.get("sourceHealthShadow") or {})
        trust_summary = self._summarize_participation_trust(bridge, research_payload)

        reasons: List[str] = []
        if not overlay.get("matched"):
            reasons.append("LineStar overlay unmatched; using DK projection coverage only")
        if projection_coverage < 60.0:
            reasons.append(f"projection coverage thin ({projection_coverage:.1f}%)")
        if ownership_coverage < 20.0:
            reasons.append(f"thin ownership ({ownership_coverage:.1f}%)")
        elif ownership_coverage < 50.0:
            reasons.append(f"ownership not fully enriched ({ownership_coverage:.1f}%)")
        if fallback_projection_pct > 25.0:
            reasons.append(f"fallback-heavy projections ({fallback_projection_pct:.1f}%)")
        elif fallback_projection_pct > 10.0:
            reasons.append(f"some fallback projections ({fallback_projection_pct:.1f}%)")
        if zero_projection_filtered_pct_raw > 10.0:
            reasons.append(f"zero-projection rows filtered ({zero_projection_filtered_pct_raw:.1f}%)")
        elif zero_projection_filtered_pct_raw > 2.0:
            reasons.append(f"projection cleanup needed ({zero_projection_filtered_pct_raw:.1f}%)")
        if official_summary.get("allUnavailable"):
            reasons.append("official participation corroboration unavailable")
        elif safe_int(official_summary.get("errorCount")) > 0:
            reasons.append("official participation corroboration partially unavailable")
        if (source_health_shadow.get("anomalies") or []):
            reasons.append(f"source drift detected ({', '.join(source_health_shadow['anomalies'][:2])})")

        if (
            projection_coverage >= 85.0
            and ownership_coverage >= 50.0
            and fallback_projection_pct <= 10.0
            and zero_projection_filtered_pct_raw <= 2.0
        ):
            signal_quality = "high"
            run_quality_level = "normal"
            run_quality_banner = None
        elif (
            projection_coverage >= 60.0
            and ownership_coverage >= 20.0
            and fallback_projection_pct <= 25.0
            and zero_projection_filtered_pct_raw <= 10.0
        ):
            signal_quality = "medium"
            run_quality_level = "caution"
            banner_reasons = ", ".join(reasons[:2]) if reasons else "mixed signal coverage"
            run_quality_banner = f"Signal quality caution: {banner_reasons}."
        else:
            signal_quality = "low"
            run_quality_level = "degraded"
            banner_reasons = ", ".join(reasons[:2]) if reasons else "coverage is degraded"
            run_quality_banner = f"Signal quality degraded: {banner_reasons}."

        lineups = list((research_payload or {}).get("lineups", []) or [])
        primary_lineup = None
        if lineups:
            primary_lineup = max(
                lineups,
                key=lambda lineup: (
                    safe_float(lineup.get("confidence_score")) - (safe_float(lineup.get("fragility_score")) * 0.35),
                    safe_float(lineup.get("confidence_score")),
                    -safe_float(lineup.get("fragility_score")),
                    safe_float(lineup.get("p_gt_300")),
                    safe_float(lineup.get("projected")),
                ),
            )
        warned_in_primary = safe_int((primary_lineup or {}).get("ghostWarnCount") or (primary_lineup or {}).get("ghost_warn_count"))
        if trust_summary["singleSourceCheapValueCoreCount"] >= 1:
            signal_quality = "low"
            run_quality_level = "degraded"
            reasons.append("single-source cheap core value survived into final shells")
            run_quality_banner = "Signal quality degraded: unsupported cheap value risk survived into final shells."
        elif warned_in_primary >= 1:
            signal_quality = "low"
            run_quality_level = "degraded"
            reasons.append("warned trust-fragile value survived in the primary shell")
            run_quality_banner = "Signal quality degraded: primary shell depends on trust-fragile value."
        elif trust_summary["ghostPlayerWarnCount"] >= 2 and trust_summary["ghostPlayerCoreShellCount"] >= 1:
            if signal_quality == "high":
                signal_quality = "medium"
                run_quality_level = "caution"
            else:
                signal_quality = "low"
                run_quality_level = "degraded"
            reasons.append("multiple warned values survived into recommended shells")
            run_quality_banner = run_quality_banner or "Signal quality caution: warned value exposure remains in final shells."

        source_health_score = 100.0
        source_health_score -= max(0.0, 85.0 - projection_coverage) * 0.30
        source_health_score -= max(0.0, 50.0 - ownership_coverage) * 0.35
        source_health_score -= trust_summary["ghostPlayerExcludedCount"] * 2.0
        source_health_score -= trust_summary["ghostPlayerWarnCount"] * 4.0
        source_health_score -= trust_summary["singleSourceCheapValueCoreCount"] * 18.0
        source_health_score -= trust_summary["ghostPlayerCoreShellCount"] * 12.0
        if official_summary.get("allUnavailable"):
            source_health_score -= 8.0
        source_health_score -= len(source_health_shadow.get("anomalies", []) or []) * 4.0
        source_health_score = round(clamp(source_health_score, 0.0, 100.0), 1)

        return {
            "signalQuality": signal_quality,
            "runQualityLevel": run_quality_level,
            "runQualityBanner": run_quality_banner,
            "signalQualityReasons": list(dict.fromkeys(reasons)),
            "projectionCoveragePct": projection_coverage,
            "ownershipCoveragePct": ownership_coverage,
            "zeroProjectionFilteredCount": safe_int(bridge.get("zeroProjectionFilteredCount")),
            "zeroProjectionFilteredPctRaw": zero_projection_filtered_pct_raw,
            "zeroProjectionInBridgePct": safe_float(bridge.get("zeroProjectionInBridgePct")),
            "projectionSourceMix": dict(bridge.get("projectionSourceMix") or {}),
            "ownershipSourceMix": dict(bridge.get("ownershipSourceMix") or {}),
            "statusSourceMix": dict(bridge.get("statusSourceMix") or {}),
            "fallbackProjectionPct": fallback_projection_pct,
            "ghostPlayerExcludedCount": trust_summary["ghostPlayerExcludedCount"],
            "ghostPlayerWarnCount": trust_summary["ghostPlayerWarnCount"],
            "singleSourceCheapValueCount": trust_summary["singleSourceCheapValueCount"],
            "singleSourceCheapValueCoreCount": trust_summary["singleSourceCheapValueCoreCount"],
            "ghostPlayerCoreShellCount": trust_summary["ghostPlayerCoreShellCount"],
            "sourceHealthScore": source_health_score,
        }

    def _attach_signal_quality(self, gate: dict, bridge: dict, overlay: dict, research_payload: Optional[dict] = None) -> dict:
        merged = dict(gate)
        merged.update(self._derive_signal_quality(bridge, overlay, research_payload))
        return merged

    def _build_bridge_audit(self, bridge: dict, research_payload: Optional[dict] = None) -> dict:
        research_payload = dict(research_payload or {})
        field_filters = dict(research_payload.get("field_filters") or {})
        junk_filtered_count = safe_int(field_filters.get("junkValueFilteredCount"))
        filtered_examples = summarize_filtered_examples(bridge.get("filteredOutPlayers", []) or [])
        junk_filtered_examples = [
            str(name).strip()
            for name in field_filters.get("junkValueFilteredPlayers", []) or []
            if str(name).strip()
        ][:5]
        if junk_filtered_examples:
            filtered_examples["junk_value_gate"] = junk_filtered_examples

        return {
            "generatedAt": utc_now_iso(),
            "rawActiveCount": safe_int(bridge.get("postStatusRawCount")),
            "hardOutFilteredCount": safe_int(bridge.get("hardOutFilteredCount")),
            "zeroProjectionFilteredCount": safe_int(bridge.get("zeroProjectionFilteredCount")),
            "junkValueFilteredCount": junk_filtered_count,
            "includedCount": safe_int(bridge.get("rowCount")),
            "projectionCoveragePct": safe_float(bridge.get("projectionCoveragePct")),
            "ownershipCoveragePct": safe_float(bridge.get("ownershipCoveragePct")),
            "zeroProjectionFilteredPctRaw": safe_float(bridge.get("zeroProjectionFilteredPctRaw")),
            "zeroProjectionInBridgePct": safe_float(bridge.get("zeroProjectionInBridgePct")),
            "projectionSourceMix": dict(bridge.get("projectionSourceMix") or {}),
            "ownershipSourceMix": dict(bridge.get("ownershipSourceMix") or {}),
            "statusSourceMix": dict(bridge.get("statusSourceMix") or {}),
            "participationTrustSummary": dict(bridge.get("participationTrustSummary") or {}),
            "officialEvidenceFetchSummary": dict(bridge.get("officialEvidenceFetchSummary") or {}),
            "sourceHealthShadow": dict(bridge.get("sourceHealthShadow") or {}),
            "exampleFilteredPlayersByReason": filtered_examples,
        }

    def _finalize_gate(self, checks: Sequence[dict]) -> dict:
        reason_codes = [item["code"] for item in checks if item["status"] == "fail" and item["severity"] == "hard"]
        warnings = [item["message"] for item in checks if item["status"] in {"warn", "fail"}]
        gate = LaunchReadinessGate(
            entrySafe=not reason_codes,
            quarantined=bool(reason_codes),
            reasonCodes=reason_codes,
            checks=[LaunchReadinessCheck.model_validate(item) for item in checks],
            warnings=warnings,
        )
        return gate.model_dump(mode="json", by_alias=True)
