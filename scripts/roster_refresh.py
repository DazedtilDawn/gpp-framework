#!/usr/bin/env python3
"""NBA roster refresh — pulls current active players from nba_api
and updates nba_stats.db players table + auto-discovers new aliases.

Run before each slate to catch trades, callups, 10-day contracts.
Integrated into Phase 0 of gpp_auto.py pipeline.
"""

import sqlite3
import unicodedata
import sys
import time
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "stats" / "nba_stats.db"

def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize('NFKD', name)
    return ''.join(c for c in nfkd if not unicodedata.combining(c))

def refresh_rosters(verbose: bool = True) -> dict:
    """Pull current NBA rosters and update local DB.
    
    Returns: {'new_players': int, 'updated': int, 'new_aliases': int, 'total_active': int}
    """
    from nba_api.stats.endpoints import commonallplayers
    
    if verbose:
        print("  🔄 Refreshing NBA rosters from nba_api...")
    
    start = time.time()
    
    try:
        result = commonallplayers.CommonAllPlayers(
            is_only_current_season=1,
            league_id='00',
            season='2025-26',
            timeout=30
        )
        df = result.get_data_frames()[0]
    except Exception as e:
        if verbose:
            print(f"  ⚠️  nba_api fetch failed: {e} — using cached data")
        return {'new_players': 0, 'updated': 0, 'new_aliases': 0, 'total_active': 0, 'error': str(e)}
    
    db = sqlite3.connect(str(DB_PATH))
    
    # Ensure tables exist
    db.execute("""
        CREATE TABLE IF NOT EXISTS players (
            person_id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            first_name TEXT,
            last_name TEXT,
            team TEXT,
            roster_status INTEGER,
            from_year INTEGER,
            to_year INTEGER,
            player_code TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS player_aliases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_name TEXT NOT NULL,
            alias TEXT NOT NULL UNIQUE,
            source TEXT DEFAULT 'auto',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_alias ON player_aliases(alias)")
    
    # Get existing players for diff
    existing = set(r[0] for r in db.execute("SELECT person_id FROM players").fetchall())
    existing_aliases = set(r[0] for r in db.execute("SELECT alias FROM player_aliases").fetchall())
    
    new_players = 0
    updated = 0
    new_aliases = 0
    
    for _, row in df.iterrows():
        pid = int(row['PERSON_ID'])
        name = str(row['DISPLAY_FIRST_LAST'])
        team = str(row.get('TEAM_ABBREVIATION', ''))
        status = int(row.get('ROSTERSTATUS', 0))
        name_parts = name.split(' ', 1)
        first = name_parts[0] if name_parts else ''
        last = name_parts[1] if len(name_parts) > 1 else ''
        
        if pid in existing:
            # Update team/status (catches trades, signings)
            db.execute("""
                UPDATE players SET team=?, roster_status=?, updated_at=CURRENT_TIMESTAMP
                WHERE person_id=? AND (team != ? OR roster_status != ?)
            """, (team, status, pid, team, status))
            updated += 1
        else:
            db.execute("""
                INSERT INTO players 
                (person_id, full_name, first_name, last_name, team, roster_status, 
                 from_year, to_year, player_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (pid, name, first, last, team, status,
                  int(row.get('FROM_YEAR', 0)), int(row.get('TO_YEAR', 0)),
                  str(row.get('PLAYERCODE', ''))))
            new_players += 1
        
        # Auto-register aliases for any name not already in alias table
        norm = normalize_name(name)
        for alias, source in [(name, 'nba_api'), (norm, 'nba_api_norm')]:
            if alias not in existing_aliases:
                try:
                    db.execute(
                        "INSERT OR IGNORE INTO player_aliases (canonical_name, alias, source) VALUES (?, ?, ?)",
                        (name, alias, source))
                    new_aliases += 1
                    existing_aliases.add(alias)
                except sqlite3.IntegrityError:
                    pass
    
    db.commit()
    
    total_active = db.execute("SELECT COUNT(*) FROM players WHERE roster_status=1").fetchone()[0]
    elapsed = time.time() - start
    
    if verbose:
        parts = []
        if new_players:
            parts.append(f"{new_players} new players")
        if new_aliases:
            parts.append(f"{new_aliases} new aliases")
        parts.append(f"{total_active} active")
        print(f"  ✅ Roster refresh done ({elapsed:.1f}s): {', '.join(parts)}")
    
    db.close()
    return {'new_players': new_players, 'updated': updated, 'new_aliases': new_aliases, 'total_active': total_active}


if __name__ == '__main__':
    result = refresh_rosters(verbose=True)
    if result.get('error'):
        sys.exit(1)
