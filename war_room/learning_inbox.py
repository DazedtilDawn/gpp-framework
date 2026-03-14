from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Sequence


REVIEW_EVENT_TYPE = "review_preview"
SNAPSHOT_EVENT_TYPE = "recommendation_snapshot"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_timestamp(value: str) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def hash_payload(prefix: str, payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return prefix + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def load_jsonl(path: Path) -> List[dict]:
    if not path.exists():
        return []
    rows: List[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        rows.append(json.loads(text))
    return rows


def append_jsonl(path: Path, events: Sequence[dict]) -> None:
    if not events:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event, sort_keys=True) + "\n")


def normalize_legal_actions(actions: Sequence[dict]) -> List[dict]:
    normalized: List[dict] = []
    for action in actions:
        normalized.append(
            {
                "targetStatus": str(action.get("target_status", action.get("targetStatus", ""))),
                "label": str(action.get("label", "")),
                "recommended": bool(action.get("recommended", False)),
                "recommendation": str(action.get("recommendation", "")),
                "recommendationReason": str(action.get("recommendation_reason", action.get("recommendationReason", ""))),
            }
        )
    return normalized


def recommendation_snapshot_signature(snapshot: dict) -> str:
    return hash_payload(
        "snapshot-",
        {
            "learningId": str(snapshot.get("learningId", "")),
            "currentStatus": str(snapshot.get("currentStatus", "")),
            "recommendation": str(snapshot.get("recommendation", "")),
            "recommendationFingerprint": str(snapshot.get("recommendationFingerprint", "")),
            "occurrenceCount": int(snapshot.get("occurrenceCount", 0)),
            "distinctSlateDateCount": int(snapshot.get("distinctSlateDateCount", 0)),
            "legalActions": list(snapshot.get("legalActions", []) or []),
        },
    )


def review_signature(preview_result: dict, mode: str) -> str:
    decision_contract = preview_result.get("decisionContract", {}) or {}
    live_snapshot = preview_result.get("liveSnapshot", {}) or {}
    return hash_payload(
        "review-",
        {
            "mode": mode,
            "learningId": str(decision_contract.get("learningId", "")),
            "targetStatus": str(decision_contract.get("targetStatus", "")),
            "expectedFingerprint": str(decision_contract.get("expectedFingerprint", "")),
            "resultCode": str(preview_result.get("resultCode", "")),
            "staleReview": bool(preview_result.get("staleReview", False)),
            "liveStatus": str(live_snapshot.get("currentStatus", "")),
            "liveRecommendation": str(live_snapshot.get("recommendation", "")),
            "liveFingerprint": str(live_snapshot.get("recommendationFingerprint", "")),
        },
    )


def review_state_signature(preview_result: dict) -> str:
    decision_contract = preview_result.get("decisionContract", {}) or {}
    return hash_payload(
        "review-state-",
        {
            "learningId": str(decision_contract.get("learningId", "")),
            "targetStatus": str(decision_contract.get("targetStatus", "")),
            "resultCode": str(preview_result.get("resultCode", "")),
            "staleReview": bool(preview_result.get("staleReview", False)),
            "liveSnapshot": preview_result.get("liveSnapshot") or {},
            "validationDiff": preview_result.get("validationDiff", []) or [],
        },
    )


def latest_activity_event(events: Sequence[dict], learning_id: str, event_type: str) -> Optional[dict]:
    latest: Optional[dict] = None
    latest_key: tuple = (datetime.min.replace(tzinfo=timezone.utc), -1)
    for index, event in enumerate(events):
        if str(event.get("learning_id", "")) != learning_id:
            continue
        if str(event.get("event_type", "")) != event_type:
            continue
        current_key = (parse_timestamp(str(event.get("timestamp", ""))) or datetime.min.replace(tzinfo=timezone.utc), index)
        if current_key >= latest_key:
            latest = event
            latest_key = current_key
    return latest


def sync_recommendation_snapshots(
    activity_path: Path,
    report: dict,
    legal_actions_for_learning: Callable[[dict], Sequence[dict]],
) -> List[dict]:
    events = load_jsonl(activity_path)
    latest_by_learning: dict[str, str] = {}
    for event in events:
        if str(event.get("event_type", "")) != SNAPSHOT_EVENT_TYPE:
            continue
        learning_id = str(event.get("learning_id", ""))
        if learning_id:
            latest_by_learning[learning_id] = str(event.get("snapshot_signature", ""))

    appended: List[dict] = []
    generated_at = str(report.get("generated_at", "")) or utc_now()
    report_path = str(report.get("ledger_path", ""))
    for learning in report.get("learnings", []) or []:
        legal_actions = normalize_legal_actions(legal_actions_for_learning(learning))
        snapshot = {
            "learningId": str(learning.get("learning_id", "")),
            "claim": str(learning.get("claim", "")),
            "lane": str(learning.get("lane", "")),
            "category": str(learning.get("category", "")),
            "currentStatus": str(learning.get("current_status", "")),
            "recommendation": str(learning.get("recommendation", "")),
            "recommendationReason": str(learning.get("recommendation_reason", "")),
            "recommendationFingerprint": str(learning.get("recommendation_fingerprint", "")),
            "occurrenceCount": int(learning.get("occurrence_count", 0)),
            "distinctSlateDateCount": int(learning.get("distinct_slate_date_count", 0)),
            "legalActions": legal_actions,
            "reportGeneratedAt": generated_at,
            "reportPath": report_path,
        }
        signature = recommendation_snapshot_signature(snapshot)
        learning_id = snapshot["learningId"]
        if latest_by_learning.get(learning_id) == signature:
            continue
        event = {
            "event_id": hash_payload(
                "activity-",
                {
                    "learningId": learning_id,
                    "signature": signature,
                    "timestamp": generated_at,
                },
            ),
            "event_type": SNAPSHOT_EVENT_TYPE,
            "learning_id": learning_id,
            "timestamp": generated_at,
            "snapshot_signature": signature,
            "snapshot": snapshot,
        }
        appended.append(event)
        latest_by_learning[learning_id] = signature

    append_jsonl(activity_path, appended)
    return events + appended


def record_review_preview(activity_path: Path, preview_result: dict, *, mode: str) -> List[dict]:
    events = load_jsonl(activity_path)
    decision_contract = preview_result.get("decisionContract", {}) or {}
    learning_id = str(decision_contract.get("learningId", ""))
    target_status = str(decision_contract.get("targetStatus", ""))
    if not learning_id or not target_status:
        return events

    signature = review_signature(preview_result, mode)
    latest_signature = ""
    for event in events:
        if str(event.get("event_type", "")) != REVIEW_EVENT_TYPE:
            continue
        if str(event.get("learning_id", "")) != learning_id:
            continue
        if str(event.get("target_status", "")) != target_status:
            continue
        latest_signature = str(event.get("review_signature", latest_signature))
    if latest_signature == signature:
        return events

    event = {
        "event_id": hash_payload(
            "activity-",
            {
                "learningId": learning_id,
                "targetStatus": target_status,
                "signature": signature,
                "timestamp": str(preview_result.get("timestamp", "")) or utc_now(),
            },
        ),
        "event_type": REVIEW_EVENT_TYPE,
        "learning_id": learning_id,
        "target_status": target_status,
        "timestamp": str(preview_result.get("timestamp", "")) or utc_now(),
        "review_mode": mode,
        "review_signature": signature,
        "result_code": str(preview_result.get("resultCode", "")),
        "result_message": str(preview_result.get("resultMessage", "")),
        "stale_review": bool(preview_result.get("staleReview", False)),
        "decision_contract": preview_result.get("decisionContract", {}) or {},
        "reviewed_snapshot": preview_result.get("reviewedSnapshot"),
        "live_snapshot": preview_result.get("liveSnapshot"),
        "validation_diff": preview_result.get("validationDiff", []) or [],
        "validation_checks": preview_result.get("validationChecks", []) or [],
        "legal_actions": preview_result.get("legalActions", []) or [],
    }
    append_jsonl(activity_path, [event])
    return events + [event]


def load_decision_artifacts(decisions_root: Path) -> List[dict]:
    if not decisions_root.exists():
        return []
    artifacts: List[dict] = []
    for path in sorted(decisions_root.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        decision_contract = payload.get("decisionContract") or payload.get("decision_contract") or {}
        normalized = {
            "decisionId": str(payload.get("decisionId", payload.get("decision_id", ""))),
            "timestamp": str(payload.get("timestamp", "")),
            "resultCode": str(payload.get("resultCode", payload.get("result_code", ""))),
            "resultMessage": str(payload.get("resultMessage", payload.get("result_message", ""))),
            "statusEventId": payload.get("statusEventId", payload.get("status_event_id")),
            "decisionContract": {
                "learningId": str(decision_contract.get("learningId", decision_contract.get("learning_id", ""))),
                "targetStatus": str(decision_contract.get("targetStatus", decision_contract.get("target_status", ""))),
                "expectedFingerprint": str(decision_contract.get("expectedFingerprint", decision_contract.get("expected_fingerprint", ""))),
            },
            "artifactPath": str(path),
        }
        artifacts.append(normalized)
    return artifacts


def history_for_learning(events: Sequence[dict], learning_id: str, event_type: str) -> List[dict]:
    filtered = [event for event in events if str(event.get("learning_id", "")) == learning_id and str(event.get("event_type", "")) == event_type]
    filtered.sort(key=lambda event: (parse_timestamp(str(event.get("timestamp", ""))) or datetime.min.replace(tzinfo=timezone.utc), str(event.get("event_id", ""))))
    return filtered


def timeline_for_learning(
    learning_id: str,
    ledger_events: Sequence[dict],
    activity_events: Sequence[dict],
    decision_artifacts: Sequence[dict],
) -> List[dict]:
    timeline: List[dict] = []
    for event in ledger_events:
        if str(event.get("learning_id", "")) != learning_id:
            continue
        event_type = str(event.get("event_type", ""))
        if event_type == "recorded":
            timeline.append(
                {
                    "id": str(event.get("event_id", "")),
                    "timestamp": str(event.get("timestamp", "")),
                    "type": "recorded",
                    "title": "Observation recorded",
                    "summary": str(event.get("status_reason", "")) or str(event.get("claim", "")),
                    "data": {
                        "status": str(event.get("status", "")),
                        "sourceConfidence": str(event.get("source_verdict_confidence", "")),
                        "learningConfidence": str(event.get("learning_confidence", "")),
                        "sourceArtifact": str(event.get("source_artifact", "")),
                    },
                }
            )
        elif event_type == "status_changed":
            timeline.append(
                {
                    "id": str(event.get("event_id", "")),
                    "timestamp": str(event.get("timestamp", "")),
                    "type": "status_changed",
                    "title": f"Status changed to {event.get('status', '')}",
                    "summary": str(event.get("status_reason", "")),
                    "data": {
                        "previousStatus": str(event.get("previous_status", "")),
                        "status": str(event.get("status", "")),
                    },
                }
            )

    for event in activity_events:
        if str(event.get("learning_id", "")) != learning_id:
            continue
        event_type = str(event.get("event_type", ""))
        if event_type == SNAPSHOT_EVENT_TYPE:
            snapshot = event.get("snapshot", {}) or {}
            timeline.append(
                {
                    "id": str(event.get("event_id", "")),
                    "timestamp": str(event.get("timestamp", "")),
                    "type": "recommendation_snapshot",
                    "title": f"Recommendation snapshot: {snapshot.get('recommendation', '')}",
                    "summary": f"Status {snapshot.get('currentStatus', '')} · {snapshot.get('occurrenceCount', 0)} occurrences · {snapshot.get('distinctSlateDateCount', 0)} slate dates",
                    "data": snapshot,
                }
            )
        elif event_type == REVIEW_EVENT_TYPE:
            stale = bool(event.get("stale_review", False))
            title = "Review drifted" if stale else "Review refreshed"
            timeline.append(
                {
                    "id": str(event.get("event_id", "")),
                    "timestamp": str(event.get("timestamp", "")),
                    "type": "review_preview",
                    "title": title,
                    "summary": str(event.get("result_message", "")),
                    "data": {
                        "mode": str(event.get("review_mode", "")),
                        "targetStatus": str(event.get("target_status", "")),
                        "resultCode": str(event.get("result_code", "")),
                        "staleReview": stale,
                        "validationDiff": list(event.get("validation_diff", []) or []),
                    },
                }
            )

    for artifact in decision_artifacts:
        decision_contract = artifact.get("decisionContract", {}) or {}
        if str(decision_contract.get("learningId", "")) != learning_id:
            continue
        timeline.append(
            {
                "id": str(artifact.get("decisionId", "")),
                "timestamp": str(artifact.get("timestamp", "")),
                "type": "decision_artifact",
                "title": f"Decision {artifact.get('resultCode', '')}",
                "summary": str(artifact.get("resultMessage", "")),
                "data": {
                    "targetStatus": str(decision_contract.get("targetStatus", "")),
                    "resultCode": str(artifact.get("resultCode", "")),
                    "decisionArtifactPath": str(artifact.get("artifactPath", "")),
                    "statusEventId": artifact.get("statusEventId"),
                },
            }
        )

    timeline.sort(
        key=lambda item: (parse_timestamp(str(item.get("timestamp", ""))) or datetime.min.replace(tzinfo=timezone.utc), str(item.get("id", ""))),
        reverse=True,
    )
    return timeline


def age_seconds(now: datetime, timestamp: str) -> Optional[int]:
    parsed = parse_timestamp(timestamp)
    if parsed is None:
        return None
    return max(int((now - parsed).total_seconds()), 0)


def humanize_seconds(seconds: Optional[int]) -> Optional[str]:
    if seconds is None:
        return None
    remaining = int(seconds)
    days, remaining = divmod(remaining, 86400)
    hours, remaining = divmod(remaining, 3600)
    minutes, _ = divmod(remaining, 60)
    parts: List[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)
