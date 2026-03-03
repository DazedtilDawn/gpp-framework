#!/usr/bin/env python3
"""Slate coverage validator — ensures every player on tonight's slate
is matched in our backtest/PAC/cascade databases.

Run standalone:  python3 slate_validator.py <csv_path>
Or integrated:   called by gpp_auto.py at Phase 0 before load_and_validate()

Outputs:
  - Coverage report (matched/unmatched/diacritics/suffix)
  - Auto-registers new players in player_aliases table
  - Returns list of unresolved names for manual review
"""

import sqlite3
import unicodedata
import csv
import sys
import json
from pathlib import Path
from collections import defaultdict
from difflib import SequenceMatcher

DB_PATH = Path(__file__).parent.parent / "data" / "stats"
BACKTEST_DB = DB_PATH / "backtest.db"
STATS_DB = DB_PATH / "nba_stats.db"

def normalize_name(name: str) -> str:
    """Strip diacritics: Jokić → Jokic"""
    nfkd = unicodedata.normalize('NFKD', name)
    return ''.join(c for c in nfkd if not unicodedata.combining(c))

def strip_suffix(name: str) -> str:
    """Remove Jr./III/II/IV suffixes"""
    for suf in [' Jr.', ' Jr', ' IV', ' III', ' II']:
        if name.endswith(suf):
            return name[:-len(suf)].strip()
    return name

def fuzzy_match(name: str, candidates: list, threshold: float = 0.85) -> str | None:
    """Find best fuzzy match above threshold"""
    best_score = 0
    best_match = None
    name_lower = name.lower()
    for candidate in candidates:
        score = SequenceMatcher(None, name_lower, candidate.lower()).ratio()
        if score > best_score and score >= threshold:
            best_score = score
            best_match = candidate
    return best_match

def init_aliases_db():
    """Create player_aliases table in nba_stats.db if it doesn't exist"""
    db = sqlite3.connect(str(STATS_DB))
    db.execute("""
        CREATE TABLE IF NOT EXISTS player_aliases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_name TEXT NOT NULL,
            alias TEXT NOT NULL UNIQUE,
            source TEXT DEFAULT 'auto',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_alias ON player_aliases(alias)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_canonical ON player_aliases(canonical_name)
    """)
    db.commit()
    return db

def load_known_names():
    """Load all known player names from backtest + PAC + cascade"""
    bt_db = sqlite3.connect(str(BACKTEST_DB))
    
    names = set()
    # Backtest names
    for r in bt_db.execute("SELECT DISTINCT name FROM backtest").fetchall():
        names.add(r[0])
    # PAC names  
    for r in bt_db.execute("SELECT DISTINCT player_name FROM pac_data").fetchall():
        names.add(r[0])
    # Cascade names
    for r in bt_db.execute("SELECT DISTINCT star FROM injury_cascade UNION SELECT DISTINCT teammate FROM injury_cascade").fetchall():
        names.add(r[0])
    
    bt_db.close()
    return names

def load_aliases():
    """Load existing aliases from nba_stats.db"""
    db = sqlite3.connect(str(STATS_DB))
    aliases = {}
    try:
        for alias, canonical in db.execute("SELECT alias, canonical_name FROM player_aliases").fetchall():
            aliases[alias] = canonical
            aliases[normalize_name(alias)] = canonical
    except sqlite3.OperationalError:
        pass  # table doesn't exist yet
    db.close()
    return aliases

def resolve_player(name: str, known_names: set, aliases: dict) -> dict:
    """Resolve a player name through multiple strategies.
    
    Returns: {
        'input': original name,
        'resolved': canonical name or None,
        'method': 'exact'|'alias'|'normalize'|'suffix'|'fuzzy'|'unresolved',
        'confidence': float 0-1
    }
    """
    # 1. Exact match
    if name in known_names:
        return {'input': name, 'resolved': name, 'method': 'exact', 'confidence': 1.0}
    
    # 2. Alias lookup
    if name in aliases:
        return {'input': name, 'resolved': aliases[name], 'method': 'alias', 'confidence': 1.0}
    
    # 3. Normalize (strip diacritics)
    norm = normalize_name(name)
    norm_lookup = {normalize_name(n): n for n in known_names}
    if norm in norm_lookup:
        return {'input': name, 'resolved': norm_lookup[norm], 'method': 'normalize', 'confidence': 0.99}
    
    # 4. Suffix variation (Jr./III/II)
    stripped = strip_suffix(name)
    if stripped != name:
        if stripped in known_names:
            return {'input': name, 'resolved': stripped, 'method': 'suffix', 'confidence': 0.95}
        stripped_norm = normalize_name(stripped)
        if stripped_norm in norm_lookup:
            return {'input': name, 'resolved': norm_lookup[stripped_norm], 'method': 'suffix+normalize', 'confidence': 0.94}
    
    # Also try ADDING suffixes
    for suf in [' Jr.', ' Jr', ' III', ' II']:
        with_suf = name + suf
        if with_suf in known_names:
            return {'input': name, 'resolved': with_suf, 'method': 'suffix_add', 'confidence': 0.93}
        with_suf_norm = normalize_name(with_suf)
        if with_suf_norm in norm_lookup:
            return {'input': name, 'resolved': norm_lookup[with_suf_norm], 'method': 'suffix_add+normalize', 'confidence': 0.92}
    
    # 5. Fuzzy match (last resort)
    fuzzy = fuzzy_match(name, list(known_names))
    if fuzzy:
        return {'input': name, 'resolved': fuzzy, 'method': 'fuzzy', 'confidence': 0.85}
    
    return {'input': name, 'resolved': None, 'method': 'unresolved', 'confidence': 0.0}

def auto_register_alias(db, alias: str, canonical: str, source: str = 'auto'):
    """Register a new alias mapping"""
    try:
        db.execute(
            "INSERT OR IGNORE INTO player_aliases (canonical_name, alias, source) VALUES (?, ?, ?)",
            (canonical, alias, source)
        )
        db.commit()
    except sqlite3.IntegrityError:
        pass

def validate_slate(csv_path: str, verbose: bool = True) -> dict:
    """Main entry point: validate all players on a slate.
    
    Returns coverage report dict.
    """
    # Load slate
    players = []
    with open(csv_path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            players.append({
                'name': row['Name'],
                'team': row.get('Team', ''),
                'salary': int(row.get('Salary', 0)),
                'projected': float(row.get('Projected', 0)),
            })
    
    known_names = load_known_names()
    aliases = load_aliases()
    alias_db = init_aliases_db()
    
    results = {
        'total': len(players),
        'exact': [], 'alias': [], 'normalize': [], 'suffix': [],
        'fuzzy': [], 'unresolved': [], 'new_aliases': []
    }
    
    if verbose:
        print("\n=== PHASE 0: Slate Coverage Validator ===")
    
    for p in players:
        res = resolve_player(p['name'], known_names, aliases)
        method = res['method'].split('+')[0]  # group normalize variants
        
        if method in ('exact', 'alias'):
            results.get(method, results['exact']).append(res)
        elif 'normalize' in res['method'] or 'suffix' in res['method']:
            bucket = 'normalize' if 'normalize' in res['method'] else 'suffix'
            results[bucket].append(res)
            # Auto-register this alias
            if res['resolved']:
                auto_register_alias(alias_db, p['name'], res['resolved'], f'auto_{res["method"]}')
                results['new_aliases'].append(f"{p['name']} → {res['resolved']}")
        elif method == 'fuzzy':
            results['fuzzy'].append(res)
            if res['resolved']:
                auto_register_alias(alias_db, p['name'], res['resolved'], 'auto_fuzzy')
                results['new_aliases'].append(f"{p['name']} ~→ {res['resolved']}")
        else:
            results['unresolved'].append({**res, 'team': p['team'], 'salary': p['salary']})
    
    alias_db.close()
    
    if verbose:
        matched = results['total'] - len(results['unresolved'])
        pct = 100 * matched / results['total'] if results['total'] else 0
        print(f"  Players: {results['total']} | Matched: {matched} ({pct:.1f}%)")
        print(f"  Exact: {len(results['exact'])} | Alias: {len(results['alias'])} | "
              f"Normalize: {len(results['normalize'])} | Suffix: {len(results['suffix'])} | "
              f"Fuzzy: {len(results['fuzzy'])}")
        
        if results['new_aliases']:
            print(f"  📝 Auto-registered {len(results['new_aliases'])} new aliases:")
            for a in results['new_aliases']:
                print(f"     {a}")
        
        if results['unresolved']:
            print(f"  ❌ Unresolved ({len(results['unresolved'])}):")
            for u in results['unresolved']:
                print(f"     {u['input']} ({u['team']}) ${u['salary']:,}")
        elif verbose:
            print(f"  ✅ 100% coverage — all players matched!")
    
    return results

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Usage: python3 slate_validator.py <csv_path>")
        sys.exit(1)
    
    results = validate_slate(sys.argv[1])
    
    if results['unresolved']:
        print(f"\n⚠️  {len(results['unresolved'])} players unresolved — add manually or check data sources")
        sys.exit(1)
    else:
        sys.exit(0)
