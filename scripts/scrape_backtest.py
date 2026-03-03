#!/usr/bin/env python3
"""
LineStar Historical Backtest Scraper
Meant to be driven by browser automation - this handles the DB side.
Feed it JSON blobs from the browser extract.

Usage:
  echo '{"date":"2026-03-01","pid":2515,"rows":[[...]]}' | python3 scrape_backtest.py
  python3 scrape_backtest.py --status
  python3 scrape_backtest.py --missing  (show periods not yet scraped)
"""
import sqlite3, json, sys, os

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'stats', 'backtest.db')

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''CREATE TABLE IF NOT EXISTS backtest (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        period_date TEXT, period_id INTEGER, slate_name TEXT,
        name TEXT, team TEXT, position TEXT, salary INTEGER,
        projected REAL, actual_fp REAL, proj_ownership REAL,
        floor REAL, ceiling REAL, ppg REAL, vegas_implied REAL,
        game TEXT, status INTEGER,
        UNIQUE(period_date, name, slate_name)
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS scrape_log (
        period_id INTEGER PRIMARY KEY,
        period_date TEXT,
        player_count INTEGER,
        actual_count INTEGER,
        game_count INTEGER,
        scraped_at TEXT DEFAULT (datetime('now'))
    )''')
    return conn

def store_period(data):
    """Store a period's data. data = {date, pid, rows: [[name,team,pos,sal,proj,actual,own,floor,ceil,ppg,vegas,game,status]]}"""
    conn = get_conn()
    date = data['date']
    pid = data['pid']
    rows = data['rows']
    
    count = 0
    actual_count = 0
    games = set()
    for r in rows:
        try:
            conn.execute('''INSERT OR REPLACE INTO backtest 
                (period_date,period_id,slate_name,name,team,position,salary,
                 projected,actual_fp,proj_ownership,floor,ceiling,ppg,vegas_implied,game,status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (date, pid, 'Main', r[0],r[1],r[2],r[3],r[4],r[5],r[6],
                 r[7],r[8],r[9],float(r[10]),r[11],r[12]))
            count += 1
            if r[5] and r[5] > 0: actual_count += 1
            if r[11]: games.add(r[11])
        except Exception as e:
            print(f"  Skip {r[0]}: {e}", file=sys.stderr)
    
    conn.execute('''INSERT OR REPLACE INTO scrape_log 
        (period_id, period_date, player_count, actual_count, game_count)
        VALUES (?,?,?,?,?)''', (pid, date, count, actual_count, len(games)))
    conn.commit()
    conn.close()
    return count, actual_count, len(games)

def show_status():
    conn = get_conn()
    dates = conn.execute('''SELECT period_date, COUNT(*), SUM(CASE WHEN actual_fp > 0 THEN 1 ELSE 0 END)
        FROM backtest GROUP BY period_date ORDER BY period_date DESC''').fetchall()
    total = 0
    for d in dates:
        total += d[1]
        print(f'{d[0]}: {d[1]} players ({d[2]} with actuals)')
    print(f'\nTOTAL: {total} records / {len(dates)} days')
    
    avg_err = conn.execute('SELECT AVG(ABS(actual_fp - projected)) FROM backtest WHERE projected > 5 AND actual_fp > 0').fetchone()[0]
    if avg_err:
        print(f'Avg projection error: {avg_err:.1f} FP')
    conn.close()

if __name__ == '__main__':
    if '--status' in sys.argv:
        show_status()
    elif '--missing' in sys.argv:
        conn = get_conn()
        scraped = set(r[0] for r in conn.execute('SELECT period_id FROM scrape_log').fetchall())
        print(f'Scraped {len(scraped)} periods so far')
        print(f'IDs: {sorted(scraped)}')
        conn.close()
    else:
        data = json.load(sys.stdin)
        count, actuals, games = store_period(data)
        print(f'Stored {count} players ({actuals} with actuals, {games} games) for {data["date"]}')
