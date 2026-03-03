#!/usr/bin/env python3
"""Quick CLI queries for the local NBA stats database."""

from __future__ import annotations

import argparse
import re
import sqlite3
import tempfile
from pathlib import Path
import shutil

from nba_stats_db import DB_PATH


def _sqlite_access_denied(exc: Exception) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "access permission denied" in str(exc).lower()


def connect_db(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}")
    try:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1;")
        return conn
    except Exception as exc:  # noqa: BLE001 - fallback for sandbox sqlite restrictions
        if not _sqlite_access_denied(exc):
            raise
        temp_path = Path(tempfile.gettempdir()) / f"{path.stem}.query.db"
        shutil.copy2(path, temp_path)
        conn = sqlite3.connect(temp_path)
        conn.row_factory = sqlite3.Row
        return conn


def print_player(conn: sqlite3.Connection, name: str) -> None:
    players = conn.execute(
        """
        SELECT *
        FROM players
        WHERE full_name LIKE ?
        ORDER BY CASE WHEN lower(full_name) = lower(?) THEN 0 ELSE 1 END, is_active DESC, full_name ASC
        LIMIT 5
        """,
        (f"%{name}%", name),
    ).fetchall()

    if not players:
        print(f'No player found for "{name}".')
        return

    player = players[0]
    if len(players) > 1:
        alternates = ", ".join(row["full_name"] for row in players[1:])
        print(f'Using "{player["full_name"]}". Other matches: {alternates}')

    print(f'Player: {player["full_name"]} (ID: {player["player_id"]})')
    print(f'Team: {player["team_abbr"] or "FA"} | Position: {player["position"] or "-"} | Jersey: {player["jersey_number"] or "-"}')
    print(f'Active: {bool(player["is_active"])} | Updated: {player["last_updated"]}')

    logs = conn.execute(
        """
        SELECT game_date, opponent, home_away, minutes, pts, reb, ast, stl, blk, tov, dk_fpts
        FROM game_logs
        WHERE player_id = ?
        ORDER BY game_date DESC
        LIMIT 10
        """,
        (player["player_id"],),
    ).fetchall()

    if not logs:
        print("No game logs available.")
        return

    print("")
    print("L10 Game Logs:")
    print("Date       Opp  H/A   MIN   PTS REB AST STL BLK TOV   DK")
    for row in logs:
        print(
            f'{row["game_date"]:<10} {row["opponent"] or "-":<4} {row["home_away"] or "-":<4} '
            f'{(row["minutes"] or 0):>5.1f} {(row["pts"] or 0):>4} {(row["reb"] or 0):>3} '
            f'{(row["ast"] or 0):>3} {(row["stl"] or 0):>3} {(row["blk"] or 0):>3} {(row["tov"] or 0):>3} '
            f'{(row["dk_fpts"] or 0):>6.2f}'
        )

    avg = conn.execute(
        """
        SELECT
            AVG(pts) AS avg_pts,
            AVG(reb) AS avg_reb,
            AVG(ast) AS avg_ast,
            AVG(dk_fpts) AS avg_dk
        FROM (
            SELECT pts, reb, ast, dk_fpts
            FROM game_logs
            WHERE player_id = ?
            ORDER BY game_date DESC
            LIMIT 10
        )
        """,
        (player["player_id"],),
    ).fetchone()

    print("")
    print(
        "L10 Averages: "
        f'PTS {avg["avg_pts"] or 0:.2f} | REB {avg["avg_reb"] or 0:.2f} | '
        f'AST {avg["avg_ast"] or 0:.2f} | DK {avg["avg_dk"] or 0:.2f}'
    )


def print_team(conn: sqlite3.Connection, team_abbr: str) -> None:
    team = team_abbr.upper()
    team_row = conn.execute("SELECT * FROM teams WHERE team_abbr = ?", (team,)).fetchone()
    if not team_row:
        print(f"No team ratings found for {team}.")
    else:
        print(
            f'{team_row["team_name"]} ({team_row["team_abbr"]}) | '
            f'PACE {team_row["pace"] if team_row["pace"] is not None else "N/A"} | '
            f'OFF {team_row["off_rating"] if team_row["off_rating"] is not None else "N/A"} | '
            f'DEF {team_row["def_rating"] if team_row["def_rating"] is not None else "N/A"} | '
            f'NET {team_row["net_rating"] if team_row["net_rating"] is not None else "N/A"}'
        )
        print(f'Updated: {team_row["last_updated"]}')

    roster = conn.execute(
        """
        SELECT full_name, position, jersey_number, is_active
        FROM players
        WHERE team_abbr = ?
        ORDER BY is_active DESC, full_name ASC
        """,
        (team,),
    ).fetchall()

    print("")
    print(f"Roster ({len(roster)} players):")
    if not roster:
        print("No players found.")
        return

    for row in roster:
        status = "A" if row["is_active"] else "I"
        print(
            f'[{status}] {row["full_name"]} | Pos {row["position"] or "-"} | '
            f'No. {row["jersey_number"] or "-"}'
        )


def parse_matchup_input(value: str) -> tuple[str, str]:
    pattern = re.compile(r"^\s*([A-Za-z]{2,3})\s*(?:vs\.?|@)\s*([A-Za-z]{2,3})\s*$")
    match = pattern.match(value)
    if not match:
        raise ValueError('Matchup must look like "OKC vs DAL" or "OKC @ DAL".')
    return match.group(1).upper(), match.group(2).upper()


def _team_context(conn: sqlite3.Connection, team: str) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT team_abbr, team_name, pace, off_rating, def_rating, net_rating
        FROM teams
        WHERE team_abbr = ?
        """,
        (team,),
    ).fetchone()


def _top_recent_players(conn: sqlite3.Connection, team: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT p.full_name, AVG(gl.dk_fpts) AS avg_dk, COUNT(*) AS games
        FROM game_logs gl
        JOIN players p ON p.player_id = gl.player_id
        WHERE gl.team_abbr = ? AND gl.game_date >= date('now', '-14 day')
        GROUP BY p.player_id, p.full_name
        HAVING COUNT(*) >= 2
        ORDER BY avg_dk DESC
        LIMIT 5
        """,
        (team,),
    ).fetchall()


def print_matchup(conn: sqlite3.Connection, value: str) -> None:
    team_a, team_b = parse_matchup_input(value)

    print(f"Matchup: {team_a} vs {team_b}")
    print("")

    for team in (team_a, team_b):
        info = _team_context(conn, team)
        if info:
            print(
                f'{info["team_name"]} ({info["team_abbr"]}) | '
                f'PACE {info["pace"] if info["pace"] is not None else "N/A"} | '
                f'OFF {info["off_rating"] if info["off_rating"] is not None else "N/A"} | '
                f'DEF {info["def_rating"] if info["def_rating"] is not None else "N/A"} | '
                f'NET {info["net_rating"] if info["net_rating"] is not None else "N/A"}'
            )
        else:
            print(f"{team}: no team ratings found.")

        top_players = _top_recent_players(conn, team)
        if not top_players:
            print("  Recent contributors: no data.")
        else:
            summary = ", ".join(
                f'{row["full_name"]} ({row["avg_dk"]:.1f} DK/{row["games"]}g)'
                for row in top_players
            )
            print(f"  Recent contributors: {summary}")
        print("")


def print_trades(conn: sqlite3.Connection, days: int) -> None:
    rows = conn.execute(
        """
        SELECT transaction_date, player_id, from_team, to_team, transaction_type, notes
        FROM transactions
        WHERE transaction_date >= date('now', ?)
        ORDER BY transaction_date DESC, id DESC
        """,
        (f"-{days} day",),
    ).fetchall()

    print(f"Transactions in last {days} day(s): {len(rows)}")
    if not rows:
        return

    for row in rows:
        print(
            f'{row["transaction_date"]} | player_id={row["player_id"]} | '
            f'{row["from_team"] or "-"} -> {row["to_team"] or "-"} | '
            f'{row["transaction_type"] or "-"} | {row["notes"] or "-"}'
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Query local NBA stats data.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    player_parser = subparsers.add_parser("player", help='Lookup player info and L10 stats, e.g. player "LeBron James"')
    player_parser.add_argument("name", help="Player name")

    team_parser = subparsers.add_parser("team", help="Show team roster and ratings, e.g. team LAL")
    team_parser.add_argument("abbr", help="Team abbreviation")

    matchup_parser = subparsers.add_parser("matchup", help='Show matchup context, e.g. matchup "OKC vs DAL"')
    matchup_parser.add_argument("matchup", help='Matchup string like "OKC vs DAL"')

    trades_parser = subparsers.add_parser("trades", help="Show recent transactions")
    trades_parser.add_argument("--days", type=int, default=30, help="Lookback window in days")

    return parser


def main() -> None:
    args = build_parser().parse_args()
    conn = connect_db(DB_PATH)
    with conn:
        if args.command == "player":
            print_player(conn, args.name)
        elif args.command == "team":
            print_team(conn, args.abbr)
        elif args.command == "matchup":
            print_matchup(conn, args.matchup)
        elif args.command == "trades":
            print_trades(conn, args.days)


if __name__ == "__main__":
    main()
