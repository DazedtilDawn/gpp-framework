#!/usr/bin/env python3
"""Pre-lock lineup safety check.

Checks selected lineup players against live status feeds plus historical L5 minutes
and outputs hard excludes / warnings before lock (recommended T-30 and T-10).

Primary source order:
1. LineStar salaries feed for the target period
2. DraftKings draftables fallback when the run draftgroup is available

Usage:
  python3 scripts/prelock_status_check.py --period-id 2517
  python3 scripts/prelock_status_check.py --players "Player A,Player B" --period-id 2517
  python3 scripts/prelock_status_check.py --lineup-artifact data/artifacts/latest_research.json --csv-path data/slates/tonight.csv
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.request
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from late_swap_core import LOCAL_TZ, format_et, load_dk_source, parse_timestamp, player_status_level

FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARTIFACT = FRAMEWORK_ROOT / "data" / "artifacts" / "latest_research.json"
DEFAULT_DB = FRAMEWORK_ROOT / "data" / "stats" / "backtest.db"


def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(name or ""))
    return "".join(c for c in nfkd if not unicodedata.combining(c)).strip().lower()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Pre-lock status and rotation check")
    p.add_argument("--lineup-artifact", type=str, default=str(DEFAULT_ARTIFACT),
                   help="Path to gpp_auto artifact JSON (default: latest_research.json)")
    p.add_argument("--players", type=str, default="",
                   help="Comma-separated player names (overrides artifact parsing if provided)")
    p.add_argument("--period-id", type=int, default=0,
                   help="LineStar period id (default: infer from run artifact, then backtest.db)")
    p.add_argument("--draftgroup-id", type=int, default=0,
                   help="DraftKings draftgroup id for live status fallback (default: infer from run artifact)")
    p.add_argument("--site", type=int, default=1)
    p.add_argument("--sport", type=int, default=2)
    p.add_argument("--db-path", type=str, default=str(DEFAULT_DB))
    p.add_argument("--l5-hard-minutes", type=float, default=8.0,
                   help="Hard exclude if L5 avg minutes below this (and >0)")
    p.add_argument("--l5-warn-minutes", type=float, default=12.0,
                   help="Warn if L5 avg minutes below this")
    p.add_argument("--csv-path", type=str, default="",
                   help="Optional slate CSV path for rebuild command hint")
    p.add_argument("--json-output", type=str, default="",
                   help="Optional structured JSON output path")
    p.add_argument("--now", type=str, default="",
                   help="Optional evaluation timestamp. Naive times are interpreted in America/New_York.")
    return p.parse_args()


def infer_latest_period(db_path: Path) -> int:
    if not db_path.exists():
        return 0
    con = sqlite3.connect(str(db_path))
    try:
        v = con.execute("SELECT MAX(period_id) FROM backtest").fetchone()[0]
        return int(v or 0)
    finally:
        con.close()


def read_json_file(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def infer_period_from_artifact_context(artifact_path: Path) -> int:
    status_path = artifact_path.with_name("launch_status.json")
    payload = read_json_file(status_path) or {}
    direct = int(payload.get("periodId") or 0)
    if direct > 0:
        return direct
    readiness = dict(payload.get("readiness") or {})
    for check in readiness.get("checks", []) or []:
        if str(check.get("code", "")).strip() != "linestar_overlay_match":
            continue
        details = dict(check.get("details") or {})
        period_id = int(details.get("periodId") or 0)
        if period_id > 0:
            return period_id
    return 0


def infer_draftgroup_from_artifact_context(artifact_path: Path) -> int:
    for candidate_path in (artifact_path.with_name("run.json"), artifact_path.with_name("launch_status.json")):
        payload = read_json_file(candidate_path) or {}
        draftgroup_id = int(payload.get("draftgroupId") or payload.get("draftgroup_id") or 0)
        if draftgroup_id > 0:
            return draftgroup_id
    return 0


def load_players_from_artifact(path: Path) -> List[str]:
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text())
    except Exception:
        return []

    out: List[str] = []
    for lu in payload.get("lineups", []) or []:
        for name in lu.get("players", []) or []:
            if isinstance(name, str) and name.strip():
                out.append(name.strip())
    # preserve order/uniqueness
    seen = set()
    uniq = []
    for n in out:
        k = normalize_name(n)
        if k and k not in seen:
            seen.add(k)
            uniq.append(n)
    return uniq


def fetch_linestar_salaries(period_id: int, site: int, sport: int) -> Dict[str, dict]:
    url = (
        "https://www.linestarapp.com/DesktopModules/DailyFantasyApi/API/Fantasy/"
        f"GetSalariesV5?periodId={period_id}&site={site}&sport={sport}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read())
    sc = json.loads(data["SalaryContainerJson"])

    rows = {}
    for p in sc.get("Salaries", []) or []:
        nm = str(p.get("Name") or "").strip()
        if not nm:
            continue
        rows[normalize_name(nm)] = p
    return rows


def fetch_dk_status_index(draftgroup_id: int) -> Dict[str, dict]:
    if draftgroup_id <= 0:
        return {}
    dk_state = load_dk_source(draftgroup_id=draftgroup_id)
    rows: Dict[str, dict] = {}
    for player in dk_state.get("players", []) or []:
        name = str(player.get("name") or "").strip()
        if not name:
            continue
        rows[normalize_name(name)] = dict(player)
    return rows


def notes_text(notes_raw) -> str:
    if not notes_raw:
        return ""
    s = str(notes_raw)
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            parts = []
            for x in parsed:
                if isinstance(x, dict):
                    parts.append(str(x.get("Note", "")))
                elif isinstance(x, str):
                    parts.append(x)
            return " | ".join(parts).lower()
    except Exception:
        pass
    return s.lower()


def l5_minutes(db_path: Path, name: str) -> Optional[float]:
    if not db_path.exists():
        return None
    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute(
            """
            SELECT minutes FROM pac_data
            WHERE LOWER(TRIM(player_name)) = ? AND minutes IS NOT NULL
            ORDER BY game_date DESC
            LIMIT 5
            """,
            (normalize_name(name),),
        ).fetchall()
        if not rows:
            return None
        return float(sum(r[0] for r in rows) / len(rows))
    finally:
        con.close()


def classify(stat: int, notes_low: str) -> Tuple[str, str]:
    # STAT=4 has consistently mapped to Out in current feed
    if stat == 4 or any(k in notes_low for k in [" out", "inactive", "suspended", "doubtful"]):
        return "HARD", "Out/Inactive signal"
    if any(k in notes_low for k in ["questionable", "game time decision", "gtd", "probable"]):
        return "WARN", "Late-status volatility"
    return "OK", ""


def resolve_player_status(name: str, linestar_feed: Dict[str, dict], dk_feed: Dict[str, dict]) -> dict:
    key = normalize_name(name)
    linestar_row = linestar_feed.get(key)
    if linestar_row:
        stat_raw = linestar_row.get("STAT")
        try:
            stat = int(stat_raw)
        except (TypeError, ValueError):
            stat = -1
        level, reason = classify(stat, notes_text(linestar_row.get("Notes")))
        return {
            "source": "LS",
            "status_display": str(stat_raw if stat_raw not in (None, "") else "-"),
            "level": level,
            "reason": reason,
        }

    dk_row = dk_feed.get(key)
    if dk_row:
        dk_level, dk_reason = player_status_level(dk_row)
        return {
            "source": "DK",
            "status_display": str(dk_row.get("status") or "NONE"),
            "level": "WARN" if dk_level == "SOFT" else dk_level,
            "reason": dk_reason,
        }

    return {
        "source": "--",
        "status_display": "MISS",
        "level": "WARN",
        "reason": "No live status feed match",
    }


def resolve_period_id(explicit_period_id: int, artifact_path: Path, db_path: Path) -> int:
    if explicit_period_id > 0:
        return explicit_period_id
    artifact_period_id = infer_period_from_artifact_context(artifact_path)
    if artifact_period_id > 0:
        return artifact_period_id
    return infer_latest_period(db_path)


def resolve_draftgroup_id(explicit_draftgroup_id: int, artifact_path: Path) -> int:
    if explicit_draftgroup_id > 0:
        return explicit_draftgroup_id
    return infer_draftgroup_from_artifact_context(artifact_path)


def resolve_now(value: str) -> datetime:
    if str(value or "").strip():
        parsed = parse_timestamp(str(value).strip(), default_tz=LOCAL_TZ)
        if parsed:
            return parsed
    return datetime.now(timezone.utc)


def build_prelock_report(
    *,
    players: List[str],
    linestar_feed: Dict[str, dict],
    dk_feed: Dict[str, dict],
    db_path: Path,
    now_utc: datetime,
    l5_hard_minutes: float,
    l5_warn_minutes: float,
    period_id: int,
    draftgroup_id: int,
    linestar_error: str = "",
    dk_error: str = "",
) -> dict:
    hard: List[str] = []
    warn: List[str] = []
    rows: List[dict] = []
    linestar_hits = sum(1 for name in players if normalize_name(name) in linestar_feed)
    dk_hits = sum(1 for name in players if normalize_name(name) in dk_feed)

    for name in players:
        status = resolve_player_status(name, linestar_feed, dk_feed)
        lvl = status["level"]
        reason = status["reason"]
        l5 = l5_minutes(db_path, name)
        dk_row = dk_feed.get(normalize_name(name), {})
        start_time = dk_row.get("start_time")
        is_locked = bool(start_time and now_utc >= start_time)
        minutes_to_lock = None
        if start_time:
            minutes_to_lock = max(int(round((start_time - now_utc).total_seconds() / 60.0)), 0)

        if l5 is not None and l5 > 0 and l5 < l5_hard_minutes:
            lvl, reason = "HARD", f"L5 minutes {l5:0.1f} < {l5_hard_minutes:0.1f}"
        elif lvl == "OK" and l5 is not None and l5 < l5_warn_minutes:
            lvl, reason = "WARN", f"L5 minutes {l5:0.1f} < {l5_warn_minutes:0.1f}"
        elif lvl == "OK" and l5 is None:
            lvl, reason = "WARN", "No L5 minutes data"

        row = {
            "name": name,
            "source": status["source"],
            "statusDisplay": status["status_display"],
            "level": lvl,
            "reason": reason,
            "l5Minutes": None if l5 is None else round(float(l5), 1),
            "gameKey": str(dk_row.get("game_key", "")),
            "gameStartTimeEt": format_et(start_time) if start_time else "unknown",
            "isLocked": is_locked,
            "minutesToLock": minutes_to_lock,
            "lockWindow": "locked" if is_locked else (f"T-{minutes_to_lock}" if minutes_to_lock is not None else "unknown"),
        }
        rows.append(row)
        if lvl == "HARD":
            hard.append(name)
        elif lvl == "WARN":
            warn.append(name)

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "evaluationTimeEt": now_utc.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %I:%M %p %Z"),
        "periodId": period_id,
        "draftgroupId": draftgroup_id or None,
        "playerCount": len(players),
        "coverage": {
            "linestar": {"count": linestar_hits, "pct": round((linestar_hits / max(len(players), 1)) * 100.0, 1)},
            "dk": {"count": dk_hits, "pct": round((dk_hits / max(len(players), 1)) * 100.0, 1)},
        },
        "sourceWarnings": {
            "linestar": linestar_error,
            "dk": dk_error,
        },
        "hardCount": len(hard),
        "warnCount": len(warn),
        "hardExcludes": hard,
        "players": rows,
    }


def main() -> int:
    args = parse_args()

    db_path = Path(args.db_path)
    artifact_path = Path(args.lineup_artifact)
    now_utc = resolve_now(args.now)
    period_id = resolve_period_id(int(args.period_id or 0), artifact_path, db_path)
    if period_id <= 0:
        print("❌ Could not infer period id; pass --period-id")
        return 1
    draftgroup_id = resolve_draftgroup_id(int(args.draftgroup_id or 0), artifact_path)

    if args.players.strip():
        players = [x.strip() for x in args.players.split(",") if x.strip()]
    else:
        players = load_players_from_artifact(artifact_path)

    if not players:
        print("❌ No players provided/found. Use --players or --lineup-artifact.")
        return 1

    linestar_error = ""
    try:
        linestar_feed = fetch_linestar_salaries(period_id=period_id, site=args.site, sport=args.sport)
    except Exception as exc:
        linestar_feed = {}
        linestar_error = str(exc)

    dk_error = ""
    try:
        dk_feed = fetch_dk_status_index(draftgroup_id=draftgroup_id)
    except Exception as exc:
        dk_feed = {}
        dk_error = str(exc)

    print(
        f"Pre-lock check | period={period_id} | draftgroup={draftgroup_id or 'n/a'} | players={len(players)}"
    )
    report = build_prelock_report(
        players=players,
        linestar_feed=linestar_feed,
        dk_feed=dk_feed,
        db_path=db_path,
        now_utc=now_utc,
        l5_hard_minutes=float(args.l5_hard_minutes),
        l5_warn_minutes=float(args.l5_warn_minutes),
        period_id=period_id,
        draftgroup_id=draftgroup_id,
        linestar_error=linestar_error,
        dk_error=dk_error,
    )
    linestar_hits = int(((report.get("coverage") or {}).get("linestar") or {}).get("count") or 0)
    dk_hits = int(((report.get("coverage") or {}).get("dk") or {}).get("count") or 0)

    print(
        f"Live status coverage | LineStar {linestar_hits}/{len(players)} | DK {dk_hits}/{len(players)}"
    )
    if linestar_error:
        print(f"LineStar fetch warning: {linestar_error}")
    if dk_error:
        print(f"DraftKings fetch warning: {dk_error}")
    print("-" * 108)
    print(f"{'PLAYER':28s} {'SRC':>3s} {'STATUS':>8s} {'L5_MIN':>7s}  {'LEVEL':5s}  REASON")
    print("-" * 108)

    hard = list(report["hardExcludes"])
    warn = [row["name"] for row in report["players"] if row["level"] == "WARN"]

    for row in report["players"]:
        l5_disp = "n/a" if row["l5Minutes"] is None else f"{row['l5Minutes']:0.1f}"
        print(
            f"{row['name'][:28]:28s} {row['source']:>3s} {row['statusDisplay'][:8]:>8s} "
            f"{l5_disp:>7s}  {row['level']:5s}  {row['reason']}"
        )

    print("-" * 108)
    print(f"HARD excludes: {len(hard)} | WARN: {len(warn)}")

    if hard:
        ex = ",".join(hard)
        print(f"\n🚫 Exclude list:\n{ex}")
        if args.csv_path:
            print("\nSuggested rebuild command:")
            print(
                "python3 scripts/gpp_auto.py "
                f"{args.csv_path} --exclude-players \"{ex}\""
            )
        if args.json_output.strip():
            json_path = Path(args.json_output).expanduser()
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
        return 2

    if args.json_output.strip():
        json_path = Path(args.json_output).expanduser()
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
