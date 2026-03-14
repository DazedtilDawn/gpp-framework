from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .learning_inbox import (
    REVIEW_EVENT_TYPE,
    SNAPSHOT_EVENT_TYPE,
    age_seconds,
    history_for_learning,
    humanize_seconds,
    latest_activity_event,
    load_decision_artifacts,
    parse_timestamp,
    record_review_preview,
    review_state_signature,
    sync_recommendation_snapshots,
    timeline_for_learning,
)
from .learning_operations import (
    build_escalations,
    build_follow_ups,
    build_projection_health,
    build_queue_health,
    sweep_reason_for_item,
)
from .settings import WarRoomSettings


class LearningServiceError(RuntimeError):
    pass


RECENTLY_CHANGED_WINDOW_SECONDS = 72 * 3600
BUCKET_ORDER = {
    "ready_now": 0,
    "needs_refresh": 1,
    "recently_changed": 2,
    "blocked": 3,
}
RECOMMENDATION_ORDER = {
    "promote_approved": 0,
    "promote_validate": 1,
    "promote_rejected": 2,
    "watch": 3,
    "no_change": 4,
}


class LearningService:
    def __init__(self, settings: WarRoomSettings) -> None:
        self.settings = settings
        self._scripts_loaded = False

    def _ensure_scripts_loaded(self) -> None:
        if self._scripts_loaded:
            return
        scripts_root = Path(__file__).resolve().parents[1] / "scripts"
        if str(scripts_root) not in sys.path:
            sys.path.insert(0, str(scripts_root))
        from learning_decision_apply import apply_decision, legal_actions_for_learning, preview_decision  # type: ignore
        from learning_ledger import load_ledger_events  # type: ignore
        from upgrade_candidate_report import build_report, render_markdown  # type: ignore

        self._apply_decision = apply_decision
        self._build_report = build_report
        self._legal_actions_for_learning = legal_actions_for_learning
        self._load_ledger_events = load_ledger_events
        self._preview_decision = preview_decision
        self._render_markdown = render_markdown
        self._scripts_loaded = True

    def _seed_ledger_if_needed(self) -> Path:
        ledger_path = self.settings.learning_ledger_path
        if ledger_path.exists():
            return ledger_path
        fallback = self.settings.zeus_root / "missions" / "learning-ledger-v1" / "artifacts" / "live" / "learning_ledger.jsonl"
        if fallback.exists():
            ledger_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fallback, ledger_path)
            return ledger_path
        raise LearningServiceError(f"Learning ledger not found: {ledger_path}")

    def _persist_report(self, report: dict) -> None:
        self.settings.learning_report_json_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings.learning_report_json_path.write_text(
            json.dumps(report, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        self.settings.learning_report_md_path.write_text(self._render_markdown(report), encoding="utf-8")

    def _build_live_report(self) -> tuple[Path, dict, list[dict]]:
        self._ensure_scripts_loaded()
        ledger_path = self._seed_ledger_if_needed()
        report = self._build_report(ledger_path)
        report["ledger_path"] = str(ledger_path)
        self._persist_report(report)
        activity_events = sync_recommendation_snapshots(
            self.settings.learning_activity_path,
            report,
            self._legal_actions_for_learning,
        )
        return ledger_path, report, activity_events

    def _load_live_state(self) -> tuple[Path, dict, list[dict], list[dict], list[dict]]:
        ledger_path, report, activity_events = self._build_live_report()
        ledger_events = self._load_ledger_events(ledger_path)
        decision_artifacts = load_decision_artifacts(self.settings.learning_decisions_root)
        return ledger_path, report, activity_events, ledger_events, decision_artifacts

    def _review_context(self, learning: dict, report: dict) -> dict:
        return {
            "learningId": str(learning.get("learning_id", "")),
            "sourceReportPath": str(self.settings.learning_report_json_path),
            "reviewedAt": str(report.get("generated_at", "")),
            "expectedFingerprint": str(learning.get("recommendation_fingerprint", "")),
            "expectedCurrentStatus": str(learning.get("current_status", "")),
            "expectedRecommendation": str(learning.get("recommendation", "")),
            "expectedOccurrences": int(learning.get("occurrence_count", 0)),
            "expectedDistinctSlateDates": int(learning.get("distinct_slate_date_count", 0)),
        }

    def _normalize_action(self, action: dict) -> dict:
        return {
            "targetStatus": str(action.get("target_status", action.get("targetStatus", ""))),
            "label": str(action.get("label", "")),
            "recommended": bool(action.get("recommended", False)),
            "recommendation": str(action.get("recommendation", "")),
            "recommendationReason": str(action.get("recommendation_reason", action.get("recommendationReason", ""))),
        }

    def _normalize_learning(self, learning: dict, report: dict) -> dict:
        actions = [self._normalize_action(action) for action in self._legal_actions_for_learning(learning)]
        return {
            "id": str(learning.get("learning_id", "")),
            "claim": str(learning.get("claim", "")),
            "lane": str(learning.get("lane", "")),
            "category": str(learning.get("category", "")),
            "type": str(learning.get("type", "")),
            "currentStatus": str(learning.get("current_status", "")),
            "currentStatusReason": str(learning.get("current_status_reason", "")),
            "recommendation": str(learning.get("recommendation", "")),
            "recommendationReason": str(learning.get("recommendation_reason", "")),
            "recommendationFingerprint": str(learning.get("recommendation_fingerprint", "")),
            "occurrenceCount": int(learning.get("occurrence_count", 0)),
            "distinctSlateDateCount": int(learning.get("distinct_slate_date_count", 0)),
            "sourceConfidenceCounts": dict(learning.get("source_confidence_counts", {}) or {}),
            "learningConfidenceCounts": dict(learning.get("learning_confidence_counts", {}) or {}),
            "firstSeenAt": str(learning.get("first_seen_at", "")),
            "lastSeenAt": str(learning.get("last_seen_at", "")),
            "statusHistory": list(learning.get("status_history", []) or []),
            "evidenceExamples": list(learning.get("evidence_examples", []) or []),
            "actionable": bool(actions),
            "legalActions": actions,
            "reviewContext": self._review_context(learning, report),
        }

    def _find_learning(self, report: dict, learning_id: str) -> Optional[dict]:
        for learning in report.get("learnings", []) or []:
            if str(learning.get("learning_id", "")) == learning_id:
                return learning
        return None

    def _preview_request_kwargs(self, decision_contract: dict, operator: str = "") -> dict:
        report_path = str(decision_contract.get("sourceReportPath", "")).strip()
        return {
            "ledger_path": self._seed_ledger_if_needed(),
            "report_path": Path(report_path).expanduser() if report_path else None,
            "learning_id": str(decision_contract.get("learningId", "")),
            "target_status": str(decision_contract.get("targetStatus", "")),
            "operator": operator,
            "expected_fingerprint": str(decision_contract.get("expectedFingerprint", "")),
            "expected_current_status": str(decision_contract.get("expectedCurrentStatus", "")),
            "expected_recommendation": str(decision_contract.get("expectedRecommendation", "")),
            "expected_occurrences": decision_contract.get("expectedOccurrences"),
            "expected_distinct_slate_dates": decision_contract.get("expectedDistinctSlateDates"),
        }

    def _normalize_snapshot(self, snapshot: Optional[dict]) -> Optional[dict]:
        if snapshot is None:
            return None
        return {
            "learningId": str(snapshot.get("learning_id", "")),
            "claim": str(snapshot.get("claim", "")),
            "lane": str(snapshot.get("lane", "")),
            "category": str(snapshot.get("category", "")),
            "currentStatus": snapshot.get("current_status"),
            "recommendation": snapshot.get("recommendation"),
            "occurrenceCount": snapshot.get("occurrence_count"),
            "distinctSlateDateCount": snapshot.get("distinct_slate_date_count"),
            "recommendationFingerprint": snapshot.get("recommendation_fingerprint"),
            "reportPath": str(snapshot.get("report_path", "")),
            "reviewedAt": str(snapshot.get("report_generated_at", "")),
        }

    def _normalize_decision_result(self, result: dict) -> dict:
        decision_contract = result.get("decision_contract", {}) or {}
        return {
            "timestamp": str(result.get("timestamp", "")),
            "decisionId": str(result.get("decision_id", "")),
            "resultCode": str(result.get("result_code", "")),
            "resultMessage": str(result.get("result_message", "")),
            "validated": bool(result.get("validated", False)),
            "applied": bool(result.get("applied", False)),
            "idempotentReplay": bool(result.get("idempotent_replay", False)),
            "staleReview": bool(result.get("stale_review", False)),
            "statusEventId": result.get("status_event_id"),
            "decisionArtifactPath": result.get("decision_artifact_path"),
            "sourceLedgerPath": str(result.get("source_ledger_path", "")),
            "sourceReportPath": str(result.get("source_report_path", "")),
            "decisionContract": {
                "learningId": str(decision_contract.get("learning_id", "")),
                "targetStatus": str(decision_contract.get("target_status", "")),
                "expectedFingerprint": str(decision_contract.get("expected_fingerprint", "")),
                "expectedCurrentStatus": str(decision_contract.get("expected_current_status", "")),
                "expectedRecommendation": str(decision_contract.get("expected_recommendation", "")),
                "expectedOccurrences": decision_contract.get("expected_occurrences"),
                "expectedDistinctSlateDates": decision_contract.get("expected_distinct_slate_dates"),
                "sourceReportPath": str(decision_contract.get("source_report_path", "")),
                "reviewedAt": str(decision_contract.get("reviewed_at", "")),
            },
            "reviewedSnapshot": self._normalize_snapshot(result.get("reviewed_snapshot")),
            "liveSnapshot": self._normalize_snapshot(result.get("live_snapshot")),
            "validationChecks": list(result.get("validation_checks", []) or []),
            "validationDiff": [
                {
                    "field": str(item.get("field", "")),
                    "reviewed": item.get("reviewed"),
                    "live": item.get("live"),
                    "matches": bool(item.get("matches", False)),
                }
                for item in result.get("validation_diff", []) or []
            ],
            "legalActions": [self._normalize_action(action) for action in result.get("legal_actions", []) or []],
        }

    def _preview(self, decision_contract: dict) -> dict:
        self._ensure_scripts_loaded()
        return self._normalize_decision_result(self._preview_decision(**self._preview_request_kwargs(decision_contract)))

    def _record_preview(self, preview_result: dict, *, mode: str) -> list[dict]:
        return record_review_preview(self.settings.learning_activity_path, preview_result, mode=mode)

    def _preview_and_record(self, decision_contract: dict, *, mode: str) -> dict:
        normalized = self._preview(decision_contract)
        self._record_preview(normalized, mode=mode)
        return normalized

    def _latest_review_event_for_target(
        self,
        activity_events: list[dict],
        learning_id: str,
        target_status: str,
    ) -> Optional[dict]:
        latest: Optional[dict] = None
        latest_ts = datetime.min.replace(tzinfo=timezone.utc)
        for event in activity_events:
            if str(event.get("event_type", "")) != REVIEW_EVENT_TYPE:
                continue
            if str(event.get("learning_id", "")) != learning_id:
                continue
            if str(event.get("target_status", "")) != target_status:
                continue
            event_ts = parse_timestamp(str(event.get("timestamp", ""))) or datetime.min.replace(tzinfo=timezone.utc)
            if event_ts >= latest_ts:
                latest = event
                latest_ts = event_ts
        return latest

    def _material_review_change(
        self,
        previous_review_event: Optional[dict],
        preview_result: dict,
    ) -> bool:
        if previous_review_event is None:
            return True
        previous_payload = {
            "decisionContract": previous_review_event.get("decision_contract") or {},
            "resultCode": previous_review_event.get("result_code"),
            "staleReview": previous_review_event.get("stale_review"),
            "liveSnapshot": previous_review_event.get("live_snapshot"),
            "validationDiff": previous_review_event.get("validation_diff") or [],
        }
        return review_state_signature(previous_payload) != review_state_signature(preview_result)

    def _latest_decision_artifact(self, decision_artifacts: list[dict], learning_id: str) -> Optional[dict]:
        latest: Optional[dict] = None
        latest_ts = datetime.min.replace(tzinfo=timezone.utc)
        for artifact in decision_artifacts:
            if str(((artifact.get("decisionContract") or {}).get("learningId", ""))) != learning_id:
                continue
            artifact_ts = parse_timestamp(str(artifact.get("timestamp", ""))) or datetime.min.replace(tzinfo=timezone.utc)
            if artifact_ts >= latest_ts:
                latest = artifact
                latest_ts = artifact_ts
        return latest

    def _recent_change(self, learning: dict, latest_decision: Optional[dict], now: datetime) -> tuple[Optional[str], Optional[str]]:
        latest_status_change = None
        for event in reversed(learning.get("statusHistory", []) or []):
            if str(event.get("event_type", "")) == "status_changed":
                latest_status_change = event
                break

        candidates: list[tuple[datetime, str]] = []
        if latest_status_change:
            parsed = parse_timestamp(str(latest_status_change.get("timestamp", "")))
            if parsed is not None:
                candidates.append((parsed, "recent_status_change"))
        if latest_decision:
            parsed = parse_timestamp(str(latest_decision.get("timestamp", "")))
            if parsed is not None:
                result_code = str(latest_decision.get("resultCode", ""))
                if result_code == "applied":
                    candidates.append((parsed, "recent_decision_applied"))
                elif result_code == "idempotent_replay":
                    candidates.append((parsed, "recent_idempotent_replay"))

        if not candidates:
            return None, None
        candidates.sort(key=lambda item: item[0], reverse=True)
        latest_ts, reason = candidates[0]
        if int((now - latest_ts).total_seconds()) <= RECENTLY_CHANGED_WINDOW_SECONDS:
            return latest_ts.isoformat().replace("+00:00", "Z"), reason
        return None, None

    def _stale_reason(self, preview_result: dict) -> str:
        for item in preview_result.get("validationDiff", []) or []:
            if bool(item.get("matches", False)):
                continue
            field = str(item.get("field", ""))
            if field == "currentStatus":
                return "stale_current_status_changed"
            if field == "recommendation":
                return "stale_recommendation_changed"
            if field == "occurrenceCount":
                return "stale_occurrence_count_changed"
            if field == "distinctSlateDateCount":
                return "stale_slate_date_count_changed"
            if field == "recommendationFingerprint":
                return "stale_fingerprint_mismatch"

        result_code = str(preview_result.get("resultCode", ""))
        if result_code == "refused_recommendation_target_mismatch":
            return "stale_recommendation_changed"
        if result_code == "refused_no_effect_transition":
            return "stale_already_acted_on"
        if result_code == "refused_expected_field_mismatch":
            return "stale_expected_field_mismatch"
        if result_code == "refused_fingerprint_mismatch":
            return "stale_fingerprint_mismatch"
        return "stale_review_mismatch"

    def _blocked_reason(self, learning: dict) -> str:
        current_status = str(learning.get("currentStatus", ""))
        recommendation = str(learning.get("recommendation", ""))
        if current_status == "approved":
            return "finalized_approved"
        if current_status == "rejected":
            return "finalized_rejected"
        if current_status == "validate":
            return "already_validated"
        if recommendation == "watch" and int(learning.get("occurrenceCount", 0)) <= 1:
            return "watch_only_single_occurrence"
        if recommendation == "watch" and int(learning.get("distinctSlateDateCount", 0)) <= 1:
            return "watch_only_insufficient_cross_slate_evidence"
        return "no_legal_action_available"

    def _actionable_since(self, learning: dict, activity_events: list[dict]) -> Optional[str]:
        if not learning.get("legalActions"):
            return None
        snapshots = history_for_learning(activity_events, str(learning.get("id", "")), SNAPSHOT_EVENT_TYPE)
        current_status = str(learning.get("currentStatus", ""))
        current_recommendation = str(learning.get("recommendation", ""))
        since: Optional[str] = None
        for event in reversed(snapshots):
            snapshot = event.get("snapshot", {}) or {}
            if not snapshot.get("legalActions"):
                break
            if str(snapshot.get("currentStatus", "")) != current_status:
                break
            if str(snapshot.get("recommendation", "")) != current_recommendation:
                break
            since = str(event.get("timestamp", ""))
        return since

    def _current_status_started_at(self, learning: dict) -> Optional[str]:
        current_status = str(learning.get("currentStatus", ""))
        for event in reversed(learning.get("statusHistory", []) or []):
            if str(event.get("status", "")) == current_status:
                return str(event.get("timestamp", ""))
        return str(learning.get("firstSeenAt", "")) or None

    def _build_aging(
        self,
        learning: dict,
        *,
        activity_events: list[dict],
        latest_review_event: Optional[dict],
        bucket: str,
        now: datetime,
    ) -> dict:
        actionable_since = self._actionable_since(learning, activity_events)
        last_reviewed_at = str((latest_review_event or {}).get("timestamp", ""))
        current_status_started_at = self._current_status_started_at(learning)
        stale_age_seconds = age_seconds(now, last_reviewed_at) if bucket == "needs_refresh" else None
        return {
            "firstSeenAt": str(learning.get("firstSeenAt", "")),
            "lastReviewedAt": last_reviewed_at,
            "currentStatusStartedAt": current_status_started_at or "",
            "actionableSince": actionable_since or "",
            "timeInCurrentStatusSeconds": age_seconds(now, current_status_started_at or ""),
            "timeInCurrentStatusLabel": humanize_seconds(age_seconds(now, current_status_started_at or "")),
            "timeSinceActionableSeconds": age_seconds(now, actionable_since or "") if actionable_since else None,
            "timeSinceActionableLabel": humanize_seconds(age_seconds(now, actionable_since or "")) if actionable_since else None,
            "staleAgeSeconds": stale_age_seconds,
            "staleAgeLabel": humanize_seconds(stale_age_seconds),
        }

    def _build_inbox_item(
        self,
        learning: dict,
        *,
        activity_events: list[dict],
        decision_artifacts: list[dict],
        now: datetime,
    ) -> dict:
        learning_id = str(learning.get("id", ""))
        latest_review_event = latest_activity_event(activity_events, learning_id, REVIEW_EVENT_TYPE)
        latest_review = None
        if latest_review_event:
            latest_review = self._preview_and_record(dict(latest_review_event.get("decision_contract", {}) or {}), mode="preview")

        latest_decision = self._latest_decision_artifact(decision_artifacts, learning_id)
        recent_change_at, recent_reason = self._recent_change(learning, latest_decision, now)

        stale_reason = None
        if latest_review and (latest_review.get("staleReview") or latest_review.get("resultCode") != "preview_ready"):
            stale_reason = self._stale_reason(latest_review)

        if recent_reason:
            bucket = "recently_changed"
            disposition_reason = recent_reason
        elif stale_reason:
            bucket = "needs_refresh"
            disposition_reason = stale_reason
        elif learning.get("legalActions"):
            bucket = "ready_now"
            disposition_reason = "ready_recommendation_supported"
        else:
            bucket = "blocked"
            disposition_reason = self._blocked_reason(learning)

        aging = self._build_aging(
            learning,
            activity_events=activity_events,
            latest_review_event=latest_review_event,
            bucket=bucket,
            now=now,
        )
        return {
            **learning,
            "bucket": bucket,
            "dispositionReason": disposition_reason,
            "staleReason": stale_reason,
            "lastReview": {
                "timestamp": str(latest_review_event.get("timestamp", "")) if latest_review_event else "",
                "mode": str(latest_review_event.get("review_mode", "")) if latest_review_event else "",
                "targetStatus": str(latest_review_event.get("target_status", "")) if latest_review_event else "",
            }
            if latest_review_event
            else None,
            "latestPreview": latest_review,
            "latestDecision": latest_decision,
            "recentChangeAt": recent_change_at,
            "aging": aging,
            "followUpRequired": bucket in {"ready_now", "needs_refresh"} or bool(learning.get("legalActions")),
        }

    def _sort_inbox_item(self, item: dict) -> tuple:
        source_confidence = item.get("sourceConfidenceCounts", {}) or {}
        return (
            BUCKET_ORDER.get(str(item.get("bucket", "blocked")), 99),
            RECOMMENDATION_ORDER.get(str(item.get("recommendation", "watch")), 99),
            -int(source_confidence.get("high", 0)),
            -int(item.get("occurrenceCount", 0)),
            -int(item.get("distinctSlateDateCount", 0)),
            -int((item.get("aging", {}) or {}).get("timeSinceActionableSeconds") or 0),
            -int((item.get("aging", {}) or {}).get("staleAgeSeconds") or 0),
            str(item.get("id", "")),
        )

    def _summarize_inbox(self, items: list[dict]) -> dict:
        summary = {
            "byBucket": {},
            "byLane": {},
            "byDispositionReason": {},
        }
        lane_pressure: dict[str, dict] = {}
        for item in items:
            bucket = str(item.get("bucket", "blocked"))
            lane = str(item.get("lane", ""))
            reason = str(item.get("dispositionReason", ""))
            summary["byBucket"][bucket] = summary["byBucket"].get(bucket, 0) + 1
            summary["byLane"][lane] = summary["byLane"].get(lane, 0) + 1
            summary["byDispositionReason"][reason] = summary["byDispositionReason"].get(reason, 0) + 1
            lane_entry = lane_pressure.setdefault(
                lane,
                {"lane": lane, "readyNow": 0, "needsRefresh": 0, "recentlyChanged": 0, "blocked": 0},
            )
            if bucket == "ready_now":
                lane_entry["readyNow"] += 1
            elif bucket == "needs_refresh":
                lane_entry["needsRefresh"] += 1
            elif bucket == "recently_changed":
                lane_entry["recentlyChanged"] += 1
            else:
                lane_entry["blocked"] += 1
        summary["lanePressure"] = sorted(lane_pressure.values(), key=lambda item: item["lane"])
        return summary

    def _build_inbox_items(self) -> tuple[Path, dict, list[dict], list[dict], list[dict], list[dict]]:
        ledger_path, report, activity_events, ledger_events, decision_artifacts = self._load_live_state()
        now = datetime.now(timezone.utc)
        items = [
            self._build_inbox_item(self._normalize_learning(learning, report), activity_events=activity_events, decision_artifacts=decision_artifacts, now=now)
            for learning in report.get("learnings", []) or []
        ]
        items.sort(key=self._sort_inbox_item)
        return ledger_path, report, activity_events, ledger_events, decision_artifacts, items

    def _build_operations_view(self) -> dict:
        ledger_path, report, activity_events, ledger_events, decision_artifacts, items = self._build_inbox_items()
        now = datetime.now(timezone.utc)
        queue_health = build_queue_health(
            items,
            activity_events=activity_events,
            ledger_events=ledger_events,
            decision_artifacts=decision_artifacts,
            now=now,
        )
        escalations = build_escalations(items, now=now)
        follow_ups = build_follow_ups(items)
        health = build_projection_health(
            report,
            items,
            activity_events=activity_events,
            ledger_events=ledger_events,
            decision_artifacts=decision_artifacts,
        )
        return {
            "ledgerPath": str(ledger_path),
            "reportPath": str(self.settings.learning_report_json_path),
            "activityPath": str(self.settings.learning_activity_path),
            "generatedAt": str(report.get("generated_at", "")),
            "queueHealth": queue_health,
            "escalations": escalations,
            "followUps": follow_ups,
            "health": health,
            "items": items,
        }

    def status(self) -> dict:
        try:
            operations = self._build_operations_view()
            return {
                "ok": True,
                "ledgerPath": operations["ledgerPath"],
                "reportPath": operations["reportPath"],
                "activityPath": operations["activityPath"],
                "recommendationCount": operations["queueHealth"]["totalItems"],
                "inboxSummary": self._summarize_inbox(operations["items"]),
                "operationsSummary": {
                    "escalationCount": len(operations["escalations"]),
                    "followUpCount": len(operations["followUps"]),
                    "healthStatus": operations["health"]["status"],
                    "staleRate": operations["queueHealth"]["staleRate"],
                },
            }
        except LearningServiceError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "ledgerPath": str(self.settings.learning_ledger_path),
                "reportPath": str(self.settings.learning_report_json_path),
                "activityPath": str(self.settings.learning_activity_path),
                "recommendationCount": 0,
                "inboxSummary": {"byBucket": {}, "byLane": {}, "byDispositionReason": {}, "lanePressure": []},
                "operationsSummary": {"escalationCount": 0, "followUpCount": 0, "healthStatus": "error", "staleRate": 0.0},
            }

    def list_recommendations(self) -> dict:
        ledger_path, report, _, _, _, items = self._build_inbox_items()
        return {
            "ledgerPath": str(ledger_path),
            "reportPath": str(self.settings.learning_report_json_path),
            "generatedAt": str(report.get("generated_at", "")),
            "summary": dict(report.get("summary", {}) or {}),
            "recommendations": [
                {
                    key: value
                    for key, value in item.items()
                    if key not in {"bucket", "dispositionReason", "staleReason", "latestPreview", "latestDecision", "recentChangeAt", "aging", "followUpRequired", "lastReview"}
                }
                for item in items
            ],
        }

    def get_recommendation(self, learning_id: str) -> dict:
        ledger_path, report, _, _, _, items = self._build_inbox_items()
        item = next((item for item in items if item["id"] == learning_id), None)
        if item is None:
            raise LearningServiceError(f"Learning not found: {learning_id}")
        recommendation = {
            key: value
            for key, value in item.items()
            if key not in {"bucket", "dispositionReason", "staleReason", "latestPreview", "latestDecision", "recentChangeAt", "aging", "followUpRequired", "lastReview"}
        }
        return {
            "ledgerPath": str(ledger_path),
            "reportPath": str(self.settings.learning_report_json_path),
            "generatedAt": str(report.get("generated_at", "")),
            "recommendation": recommendation,
        }

    def list_inbox(self) -> dict:
        ledger_path, report, _, _, _, items = self._build_inbox_items()
        return {
            "ledgerPath": str(ledger_path),
            "reportPath": str(self.settings.learning_report_json_path),
            "activityPath": str(self.settings.learning_activity_path),
            "generatedAt": str(report.get("generated_at", "")),
            "summary": self._summarize_inbox(items),
            "items": items,
        }

    def get_inbox_item(self, learning_id: str) -> dict:
        ledger_path, report, activity_events, ledger_events, decision_artifacts, items = self._build_inbox_items()
        item = next((item for item in items if item["id"] == learning_id), None)
        if item is None:
            raise LearningServiceError(f"Learning not found: {learning_id}")
        return {
            "ledgerPath": str(ledger_path),
            "reportPath": str(self.settings.learning_report_json_path),
            "activityPath": str(self.settings.learning_activity_path),
            "generatedAt": str(report.get("generated_at", "")),
            "item": item,
            "timeline": timeline_for_learning(learning_id, ledger_events, activity_events, decision_artifacts),
        }

    def operations_summary(self) -> dict:
        operations = self._build_operations_view()
        return {
            "ledgerPath": operations["ledgerPath"],
            "reportPath": operations["reportPath"],
            "activityPath": operations["activityPath"],
            "generatedAt": operations["generatedAt"],
            "queueHealth": operations["queueHealth"],
            "escalations": operations["escalations"],
            "followUps": operations["followUps"],
            "health": operations["health"],
        }

    def operations_escalations(self) -> dict:
        operations = self._build_operations_view()
        return {
            "generatedAt": operations["generatedAt"],
            "escalations": operations["escalations"],
        }

    def operations_follow_ups(self) -> dict:
        operations = self._build_operations_view()
        return {
            "generatedAt": operations["generatedAt"],
            "followUps": operations["followUps"],
        }

    def operations_health(self) -> dict:
        operations = self._build_operations_view()
        return {
            "generatedAt": operations["generatedAt"],
            "health": operations["health"],
        }

    def refresh_stale_operations(self) -> dict:
        ledger_line_count_before = 0
        if self._seed_ledger_if_needed().exists():
            ledger_line_count_before = len(self.settings.learning_ledger_path.read_text(encoding="utf-8").splitlines())

        ledger_path, report, activity_events, ledger_events, decision_artifacts, items = self._build_inbox_items()
        now = datetime.now(timezone.utc)
        results: list[dict] = []

        for item in items:
            sweep_reason = sweep_reason_for_item(item, now=now)
            if not sweep_reason:
                continue
            target_status = str(((item.get("lastReview") or {}).get("targetStatus")) or "")
            if not target_status:
                actions = item.get("legalActions", []) or []
                if actions:
                    target_status = str(actions[0].get("targetStatus", ""))
            if not target_status:
                results.append(
                    {
                        "learningId": item["id"],
                        "targetStatus": "",
                        "sweepReasonCode": sweep_reason,
                        "previousBucket": item["bucket"],
                        "previousDispositionReason": item["dispositionReason"],
                        "resultCode": "no_legal_action_available",
                        "staleReview": bool(item.get("staleReason")),
                        "materialChanged": False,
                        "persistedReviewEvent": False,
                    }
                )
                continue

            decision_contract = {
                **(item.get("reviewContext", {}) or {}),
                "learningId": item["id"],
                "targetStatus": target_status,
            }
            preview = self._preview(decision_contract)
            previous_review_event = self._latest_review_event_for_target(activity_events, item["id"], target_status)
            material_changed = self._material_review_change(previous_review_event, preview)
            if material_changed:
                activity_events = self._record_preview(preview, mode="sweep")
            results.append(
                {
                    "learningId": item["id"],
                    "targetStatus": target_status,
                    "sweepReasonCode": sweep_reason,
                    "previousBucket": item["bucket"],
                    "previousDispositionReason": item["dispositionReason"],
                    "resultCode": preview.get("resultCode"),
                    "staleReview": bool(preview.get("staleReview", False)),
                    "materialChanged": material_changed,
                    "persistedReviewEvent": material_changed,
                    "preview": preview,
                }
            )

        refreshed_inbox = self.list_inbox()
        refreshed_items = {item["id"]: item for item in refreshed_inbox.get("items", []) or []}
        for result in results:
            refreshed_item = refreshed_items.get(str(result.get("learningId", "")))
            if refreshed_item is not None:
                result["currentBucket"] = refreshed_item.get("bucket")
                result["currentDispositionReason"] = refreshed_item.get("dispositionReason")
                result["bucketChanged"] = result.get("previousBucket") != refreshed_item.get("bucket")
            else:
                result["currentBucket"] = result.get("previousBucket")
                result["currentDispositionReason"] = result.get("previousDispositionReason")
                result["bucketChanged"] = False

        bucket_transitions: dict[str, int] = {}
        changed_count = 0
        unchanged_count = 0
        skipped_count = 0
        for result in results:
            if result.get("resultCode") == "no_legal_action_available":
                skipped_count += 1
            elif result.get("materialChanged"):
                changed_count += 1
            else:
                unchanged_count += 1
            transition = f"{result.get('previousBucket', 'unknown')}->{result.get('currentBucket', result.get('previousBucket', 'unknown'))}"
            bucket_transitions[transition] = bucket_transitions.get(transition, 0) + 1

        ledger_line_count_after = len(self.settings.learning_ledger_path.read_text(encoding="utf-8").splitlines())
        return {
            "generatedAt": str(report.get("generated_at", "")),
            "ledgerPath": str(ledger_path),
            "reportPath": str(self.settings.learning_report_json_path),
            "activityPath": str(self.settings.learning_activity_path),
            "eligibleCount": len(results),
            "changedCount": changed_count,
            "unchangedCount": unchanged_count,
            "skippedCount": skipped_count,
            "ledgerLineCountBefore": ledger_line_count_before,
            "ledgerLineCountAfter": ledger_line_count_after,
            "results": results,
            "summary": {
                "byOutcome": {
                    "changed": changed_count,
                    "unchanged": unchanged_count,
                    "skipped": skipped_count,
                },
                "byBucketTransition": bucket_transitions,
            },
            "inbox": refreshed_inbox,
        }

    def preview_decision(self, decision_contract: dict) -> dict:
        return self._preview_and_record(decision_contract, mode="preview")

    def refresh_review(self, learning_id: str, *, target_status: Optional[str] = None) -> dict:
        detail = self.get_inbox_item(learning_id)
        item = detail["item"]
        target = str(target_status or "").strip()
        if not target:
            actions = item.get("legalActions", []) or []
            if actions:
                target = str(actions[0].get("targetStatus", ""))
        if not target:
            return {
                "refreshed": False,
                "resultCode": "no_legal_action_available",
                "item": item,
                "timeline": detail["timeline"],
                "preview": None,
            }

        decision_contract = {
            **(item.get("reviewContext", {}) or {}),
            "learningId": learning_id,
            "targetStatus": target,
        }
        preview = self._preview_and_record(decision_contract, mode="refresh")
        refreshed_detail = self.get_inbox_item(learning_id)
        return {
            "refreshed": True,
            "resultCode": preview.get("resultCode"),
            "preview": preview,
            "item": refreshed_detail["item"],
            "timeline": refreshed_detail["timeline"],
        }

    def apply_decision(self, decision_contract: dict, *, reason: str, operator: str = "War Room") -> dict:
        self._ensure_scripts_loaded()
        result = self._apply_decision(
            **self._preview_request_kwargs(decision_contract, operator=operator),
            reason=reason,
        )
        normalized = self._normalize_decision_result(result)
        refreshed = self.get_inbox_item(str(decision_contract.get("learningId", "")))
        return {
            **normalized,
            "recommendation": refreshed["item"],
            "timeline": refreshed["timeline"],
        }
