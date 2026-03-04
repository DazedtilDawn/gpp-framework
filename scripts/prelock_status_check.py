#!/usr/bin/env python3
"""Pre-lock lineup safety check.

Checks selected lineup players against live LineStar status + historical L5 minutes
and outputs hard excludes / warnings before lock (recommended T-30 and T-10).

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
from pathlib import Path
from typing import Dict, List, Optional, Tuple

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
                   help="LineStar period id (default: infer latest from backtest.db)")
    p.add_argument("--site", type=int, default=1)
    p.add_argument("--sport", type=int, default=2)
    p.add_argument("--db-path", type=str, default=str(DEFAULT_DB))
    p.add_argument("--l5-hard-minutes", type=float, default=8.0,
                   help="Hard exclude if L5 avg minutes below this (and >0)")
    p.add_argument("--l5-warn-minutes", type=float, default=12.0,
                   help="Warn if L5 avg minutes below this")
    p.add_argument("--csv-path", type=str, default="",
                   help="Optional slate CSV path for rebuild command hint")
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


def main() -> int:
    args = parse_args()

    db_path = Path(args.db_path)
    period_id = int(args.period_id or infer_latest_period(db_path))
    if period_id <= 0:
        print("❌ Could not infer period id; pass --period-id")
        return 1

    if args.players.strip():
        players = [x.strip() for x in args.players.split(",") if x.strip()]
    else:
        players = load_players_from_artifact(Path(args.lineup_artifact))

    if not players:
        print("❌ No players provided/found. Use --players or --lineup-artifact.")
        return 1

    feed = fetch_linestar_salaries(period_id=period_id, site=args.site, sport=args.sport)

    hard: List[str] = []
    warn: List[str] = []

    print(f"Pre-lock check | period={period_id} | players={len(players)}")
    print("-" * 90)
    print(f"{'PLAYER':28s} {'STAT':>4s} {'L5_MIN':>7s}  {'LEVEL':5s}  REASON")
    print("-" * 90)

    for name in players:
        key = normalize_name(name)
        row = feed.get(key)
        stat = int(row.get("STAT", 0)) if row else -1
        ntext = notes_text(row.get("Notes") if row else "")
        lvl, reason = classify(stat, ntext)

        l5 = l5_minutes(db_path, name)
        l5_disp = "n/a" if l5 is None else f"{l5:0.1f}"

        if l5 is not None and l5 > 0 and l5 < args.l5_hard_minutes:
            lvl, reason = "HARD", f"L5 minutes {l5:0.1f} < {args.l5_hard_minutes:0.1f}"
        elif lvl == "OK" and l5 is not None and l5 < args.l5_warn_minutes:
            lvl, reason = "WARN", f"L5 minutes {l5:0.1f} < {args.l5_warn_minutes:0.1f}"
        elif lvl == "OK" and l5 is None:
            lvl, reason = "WARN", "No L5 minutes data"

        print(f"{name[:28]:28s} {stat:>4d} {l5_disp:>7s}  {lvl:5s}  {reason}")

        if lvl == "HARD":
            hard.append(name)
        elif lvl == "WARN":
            warn.append(name)

    print("-" * 90)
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
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
