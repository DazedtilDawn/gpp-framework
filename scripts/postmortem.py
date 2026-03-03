#!/usr/bin/env python3
"""DraftKings NBA DFS contest post-mortem analyzer."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


ROSTER_SPLIT_RE = re.compile(r"\s+(?:C|F|G|PF|PG|SF|SG|UTIL)\s+")
ENTRY_MULTI_RE = re.compile(r"\s+\(\d+/\d+\)\s*$")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze a DraftKings contest standings CSV and write a structured review."
    )
    parser.add_argument("csv_path", type=Path, help="Path to DraftKings contest standings CSV.")
    parser.add_argument("--our-entry", required=True, help="Entry/user name to analyze.")
    parser.add_argument("--date", required=True, help="Slate date in YYYY-MM-DD format.")
    parser.add_argument("--slate", required=True, help="Slate label (ex: main, turbo).")
    parser.add_argument(
        "--entry-fee",
        type=float,
        required=True,
        help="Contest entry fee in dollars.",
    )
    parser.add_argument(
        "--cash-rate",
        type=float,
        default=0.25,
        help="Approximate paid field rate for cash line (default: 0.25).",
    )
    parser.add_argument(
        "--chalk-threshold",
        type=float,
        default=25.0,
        help="Ownership threshold for chalk classification (default: 25).",
    )
    parser.add_argument(
        "--leverage-threshold",
        type=float,
        default=10.0,
        help="Ownership threshold for leverage classification (default: 10).",
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=50,
        help="Top N lineups to use for common-player analysis (default: 50).",
    )
    parser.add_argument(
        "--reviews-dir",
        type=Path,
        default=Path("reviews"),
        help="Output directory for JSON/Markdown review files (default: reviews).",
    )
    parser.add_argument(
        "--contest-name",
        default=None,
        help="Optional contest name override. Defaults to CSV file stem.",
    )
    return parser.parse_args()


def parse_lineup_players(lineup_raw: str) -> list[str]:
    if not isinstance(lineup_raw, str):
        return []
    lineup = lineup_raw.strip()
    if not lineup:
        return []
    parts = [p.strip() for p in ROSTER_SPLIT_RE.split(f" {lineup} ") if p.strip()]
    return parts


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value).strip()).lower()


def base_entry_name(entry_name: str) -> str:
    return ENTRY_MULTI_RE.sub("", str(entry_name).strip())


def load_contest_csv(csv_path: Path) -> pd.DataFrame:
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")

    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    required_cols = {"Rank", "EntryName", "Points", "Lineup", "Player", "FPTS"}
    missing = sorted(required_cols - set(df.columns))
    if missing:
        raise ValueError(f"CSV missing required columns: {', '.join(missing)}")

    df = df.copy()
    df["Rank"] = pd.to_numeric(df["Rank"], errors="coerce")
    df["Points"] = pd.to_numeric(df["Points"], errors="coerce")
    df["FPTS"] = pd.to_numeric(df["FPTS"], errors="coerce")
    df = df.dropna(subset=["Rank", "Points", "EntryName"]).copy()
    df["Rank"] = df["Rank"].astype(int)
    df["Lineup"] = df["Lineup"].fillna("").astype(str)
    df["EntryName"] = df["EntryName"].astype(str)
    df["lineup_players"] = df["Lineup"].map(parse_lineup_players)
    return df


def resolve_entry_row(df: pd.DataFrame, our_entry_query: str) -> tuple[pd.Series, int, str]:
    query = normalize_text(our_entry_query)
    work = df.copy()
    work["entry_name_norm"] = work["EntryName"].map(normalize_text)
    work["entry_base_norm"] = work["EntryName"].map(base_entry_name).map(normalize_text)

    candidates = work[work["entry_name_norm"] == query]
    mode = "exact_entry_name"

    if candidates.empty:
        candidates = work[work["entry_base_norm"] == query]
        mode = "base_entry_name"

    if candidates.empty:
        candidates = work[work["entry_base_norm"].str.contains(re.escape(query), regex=True)]
        mode = "contains_base_name"

    if candidates.empty:
        available = (
            work["EntryName"]
            .dropna()
            .astype(str)
            .head(12)
            .tolist()
        )
        sample = ", ".join(available)
        raise ValueError(
            f"Could not find entry matching '{our_entry_query}'. Sample names: {sample}"
        )

    selected = candidates.sort_values(["Rank", "Points"], ascending=[True, False]).iloc[0]
    return selected, len(candidates), mode


def build_player_ownership(df: pd.DataFrame) -> tuple[dict[str, float], Counter[str]]:
    counts: Counter[str] = Counter()
    for players in df["lineup_players"]:
        counts.update(players)
    field_size = max(1, len(df))
    ownership = {name: (count / field_size) * 100.0 for name, count in counts.items()}
    return ownership, counts


def build_player_fpts_map(df: pd.DataFrame) -> dict[str, float]:
    fpts_series = (
        df.dropna(subset=["Player", "FPTS"])
        .groupby("Player", dropna=True)["FPTS"]
        .median()
    )
    return {str(name): float(val) for name, val in fpts_series.to_dict().items()}


def counter_for_top(df_sorted: pd.DataFrame, n: int) -> tuple[pd.DataFrame, Counter[str]]:
    subset = df_sorted.head(n)
    counter: Counter[str] = Counter()
    for players in subset["lineup_players"]:
        counter.update(players)
    return subset, counter


def verdict_from_top50_count(top_count: int) -> str:
    if top_count >= 20:
        return "SMASH"
    if top_count >= 8:
        return "HIT"
    if top_count >= 2:
        return "OK"
    return "BUST"


def round_or_none(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return round(float(value), digits)


def build_lessons(
    incorrect_chalk: list[dict[str, Any]],
    leverage_worked: list[dict[str, Any]],
    leverage_failed: list[dict[str, Any]],
    gap_first: float,
    gap_top10: float,
    percentile: float,
) -> list[str]:
    lessons: list[str] = []

    for item in sorted(incorrect_chalk, key=lambda x: x["top10_count"], reverse=True)[:3]:
        lessons.append(
            f"{item['name']} fade was wrong - appeared in {item['top10_count']}/10 top lineups "
            f"despite {item['ownership']:.1f}% ownership."
        )

    for item in sorted(leverage_worked, key=lambda x: x["top50_count"], reverse=True)[:2]:
        lessons.append(
            f"{item['name']} at {item['ownership']:.1f}% ownership was a strong leverage play "
            f"({item['top50_count']}/50 top lineups)."
        )

    for item in leverage_failed[:2]:
        lessons.append(
            f"{item['name']} at {item['ownership']:.1f}% ownership failed to gain traction "
            "(0/50 top lineups)."
        )

    if gap_first <= 10:
        lessons.append(f"We were only {gap_first:.2f} FP from first; one 2v2 swing could win this slate.")
    elif gap_top10 <= 5:
        lessons.append(f"We were {gap_top10:.2f} FP from top-10; tighten weakest slot selection.")

    if percentile <= 5:
        lessons.append("Process is competitive in this field; preserve core construction logic.")

    if not lessons:
        lessons.append("No dominant signal found; review late-swap decisions and chalk exposure balance.")

    return lessons[:8]


def build_tags(
    percentile: float,
    cashed: bool,
    leverage_worked: list[dict[str, Any]],
    leverage_failed: list[dict[str, Any]],
    correct_chalk: list[str],
    incorrect_chalk: list[str],
) -> list[str]:
    tags: list[str] = []
    if percentile <= 1:
        tags.append("top-1-pct")
    elif percentile <= 5:
        tags.append("top-5-pct")
    elif percentile <= 10:
        tags.append("top-10-pct")
    else:
        tags.append("outside-top-10-pct")

    tags.append("cashed" if cashed else "did-not-cash")
    if leverage_worked:
        tags.append("leverage-hit")
    if leverage_failed:
        tags.append("leverage-miss")
    if correct_chalk:
        tags.append("chalk-fade-hit")
    if incorrect_chalk:
        tags.append("chalk-fade-miss")
    return tags


def write_markdown(review: dict[str, Any], output_path: Path) -> None:
    our_players = review["our_players"]
    missed_players = review["missed_players"]
    chalk_hit = review["analysis"]["chalk_that_hit"]
    leverage_worked = review["analysis"]["leverage_that_worked"]
    leverage_failed = review["analysis"]["leverage_that_failed"]
    gaps = review["analysis"]["gaps"]

    lines: list[str] = []
    lines.append(f"# DFS Post-Mortem: {review['date']} ({review['slate']})")
    lines.append("")
    lines.append("## Contest")
    lines.append(f"- Name: {review['contest']['name']}")
    lines.append(f"- Entry Fee: ${review['contest']['entry_fee']:.2f}")
    lines.append(f"- Field Size: {review['contest']['field_size']:,}")
    lines.append("")
    lines.append("## Result Snapshot")
    lines.append(f"- Entry: {review['our_result']['entry_name']}")
    lines.append(f"- Rank: {review['our_result']['rank']:,}")
    lines.append(f"- Points: {review['our_result']['points']:.2f}")
    lines.append(f"- Top Percentile: {review['our_result']['percentile']:.2f}%")
    lines.append(f"- Cashed: {'Yes' if review['our_result']['cashed'] else 'No'}")
    lines.append("")
    lines.append("## Gap Analysis")
    lines.append(f"- To 1st: {gaps['to_first']:.2f} FP")
    lines.append(f"- To Top-10: {gaps['to_top10']:.2f} FP")
    lines.append(f"- To Cash Line: {gaps['to_cash']:.2f} FP")
    lines.append("")
    lines.append("## Our Players")
    lines.append("| Player | FPTS | Own% | Top-50 Count | Verdict |")
    lines.append("|---|---:|---:|---:|---|")
    for item in our_players:
        fpts_val = "n/a" if item["fpts"] is None else f"{item['fpts']:.2f}"
        lines.append(
            f"| {item['name']} | {fpts_val} | {item['ownership']:.2f}% | "
            f"{item['top50_count']} | {item['verdict']} |"
        )
    lines.append("")
    lines.append("## Players We Missed (Top 10 in Top-50 Builds)")
    if missed_players:
        lines.append("| Player | Top-50 Count | Own% |")
        lines.append("|---|---:|---:|")
        for item in missed_players:
            lines.append(f"| {item['name']} | {item['top50_count']} | {item['ownership']:.2f}% |")
    else:
        lines.append("- None")
    lines.append("")
    lines.append("## Chalk That Hit")
    if chalk_hit:
        for item in chalk_hit:
            had = " (we had)" if item["had_player"] else " (we faded)"
            lines.append(
                f"- {item['name']}: {item['ownership']:.2f}% owned, "
                f"{item['top10_count']}/10 top lineups{had}"
            )
    else:
        lines.append("- None")
    lines.append("")
    lines.append("## Leverage")
    lines.append("### Worked")
    if leverage_worked:
        for item in leverage_worked:
            lines.append(
                f"- {item['name']}: {item['ownership']:.2f}% own, "
                f"{item['top50_count']}/50 top lineups"
            )
    else:
        lines.append("- None")
    lines.append("")
    lines.append("### Failed")
    if leverage_failed:
        for item in leverage_failed:
            lines.append(f"- {item['name']}: {item['ownership']:.2f}% own, 0/50 top lineups")
    else:
        lines.append("- None")
    lines.append("")
    lines.append("## Lessons")
    for lesson in review["lessons"]:
        lines.append(f"- {lesson}")
    lines.append("")
    lines.append("## Ownership Calibration")
    if review["ownership_accuracy"]:
        lines.append("| Player | Projected | Actual | Delta |")
        lines.append("|---|---:|---:|---:|")
        for row in review["ownership_accuracy"]:
            lines.append(
                f"| {row['name']} | {row['projected_own']:.2f}% | "
                f"{row['actual_own']:.2f}% | {row['delta']:.2f}% |"
            )
    else:
        lines.append("- No ownership projection input was supplied for calibration.")
    lines.append("")
    lines.append(f"_Generated at {datetime.now().isoformat(timespec='seconds')}_")
    lines.append("")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def print_console_summary(review: dict[str, Any], match_count: int, match_mode: str) -> None:
    contest = review["contest"]
    our = review["our_result"]
    winner = review["winner"]
    cash = review["cash_line"]
    analysis = review["analysis"]

    print("")
    print("=== DFS Post-Mortem Summary ===")
    print(f"Date/Slate: {review['date']} / {review['slate']}")
    print(f"Contest: {contest['name']} | Field: {contest['field_size']:,} | Entry Fee: ${contest['entry_fee']:.2f}")
    print(
        f"Our Entry: {our['entry_name']} (match mode: {match_mode}, matches: {match_count})"
    )
    print(
        f"Rank: {our['rank']:,}/{contest['field_size']:,} | "
        f"Top Percentile: {our['percentile']:.2f}% | Cashed: {'Yes' if our['cashed'] else 'No'}"
    )
    print(
        f"Points: {our['points']:.2f} | Winner: {winner['points']:.2f} | Cash Line: {cash['points']:.2f}"
    )
    print("")
    print("Gap Analysis:")
    print(f"- To 1st: {analysis['gaps']['to_first']:.2f} FP")
    print(f"- To Top-10: {analysis['gaps']['to_top10']:.2f} FP")
    print(f"- To Cash Line: {analysis['gaps']['to_cash']:.2f} FP")
    print("")
    print("Our Players:")
    for item in review["our_players"]:
        fpts_val = "n/a" if item["fpts"] is None else f"{item['fpts']:.2f}"
        print(
            f"- {item['name']}: {fpts_val} FP | {item['ownership']:.2f}% own | "
            f"Top-50: {item['top50_count']} | {item['verdict']}"
        )
    print("")
    print("Players We Missed (Top 10):")
    missed = review["missed_players"]
    if not missed:
        print("- None")
    else:
        for item in missed:
            print(f"- {item['name']}: Top-50 count {item['top50_count']}, own {item['ownership']:.2f}%")
    print("")
    print("Chalk That Hit (> threshold & in top-10 lineups):")
    if not analysis["chalk_that_hit"]:
        print("- None")
    else:
        for item in analysis["chalk_that_hit"]:
            had = "had" if item["had_player"] else "faded"
            print(f"- {item['name']}: own {item['ownership']:.2f}%, top-10 {item['top10_count']}/10 ({had})")
    print("")
    print("Leverage That Worked (< threshold own, in top-50):")
    if not analysis["leverage_that_worked"]:
        print("- None")
    else:
        for item in analysis["leverage_that_worked"]:
            print(f"- {item['name']}: own {item['ownership']:.2f}%, top-50 {item['top50_count']}/50")
    print("")
    print("Leverage That Failed (< threshold own, not in top-50):")
    if not analysis["leverage_that_failed"]:
        print("- None")
    else:
        for item in analysis["leverage_that_failed"]:
            print(f"- {item['name']}: own {item['ownership']:.2f}%, top-50 0/50")
    print("")
    print("Lessons:")
    for lesson in review["lessons"]:
        print(f"- {lesson}")
    print("")


def analyze(args: argparse.Namespace) -> tuple[dict[str, Any], Path, Path, int, str]:
    try:
        datetime.strptime(args.date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("--date must be YYYY-MM-DD") from exc

    df = load_contest_csv(args.csv_path)
    if df.empty:
        raise ValueError("CSV has no valid standings rows after parsing.")

    df_sorted = df.sort_values(["Rank", "Points"], ascending=[True, False]).reset_index(drop=True)
    field_size = len(df_sorted)
    contest_name = args.contest_name or args.csv_path.stem

    our_row, match_count, match_mode = resolve_entry_row(df_sorted, args.our_entry)
    winner_row = df_sorted.iloc[0]

    ownership_map, ownership_counts = build_player_ownership(df_sorted)
    fpts_map = build_player_fpts_map(df_sorted)

    top_n = max(1, args.top_n)
    top50_df, top50_counter = counter_for_top(df_sorted, top_n)
    top10_df, top10_counter = counter_for_top(df_sorted, 10)

    our_players = parse_lineup_players(our_row["Lineup"])
    our_player_set = set(our_players)

    cash_target = max(1, int(np.floor(field_size * args.cash_rate)))
    cash_index = min(cash_target - 1, field_size - 1)
    cash_row = df_sorted.iloc[cash_index]

    top10_cut_points = float(df_sorted.iloc[min(9, field_size - 1)]["Points"])
    winner_points = float(winner_row["Points"])
    our_points = float(our_row["Points"])
    cash_points = float(cash_row["Points"])

    our_rank = int(our_row["Rank"])
    percentile = (our_rank / field_size) * 100.0
    cashed = our_points >= cash_points

    our_player_rows: list[dict[str, Any]] = []
    for name in our_players:
        top_count = int(top50_counter.get(name, 0))
        player_row = {
            "name": name,
            "fpts": round_or_none(fpts_map.get(name), 2),
            "ownership": round_or_none(ownership_map.get(name, 0.0), 2),
            "top50_count": top_count,
            "verdict": verdict_from_top50_count(top_count),
        }
        our_player_rows.append(player_row)

    missed_players: list[dict[str, Any]] = []
    for name, count in top50_counter.items():
        if name in our_player_set:
            continue
        missed_players.append(
            {
                "name": name,
                "top50_count": int(count),
                "ownership": round_or_none(ownership_map.get(name, 0.0), 2),
            }
        )
    missed_players.sort(key=lambda x: (-x["top50_count"], -x["ownership"], x["name"]))
    missed_players = missed_players[:10]

    chalk_that_hit: list[dict[str, Any]] = []
    for name, own in ownership_map.items():
        top10_count = int(top10_counter.get(name, 0))
        if own > args.chalk_threshold and top10_count > 0:
            chalk_that_hit.append(
                {
                    "name": name,
                    "ownership": round_or_none(own, 2),
                    "top10_count": top10_count,
                    "had_player": name in our_player_set,
                }
            )
    chalk_that_hit.sort(key=lambda x: (-x["top10_count"], -x["ownership"], x["name"]))

    leverage_worked = [
        p for p in our_player_rows
        if p["ownership"] is not None
        and p["ownership"] < args.leverage_threshold
        and p["top50_count"] > 0
    ]
    leverage_failed = [
        p for p in our_player_rows
        if p["ownership"] is not None
        and p["ownership"] < args.leverage_threshold
        and p["top50_count"] == 0
    ]

    high_owned_players = [
        (name, own)
        for name, own in ownership_map.items()
        if own > args.chalk_threshold and name not in our_player_set
    ]
    correct_chalk_fades = sorted(
        [
            name for name, _ in high_owned_players
            if int(top10_counter.get(name, 0)) == 0
        ]
    )
    incorrect_chalk_fades = sorted(
        [
            name for name, _ in high_owned_players
            if int(top10_counter.get(name, 0)) > 0
        ]
    )

    incorrect_chalk_rows = [x for x in chalk_that_hit if not x["had_player"]]

    gap_to_first = max(0.0, winner_points - our_points)
    gap_to_top10 = max(0.0, top10_cut_points - our_points)
    gap_to_cash = max(0.0, cash_points - our_points)

    lessons = build_lessons(
        incorrect_chalk=incorrect_chalk_rows,
        leverage_worked=leverage_worked,
        leverage_failed=leverage_failed,
        gap_first=gap_to_first,
        gap_top10=gap_to_top10,
        percentile=percentile,
    )

    tags = build_tags(
        percentile=percentile,
        cashed=cashed,
        leverage_worked=leverage_worked,
        leverage_failed=leverage_failed,
        correct_chalk=correct_chalk_fades,
        incorrect_chalk=incorrect_chalk_fades,
    )

    review = {
        "date": args.date,
        "slate": args.slate,
        "contest": {
            "name": contest_name,
            "entry_fee": float(args.entry_fee),
            "field_size": field_size,
        },
        "our_result": {
            "entry_name": str(our_row["EntryName"]),
            "rank": our_rank,
            "points": round(our_points, 2),
            "percentile": round(percentile, 2),
            "cashed": bool(cashed),
            "match_mode": match_mode,
            "matched_entries": int(match_count),
        },
        "winner": {
            "entry_name": str(winner_row["EntryName"]),
            "points": round(winner_points, 2),
            "lineup": parse_lineup_players(winner_row["Lineup"]),
        },
        "cash_line": {
            "rank": int(cash_row["Rank"]),
            "points": round(cash_points, 2),
        },
        "our_players": our_player_rows,
        "missed_players": missed_players,
        "ownership_accuracy": [],
        "lessons": lessons,
        "chalk_fades": {
            "correct": correct_chalk_fades,
            "incorrect": incorrect_chalk_fades,
        },
        "tags": tags,
        "analysis": {
            "top50_size": int(len(top50_df)),
            "top10_size": int(len(top10_df)),
            "chalk_threshold": float(args.chalk_threshold),
            "leverage_threshold": float(args.leverage_threshold),
            "gaps": {
                "to_first": round(gap_to_first, 2),
                "to_top10": round(gap_to_top10, 2),
                "to_cash": round(gap_to_cash, 2),
            },
            "chalk_that_hit": chalk_that_hit,
            "leverage_that_worked": leverage_worked,
            "leverage_that_failed": leverage_failed,
            "top50_player_counts": [
                {"name": name, "count": int(count), "ownership": round_or_none(ownership_map.get(name, 0.0), 2)}
                for name, count in top50_counter.most_common(50)
            ],
            "field_ownership": {
                name: round_or_none((count / field_size) * 100.0, 4)
                for name, count in ownership_counts.items()
            },
        },
    }

    args.reviews_dir.mkdir(parents=True, exist_ok=True)
    review_json_path = args.reviews_dir / f"{args.date}-{args.slate}.json"
    review_md_path = args.reviews_dir / f"{args.date}-{args.slate}.md"

    review_json_path.write_text(json.dumps(review, indent=2), encoding="utf-8")
    write_markdown(review, review_md_path)
    return review, review_json_path, review_md_path, match_count, match_mode


def main() -> int:
    args = parse_args()
    try:
        review, json_path, md_path, match_count, match_mode = analyze(args)
    except Exception as exc:  # pragma: no cover - CLI safety path
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print_console_summary(review, match_count=match_count, match_mode=match_mode)
    print(f"Wrote JSON review: {json_path}")
    print(f"Wrote Markdown review: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
