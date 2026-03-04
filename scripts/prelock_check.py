#!/usr/bin/env python3
"""
prelock_check.py — Pre-Lock Status Check for DraftKings lineups.

Usage:
  python3 prelock_check.py --draftgroup 142852 --players "Bam Adebayo,Tyler Herro"
  python3 prelock_check.py --draftgroup 142852 --lineup lineup.txt
  python3 prelock_check.py --draftgroup 142852 --lineup lineup.csv --slate slate.csv
"""

import argparse
import csv
import json
import sys
import unicodedata
import urllib.request
from collections import defaultdict

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DK_API = "https://api.draftkings.com/draftgroups/v1/draftgroups/{}/draftables"
FPPG_ATTR_ID = 219
GAME_CONFIRMED_ATTR_ID = 100  # playerGameAttributes id=100 'true' = confirmed game activity

# Statuses that mean the player is definitely OUT
HARD_OUT_STATUSES = {"O", "IR", "OUT", "INR", "DL", "IL", "SUSP", "INACTIVE"}
# Statuses that are risky
SOFT_FLAG_STATUSES = {"Q", "QUES", "QUESTIONABLE", "DOUBTFUL", "D", "GTD"}


# ---------------------------------------------------------------------------
# Name normalisation
# ---------------------------------------------------------------------------
def _nfkd(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def normalize_name(name: str) -> str:
    """Lowercase, strip accents, collapse whitespace, drop punctuation."""
    n = _nfkd(name.strip().lower())
    n = "".join(c if c.isalnum() or c.isspace() else " " for c in n)
    return " ".join(n.split())


# ---------------------------------------------------------------------------
# DK API helpers
# ---------------------------------------------------------------------------
def fetch_draftables(draftgroup_id: int) -> dict:
    url = DK_API.format(draftgroup_id)
    req = urllib.request.Request(url, headers={"User-Agent": "prelock-check/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def get_fppg(player: dict) -> float:
    for attr in player.get("draftStatAttributes", []):
        if attr["id"] == FPPG_ATTR_ID:
            try:
                return float(attr["value"])
            except (ValueError, TypeError):
                pass
    return 0.0


def has_game_confirmed(player: dict) -> bool:
    for attr in player.get("playerGameAttributes", []):
        if attr.get("id") == GAME_CONFIRMED_ATTR_ID and str(attr.get("value", "")).lower() == "true":
            return True
    return False


def player_status_flag(player: dict):
    """
    Returns (flag_level, reason):
      "HARD" — definitely out
      "SOFT" — questionable / unconfirmed
      "OK"   — confirmed active
    """
    status = (player.get("status") or "").strip().upper()
    disabled = player.get("isDisabled", False)
    alerts = player.get("draftAlerts", [])

    if disabled:
        return "HARD", "DISABLED"
    if status in HARD_OUT_STATUSES:
        return "HARD", f"STATUS={status}"
    if alerts:
        msgs = [a.get("message", "") for a in alerts if a.get("message")]
        return "SOFT", "; ".join(msgs) if msgs else "HAS ALERTS"
    if status in SOFT_FLAG_STATUSES:
        return "SOFT", f"STATUS={status}"
    if not has_game_confirmed(player):
        return "SOFT", "UNCONFIRMED (no lineup signal)"
    return "OK", "ACTIVE"


def status_confidence(level: str, reason: str) -> tuple[str, float]:
    """Map status to human-readable confidence rank + numeric score."""
    r = (reason or "").upper()
    if level == "OK":
        return "HIGH", 1.0
    if level == "HARD":
        return "NONE", 0.0
    # SOFT bucket
    if "UNCONFIRMED" in r:
        return "LOW", 0.40
    if "DOUBTFUL" in r or "STATUS=D" in r:
        return "LOW", 0.35
    if "QUESTIONABLE" in r or "STATUS=Q" in r or "GTD" in r:
        return "MED", 0.55
    return "MED", 0.60


# ---------------------------------------------------------------------------
# Position helpers
# ---------------------------------------------------------------------------
def positions_for(player: dict) -> set:
    pos_str = player.get("position", "")
    return set(p.strip() for p in pos_str.split("/") if p.strip())


def can_fill_slot(candidate: dict, target_positions: set) -> bool:
    return bool(positions_for(candidate) & target_positions)


# ---------------------------------------------------------------------------
# Lineup parsing
# ---------------------------------------------------------------------------
def parse_lineup(args) -> list:
    if args.players:
        return [p.strip() for p in args.players.split(",") if p.strip()]
    if args.lineup:
        with open(args.lineup, newline="", encoding="utf-8") as f:
            sample = f.read(512)
            f.seek(0)
            if "," in sample.split("\n")[0]:
                reader = csv.DictReader(f)
                names = []
                for row in reader:
                    name = row.get("Name") or row.get("name") or ""
                    if name.strip():
                        names.append(name.strip())
                return names
            else:
                return [line.strip() for line in f if line.strip()]
    return []


# ---------------------------------------------------------------------------
# Slate projections
# ---------------------------------------------------------------------------
def load_slate_projections(path: str) -> dict:
    proj = {}
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = row.get("Name") or row.get("name") or row.get("Player") or ""
            pts_raw = row.get("Projected") or row.get("projected") or row.get("Proj") or "0"
            if name.strip():
                try:
                    proj[normalize_name(name)] = float(pts_raw)
                except ValueError:
                    pass
    return proj


# ---------------------------------------------------------------------------
# Draftables index (deduplicated by displayName+team)
# ---------------------------------------------------------------------------
def build_draftable_index(draftables: list) -> dict:
    seen = set()
    index = {}
    for p in draftables:
        key = (p["displayName"], p.get("teamAbbreviation", ""))
        if key in seen:
            continue
        seen.add(key)
        norm = normalize_name(p["displayName"])
        if norm not in index or p["salary"] > index[norm]["salary"]:
            index[norm] = p
    return index


def find_player(name: str, index: dict):
    norm = normalize_name(name)
    if norm in index:
        return index[norm]
    # Last-name fallback
    last = norm.split()[-1] if norm.split() else norm
    for k, v in index.items():
        if k.split()[-1] == last:
            return v
    return None


# ---------------------------------------------------------------------------
# Swap recommendation
# ---------------------------------------------------------------------------
def recommend_swap(
    flagged: dict,
    unique_draftables: list,
    salary_cap_remaining: int,
    slate_proj: dict,
    lineup_norm: set,
    used_swaps: set | None = None,
    allow_duplicate: bool = False,
):
    target_pos = positions_for(flagged)
    max_salary = flagged["salary"] + salary_cap_remaining
    used_swaps = used_swaps or set()

    # Build candidate pool: prefer fully confirmed (OK), fall back to SOFT
    ok_candidates = []
    soft_candidates = []
    for p in unique_draftables:
        cand_norm = normalize_name(p["displayName"])
        if p["displayName"] == flagged["displayName"]:
            continue
        if cand_norm in lineup_norm:
            continue
        if (not allow_duplicate) and cand_norm in used_swaps:
            continue
        if p["salary"] > max_salary:
            continue
        if not can_fill_slot(p, target_pos):
            continue

        flag_level, reason = player_status_flag(p)
        if flag_level == "HARD":
            continue

        proj = slate_proj.get(cand_norm, get_fppg(p))
        conf_rank, conf_score = status_confidence(flag_level, reason)
        item = (conf_score, proj, p, flag_level, reason, conf_rank)

        if flag_level == "OK":
            ok_candidates.append(item)
        else:
            soft_candidates.append(item)

    candidates = ok_candidates if ok_candidates else soft_candidates
    if not candidates:
        return None

    # sort by confidence, then projection
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    conf_score, proj, best, lvl, reason, conf_rank = candidates[0]
    best = dict(best)
    best["_proj"] = proj
    best["_is_soft"] = not bool(ok_candidates)  # fallback bucket
    best["_status_level"] = lvl
    best["_status_reason"] = reason
    best["_confidence_rank"] = conf_rank
    best["_confidence_score"] = conf_score
    best["_duplicate_allowed"] = allow_duplicate
    return best


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Pre-lock DraftKings lineup status check")
    parser.add_argument("--draftgroup", type=int, required=True, help="DK draftgroup ID")
    parser.add_argument("--players", type=str, help='Comma-separated player names')
    parser.add_argument("--lineup", type=str, help="Path to lineup file (.txt or .csv)")
    parser.add_argument("--slate", type=str, help="Slate CSV with Projected column")
    parser.add_argument("--salary-cap-remaining", type=int, default=0,
                        dest="salary_cap_remaining",
                        help="Extra cap space for upgrades (default 0)")
    args = parser.parse_args()

    lineup_names_raw = parse_lineup(args)
    if not lineup_names_raw:
        print("ERROR: No players provided. Use --players or --lineup.", file=sys.stderr)
        sys.exit(1)

    slate_proj = {}
    if args.slate:
        slate_proj = load_slate_projections(args.slate)
        print(f"Loaded {len(slate_proj)} projections from {args.slate}")

    print(f"\nFetching draftables for DraftGroup {args.draftgroup}...", flush=True)
    try:
        data = fetch_draftables(args.draftgroup)
    except Exception as e:
        print(f"ERROR: Could not fetch draftables — {e}", file=sys.stderr)
        sys.exit(1)

    all_draftables = data.get("draftables", [])
    index = build_draftable_index(all_draftables)
    unique_draftables = list(index.values())

    lineup_norm = {normalize_name(n) for n in lineup_names_raw}

    print(f"\nPRE-LOCK STATUS CHECK — DraftGroup {args.draftgroup}")
    print("=" * 52)

    flag_count = 0
    results = []
    used_swap_names = set()

    for raw_name in lineup_names_raw:
        player = find_player(raw_name, index)

        if player is None:
            flag_count += 1
            results.append({"raw": raw_name, "player": None,
                             "flag_level": "HARD", "reason": "NOT FOUND IN SLATE", "swap": None})
            continue

        flag_level, reason = player_status_flag(player)
        swap = None
        if flag_level != "OK":
            flag_count += 1
            swap = recommend_swap(
                player,
                unique_draftables,
                args.salary_cap_remaining,
                slate_proj,
                lineup_norm,
                used_swaps=used_swap_names,
                allow_duplicate=False,
            )
            # fallback: allow duplicate swap only if no unique candidate exists
            if swap is None:
                swap = recommend_swap(
                    player,
                    unique_draftables,
                    args.salary_cap_remaining,
                    slate_proj,
                    lineup_norm,
                    used_swaps=used_swap_names,
                    allow_duplicate=True,
                )
            if swap is not None:
                used_swap_names.add(normalize_name(swap["displayName"]))

        results.append({"raw": raw_name, "player": player,
                         "flag_level": flag_level, "reason": reason, "swap": swap})

    for r in results:
        p = r["player"]

        if p is None:
            print(f"⛔ {r['raw']:<26s} ???   — NOT FOUND IN SLATE")
            continue

        name  = p["displayName"]
        team  = p.get("teamAbbreviation", "???")
        sal   = p["salary"]
        lvl   = r["flag_level"]
        rsn   = r["reason"]

        if lvl == "OK":
            icon = "✅"
            line = f"✅ {name:<26s} {team:<5s} ${sal:,}  — ACTIVE"
        elif lvl == "SOFT":
            icon = "⚠️ "
            line = f"⚠️  {name:<25s} {team:<5s} ${sal:,}  — DNP-RISK ({rsn})"
        else:
            icon = "⛔"
            line = f"⛔ {name:<26s} {team:<5s} ${sal:,}  — OUT ({rsn})"

        print(line)

        if r["swap"]:
            sw = r["swap"]
            sw_proj = sw.get("_proj", get_fppg(sw))
            conf = sw.get("_confidence_rank", "UNK")
            note = " ⚠️ unconfirmed" if sw.get("_is_soft") else ""
            dup = " (duplicate fallback)" if sw.get("_duplicate_allowed") else ""
            print(f"   SWAP → {sw['displayName']} {sw.get('teamAbbreviation','???')} "
                  f"${sw['salary']:,} ({sw_proj:.1f} proj) [{conf}]{note}{dup}")

    print("=" * 52)
    if flag_count == 0:
        print("LINEUP STATUS: ✅ ALL CLEAR — safe to lock")
    else:
        print(f"LINEUP STATUS: {flag_count} FLAG{'S' if flag_count != 1 else ''} — review before lock")
    print()


if __name__ == "__main__":
    main()
