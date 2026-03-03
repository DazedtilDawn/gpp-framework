#!/usr/bin/env python3
"""Daily NBA stats updater using nba_api."""

from __future__ import annotations

import argparse
import math
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from nba_api.stats.endpoints import commonallplayers, leaguedashteamstats, playergamelogs
from nba_api.stats.static import players as static_players
from nba_api.stats.static import teams as static_teams

from nba_stats_db import DB_PATH, initialize_db, sync_working_db


DEFAULT_HEADERS = {
    "Host": "stats.nba.com",
    "Connection": "keep-alive",
    "Accept": "application/json, text/plain, */*",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/123.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "Accept-Language": "en-US,en;q=0.9",
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token": "true",
}


def utc_now_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def current_season(today: date | None = None) -> str:
    today = today or date.today()
    if today.month >= 10:
        start = today.year
    else:
        start = today.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def format_api_date(value: date) -> str:
    return value.strftime("%m/%d/%Y")


def is_nullish(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return False


def to_int(value: Any) -> int | None:
    if is_nullish(value):
        return None
    return int(value)


def to_float(value: Any) -> float | None:
    if is_nullish(value):
        return None
    return float(value)


def parse_minutes(value: Any) -> float | None:
    if is_nullish(value):
        return None
    if isinstance(value, str) and ":" in value:
        minutes, seconds = value.split(":", 1)
        return int(minutes) + int(seconds) / 60.0
    return float(value)


def normalize_game_date(value: Any) -> str:
    return pd.to_datetime(value).strftime("%Y-%m-%d")


def parse_matchup(matchup: str) -> tuple[str | None, str | None]:
    if not matchup:
        return None, None
    if " vs. " in matchup:
        _, right = matchup.split(" vs. ", 1)
        return right.strip().split(" ")[0], "HOME"
    if " @ " in matchup:
        _, right = matchup.split(" @ ", 1)
        return right.strip().split(" ")[0], "AWAY"
    return None, None


def calculate_dk_fpts(row: pd.Series) -> float:
    pts = float(row.get("PTS", 0) or 0)
    reb = float(row.get("REB", 0) or 0)
    ast = float(row.get("AST", 0) or 0)
    stl = float(row.get("STL", 0) or 0)
    blk = float(row.get("BLK", 0) or 0)
    tov = float(row.get("TOV", 0) or 0)

    categories = [pts, reb, ast, stl, blk]
    double_figures = sum(1 for stat in categories if stat >= 10)
    dd_bonus = 1.5 if double_figures >= 2 else 0.0
    td_bonus = 3.0 if double_figures >= 3 else 0.0

    score = (
        pts
        + (reb * 1.25)
        + (ast * 1.5)
        + (stl * 2.0)
        + (blk * 2.0)
        - (tov * 0.5)
        + dd_bonus
        + td_bonus
    )
    return round(score, 3)


def select_metric(row: pd.Series, candidates: list[str]) -> float | None:
    for metric in candidates:
        if metric in row and not is_nullish(row[metric]):
            return float(row[metric])
    return None


@dataclass
class NbaApiClient:
    min_interval_seconds: float = 0.6
    _last_call_monotonic: float = 0.0

    def _throttle(self) -> None:
        if self._last_call_monotonic == 0:
            return
        elapsed = time.monotonic() - self._last_call_monotonic
        if elapsed < self.min_interval_seconds:
            time.sleep(self.min_interval_seconds - elapsed)

    def request_df(self, endpoint_cls: Any, **kwargs: Any) -> pd.DataFrame:
        self._throttle()
        kwargs.setdefault("headers", DEFAULT_HEADERS)
        response = endpoint_cls(**kwargs)
        self._last_call_monotonic = time.monotonic()
        return response.get_data_frames()[0]


class StatsUpdater:
    def __init__(self, db_path: Path, api_client: NbaApiClient) -> None:
        self.db_path = db_path
        self.api = api_client
        self.team_id_to_abbr = {team["id"]: team["abbreviation"] for team in static_teams.get_teams()}

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def update_rosters(self, season: str) -> int:
        try:
            df = self.api.request_df(
                commonallplayers.CommonAllPlayers,
                is_only_current_season=1,
                season=season,
            )
            source = "commonallplayers"
        except Exception as exc:  # noqa: BLE001 - fallback for offline execution
            source = "static_players_fallback"
            print(
                "Warning: commonallplayers request failed; using static active player list fallback. "
                f"Details: {exc}"
            )
            df = pd.DataFrame(
                [
                    {
                        "PERSON_ID": player["id"],
                        "DISPLAY_FIRST_LAST": player["full_name"],
                        "TEAM_ABBREVIATION": None,
                        "ROSTERSTATUS": 1 if player.get("is_active") else 0,
                    }
                    for player in static_players.get_active_players()
                ]
            )
        now = utc_now_str()

        records: list[tuple[Any, ...]] = []
        for _, row in df.iterrows():
            records.append(
                (
                    int(row["PERSON_ID"]),
                    row["DISPLAY_FIRST_LAST"],
                    row.get("TEAM_ABBREVIATION") or None,
                    None,
                    None,
                    int(row.get("ROSTERSTATUS") or 0),
                    now,
                )
            )

        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO players (
                    player_id, full_name, team_abbr, position, jersey_number, is_active, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(player_id) DO UPDATE SET
                    full_name = excluded.full_name,
                    team_abbr = excluded.team_abbr,
                    position = excluded.position,
                    jersey_number = excluded.jersey_number,
                    is_active = excluded.is_active,
                    last_updated = excluded.last_updated
                """,
                records,
            )
            conn.commit()
        print(f"Roster source: {source}")
        return len(records)

    def update_game_logs(self, season: str, date_from: date, date_to: date) -> int:
        try:
            df = self.api.request_df(
                playergamelogs.PlayerGameLogs,
                season_nullable=season,
                season_type_nullable="Regular Season",
                date_from_nullable=format_api_date(date_from),
                date_to_nullable=format_api_date(date_to),
            )
        except Exception as exc:  # noqa: BLE001 - allow offline mode
            print(f"Warning: playergamelogs request failed; no game logs updated. Details: {exc}")
            return 0

        if df.empty:
            return 0

        now = utc_now_str()
        records: list[tuple[Any, ...]] = []
        for _, row in df.iterrows():
            opponent, home_away = parse_matchup(str(row.get("MATCHUP", "")))
            records.append(
                (
                    int(row["PLAYER_ID"]),
                    str(row["GAME_ID"]),
                    normalize_game_date(row["GAME_DATE"]),
                    row.get("TEAM_ABBREVIATION") or None,
                    opponent,
                    home_away,
                    parse_minutes(row.get("MIN")),
                    to_int(row.get("PTS")),
                    to_int(row.get("REB")),
                    to_int(row.get("AST")),
                    to_int(row.get("STL")),
                    to_int(row.get("BLK")),
                    to_int(row.get("TOV")),
                    to_int(row.get("FGM")),
                    to_int(row.get("FGA")),
                    to_int(row.get("FG3M")),
                    to_int(row.get("FG3A")),
                    to_int(row.get("FTM")),
                    to_int(row.get("FTA")),
                    calculate_dk_fpts(row),
                    to_float(row.get("PLUS_MINUS")),
                    now,
                )
            )

        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO game_logs (
                    player_id, game_id, game_date, team_abbr, opponent, home_away,
                    minutes, pts, reb, ast, stl, blk, tov, fg_made, fg_att,
                    fg3_made, fg3_att, ft_made, ft_att, dk_fpts, plus_minus
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(player_id, game_id) DO UPDATE SET
                    game_date = excluded.game_date,
                    team_abbr = excluded.team_abbr,
                    opponent = excluded.opponent,
                    home_away = excluded.home_away,
                    minutes = excluded.minutes,
                    pts = excluded.pts,
                    reb = excluded.reb,
                    ast = excluded.ast,
                    stl = excluded.stl,
                    blk = excluded.blk,
                    tov = excluded.tov,
                    fg_made = excluded.fg_made,
                    fg_att = excluded.fg_att,
                    fg3_made = excluded.fg3_made,
                    fg3_att = excluded.fg3_att,
                    ft_made = excluded.ft_made,
                    ft_att = excluded.ft_att,
                    dk_fpts = excluded.dk_fpts,
                    plus_minus = excluded.plus_minus
                """,
                records,
            )
            conn.commit()

        return len(records)

    def update_team_stats(self, season: str) -> int:
        try:
            df = self.api.request_df(
                leaguedashteamstats.LeagueDashTeamStats,
                season=season,
                season_type_all_star="Regular Season",
                measure_type_detailed_defense="Advanced",
                per_mode_detailed="PerGame",
            )
        except Exception as exc:  # noqa: BLE001 - allow offline mode
            print(f"Warning: leaguedashteamstats request failed; no team stats updated. Details: {exc}")
            return 0

        if df.empty:
            return 0

        now = utc_now_str()
        records: list[tuple[Any, ...]] = []
        for _, row in df.iterrows():
            team_id = to_int(row.get("TEAM_ID"))
            team_abbr = self.team_id_to_abbr.get(team_id) if team_id is not None else None
            if not team_abbr:
                continue
            records.append(
                (
                    team_abbr,
                    row.get("TEAM_NAME") or team_abbr,
                    select_metric(row, ["PACE", "EST_PACE"]),
                    select_metric(row, ["OFF_RATING", "E_OFF_RATING"]),
                    select_metric(row, ["DEF_RATING", "E_DEF_RATING"]),
                    select_metric(row, ["NET_RATING", "E_NET_RATING", "PLUS_MINUS"]),
                    now,
                )
            )

        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO teams (
                    team_abbr, team_name, pace, off_rating, def_rating, net_rating, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(team_abbr) DO UPDATE SET
                    team_name = excluded.team_name,
                    pace = excluded.pace,
                    off_rating = excluded.off_rating,
                    def_rating = excluded.def_rating,
                    net_rating = excluded.net_rating,
                    last_updated = excluded.last_updated
                """,
                records,
            )
            conn.commit()

        return len(records)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Update local NBA stats database.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--full", action="store_true", help="Update rosters, last 30 days of logs, and team stats.")
    group.add_argument("--today", action="store_true", help="Update game logs for today only.")
    group.add_argument("--roster", action="store_true", help="Update player rosters only.")
    group.add_argument("--team-stats", action="store_true", help="Update team ratings only.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not any((args.full, args.today, args.roster, args.team_stats)):
        args.full = True

    working_db_path, using_working_copy = initialize_db(DB_PATH)
    updater = StatsUpdater(working_db_path, NbaApiClient(min_interval_seconds=0.6))
    season = current_season()
    today = date.today()

    try:
        if args.roster:
            inserted = updater.update_rosters(season)
            print(f"Rosters updated: {inserted} players")
            return

        if args.team_stats:
            inserted = updater.update_team_stats(season)
            print(f"Team stats updated: {inserted} teams")
            return

        if args.today:
            inserted = updater.update_game_logs(season, today, today)
            print(f"Today logs updated: {inserted} game logs")
            return

        # Full mode
        roster_count = updater.update_rosters(season)
        log_count = updater.update_game_logs(season, today - timedelta(days=30), today)
        team_count = updater.update_team_stats(season)
        print(
            "Full update complete: "
            f"{roster_count} players, {log_count} game logs, {team_count} teams"
        )
    finally:
        sync_working_db(working_db_path, DB_PATH, using_working_copy)


if __name__ == "__main__":
    main()
