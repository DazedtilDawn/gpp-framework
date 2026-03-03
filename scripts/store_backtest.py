#!/usr/bin/env python3
"""Store backtest CSV data into SQLite database."""
import sqlite3
import csv
import sys
import os

DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'data', 'stats', 'backtest.db')

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('''CREATE TABLE IF NOT EXISTS backtest (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        period_date TEXT,
        period_id INTEGER,
        slate_name TEXT,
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
    )''')
    conn.commit()
    return conn

def store_csv(csv_path, period_date, period_id, slate_name='Main'):
    conn = init_db()
    count = 0
    with open(csv_path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                conn.execute('''INSERT OR REPLACE INTO backtest 
                    (period_date, period_id, slate_name, name, team, position, 
                     salary, projected, actual_fp, proj_ownership, floor, ceiling, 
                     ppg, vegas_implied, game, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (period_date, period_id, slate_name,
                     row['Name'], row['Team'], row['Position'],
                     int(row['Salary']), float(row['Projected']), float(row['Actual']),
                     float(row['ProjOwn']), float(row['Floor']), float(row['Ceiling']),
                     float(row['PPG']), float(row.get('Vegas', 0)),
                     row['Game'], int(row.get('Status', 1))))
                count += 1
            except Exception as e:
                print(f"  Skip {row.get('Name','?')}: {e}")
    conn.commit()
    conn.close()
    return count

if __name__ == '__main__':
    if len(sys.argv) < 4:
        print("Usage: store_backtest.py <csv> <date> <period_id> [slate_name]")
        sys.exit(1)
    csv_path, date, pid = sys.argv[1], sys.argv[2], int(sys.argv[3])
    slate = sys.argv[4] if len(sys.argv) > 4 else 'Main'
    n = store_csv(csv_path, date, pid, slate)
    print(f"Stored {n} records for {date} ({slate})")
