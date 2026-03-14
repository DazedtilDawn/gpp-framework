#!/usr/bin/env python3
"""Harmony late-swap wrapper with strict game-time lock enforcement."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from late_swap_core import (
    DEFAULT_ARTIFACT,
    LOCAL_TZ,
    build_late_swap_inventory_payload,
    build_late_swap_recommendations_payload,
    build_prelock_watch_payload,
    generate_late_swap_report,
    infer_draftgroup_from_artifact,
    json_ready,
    load_artifact,
    load_dk_source,
    parse_timestamp,
    render_inventory_markdown,
    render_report_markdown,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Strict lock-aware late swap engine")
    parser.add_argument(
        "--artifact",
        default=str(DEFAULT_ARTIFACT),
        help="Path to Harmony latest_research.json artifact",
    )
    parser.add_argument(
        "--draftgroup",
        type=int,
        default=0,
        help="DraftKings draftgroup id. If omitted, infer from artifact games via lobby + draftables.",
    )
    parser.add_argument(
        "--dk-raw",
        default="",
        help="Optional local DK payload path (draftables JSON or SalaryContainer fixture)",
    )
    parser.add_argument(
        "--lineup-index",
        type=int,
        action="append",
        dest="lineup_indices",
        help="Optional zero-based lineup index. Repeat to target multiple lineups. Defaults to all.",
    )
    parser.add_argument(
        "--now",
        default="",
        help="Evaluation timestamp. Naive times are interpreted in America/New_York.",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Markdown late-swap report path (default: artifact sibling/late_swap_report.md)",
    )
    parser.add_argument(
        "--inventory-output",
        default="",
        help="Optional markdown lock inventory path (default: artifact sibling/late_swap_inventory.md)",
    )
    parser.add_argument(
        "--json-inventory-output",
        default="",
        help="Optional JSON inventory path (default: artifact sibling/late_swap_inventory.json)",
    )
    parser.add_argument(
        "--json-recommendations-output",
        default="",
        help="Optional JSON recommendations path (default: artifact sibling/late_swap_recommendations.json)",
    )
    parser.add_argument(
        "--prelock-watch-output",
        default="",
        help="Optional JSON prelock watch path (default: artifact sibling/prelock_swap_watch.json)",
    )
    return parser.parse_args()


def resolve_now(value: str) -> datetime:
    if value.strip():
        parsed = parse_timestamp(value.strip(), default_tz=LOCAL_TZ)
        if not parsed:
            raise ValueError(f"Could not parse --now value: {value}")
        return parsed
    return datetime.now(timezone.utc)


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json_ready(payload), indent=2, sort_keys=True))


def main() -> int:
    args = parse_args()
    artifact_path = Path(args.artifact).expanduser()
    if not artifact_path.exists():
        raise SystemExit(f"Artifact not found: {artifact_path}")

    payload = load_artifact(artifact_path)
    now_utc = resolve_now(args.now)

    draftgroup_id = int(args.draftgroup or 0)
    raw_path = Path(args.dk_raw).expanduser() if args.dk_raw.strip() else None
    if draftgroup_id <= 0 and raw_path is None:
        draftgroup_id = infer_draftgroup_from_artifact(payload)

    dk_state = load_dk_source(draftgroup_id=draftgroup_id, raw_path=raw_path)
    report = generate_late_swap_report(
        payload,
        dk_state,
        now_utc=now_utc,
        lineup_indices=args.lineup_indices,
    )

    output_path = Path(args.output).expanduser() if args.output.strip() else artifact_path.with_name("late_swap_report.md")
    inventory_path = (
        Path(args.inventory_output).expanduser()
        if args.inventory_output.strip()
        else artifact_path.with_name("late_swap_inventory.md")
    )
    inventory_json_path = (
        Path(args.json_inventory_output).expanduser()
        if args.json_inventory_output.strip()
        else artifact_path.with_name("late_swap_inventory.json")
    )
    recommendations_json_path = (
        Path(args.json_recommendations_output).expanduser()
        if args.json_recommendations_output.strip()
        else artifact_path.with_name("late_swap_recommendations.json")
    )
    prelock_watch_path = (
        Path(args.prelock_watch_output).expanduser()
        if args.prelock_watch_output.strip()
        else artifact_path.with_name("prelock_swap_watch.json")
    )
    write_text(output_path, render_report_markdown(report))
    write_text(inventory_path, render_inventory_markdown(report))
    write_json(inventory_json_path, build_late_swap_inventory_payload(report))
    write_json(recommendations_json_path, build_late_swap_recommendations_payload(report))
    write_json(prelock_watch_path, build_prelock_watch_payload(report))

    print(f"Late-swap report written: {output_path}")
    print(f"Lock inventory written: {inventory_path}")
    print(f"Late-swap inventory JSON written: {inventory_json_path}")
    print(f"Late-swap recommendations JSON written: {recommendations_json_path}")
    print(f"Prelock swap watch JSON written: {prelock_watch_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
