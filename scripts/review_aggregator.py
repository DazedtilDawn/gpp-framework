#!/usr/bin/env python3
"""Aggregate DFS post-mortem JSON reviews into portfolio-level insights."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Aggregate JSON post-mortem reviews into insights/summary.md"
    )
    parser.add_argument(
        "--reviews-dir",
        type=Path,
        default=Path("reviews"),
        help="Directory containing review JSON files (default: reviews).",
    )
    parser.add_argument(
        "--insights-dir",
        type=Path,
        default=Path("insights"),
        help="Output directory for generated insights (default: insights).",
    )
    parser.add_argument(
        "--last",
        type=int,
        default=None,
        help="Only include reviews from the last N days.",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Override as-of date (YYYY-MM-DD) for --last filtering.",
    )
    return parser.parse_args()


def load_reviews(reviews_dir: Path) -> list[dict[str, Any]]:
    if not reviews_dir.exists():
        return []

    reviews: list[dict[str, Any]] = []
    for path in sorted(reviews_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["_source_path"] = str(path)
            reviews.append(raw)
        except Exception:
            continue
    return reviews


def parse_review_date(review: dict[str, Any]) -> date | None:
    raw = review.get("date")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def filter_reviews(reviews: list[dict[str, Any]], last_days: int | None, as_of: date) -> list[dict[str, Any]]:
    if not last_days:
        return reviews
    cutoff = as_of - timedelta(days=max(0, last_days - 1))
    filtered = []
    for review in reviews:
        r_date = parse_review_date(review)
        if r_date is not None and r_date >= cutoff:
            filtered.append(review)
    return filtered


def get_nested(data: dict[str, Any], *path: str, default: Any = None) -> Any:
    cur: Any = data
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def build_summary_markdown(
    reviews: list[dict[str, Any]],
    as_of: date,
    applied_last: int | None,
) -> str:
    lines: list[str] = []
    lines.append("# DFS Review Insights Summary")
    lines.append("")
    lines.append(f"- Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append(f"- Reviews analyzed: {len(reviews)}")
    if applied_last:
        lines.append(f"- Window: last {applied_last} day(s) as of {as_of.isoformat()}")
    lines.append("")

    if not reviews:
        lines.append("No review JSON files found for the selected filter.")
        return "\n".join(lines) + "\n"

    # Win rate by slate type + average percentile by slate
    slate_bucket: dict[str, dict[str, Any]] = defaultdict(lambda: {"wins": 0, "count": 0, "percentiles": []})
    all_percentiles: list[float] = []

    for review in reviews:
        slate = str(review.get("slate", "unknown"))
        rank = get_nested(review, "our_result", "rank")
        percentile = get_nested(review, "our_result", "percentile")
        if isinstance(percentile, (int, float)):
            slate_bucket[slate]["percentiles"].append(float(percentile))
            all_percentiles.append(float(percentile))
        slate_bucket[slate]["count"] += 1
        if rank == 1:
            slate_bucket[slate]["wins"] += 1

    lines.append("## Win Rate by Slate Type")
    lines.append("| Slate | Reviews | Wins | Win Rate | Avg Percentile |")
    lines.append("|---|---:|---:|---:|---:|")
    for slate, payload in sorted(slate_bucket.items(), key=lambda x: x[0]):
        count = payload["count"]
        wins = payload["wins"]
        win_rate = (wins / count * 100.0) if count else 0.0
        avg_pct = sum(payload["percentiles"]) / len(payload["percentiles"]) if payload["percentiles"] else float("nan")
        pct_txt = "n/a" if avg_pct != avg_pct else f"{avg_pct:.2f}%"
        lines.append(f"| {slate} | {count} | {wins} | {win_rate:.2f}% | {pct_txt} |")
    lines.append("")

    lines.append("## Average Percentile Finish")
    if all_percentiles:
        lines.append(f"- Overall average top-percentile finish: {sum(all_percentiles) / len(all_percentiles):.2f}%")
    else:
        lines.append("- No percentile data available.")
    lines.append("")

    # Most successful leverage players
    leverage_stats: dict[str, dict[str, float]] = defaultdict(
        lambda: {"appearances": 0, "hits": 0, "top50_sum": 0.0, "own_sum": 0.0}
    )
    for review in reviews:
        for row in review.get("our_players", []):
            name = row.get("name")
            own = row.get("ownership")
            top50_count = row.get("top50_count", 0)
            if not isinstance(name, str) or not isinstance(own, (int, float)):
                continue
            if own >= 10:
                continue
            leverage_stats[name]["appearances"] += 1
            leverage_stats[name]["top50_sum"] += float(top50_count)
            leverage_stats[name]["own_sum"] += float(own)
            if isinstance(top50_count, (int, float)) and top50_count > 0:
                leverage_stats[name]["hits"] += 1

    lines.append("## Most Successful Leverage Players")
    if not leverage_stats:
        lines.append("- No low-owned player samples yet.")
    else:
        ranked_leverage = []
        for name, stat in leverage_stats.items():
            ap = stat["appearances"]
            hits = stat["hits"]
            hit_rate = (hits / ap * 100.0) if ap else 0.0
            avg_top50 = stat["top50_sum"] / ap if ap else 0.0
            avg_own = stat["own_sum"] / ap if ap else 0.0
            ranked_leverage.append((name, ap, hits, hit_rate, avg_top50, avg_own))
        ranked_leverage.sort(key=lambda x: (-x[2], -x[3], -x[1], x[0]))
        lines.append("| Player | Appearances | Hits | Hit Rate | Avg Top-50 Count | Avg Own% |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for name, ap, hits, hit_rate, avg_top50, avg_own in ranked_leverage[:15]:
            lines.append(
                f"| {name} | {ap} | {hits} | {hit_rate:.2f}% | {avg_top50:.2f} | {avg_own:.2f}% |"
            )
    lines.append("")

    # Most common mistakes
    chalk_miss_counter: Counter[str] = Counter()
    for review in reviews:
        misses = get_nested(review, "chalk_fades", "incorrect", default=[])
        if isinstance(misses, list):
            chalk_miss_counter.update([m for m in misses if isinstance(m, str)])

    lines.append("## Most Common Mistakes (Chalk Fades That Burned Us)")
    if not chalk_miss_counter:
        lines.append("- No repeated chalk-fade misses in current sample.")
    else:
        for name, count in chalk_miss_counter.most_common(15):
            lines.append(f"- {name}: {count} slates")
    lines.append("")

    # Ownership calibration trends
    deltas: list[float] = []
    delta_by_player: dict[str, list[float]] = defaultdict(list)
    over_projection = 0
    under_projection = 0
    rows_seen = 0

    for review in reviews:
        for row in review.get("ownership_accuracy", []):
            name = row.get("name")
            delta = row.get("delta")
            if not isinstance(name, str) or not isinstance(delta, (int, float)):
                continue
            rows_seen += 1
            d = float(delta)
            deltas.append(d)
            delta_by_player[name].append(d)
            if d > 0:
                under_projection += 1
            elif d < 0:
                over_projection += 1

    lines.append("## Ownership Calibration Trends")
    if not deltas:
        lines.append("- No ownership calibration rows found (`ownership_accuracy` is empty).")
    else:
        mae = sum(abs(d) for d in deltas) / len(deltas)
        mean_delta = sum(deltas) / len(deltas)
        lines.append(f"- Samples: {rows_seen}")
        lines.append(f"- Mean Delta (Actual - Projected): {mean_delta:.2f} pts")
        lines.append(f"- Mean Absolute Error: {mae:.2f} pts")
        lines.append(f"- Under-projected ownership outcomes: {under_projection}")
        lines.append(f"- Over-projected ownership outcomes: {over_projection}")
        lines.append("")
        lines.append("Top recurring calibration misses:")
        ranked_delta = []
        for name, vals in delta_by_player.items():
            avg_abs = sum(abs(v) for v in vals) / len(vals)
            avg_signed = sum(vals) / len(vals)
            ranked_delta.append((name, len(vals), avg_abs, avg_signed))
        ranked_delta.sort(key=lambda x: (-x[2], -x[1], x[0]))
        lines.append("| Player | Samples | Avg Abs Delta | Avg Signed Delta |")
        lines.append("|---|---:|---:|---:|")
        for name, samples, avg_abs, avg_signed in ranked_delta[:15]:
            lines.append(f"| {name} | {samples} | {avg_abs:.2f} | {avg_signed:.2f} |")
    lines.append("")

    # ROI by entry fee (proxy if payout is absent)
    fee_stats: dict[float, dict[str, float]] = defaultdict(
        lambda: {"count": 0.0, "cashed": 0.0, "net": 0.0, "spent": 0.0}
    )
    used_proxy_roi = False

    for review in reviews:
        fee = get_nested(review, "contest", "entry_fee")
        if not isinstance(fee, (int, float)) or fee <= 0:
            continue

        cashed = bool(get_nested(review, "our_result", "cashed", default=False))
        payout = get_nested(review, "our_result", "payout", default=None)
        net_profit = get_nested(review, "our_result", "net_profit", default=None)

        if isinstance(net_profit, (int, float)):
            net = float(net_profit)
        elif isinstance(payout, (int, float)):
            net = float(payout) - float(fee)
        else:
            # Proxy when no payout data exists.
            used_proxy_roi = True
            net = float(fee) if cashed else -float(fee)

        fee_key = float(fee)
        fee_stats[fee_key]["count"] += 1
        fee_stats[fee_key]["spent"] += float(fee)
        fee_stats[fee_key]["net"] += net
        if cashed:
            fee_stats[fee_key]["cashed"] += 1

    lines.append("## ROI by Contest Entry Fee")
    if not fee_stats:
        lines.append("- No entry fee data found.")
    else:
        if used_proxy_roi:
            lines.append("- Note: ROI uses a cash/no-cash proxy where payout is missing (+1x fee for cash, -1x fee for miss).")
            lines.append("")
        lines.append("| Entry Fee | Slates | Cash Rate | Net Profit | ROI |")
        lines.append("|---:|---:|---:|---:|---:|")
        for fee in sorted(fee_stats):
            stat = fee_stats[fee]
            count = stat["count"]
            spent = stat["spent"]
            net = stat["net"]
            cash_rate = (stat["cashed"] / count * 100.0) if count else 0.0
            roi = (net / spent * 100.0) if spent else 0.0
            lines.append(f"| ${fee:.2f} | {int(count)} | {cash_rate:.2f}% | ${net:.2f} | {roi:.2f}% |")
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    args = parse_args()
    if args.as_of:
        try:
            as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date()
        except ValueError:
            print("Error: --as-of must be YYYY-MM-DD")
            return 1
    else:
        as_of = date.today()

    reviews = load_reviews(args.reviews_dir)
    filtered = filter_reviews(reviews, args.last, as_of)
    summary = build_summary_markdown(filtered, as_of=as_of, applied_last=args.last)

    args.insights_dir.mkdir(parents=True, exist_ok=True)
    output_path = args.insights_dir / "summary.md"
    output_path.write_text(summary, encoding="utf-8")

    print(f"Wrote insights summary: {output_path}")
    print(f"Reviews loaded: {len(reviews)} | Reviews used: {len(filtered)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
