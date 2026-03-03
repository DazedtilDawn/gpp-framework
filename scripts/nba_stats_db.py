#!/usr/bin/env python3
"""Initialize the local NBA stats SQLite database."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
DB_PATH = ROOT_DIR / "data" / "stats" / "nba_stats.db"


def _sqlite_access_denied(exc: Exception) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "access permission denied" in str(exc).lower()


def _can_use_path_with_sqlite(db_path: Path) -> bool:
    try:
        with sqlite3.connect(db_path) as conn:
            conn.execute("SELECT 1;")
        return True
    except Exception as exc:  # noqa: BLE001 - needs to handle sqlite operational variants
        if _sqlite_access_denied(exc):
            return False
        raise


def prepare_working_db_path(db_path: Path) -> tuple[Path, bool]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if _can_use_path_with_sqlite(db_path):
        return db_path, False

    working_path = Path(tempfile.gettempdir()) / f"{db_path.stem}.working.db"
    if db_path.exists() and db_path.stat().st_size > 0:
        shutil.copy2(db_path, working_path)
    elif working_path.exists():
        working_path.unlink()
    return working_path, True


def sync_working_db(working_path: Path, db_path: Path, using_working_copy: bool) -> None:
    if using_working_copy:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(working_path, db_path)


def initialize_db(db_path: Path) -> tuple[Path, bool]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    working_path, using_working_copy = prepare_working_db_path(db_path)

    with sqlite3.connect(working_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        cursor = conn.cursor()

        cursor.executescript(
            """
            CREATE TABLE IF NOT EXISTS players (
                player_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL,
                team_abbr TEXT,
                position TEXT,
                jersey_number TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_updated TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS game_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_id INTEGER NOT NULL,
                game_id TEXT NOT NULL,
                game_date TEXT NOT NULL,
                team_abbr TEXT,
                opponent TEXT,
                home_away TEXT,
                minutes REAL,
                pts INTEGER,
                reb INTEGER,
                ast INTEGER,
                stl INTEGER,
                blk INTEGER,
                tov INTEGER,
                fg_made INTEGER,
                fg_att INTEGER,
                fg3_made INTEGER,
                fg3_att INTEGER,
                ft_made INTEGER,
                ft_att INTEGER,
                dk_fpts REAL,
                plus_minus REAL,
                FOREIGN KEY (player_id) REFERENCES players (player_id)
            );

            CREATE TABLE IF NOT EXISTS teams (
                team_abbr TEXT PRIMARY KEY,
                team_name TEXT NOT NULL,
                pace REAL,
                off_rating REAL,
                def_rating REAL,
                net_rating REAL,
                last_updated TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_id INTEGER NOT NULL,
                transaction_date TEXT NOT NULL,
                from_team TEXT,
                to_team TEXT,
                transaction_type TEXT,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS contest_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contest_date TEXT NOT NULL,
                slate_type TEXT,
                contest_name TEXT,
                entry_fee REAL,
                field_size INTEGER,
                our_rank INTEGER,
                our_points REAL,
                winning_points REAL,
                cash_line_points REAL,
                our_lineup JSON,
                winning_lineup JSON,
                notes TEXT
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_game_logs_player_game
            ON game_logs(player_id, game_id);

            CREATE INDEX IF NOT EXISTS idx_game_logs_date ON game_logs(game_date);
            CREATE INDEX IF NOT EXISTS idx_game_logs_team ON game_logs(team_abbr);
            CREATE INDEX IF NOT EXISTS idx_players_name ON players(full_name);
            CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(transaction_date);
            """
        )
        conn.commit()

    sync_working_db(working_path, db_path, using_working_copy)
    return working_path, using_working_copy


def main() -> None:
    _, using_working_copy = initialize_db(DB_PATH)
    if using_working_copy:
        print(f"Database initialized via working copy and synced: {DB_PATH}")
    else:
        print(f"Database initialized: {DB_PATH}")


if __name__ == "__main__":
    main()
