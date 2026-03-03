#!/usr/bin/env python3
"""
LineStar Historical Data Scraper - Direct API Version

Scrapes historical periods from LineStar's API endpoint.
Extended to capture:
  - game_environment (Vegas O/U, spread, moneyline)
  - player_matchup (OppRank, pace/dvp signals from Notes, L5/L20 matchup stats)

Usage:
    python3 scripts/scrape_all_periods.py                    # Scrape all missing periods
    python3 scripts/scrape_all_periods.py --status           # Show DB status
    python3 scripts/scrape_all_periods.py --force            # Re-scrape everything
    python3 scripts/scrape_all_periods.py --batch 50         # Limit batch size
    python3 scripts/scrape_all_periods.py --backfill-games   # Enrich existing periods with game/matchup tables
"""

import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DB_PATH = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
API_BASE = "https://www.linestarapp.com/DesktopModules/DailyFantasyApi/API/Fantasy"
PERIOD_MIN = 2182  # Oct 22, 2024
PERIOD_MAX = 2517  # Mar 3, 2026

REQUEST_DELAY = 1.5
MAX_RETRIES = 3
RETRY_DELAY = 5
GAME_RE = re.compile(r"([A-Z]{2,3})@([A-Z]{2,3})")


def parse_date(s: str) -> str:
    """Parse .NET JSON date /Date(ms)/ or ISO date string."""
    if not s or not isinstance(s, str):
        return ""
    m = re.match(r"/Date\((\d+)([+-]\d{4})?\)/", s)
    if m:
        from datetime import datetime, timezone

        ms = int(m.group(1))
        dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")
    if "T" in s:
        return s.split("T")[0]
    return s


def to_float(v, default: Optional[float] = None) -> Optional[float]:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except Exception:
        return default


def parse_game_key(game_text: str) -> str:
    m = GAME_RE.search(str(game_text or "").upper())
    if not m:
        return ""
    return f"{m.group(1)}@{m.group(2)}"


def normalize_col(col: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(col).lower())


def parse_notes_signals(notes_raw: str, position: str) -> Tuple[Optional[float], Optional[float], str]:
    """Extract pace differential + DvP FPPG from Notes blob.

    Returns:
      pace_diff_pct (float | None)
      dvp_fppg_allowed (float | None)
      notes_json (string)
    """
    if not notes_raw:
        return None, None, "[]"

    notes_texts: List[str] = []
    notes_json = "[]"

    # Notes usually arrives as JSON string array of {Alert, Note}
    try:
        parsed = json.loads(notes_raw)
        if isinstance(parsed, list):
            notes_json = json.dumps(parsed, ensure_ascii=False)
            for n in parsed:
                if isinstance(n, dict):
                    t = str(n.get("Note", ""))
                    if t:
                        notes_texts.append(t)
                elif isinstance(n, str):
                    notes_texts.append(n)
    except Exception:
        notes_texts = [str(notes_raw)]
        notes_json = json.dumps([{"Note": str(notes_raw)}], ensure_ascii=False)

    pace_diff_pct: Optional[float] = None
    dvp_fppg_allowed: Optional[float] = None
    pos_token = str(position or "").split("/")[0].upper()

    for txt in notes_texts:
        low = txt.lower()

        # pace differential signal
        if "pace differential" in low or "up-pace games" in low:
            # try to extract signed % first
            m_pct = re.search(r"([+-]?\d+(?:\.\d+)?)%", txt)
            if m_pct:
                pace_diff_pct = to_float(m_pct.group(1), pace_diff_pct)
            elif "positive pace differential" in low:
                pace_diff_pct = max(pace_diff_pct or 0.0, 1.0)
            elif "negative pace differential" in low:
                pace_diff_pct = min(pace_diff_pct or 0.0, -1.0)

        # DvP: "allowing 29.7 FPPG to SG starters" / "giving up"
        m_dvp = re.search(r"(?:allowing|giving up)\s+([0-9]+(?:\.[0-9]+)?)\s+FPPG\s+to\s+([A-Z]{1,3})\s+starters", txt, re.IGNORECASE)
        if m_dvp:
            val = to_float(m_dvp.group(1))
            note_pos = m_dvp.group(2).upper()
            if val is not None:
                if note_pos == pos_token:
                    dvp_fppg_allowed = val
                elif dvp_fppg_allowed is None:
                    # fallback if no exact-pos match found yet
                    dvp_fppg_allowed = val

    return pace_diff_pct, dvp_fppg_allowed, notes_json


def extract_matchup_stats(matchup_data: list) -> Dict[int, Dict[str, float]]:
    """Extract L5/L20 starter metrics keyed by PlayerId from MatchupData blocks."""
    out: Dict[int, Dict[str, float]] = {}
    if not matchup_data:
        return out

    for block in matchup_data:
        if not isinstance(block, dict):
            continue
        name = str(block.get("Name", "")).lower()
        prefix = None
        if "last 5" in name:
            prefix = "l5"
        elif "last 20" in name or "l20" in name:
            prefix = "l20"
        if not prefix:
            continue

        cols = block.get("Columns") or []
        idx_map = {normalize_col(c): i for i, c in enumerate(cols)}
        need = {
            "minutes": idx_map.get("minsg"),
            "usage": idx_map.get("usage"),
            "fppm": idx_map.get("fppm"),
            "fppg": idx_map.get("fppg"),
        }

        for pm in block.get("PlayerMatchups") or []:
            if not isinstance(pm, dict):
                continue
            pid = pm.get("PlayerId")
            vals = pm.get("Values") or []
            if pid is None or not isinstance(vals, list):
                continue
            cur = out.setdefault(int(pid), {})
            for metric, idx in need.items():
                if idx is None or idx >= len(vals):
                    continue
                fv = to_float(vals[idx])
                if fv is not None:
                    cur[f"{prefix}_{metric}"] = fv

    return out


def build_game_environment_rows(sc: dict, period_id: int, period_date: str, slate_name: str) -> Tuple[List[dict], Dict[str, Dict[str, float]]]:
    """Build game_environment rows + implied totals lookup by game/team."""
    rows: List[dict] = []
    implied_lookup: Dict[str, Dict[str, float]] = {}

    for g in sc.get("Games") or []:
        away = str(g.get("AwayTeam") or "").upper()
        home = str(g.get("HomeTeam") or "").upper()
        if not away or not home:
            continue

        game_key = f"{away}@{home}"
        ou = to_float(g.get("VegasOverUnder"))
        line_home = to_float(g.get("VegasLineHome"))
        line_away = to_float(g.get("VegasLineAway"))
        ml_home = to_float(g.get("VegasMoneyLineHome"))
        ml_away = to_float(g.get("VegasMoneyLineAway"))

        home_implied = None
        away_implied = None
        if ou is not None and line_home is not None:
            # Home spread is usually negative for favorites; convert to expected margin.
            margin_home = -line_home
            home_implied = (ou + margin_home) / 2.0
            away_implied = ou - home_implied
            implied_lookup[game_key] = {
                home: home_implied,
                away: away_implied,
            }

        rows.append(
            {
                "period_id": period_id,
                "period_date": period_date,
                "slate_name": slate_name,
                "game_id": int(g.get("GameId") or 0),
                "game_key": game_key,
                "away_team": away,
                "home_team": home,
                "status": str(g.get("Status") or ""),
                "status_text": str(g.get("StatusText") or ""),
                "date_utc": str(g.get("DateUtc") or ""),
                "vegas_over_under": ou,
                "vegas_line_home": line_home,
                "vegas_line_away": line_away,
                "vegas_moneyline_home": ml_home,
                "vegas_moneyline_away": ml_away,
                "home_implied_total": home_implied,
                "away_implied_total": away_implied,
            }
        )

    return rows, implied_lookup


def init_db() -> sqlite3.Connection:
    db = sqlite3.connect(str(DB_PATH), timeout=30)
    db.execute("PRAGMA busy_timeout=30000")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest (
            period_date TEXT,
            period_id INTEGER,
            slate_name TEXT DEFAULT 'Main',
            name TEXT,
            team TEXT,
            position TEXT,
            salary INTEGER,
            projected REAL,
            actual_fp REAL,
            proj_ownership REAL,
            floor REAL,
            ceiling REAL,
            ppg REAL,
            vegas_implied REAL,
            game TEXT,
            status INTEGER,
            UNIQUE(period_date, name, slate_name)
        )
        """
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS scrape_log (
            period_id INTEGER PRIMARY KEY,
            period_date TEXT,
            player_count INTEGER,
            slate_name TEXT,
            games INTEGER,
            scraped_at TEXT
        )
        """
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS game_environment (
            period_id INTEGER,
            period_date TEXT,
            slate_name TEXT,
            game_id INTEGER,
            game_key TEXT,
            away_team TEXT,
            home_team TEXT,
            status TEXT,
            status_text TEXT,
            date_utc TEXT,
            vegas_over_under REAL,
            vegas_line_home REAL,
            vegas_line_away REAL,
            vegas_moneyline_home REAL,
            vegas_moneyline_away REAL,
            home_implied_total REAL,
            away_implied_total REAL,
            scraped_at TEXT DEFAULT (datetime('now')),
            UNIQUE(period_id, game_key)
        )
        """
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS player_matchup (
            period_id INTEGER,
            period_date TEXT,
            slate_name TEXT,
            name TEXT,
            player_id INTEGER,
            salary_id INTEGER,
            team TEXT,
            position TEXT,
            opp_rank INTEGER,
            pace_diff_pct REAL,
            dvp_fppg_allowed REAL,
            l5_minutes REAL,
            l5_usage REAL,
            l5_fppm REAL,
            l5_fppg REAL,
            l20_minutes REAL,
            l20_usage REAL,
            l20_fppm REAL,
            l20_fppg REAL,
            notes_json TEXT,
            scraped_at TEXT DEFAULT (datetime('now')),
            UNIQUE(period_id, name, slate_name)
        )
        """
    )

    db.execute("CREATE INDEX IF NOT EXISTS idx_backtest_period ON backtest(period_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_backtest_name ON backtest(name)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_game_env_period ON game_environment(period_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_player_matchup_period ON player_matchup(period_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_player_matchup_name ON player_matchup(name)")

    db.commit()
    return db


def get_scraped_periods(db: sqlite3.Connection) -> set:
    rows = db.execute("SELECT DISTINCT period_id FROM scrape_log").fetchall()
    return {r[0] for r in rows}


def get_backfill_periods(db: sqlite3.Connection, start: int, end: int, force: bool = False) -> List[int]:
    """Periods to enrich with game_environment/player_matchup from API."""
    src = db.execute(
        """
        SELECT DISTINCT period_id
        FROM backtest
        WHERE period_id BETWEEN ? AND ?
        ORDER BY period_id
        """,
        (start, end),
    ).fetchall()
    source_periods = [r[0] for r in src if r[0] is not None]

    if force:
        return source_periods

    done = {r[0] for r in db.execute("SELECT DISTINCT period_id FROM game_environment").fetchall()}
    return [pid for pid in source_periods if pid not in done]


def fetch_period(period_id: int) -> Optional[dict]:
    url = f"{API_BASE}/GetSalariesV5?periodId={period_id}&site=1&sport=2"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
            "Accept": "application/json",
        },
    )
    for attempt in range(MAX_RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError):
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY)
            else:
                return None
        except json.JSONDecodeError:
            return None


def parse_period(data: dict, period_id: int):
    try:
        sc = json.loads(data["SalaryContainerJson"])
    except (KeyError, json.JSONDecodeError):
        return None, None, None, None

    sals = sc.get("Salaries", [])
    if not sals:
        return None, None, None, None

    slates = sc.get("Slates", [])
    period_info = sc.get("Period", {})
    period_date = parse_date(period_info.get("StartDate", "")) if period_info else ""

    classic_slates = [sl for sl in slates if sl.get("Mode", -1) == 0]
    if not classic_slates:
        return None, None, None, None

    main_slate = max(classic_slates, key=lambda s: s.get("Games", 0))
    main_slate_id = str(main_slate.get("Id"))
    games_count = int(main_slate.get("Games", 0) or 0)

    own_data = data.get("Ownership", {})
    proj_own = own_data.get("Projected", {})
    own_map = {}
    if main_slate_id in proj_own:
        for e in proj_own[main_slate_id]:
            own_map[e.get("SalaryId")] = e.get("Owned", 0)

    # Main slate players fallback if ownership map is empty
    if not own_map:
        main_players = [p for p in sals if (p.get("PP", 0) or 0) > 0 or (p.get("PS", 0) or 0) > 5]
    else:
        main_ids = set(own_map.keys())
        main_players = [p for p in sals if p.get("Id") in main_ids]

    slate_name = "Main"

    game_rows, implied_lookup = build_game_environment_rows(sc, period_id, period_date, slate_name)
    matchup_lookup = extract_matchup_stats(data.get("MatchupData") or [])

    rows = []
    matchup_rows = []

    for p in main_players:
        name = str(p.get("Name") or "")
        team = str(p.get("PTEAM") or "")
        pos = str(p.get("POS") or "")
        game_txt = str(p.get("GI") or "")
        game_key = parse_game_key(game_txt)

        vegas_implied = to_float(p.get("OppTotal"), 0.0) or 0.0
        if game_key and game_key in implied_lookup and team:
            vegas_implied = implied_lookup[game_key].get(team.upper(), vegas_implied)

        rows.append(
            {
                "period_date": period_date,
                "name": name,
                "team": team,
                "position": pos,
                "salary": int(p.get("SAL") or 0),
                "projected": to_float(p.get("PP"), 0.0) or 0.0,
                "actual_fp": to_float(p.get("PS"), 0.0) or 0.0,
                "proj_ownership": to_float(own_map.get(p.get("Id"), 0), 0.0) or 0.0,
                "floor": to_float(p.get("Floor"), 0.0) or 0.0,
                "ceiling": to_float(p.get("Ceil"), 0.0) or 0.0,
                "ppg": to_float(p.get("PPG"), 0.0) or 0.0,
                "vegas_implied": vegas_implied,
                "game": game_txt,
                "status": int(p.get("STAT") or 0),
            }
        )

        pid = int(p.get("PID") or 0)
        sid = int(p.get("Id") or 0)
        opp_rank = p.get("OppRank")
        opp_rank = int(opp_rank) if opp_rank not in (None, "") else None

        pace_diff, dvp_fppg, notes_json = parse_notes_signals(p.get("Notes", ""), pos)
        l5l20 = matchup_lookup.get(pid, {})

        matchup_rows.append(
            {
                "period_id": period_id,
                "period_date": period_date,
                "slate_name": slate_name,
                "name": name,
                "player_id": pid,
                "salary_id": sid,
                "team": team,
                "position": pos,
                "opp_rank": opp_rank,
                "pace_diff_pct": pace_diff,
                "dvp_fppg_allowed": dvp_fppg,
                "l5_minutes": l5l20.get("l5_minutes"),
                "l5_usage": l5l20.get("l5_usage"),
                "l5_fppm": l5l20.get("l5_fppm"),
                "l5_fppg": l5l20.get("l5_fppg"),
                "l20_minutes": l5l20.get("l20_minutes"),
                "l20_usage": l5l20.get("l20_usage"),
                "l20_fppm": l5l20.get("l20_fppm"),
                "l20_fppg": l5l20.get("l20_fppg"),
                "notes_json": notes_json,
            }
        )

    meta = {
        "period_date": period_date,
        "slate_name": slate_name,
        "games": games_count,
        "player_count": len(rows),
    }
    return rows, meta, game_rows, matchup_rows


def store_period(db: sqlite3.Connection, period_id: int, rows: list, meta: dict, game_rows: list, matchup_rows: list) -> int:
    if not rows:
        return 0

    stored = 0
    for r in rows:
        try:
            db.execute(
                """
                INSERT OR REPLACE INTO backtest
                (period_date, period_id, slate_name, name, team, position, salary,
                 projected, actual_fp, proj_ownership, floor, ceiling, ppg,
                 vegas_implied, game, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["period_date"],
                    period_id,
                    meta["slate_name"],
                    r["name"],
                    r["team"],
                    r["position"],
                    r["salary"],
                    r["projected"],
                    r["actual_fp"],
                    r["proj_ownership"],
                    r["floor"],
                    r["ceiling"],
                    r["ppg"],
                    r["vegas_implied"],
                    r["game"],
                    r["status"],
                ),
            )
            stored += 1
        except sqlite3.Error:
            pass

    # Upsert game environment rows
    for g in game_rows or []:
        try:
            db.execute(
                """
                INSERT OR REPLACE INTO game_environment
                (period_id, period_date, slate_name, game_id, game_key,
                 away_team, home_team, status, status_text, date_utc,
                 vegas_over_under, vegas_line_home, vegas_line_away,
                 vegas_moneyline_home, vegas_moneyline_away,
                 home_implied_total, away_implied_total, scraped_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    g["period_id"],
                    g["period_date"],
                    g["slate_name"],
                    g["game_id"],
                    g["game_key"],
                    g["away_team"],
                    g["home_team"],
                    g["status"],
                    g["status_text"],
                    g["date_utc"],
                    g["vegas_over_under"],
                    g["vegas_line_home"],
                    g["vegas_line_away"],
                    g["vegas_moneyline_home"],
                    g["vegas_moneyline_away"],
                    g["home_implied_total"],
                    g["away_implied_total"],
                    datetime.now().isoformat(),
                ),
            )
        except sqlite3.Error:
            pass

    # Upsert player matchup rows
    for m in matchup_rows or []:
        try:
            db.execute(
                """
                INSERT OR REPLACE INTO player_matchup
                (period_id, period_date, slate_name, name, player_id, salary_id, team, position,
                 opp_rank, pace_diff_pct, dvp_fppg_allowed,
                 l5_minutes, l5_usage, l5_fppm, l5_fppg,
                 l20_minutes, l20_usage, l20_fppm, l20_fppg,
                 notes_json, scraped_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    m["period_id"],
                    m["period_date"],
                    m["slate_name"],
                    m["name"],
                    m["player_id"],
                    m["salary_id"],
                    m["team"],
                    m["position"],
                    m["opp_rank"],
                    m["pace_diff_pct"],
                    m["dvp_fppg_allowed"],
                    m["l5_minutes"],
                    m["l5_usage"],
                    m["l5_fppm"],
                    m["l5_fppg"],
                    m["l20_minutes"],
                    m["l20_usage"],
                    m["l20_fppm"],
                    m["l20_fppg"],
                    m["notes_json"],
                    datetime.now().isoformat(),
                ),
            )
        except sqlite3.Error:
            pass

    db.execute(
        """
        INSERT OR REPLACE INTO scrape_log (period_id, period_date, player_count, slate_name, games, scraped_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            period_id,
            meta["period_date"],
            stored,
            meta["slate_name"],
            meta["games"],
            datetime.now().isoformat(),
        ),
    )

    db.commit()
    return stored


def show_status(db: sqlite3.Connection):
    total = db.execute("SELECT COUNT(*) FROM backtest").fetchone()[0]
    days = db.execute("SELECT COUNT(DISTINCT period_date) FROM backtest").fetchone()[0]
    with_actuals = db.execute("SELECT COUNT(*) FROM backtest WHERE actual_fp > 0").fetchone()[0]

    game_rows = db.execute("SELECT COUNT(*) FROM game_environment").fetchone()[0]
    matchup_rows = db.execute("SELECT COUNT(*) FROM player_matchup").fetchone()[0]

    print(f"\n{'=' * 50}")
    print("BACKTEST DATABASE STATUS")
    print(f"{'=' * 50}")

    rows = db.execute(
        """
        SELECT period_date, period_id, COUNT(*) as players,
               SUM(CASE WHEN actual_fp > 0 THEN 1 ELSE 0 END) as with_actuals
        FROM backtest GROUP BY period_date ORDER BY period_date DESC LIMIT 20
        """
    ).fetchall()
    for r in rows:
        print(f"  {r[0]} (PID {r[1]}): {r[2]:>3d} players ({r[3]} with actuals)")
    if days > 20:
        print(f"  ... and {days - 20} more days")

    print(f"\nTOTAL: {total} records / {days} days ({with_actuals} with actual scores)")
    print(f"Game environment rows: {game_rows}")
    print(f"Player matchup rows:   {matchup_rows}")

    err = db.execute(
        """
        SELECT AVG(ABS(projected - actual_fp))
        FROM backtest WHERE projected > 0 AND actual_fp > 0
        """
    ).fetchone()[0]
    if err:
        print(f"Avg projection error: {err:.1f} FP")

    scraped = db.execute("SELECT COUNT(*) FROM scrape_log").fetchone()[0]
    print(f"Periods scraped: {scraped} / {PERIOD_MAX - PERIOD_MIN + 1}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=int, default=PERIOD_MIN)
    parser.add_argument("--end", type=int, default=PERIOD_MAX)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--batch", type=int, default=0)
    parser.add_argument("--delay", type=float, default=REQUEST_DELAY)
    parser.add_argument(
        "--backfill-games",
        action="store_true",
        help="Enrich existing periods with game_environment/player_matchup and corrected vegas_implied",
    )
    args = parser.parse_args()

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = init_db()

    if args.status:
        show_status(db)
        return

    if args.backfill_games:
        to_scrape = get_backfill_periods(db, args.start, args.end, force=args.force)
        mode_name = "backfill-games"
    else:
        scraped = get_scraped_periods(db) if not args.force else set()
        to_scrape = [pid for pid in range(args.start, args.end + 1) if pid not in scraped]
        mode_name = "full-scrape"

    if args.batch > 0:
        to_scrape = to_scrape[: args.batch]

    if not to_scrape:
        print("All requested periods already processed!")
        show_status(db)
        return

    print(f"Mode: {mode_name}")
    print(f"Processing {len(to_scrape)} periods (PID {to_scrape[0]}-{to_scrape[-1]})")
    print(f"Delay: {args.delay}s | ETA: ~{len(to_scrape) * args.delay / 60:.0f} min")

    success = 0
    failed = 0
    empty = 0
    total_players = 0

    for i, pid in enumerate(to_scrape):
        pct = (i + 1) / len(to_scrape) * 100
        sys.stdout.write(f"\r[{i + 1}/{len(to_scrape)} {pct:.0f}%] PID {pid}...")
        sys.stdout.flush()

        data = fetch_period(pid)
        if data is None:
            failed += 1
            sys.stdout.write(" FAILED")
            continue

        rows, meta, game_rows, matchup_rows = parse_period(data, pid)
        if not rows:
            empty += 1
            db.execute(
                """
                INSERT OR REPLACE INTO scrape_log (period_id, period_date, player_count, slate_name, games, scraped_at)
                VALUES (?, ?, 0, 'empty', 0, ?)
                """,
                (pid, "", datetime.now().isoformat()),
            )
            db.commit()
            sys.stdout.write(" empty")
            continue

        stored = store_period(db, pid, rows, meta, game_rows or [], matchup_rows or [])
        total_players += stored
        success += 1

        sys.stdout.write(
            f" {meta['period_date']} | {stored} players | {meta['games']}g | "
            f"env={len(game_rows or [])} matchup={len(matchup_rows or [])}"
        )

        if i < len(to_scrape) - 1:
            time.sleep(args.delay)

    print(f"\n\n{'=' * 50}")
    print("SCRAPE COMPLETE")
    print(f"{'=' * 50}")
    print(f"Success: {success} | Empty: {empty} | Failed: {failed}")
    print(f"Total players stored: {total_players}")
    show_status(db)


if __name__ == "__main__":
    main()
