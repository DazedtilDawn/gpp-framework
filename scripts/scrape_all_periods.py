#!/usr/bin/env python3
"""
LineStar Historical Data Scraper - Direct API Version
Scrapes ALL historical periods from LineStar's API endpoint.
No browser needed - direct HTTP requests.

Usage:
    python3 scripts/scrape_all_periods.py                    # Scrape all missing periods
    python3 scripts/scrape_all_periods.py --status           # Show DB status
    python3 scripts/scrape_all_periods.py --force            # Re-scrape everything
    python3 scripts/scrape_all_periods.py --batch 50         # Limit batch size
"""

import json
import re
import sqlite3
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime

DB_PATH = Path(__file__).parent.parent / "data" / "stats" / "backtest.db"
API_BASE = "https://www.linestarapp.com/DesktopModules/DailyFantasyApi/API/Fantasy"
PERIOD_MIN = 2182  # Oct 22, 2024
PERIOD_MAX = 2517  # Mar 3, 2026

REQUEST_DELAY = 1.5

def parse_date(s):
    """Parse .NET JSON date /Date(ms)/ or ISO date string."""
    if not s or not isinstance(s, str):
        return ""
    m = re.match(r'/Date\((\d+)([+-]\d{4})?\)/', s)
    if m:
        from datetime import datetime, timezone
        ms = int(m.group(1))
        dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
        return dt.strftime('%Y-%m-%d')
    if 'T' in s:
        return s.split('T')[0]
    return s
MAX_RETRIES = 3
RETRY_DELAY = 5


def init_db():
    db = sqlite3.connect(str(DB_PATH))
    db.execute("""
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
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS scrape_log (
            period_id INTEGER PRIMARY KEY,
            period_date TEXT,
            player_count INTEGER,
            slate_name TEXT,
            games INTEGER,
            scraped_at TEXT
        )
    """)
    db.commit()
    return db


def get_scraped_periods(db):
    rows = db.execute("SELECT DISTINCT period_id FROM scrape_log").fetchall()
    return {r[0] for r in rows}


def fetch_period(period_id):
    url = f"{API_BASE}/GetSalariesV5?periodId={period_id}&site=1&sport=2"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Accept": "application/json",
    })
    for attempt in range(MAX_RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY)
            else:
                return None
        except json.JSONDecodeError:
            return None


def parse_period(data, period_id):
    try:
        sc = json.loads(data["SalaryContainerJson"])
    except (KeyError, json.JSONDecodeError):
        return None, None

    sals = sc.get("Salaries", [])
    if not sals:
        return None, None

    slates = sc.get("Slates", [])
    period_info = sc.get("Period", {})
    period_date = parse_date(period_info.get("StartDate", "")) if period_info else ""

    classic_slates = [sl for sl in slates if sl.get("Mode", -1) == 0]
    if not classic_slates:
        return None, None

    main_slate = max(classic_slates, key=lambda s: s.get("Games", 0))
    main_slate_id = str(main_slate["Id"])
    games = main_slate.get("Games", 0)

    own_data = data.get("Ownership", {})
    proj_own = own_data.get("Projected", {})
    own_map = {}
    if main_slate_id in proj_own:
        for e in proj_own[main_slate_id]:
            own_map[e["SalaryId"]] = e["Owned"]

    main_sal_ids = set(own_map.keys())

    if not main_sal_ids:
        main_players = [p for p in sals if p.get("PP", 0) > 0 or (p.get("PS") or 0) > 5]
    else:
        main_players = [p for p in sals if p["Id"] in main_sal_ids]

    rows = []
    for p in main_players:
        rows.append({
            "period_date": period_date,
            "name": p["Name"],
            "team": p.get("PTEAM", ""),
            "position": p.get("POS", ""),
            "salary": p.get("SAL", 0),
            "projected": p.get("PP", 0) or 0,
            "actual_fp": p.get("PS", 0) or 0,
            "proj_ownership": own_map.get(p["Id"], 0),
            "floor": p.get("Floor", 0) or 0,
            "ceiling": p.get("Ceil", 0) or 0,
            "ppg": p.get("PPG", 0) or 0,
            "vegas_implied": p.get("OppTotal", 0) or 0,
            "game": p.get("GI", ""),
            "status": p.get("STAT", 0),
        })

    meta = {
        "period_date": period_date,
        "slate_name": "Main",
        "games": games,
        "player_count": len(rows),
    }
    return rows, meta


def store_period(db, period_id, rows, meta):
    if not rows:
        return 0
    stored = 0
    for r in rows:
        try:
            db.execute("""
                INSERT OR REPLACE INTO backtest
                (period_date, period_id, slate_name, name, team, position, salary,
                 projected, actual_fp, proj_ownership, floor, ceiling, ppg,
                 vegas_implied, game, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                r["period_date"], period_id, meta["slate_name"],
                r["name"], r["team"], r["position"], r["salary"],
                r["projected"], r["actual_fp"], r["proj_ownership"],
                r["floor"], r["ceiling"], r["ppg"],
                r["vegas_implied"], r["game"], r["status"],
            ))
            stored += 1
        except sqlite3.Error as e:
            pass
    db.execute("""
        INSERT OR REPLACE INTO scrape_log (period_id, period_date, player_count, slate_name, games, scraped_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (period_id, meta["period_date"], stored, meta["slate_name"], meta["games"],
          datetime.now().isoformat()))
    db.commit()
    return stored


def show_status(db):
    total = db.execute("SELECT COUNT(*) FROM backtest").fetchone()[0]
    days = db.execute("SELECT COUNT(DISTINCT period_date) FROM backtest").fetchone()[0]
    with_actuals = db.execute("SELECT COUNT(*) FROM backtest WHERE actual_fp > 0").fetchone()[0]

    print(f"\n{'='*50}")
    print(f"BACKTEST DATABASE STATUS")
    print(f"{'='*50}")

    rows = db.execute("""
        SELECT period_date, period_id, COUNT(*) as players,
               SUM(CASE WHEN actual_fp > 0 THEN 1 ELSE 0 END) as with_actuals
        FROM backtest GROUP BY period_date ORDER BY period_date DESC LIMIT 20
    """).fetchall()
    for r in rows:
        print(f"  {r[0]} (PID {r[1]}): {r[2]:>3d} players ({r[3]} with actuals)")
    if days > 20:
        print(f"  ... and {days - 20} more days")

    print(f"\nTOTAL: {total} records / {days} days ({with_actuals} with actual scores)")

    err = db.execute("""
        SELECT AVG(ABS(projected - actual_fp))
        FROM backtest WHERE projected > 0 AND actual_fp > 0
    """).fetchone()[0]
    if err:
        print(f"Avg projection error: {err:.1f} FP")

    scraped = db.execute("SELECT COUNT(*) FROM scrape_log").fetchone()[0]
    print(f"Periods scraped: {scraped} / {PERIOD_MAX - PERIOD_MIN + 1}")


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=int, default=PERIOD_MIN)
    parser.add_argument("--end", type=int, default=PERIOD_MAX)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--batch", type=int, default=0)
    parser.add_argument("--delay", type=float, default=REQUEST_DELAY)
    args = parser.parse_args()

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = init_db()

    if args.status:
        show_status(db)
        return

    scraped = get_scraped_periods(db) if not args.force else set()
    to_scrape = [pid for pid in range(args.start, args.end + 1) if pid not in scraped]
    if args.batch > 0:
        to_scrape = to_scrape[:args.batch]

    if not to_scrape:
        print("All periods already scraped!")
        show_status(db)
        return

    print(f"Scraping {len(to_scrape)} periods (PID {to_scrape[0]}-{to_scrape[-1]})")
    print(f"Delay: {args.delay}s | ETA: ~{len(to_scrape) * args.delay / 60:.0f} min")

    success = 0
    failed = 0
    empty = 0
    total_players = 0

    for i, pid in enumerate(to_scrape):
        pct = (i + 1) / len(to_scrape) * 100
        sys.stdout.write(f"\r[{i+1}/{len(to_scrape)} {pct:.0f}%] PID {pid}...")
        sys.stdout.flush()

        data = fetch_period(pid)
        if data is None:
            failed += 1
            sys.stdout.write(" FAILED")
            continue

        rows, meta = parse_period(data, pid)
        if not rows:
            empty += 1
            db.execute("""
                INSERT OR REPLACE INTO scrape_log (period_id, period_date, player_count, slate_name, games, scraped_at)
                VALUES (?, ?, 0, 'empty', 0, ?)
            """, (pid, "", datetime.now().isoformat()))
            db.commit()
            sys.stdout.write(" empty")
            continue

        stored = store_period(db, pid, rows, meta)
        total_players += stored
        success += 1
        sys.stdout.write(f" {meta['period_date']} | {stored} players | {meta['games']}g")

        if i < len(to_scrape) - 1:
            time.sleep(args.delay)

    print(f"\n\n{'='*50}")
    print(f"SCRAPE COMPLETE")
    print(f"{'='*50}")
    print(f"Success: {success} | Empty: {empty} | Failed: {failed}")
    print(f"Total players stored: {total_players}")
    show_status(db)


if __name__ == "__main__":
    main()
