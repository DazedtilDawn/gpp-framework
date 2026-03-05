#!/usr/bin/env python3
"""LineStar V2 Scraper — parses SalaryContainerJson + Ownership data.

Usage:
    python3 linestar_v2_scraper.py --db data/stats/linestar_v2.db
    python3 linestar_v2_scraper.py --db data/stats/linestar_v2.db --period 2518
    python3 linestar_v2_scraper.py --db data/stats/linestar_v2.db --backfill 2182 2518
"""
import argparse, json, sqlite3, sys, time, urllib.request
from pathlib import Path

API_URL = ("https://www.linestarapp.com/DesktopModules/DailyFantasyApi/API/Fantasy/"
           "GetSalariesV5?periodId={pid}&site=1&sport=2")
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

def init_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS linestar_players (
            period_id INTEGER, period_date TEXT, salary_id INTEGER, player_id INTEGER,
            name TEXT, team TEXT, opp_team TEXT, position TEXT, salary INTEGER,
            ppg REAL, floor REAL, ceiling REAL, confidence INTEGER, opp_rank INTEGER,
            agg_proj REAL, game_info TEXT, status INTEGER, notes_json TEXT,
            scraped_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (period_id, salary_id)
        );
        CREATE TABLE IF NOT EXISTS linestar_ownership_projected (
            period_id INTEGER, slate_id INTEGER, slate_name TEXT,
            salary_id INTEGER, player_id INTEGER, owned_pct REAL,
            scraped_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (period_id, slate_id, salary_id)
        );
        CREATE TABLE IF NOT EXISTS linestar_ownership_actual (
            period_id INTEGER, contest_id INTEGER, contest_name TEXT,
            entry_fee REAL, entry_count INTEGER, salary_id INTEGER,
            player_id INTEGER, owned_pct REAL,
            scraped_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (period_id, contest_id, salary_id)
        );
        CREATE TABLE IF NOT EXISTS linestar_slates (
            period_id INTEGER, slate_id INTEGER, slate_name TEXT,
            games INTEGER, players INTEGER, salary_cap INTEGER, mode INTEGER,
            scraped_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (period_id, slate_id)
        );
        CREATE INDEX IF NOT EXISTS idx_lp_name ON linestar_players(name);
        CREATE INDEX IF NOT EXISTS idx_lp_date ON linestar_players(period_date);
        CREATE INDEX IF NOT EXISTS idx_lop_slate ON linestar_ownership_projected(slate_id);
    """)
    conn.commit()
    return conn

def fetch_period(pid):
    url = API_URL.format(pid=pid)
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        return json.loads(resp.read())
    except Exception as e:
        print(f"  Period {pid}: fetch error - {e}")
        return None

def parse_and_store(conn, pid, data):
    stats = {"players": 0, "proj_own": 0, "actual_own": 0, "slates": 0}
    scj_raw = data.get("SalaryContainerJson", "")
    if not scj_raw or not isinstance(scj_raw, str) or len(scj_raw) < 50:
        return stats
    try:
        scj = json.loads(scj_raw)
    except json.JSONDecodeError:
        return stats

    period_info = scj.get("Period", {})
    period_name = period_info.get("Name", "")

    # Players
    sals = scj.get("Salaries", [])
    rows = []
    for s in sals:
        rows.append((pid, period_name, s.get("Id",0), s.get("PID",0), s.get("Name",""),
            s.get("PTEAM",""), s.get("OTEAM",""), s.get("POS",""), s.get("SAL",0),
            s.get("PPG",0), s.get("Floor",0), s.get("Ceil",0), s.get("Conf",0),
            s.get("OppRank",0), s.get("AggProj",0), s.get("GI",""), s.get("STAT",0),
            json.dumps(s.get("Notes","")) if s.get("Notes") else ""))
    if rows:
        conn.executemany("INSERT OR REPLACE INTO linestar_players "
            "(period_id,period_date,salary_id,player_id,name,team,opp_team,position,"
            "salary,ppg,floor,ceiling,confidence,opp_rank,agg_proj,game_info,status,notes_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        stats["players"] = len(rows)

    # Slates
    slates = scj.get("Slates", [])
    slate_map = {}
    srows = []
    for sl in slates:
        sid = sl.get("Id",0)
        sname = sl.get("SlateName","") or str(sl.get("Mode",""))
        slate_map[str(sid)] = sname
        srows.append((pid, sid, sname, sl.get("Games",0), sl.get("Players",0),
                       sl.get("SalaryCap",50000), sl.get("Mode",0)))
    if srows:
        conn.executemany("INSERT OR REPLACE INTO linestar_slates "
            "(period_id,slate_id,slate_name,games,players,salary_cap,mode) "
            "VALUES (?,?,?,?,?,?,?)", srows)
        stats["slates"] = len(srows)

    # Projected Ownership
    own = data.get("Ownership", {})
    proj = own.get("Projected", {})
    prows = []
    for slate_id_str, records in proj.items():
        if not isinstance(records, list): continue
        sname = slate_map.get(slate_id_str, "")
        for r in records:
            prows.append((pid, int(slate_id_str), sname, r.get("SalaryId",0),
                          r.get("PlayerId",0), r.get("Owned",0)))
    if prows:
        conn.executemany("INSERT OR REPLACE INTO linestar_ownership_projected "
            "(period_id,slate_id,slate_name,salary_id,player_id,owned_pct) "
            "VALUES (?,?,?,?,?,?)", prows)
        stats["proj_own"] = len(prows)

    # Actual Ownership
    contests = own.get("ContestResults", [])
    arows = []
    for cr in contests:
        c = cr.get("Contest", {})
        cid = c.get("ContestId",0) or c.get("Id",0)
        for o in cr.get("OwnershipData", []):
            arows.append((pid, cid, c.get("ContestName",""), c.get("EntryFee",0),
                          c.get("EntryCount",0), o.get("SalaryId",0),
                          o.get("PlayerId",0), o.get("Owned",0)))
    if arows:
        conn.executemany("INSERT OR REPLACE INTO linestar_ownership_actual "
            "(period_id,contest_id,contest_name,entry_fee,entry_count,"
            "salary_id,player_id,owned_pct) VALUES (?,?,?,?,?,?,?,?)", arows)
        stats["actual_own"] = len(arows)

    conn.commit()
    return stats

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--period", type=int)
    ap.add_argument("--backfill", nargs=2, type=int, metavar=("START","END"))
    ap.add_argument("--delay", type=float, default=0.5)
    args = ap.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)

    if args.period:
        print(f"Scraping period {args.period}...")
        s = parse_and_store(conn, args.period, fetch_period(args.period) or {})
        print(f"  {s['players']} players, {s['proj_own']} proj own, {s['actual_own']} actual own")
    elif args.backfill:
        start, end = args.backfill
        totals = {"players":0, "proj_own":0, "actual_own":0, "slates":0}
        empty = 0
        for pid in range(start, end+1):
            data = fetch_period(pid)
            if data is None:
                empty += 1
                continue
            s = parse_and_store(conn, pid, data)
            for k in totals: totals[k] += s[k]
            if s["players"] > 0:
                empty = 0
                if pid % 20 == 0 or s["players"] > 0:
                    print(f"  {pid}: {s['players']} pl, {s['proj_own']} proj, {s['actual_own']} actual")
            else:
                empty += 1
            if empty > 20:
                print(f"  Stopping: {empty} consecutive empty")
                break
            time.sleep(args.delay)
        print(f"\n=== BACKFILL COMPLETE ===")
        print(f"  Players:    {totals['players']:,}")
        print(f"  Proj Own:   {totals['proj_own']:,}")
        print(f"  Actual Own: {totals['actual_own']:,}")
        print(f"  Slates:     {totals['slates']:,}")
    conn.close()

if __name__ == "__main__":
    main()
