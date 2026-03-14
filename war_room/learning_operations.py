from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Sequence

from .learning_inbox import (
    REVIEW_EVENT_TYPE,
    SNAPSHOT_EVENT_TYPE,
    age_seconds,
    humanize_seconds,
    latest_activity_event,
    normalize_legal_actions,
    parse_timestamp,
    recommendation_snapshot_signature,
)


RECENT_ACTIVITY_WINDOW_SECONDS = 72 * 3600
REVIEW_SWEEP_MAX_AGE_SECONDS = 12 * 3600
READY_NOW_ESCALATION_AGE_SECONDS = 6 * 3600
STALE_BACKLOG_ESCALATION_THRESHOLD = 2
BLOCKED_BOTTLENECK_OCCURRENCES = 3
BLOCKED_BOTTLENECK_AGE_SECONDS = 24 * 3600
HIGH_PRIORITY_LANES = {"swap"}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stable_id(prefix: str, payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return prefix + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _bucket_counts(items: Sequence[dict]) -> dict[str, int]:
    counts = {"ready_now": 0, "needs_refresh": 0, "recently_changed": 0, "blocked": 0}
    for item in items:
        bucket = str(item.get("bucket", "blocked"))
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts


def _lane_counts(items: Sequence[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        lane = str(item.get("lane", ""))
        counts[lane] = counts.get(lane, 0) + 1
    return counts


def _disposition_counts(items: Sequence[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        reason = str(item.get("dispositionReason", ""))
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _lane_pressure(items: Sequence[dict]) -> list[dict]:
    pressure: dict[str, dict] = {}
    for item in items:
        lane = str(item.get("lane", ""))
        bucket = str(item.get("bucket", "blocked"))
        entry = pressure.setdefault(
            lane,
            {"lane": lane, "readyNow": 0, "needsRefresh": 0, "recentlyChanged": 0, "blocked": 0},
        )
        if bucket == "ready_now":
            entry["readyNow"] += 1
        elif bucket == "needs_refresh":
            entry["needsRefresh"] += 1
        elif bucket == "recently_changed":
            entry["recentlyChanged"] += 1
        else:
            entry["blocked"] += 1
    return sorted(pressure.values(), key=lambda item: item["lane"])


def _age_field(item: dict) -> Optional[int]:
    aging = item.get("aging", {}) or {}
    bucket = str(item.get("bucket", "blocked"))
    if bucket == "ready_now":
        return aging.get("timeSinceActionableSeconds")
    if bucket == "needs_refresh":
        return aging.get("staleAgeSeconds")
    return aging.get("timeInCurrentStatusSeconds")


def _age_summary(items: Iterable[dict]) -> dict:
    values = [int(value) for value in (_age_field(item) for item in items) if value is not None]
    count = len(values)
    if not count:
        return {
            "count": 0,
            "averageSeconds": None,
            "averageLabel": None,
            "maxSeconds": None,
            "maxLabel": None,
        }
    average = int(sum(values) / count)
    maximum = max(values)
    return {
        "count": count,
        "averageSeconds": average,
        "averageLabel": humanize_seconds(average),
        "maxSeconds": maximum,
        "maxLabel": humanize_seconds(maximum),
    }


def build_queue_health(
    items: Sequence[dict],
    *,
    activity_events: Sequence[dict],
    ledger_events: Sequence[dict],
    decision_artifacts: Sequence[dict],
    now: datetime,
) -> dict:
    total_items = len(items)
    bucket_counts = _bucket_counts(items)
    lane_counts = _lane_counts(items)
    reason_counts = _disposition_counts(items)
    cutoff = now - timedelta(seconds=RECENT_ACTIVITY_WINDOW_SECONDS)

    recent_decisions_applied = 0
    recent_idempotent = 0
    for artifact in decision_artifacts:
        parsed = parse_timestamp(str(artifact.get("timestamp", "")))
        if parsed is None or parsed < cutoff:
            continue
        result_code = str(artifact.get("resultCode", ""))
        if result_code == "applied":
            recent_decisions_applied += 1
        elif result_code == "idempotent_replay":
            recent_idempotent += 1

    recent_status_changes = 0
    for event in ledger_events:
        if str(event.get("event_type", "")) != "status_changed":
            continue
        parsed = parse_timestamp(str(event.get("timestamp", "")))
        if parsed is not None and parsed >= cutoff:
            recent_status_changes += 1

    recent_refreshes = 0
    recent_sweeps = 0
    for event in activity_events:
        if str(event.get("event_type", "")) != REVIEW_EVENT_TYPE:
            continue
        parsed = parse_timestamp(str(event.get("timestamp", "")))
        if parsed is None or parsed < cutoff:
            continue
        mode = str(event.get("review_mode", ""))
        if mode in {"refresh", "sweep"}:
            recent_refreshes += 1
        if mode == "sweep":
            recent_sweeps += 1

    return {
        "generatedAt": utc_now(),
        "totalItems": total_items,
        "byBucket": bucket_counts,
        "byLane": lane_counts,
        "byDispositionReason": reason_counts,
        "lanePressure": _lane_pressure(items),
        "staleRate": round((bucket_counts.get("needs_refresh", 0) / total_items), 4) if total_items else 0.0,
        "aging": {
            "readyNow": _age_summary(item for item in items if str(item.get("bucket", "")) == "ready_now"),
            "needsRefresh": _age_summary(item for item in items if str(item.get("bucket", "")) == "needs_refresh"),
            "recentlyChanged": _age_summary(item for item in items if str(item.get("bucket", "")) == "recently_changed"),
            "blocked": _age_summary(item for item in items if str(item.get("bucket", "")) == "blocked"),
        },
        "throughput": {
            "windowHours": int(RECENT_ACTIVITY_WINDOW_SECONDS / 3600),
            "recentDecisionsApplied": recent_decisions_applied,
            "recentIdempotentReplays": recent_idempotent,
            "recentStatusChanges": recent_status_changes,
            "recentRefreshReviews": recent_refreshes,
            "recentSweepReviews": recent_sweeps,
        },
    }


def sweep_reason_for_item(item: dict, *, now: datetime) -> Optional[str]:
    if str(item.get("bucket", "")) == "needs_refresh":
        return "stale_review_pending"
    if str(item.get("bucket", "")) != "ready_now":
        return None
    if not (item.get("legalActions") or []):
        return None
    last_review = ((item.get("lastReview") or {}).get("timestamp")) or ""
    if not last_review:
        return None
    review_age = age_seconds(now, str(last_review))
    if review_age is not None and review_age >= REVIEW_SWEEP_MAX_AGE_SECONDS:
        return "review_age_expired"
    return None


def build_escalations(items: Sequence[dict], *, now: datetime) -> list[dict]:
    escalations: list[dict] = []

    for item in items:
        bucket = str(item.get("bucket", ""))
        lane = str(item.get("lane", ""))
        age = int(((item.get("aging") or {}).get("timeSinceActionableSeconds")) or 0)
        if bucket == "ready_now" and lane in HIGH_PRIORITY_LANES:
            escalations.append(
                {
                    "id": _stable_id("esc-", {"type": "learning", "reason": "ready_high_priority_lane", "learningId": item.get("id")}),
                    "scope": "learning",
                    "severity": "high",
                    "reasonCode": "ready_high_priority_lane",
                    "title": f"{lane.title()} learning is ready now",
                    "summary": f"{item.get('claim', '')} is actionable in the {lane} lane and should be reviewed now.",
                    "learningId": item.get("id"),
                    "lane": lane,
                    "bucket": bucket,
                    "targetStatus": ((item.get("legalActions") or [{}])[0]).get("targetStatus"),
                    "recommendedAction": "open_decision_console",
                }
            )
        if bucket == "ready_now" and age >= READY_NOW_ESCALATION_AGE_SECONDS:
            escalations.append(
                {
                    "id": _stable_id("esc-", {"type": "learning", "reason": "ready_action_sla_breach", "learningId": item.get("id"), "age": age}),
                    "scope": "learning",
                    "severity": "medium",
                    "reasonCode": "ready_action_sla_breach",
                    "title": "Ready learning is aging in queue",
                    "summary": f"{item.get('claim', '')} has been actionable for {humanize_seconds(age)}.",
                    "learningId": item.get("id"),
                    "lane": lane,
                    "bucket": bucket,
                    "targetStatus": ((item.get("legalActions") or [{}])[0]).get("targetStatus"),
                    "recommendedAction": "review_or_apply",
                }
            )
        if (
            bucket == "blocked"
            and int(item.get("occurrenceCount", 0)) >= BLOCKED_BOTTLENECK_OCCURRENCES
            and int(((item.get("aging") or {}).get("timeInCurrentStatusSeconds")) or 0) >= BLOCKED_BOTTLENECK_AGE_SECONDS
        ):
            escalations.append(
                {
                    "id": _stable_id("esc-", {"type": "learning", "reason": "blocked_repeated_policy_bottleneck", "learningId": item.get("id")}),
                    "scope": "learning",
                    "severity": "low",
                    "reasonCode": "blocked_repeated_policy_bottleneck",
                    "title": "Repeated blocked learning is accumulating",
                    "summary": f"{item.get('claim', '')} is blocked despite repeated evidence and may need policy review.",
                    "learningId": item.get("id"),
                    "lane": lane,
                    "bucket": bucket,
                    "targetStatus": None,
                    "recommendedAction": "review_policy",
                }
            )

    by_lane: dict[str, int] = {}
    for item in items:
        if str(item.get("bucket", "")) == "needs_refresh":
            lane = str(item.get("lane", ""))
            by_lane[lane] = by_lane.get(lane, 0) + 1
    for lane, count in sorted(by_lane.items()):
        if count < STALE_BACKLOG_ESCALATION_THRESHOLD:
            continue
        escalations.append(
            {
                "id": _stable_id("esc-", {"type": "lane", "reason": "lane_stale_backlog", "lane": lane, "count": count}),
                "scope": "lane",
                "severity": "medium",
                "reasonCode": "lane_stale_backlog",
                "title": f"{lane.title()} lane stale backlog",
                "summary": f"{count} items in the {lane} lane need refresh and are building workflow debt.",
                "learningId": None,
                "lane": lane,
                "bucket": "needs_refresh",
                "targetStatus": None,
                "recommendedAction": "run_refresh_sweep",
            }
        )

    escalations.sort(
        key=lambda item: (
            SEVERITY_ORDER.get(str(item.get("severity", "low")), 99),
            str(item.get("lane", "")),
            str(item.get("learningId", "")),
            str(item.get("id", "")),
        )
    )
    return escalations


def _recommended_action(item: dict) -> Optional[dict]:
    actions = list(item.get("legalActions", []) or [])
    if not actions:
        return None
    for action in actions:
        if action.get("recommended"):
            return action
    return actions[0]


def build_follow_ups(items: Sequence[dict]) -> list[dict]:
    follow_ups: list[dict] = []
    for item in items:
        lane = str(item.get("lane", ""))
        bucket = str(item.get("bucket", ""))
        current_status = str(item.get("currentStatus", ""))
        disposition_reason = str(item.get("dispositionReason", ""))
        action = _recommended_action(item)

        action_type = ""
        title = ""
        summary = ""
        priority = "low"
        reason_code = ""
        target_status = None

        if bucket == "needs_refresh":
            action_type = "refresh_review"
            title = "Refresh stale review"
            summary = f"Refresh {item.get('claim', '')} against live ledger state before deciding."
            priority = "high"
            reason_code = "stale_review_pending"
        elif bucket == "ready_now" and action:
            target_status = str(action.get("targetStatus", ""))
            action_type = f"apply_{target_status}"
            title = action.get("label") or f"Apply {target_status}"
            summary = f"{item.get('claim', '')} is ready for a {target_status} decision."
            priority = "high" if lane in HIGH_PRIORITY_LANES else "medium"
            reason_code = "ready_recommendation_supported"
        elif current_status == "validate":
            if lane == "engine":
                action_type = "design_validation_backtest"
                title = "Design engine validation task"
                summary = f"Turn {item.get('claim', '')} into a bounded validation/backtest task."
                priority = "medium"
                reason_code = "validated_engine_learning"
            elif lane == "swap":
                action_type = "design_swap_contract"
                title = "Design swap contract follow-up"
                summary = f"Translate {item.get('claim', '')} into a structured late-swap contract task."
                priority = "high"
                reason_code = "validated_swap_learning"
            else:
                action_type = "update_process_playbook"
                title = "Capture process validation"
                summary = f"Document how {item.get('claim', '')} should be validated operationally."
                priority = "medium"
                reason_code = "validated_process_learning"
        elif current_status == "approved":
            action_type = f"prepare_{lane or 'learning'}_implementation"
            title = "Prepare implementation handoff"
            summary = f"{item.get('claim', '')} is approved and should move into implementation planning."
            priority = "high"
            reason_code = "approved_learning"
        elif disposition_reason.startswith("watch_only"):
            action_type = "collect_more_evidence"
            title = "Collect more evidence"
            summary = f"{item.get('claim', '')} needs more cross-slate evidence before action."
            priority = "medium"
            reason_code = disposition_reason
        elif disposition_reason == "already_validated":
            action_type = "review_validation_outcome"
            title = "Review validation outcome"
            summary = f"{item.get('claim', '')} is already in validate; review whether it should advance or be rejected."
            priority = "medium"
            reason_code = disposition_reason
        elif disposition_reason.startswith("finalized_"):
            action_type = "archive_learning"
            title = "Archive finalized learning"
            summary = f"{item.get('claim', '')} is finalized and can move out of the active queue."
            priority = "low"
            reason_code = disposition_reason
        else:
            continue

        follow_ups.append(
            {
                "id": _stable_id("follow-", {"learningId": item.get("id"), "actionType": action_type, "reason": reason_code}),
                "learningId": item.get("id"),
                "lane": lane,
                "category": item.get("category"),
                "bucket": bucket,
                "currentStatus": current_status,
                "priority": priority,
                "actionType": action_type,
                "targetStatus": target_status,
                "reasonCode": reason_code,
                "title": title,
                "summary": summary,
            }
        )

    follow_ups.sort(
        key=lambda item: (
            PRIORITY_ORDER.get(str(item.get("priority", "low")), 99),
            0 if str(item.get("bucket", "")) == "ready_now" else 1,
            str(item.get("lane", "")),
            str(item.get("learningId", "")),
        )
    )
    return follow_ups


def build_projection_health(
    report: dict,
    items: Sequence[dict],
    *,
    activity_events: Sequence[dict],
    ledger_events: Sequence[dict],
    decision_artifacts: Sequence[dict],
) -> dict:
    issues: list[dict] = []
    checks: list[dict] = []
    report_generated_at = str(report.get("generated_at", ""))
    report_path = str(report.get("ledger_path", ""))
    learning_ids = {str(item.get("id", "")) for item in items}
    status_event_ids = {
        str(event.get("event_id", ""))
        for event in ledger_events
        if str(event.get("event_type", "")) == "status_changed" and str(event.get("event_id", "")).strip()
    }

    snapshot_issue_count = 0
    for item in items:
        learning_id = str(item.get("id", ""))
        latest_snapshot = latest_activity_event(activity_events, learning_id, SNAPSHOT_EVENT_TYPE)
        if latest_snapshot is None:
            snapshot_issue_count += 1
            issues.append(
                {
                    "severity": "warning",
                    "code": "missing_recommendation_snapshot",
                    "learningId": learning_id,
                    "summary": f"Learning {learning_id} has no recommendation snapshot in activity history.",
                }
            )
            continue
        expected_snapshot = {
            "learningId": learning_id,
            "claim": str(item.get("claim", "")),
            "lane": str(item.get("lane", "")),
            "category": str(item.get("category", "")),
            "currentStatus": str(item.get("currentStatus", "")),
            "recommendation": str(item.get("recommendation", "")),
            "recommendationReason": str(item.get("recommendationReason", "")),
            "recommendationFingerprint": str(item.get("recommendationFingerprint", "")),
            "occurrenceCount": int(item.get("occurrenceCount", 0)),
            "distinctSlateDateCount": int(item.get("distinctSlateDateCount", 0)),
            "legalActions": normalize_legal_actions(item.get("legalActions", []) or []),
            "reportGeneratedAt": report_generated_at,
            "reportPath": report_path,
        }
        expected_signature = recommendation_snapshot_signature(expected_snapshot)
        actual_signature = str(latest_snapshot.get("snapshot_signature", ""))
        if expected_signature != actual_signature:
            snapshot_issue_count += 1
            issues.append(
                {
                    "severity": "warning",
                    "code": "snapshot_signature_mismatch",
                    "learningId": learning_id,
                    "summary": f"Learning {learning_id} snapshot signature does not match the current report projection.",
                }
            )
    checks.append(
        {
            "name": "snapshot_alignment",
            "ok": snapshot_issue_count == 0,
            "issueCount": snapshot_issue_count,
            "summary": "Recommendation snapshots align with the current report projection." if snapshot_issue_count == 0 else f"{snapshot_issue_count} snapshot alignment issue(s) found.",
        }
    )

    decision_issue_count = 0
    for artifact in decision_artifacts:
        if str(artifact.get("resultCode", "")) != "applied":
            continue
        status_event_id = str(artifact.get("statusEventId") or "")
        if not status_event_id:
            decision_issue_count += 1
            issues.append(
                {
                    "severity": "error",
                    "code": "decision_missing_status_event_id",
                    "learningId": str((artifact.get("decisionContract") or {}).get("learningId", "")),
                    "summary": f"Decision artifact {artifact.get('decisionId', '')} is missing a status event id.",
                }
            )
            continue
        if status_event_id not in status_event_ids:
            decision_issue_count += 1
            issues.append(
                {
                    "severity": "error",
                    "code": "decision_status_event_missing",
                    "learningId": str((artifact.get("decisionContract") or {}).get("learningId", "")),
                    "summary": f"Decision artifact {artifact.get('decisionId', '')} references missing status event {status_event_id}.",
                }
            )
    checks.append(
        {
            "name": "decision_alignment",
            "ok": decision_issue_count == 0,
            "issueCount": decision_issue_count,
            "summary": "Decision artifacts reconcile with ledger status events." if decision_issue_count == 0 else f"{decision_issue_count} decision alignment issue(s) found.",
        }
    )

    activity_issue_count = 0
    for event in activity_events:
        learning_id = str(event.get("learning_id", ""))
        if not learning_id:
            continue
        if learning_id not in learning_ids:
            activity_issue_count += 1
            issues.append(
                {
                    "severity": "warning",
                    "code": "activity_orphaned_learning",
                    "learningId": learning_id,
                    "summary": f"Activity event {event.get('event_id', '')} references missing learning {learning_id}.",
                }
            )
    checks.append(
        {
            "name": "activity_alignment",
            "ok": activity_issue_count == 0,
            "issueCount": activity_issue_count,
            "summary": "Activity history references active learnings only." if activity_issue_count == 0 else f"{activity_issue_count} activity alignment issue(s) found.",
        }
    )

    status = "ok"
    if any(issue.get("severity") == "error" for issue in issues):
        status = "error"
    elif issues:
        status = "warn"

    return {
        "generatedAt": utc_now(),
        "status": status,
        "ok": status == "ok",
        "checks": checks,
        "issues": issues,
    }
