from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


API_VERSION = "v1"
RUN_MANIFEST_NAME = "run.json"
PRIMARY_ARTIFACT_NAMES = (
    "latest_research.json",
    "slate_brief.md",
    "portfolio_view.md",
    "portfolio_view.json",
    "run_compare.md",
    "run_compare.json",
    "bridge_audit.json",
    "prelock_status.json",
    "prelock_swap_watch.json",
    "late_swap_report.md",
    "late_swap_inventory.md",
    "late_swap_inventory.json",
    "late_swap_recommendations.json",
)
LOG_ARTIFACT_NAMES = ("run.log", "stdout.log", "timeline.jsonl")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RunFeatureFlags(BaseModel):
    v3: bool = True
    brief: bool = True
    portfolio: bool = True
    late_swap: bool = Field(default=False, alias="lateSwap")

    model_config = {"populate_by_name": True}


class RunOptions(BaseModel):
    sims: int = 200
    num_lineups: int = Field(default=3, alias="numLineups")
    mode: str = "gpp"
    strategy: str = "multi"
    features: RunFeatureFlags = Field(default_factory=RunFeatureFlags)

    model_config = {"populate_by_name": True}


class RunManifestV1(BaseModel):
    manifest_version: Literal["v1"] = Field(alias="manifestVersion")
    id: str
    kind: Literal["dfs-slate-run"] = "dfs-slate-run"
    source: Literal["war-room-gui"] = Field(default="war-room-gui")
    label: str
    created_at: str = Field(alias="createdAt")
    artifact_dir: str = Field(alias="artifactDir")
    slate_path: Optional[str] = Field(default=None, alias="slatePath")
    db_path: Optional[str] = Field(default=None, alias="dbPath")
    draftgroup_id: Optional[str] = Field(default=None, alias="draftgroupId")
    status: Optional[str] = None
    entry_safe: Optional[bool] = Field(default=None, alias="entrySafe")
    quarantine_reasons: List[str] = Field(default_factory=list, alias="quarantineReasons")
    launch_bucket: Optional[str] = Field(default=None, alias="launchBucket")
    options: RunOptions = Field(default_factory=RunOptions)

    model_config = {"populate_by_name": True}


class RunSummary(BaseModel):
    lineup_count: Optional[int] = Field(default=None, alias="lineupCount")
    primary_role: Optional[str] = Field(default=None, alias="primaryRole")
    avg_confidence: Optional[float] = Field(default=None, alias="avgConfidence")
    avg_fragility: Optional[float] = Field(default=None, alias="avgFragility")

    model_config = {"populate_by_name": True}


class RunArtifactsPresence(BaseModel):
    manifest: bool = False
    latest_research: bool = Field(default=False, alias="latestResearch")
    slate_brief: bool = Field(default=False, alias="slateBrief")
    portfolio_view_md: bool = Field(default=False, alias="portfolioViewMd")
    portfolio_view_json: bool = Field(default=False, alias="portfolioViewJson")
    run_compare_md: bool = Field(default=False, alias="runCompareMd")
    run_compare_json: bool = Field(default=False, alias="runCompareJson")
    bridge_audit: bool = Field(default=False, alias="bridgeAudit")
    prelock_status_json: bool = Field(default=False, alias="prelockStatusJson")
    prelock_swap_watch: bool = Field(default=False, alias="prelockSwapWatch")
    late_swap_report: bool = Field(default=False, alias="lateSwapReport")
    late_swap_inventory: bool = Field(default=False, alias="lateSwapInventory")
    late_swap_inventory_json: bool = Field(default=False, alias="lateSwapInventoryJson")
    late_swap_recommendations_json: bool = Field(default=False, alias="lateSwapRecommendationsJson")

    model_config = {"populate_by_name": True}


class RunArtifactRecord(BaseModel):
    name: str
    path: str
    kind: str
    size_bytes: int = Field(alias="sizeBytes")
    modified_at: str = Field(alias="modifiedAt")

    model_config = {"populate_by_name": True}


class RunRecord(BaseModel):
    id: str
    source_type: Literal["gui", "legacy"] = Field(alias="sourceType")
    kind: str = "dfs-slate-run"
    label: str
    status: str
    artifact_dir: str = Field(alias="artifactDir")
    manifest_path: Optional[str] = Field(default=None, alias="manifestPath")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    draftgroup_id: Optional[str] = Field(default=None, alias="draftgroupId")
    slate_path: Optional[str] = Field(default=None, alias="slatePath")
    db_path: Optional[str] = Field(default=None, alias="dbPath")
    artifacts: RunArtifactsPresence
    readiness: Optional["LaunchReadinessGate"] = None
    summary: RunSummary = Field(default_factory=RunSummary)
    issues: List[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


class SessionRecord(BaseModel):
    id: str
    openclaw_session_id: str = Field(alias="openclawSessionId")
    openclaw_key: Optional[str] = Field(default=None, alias="openclawKey")
    agent_id: str = Field(alias="agentId")
    label: str
    session_type: str = Field(alias="sessionType")
    status: str
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    attached_run_ids: List[str] = Field(default_factory=list, alias="attachedRunIds")
    parent_session_id: Optional[str] = Field(default=None, alias="parentSessionId")

    model_config = {"populate_by_name": True}


class SessionMessage(BaseModel):
    id: str
    role: str
    text: str
    timestamp: str
    source: str = "openclaw"


class SessionCreateRequest(BaseModel):
    agent: str
    label: str
    attached_run_id: Optional[str] = Field(default=None, alias="attachedRunId")
    session_type: str = Field(default="war-room", alias="sessionType")

    model_config = {"populate_by_name": True}


class SessionForkRequest(BaseModel):
    label: Optional[str] = None


class SessionAttachRunRequest(BaseModel):
    run_id: str = Field(alias="runId")

    model_config = {"populate_by_name": True}


class SessionMessageRequest(BaseModel):
    message: str
    thinking: Optional[str] = None


class LearningDecisionContract(BaseModel):
    learning_id: str = Field(alias="learningId")
    target_status: str = Field(alias="targetStatus")
    expected_fingerprint: str = Field(alias="expectedFingerprint")
    expected_current_status: str = Field(alias="expectedCurrentStatus")
    expected_recommendation: str = Field(alias="expectedRecommendation")
    expected_occurrences: Optional[int] = Field(default=None, alias="expectedOccurrences")
    expected_distinct_slate_dates: Optional[int] = Field(default=None, alias="expectedDistinctSlateDates")
    source_report_path: Optional[str] = Field(default=None, alias="sourceReportPath")
    reviewed_at: Optional[str] = Field(default=None, alias="reviewedAt")

    model_config = {"populate_by_name": True}


class LearningPreviewRequest(BaseModel):
    decision_contract: LearningDecisionContract = Field(alias="decisionContract")

    model_config = {"populate_by_name": True}


class LearningApplyRequest(BaseModel):
    decision_contract: LearningDecisionContract = Field(alias="decisionContract")
    reason: str
    operator: Optional[str] = None

    model_config = {"populate_by_name": True}


class LearningRefreshRequest(BaseModel):
    learning_id: str = Field(alias="learningId")
    target_status: Optional[str] = Field(default=None, alias="targetStatus")

    model_config = {"populate_by_name": True}


class LaunchRunRequest(BaseModel):
    draftgroup_id: int = Field(alias="draftgroupId")
    period_id: Optional[int] = Field(default=None, alias="periodId")
    label: Optional[str] = None
    slate_bucket: Optional[str] = Field(default=None, alias="slateBucket")
    options: RunOptions = Field(default_factory=RunOptions)

    model_config = {"populate_by_name": True}


class LaunchReadinessCheck(BaseModel):
    code: str
    label: str
    phase: Literal["prelaunch", "postrun"]
    severity: Literal["hard", "warn"]
    status: Literal["pass", "warn", "fail"]
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)


class LaunchReadinessGate(BaseModel):
    entry_safe: bool = Field(alias="entrySafe")
    quarantined: bool
    reason_codes: List[str] = Field(default_factory=list, alias="reasonCodes")
    checks: List[LaunchReadinessCheck] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    signal_quality: str = Field(default="medium", alias="signalQuality")
    run_quality_level: str = Field(default="caution", alias="runQualityLevel")
    run_quality_banner: Optional[str] = Field(default=None, alias="runQualityBanner")
    signal_quality_reasons: List[str] = Field(default_factory=list, alias="signalQualityReasons")
    projection_coverage_pct: float = Field(default=0.0, alias="projectionCoveragePct")
    ownership_coverage_pct: float = Field(default=0.0, alias="ownershipCoveragePct")
    zero_projection_filtered_count: int = Field(default=0, alias="zeroProjectionFilteredCount")
    zero_projection_filtered_pct_raw: float = Field(default=0.0, alias="zeroProjectionFilteredPctRaw")
    zero_projection_in_bridge_pct: float = Field(default=0.0, alias="zeroProjectionInBridgePct")
    projection_source_mix: Dict[str, Any] = Field(default_factory=dict, alias="projectionSourceMix")
    ownership_source_mix: Dict[str, Any] = Field(default_factory=dict, alias="ownershipSourceMix")
    status_source_mix: Dict[str, Any] = Field(default_factory=dict, alias="statusSourceMix")
    fallback_projection_pct: float = Field(default=0.0, alias="fallbackProjectionPct")
    ghost_player_excluded_count: int = Field(default=0, alias="ghostPlayerExcludedCount")
    ghost_player_warn_count: int = Field(default=0, alias="ghostPlayerWarnCount")
    single_source_cheap_value_count: int = Field(default=0, alias="singleSourceCheapValueCount")
    single_source_cheap_value_core_count: int = Field(default=0, alias="singleSourceCheapValueCoreCount")
    ghost_player_core_shell_count: int = Field(default=0, alias="ghostPlayerCoreShellCount")
    source_health_score: float = Field(default=100.0, alias="sourceHealthScore")

    model_config = {"populate_by_name": True}


class LaunchSlateRecord(BaseModel):
    id: str
    draftgroup_id: int = Field(alias="draftgroupId")
    period_id: Optional[int] = Field(default=None, alias="periodId")
    label: str
    slate_bucket: str = Field(alias="slateBucket")
    game_count: int = Field(alias="gameCount")
    player_count: int = Field(alias="playerCount")
    start_time: str = Field(alias="startTime")
    start_time_et: str = Field(alias="startTimeEt")
    slate_date: str = Field(alias="slateDate")
    launchable: bool = True
    issues: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class LaunchProgressStep(BaseModel):
    key: str
    label: str
    state: Literal["pending", "current", "complete", "failed"]
    detail: Optional[str] = None


class LaunchProgressRecord(BaseModel):
    current_phase: str = Field(alias="currentPhase")
    current_label: str = Field(alias="currentLabel")
    current_message: str = Field(alias="currentMessage")
    active: bool
    terminal: bool
    steps: List[LaunchProgressStep] = Field(default_factory=list)
    log_tail: List[str] = Field(default_factory=list, alias="logTail")

    model_config = {"populate_by_name": True}


class LaunchRunRecord(BaseModel):
    id: str
    run_id: str = Field(alias="runId")
    status: str
    label: str
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    draftgroup_id: int = Field(alias="draftgroupId")
    period_id: Optional[int] = Field(default=None, alias="periodId")
    slate_bucket: str = Field(alias="slateBucket")
    slate_date: str = Field(alias="slateDate")
    artifact_dir: str = Field(alias="artifactDir")
    manifest_path: str = Field(alias="manifestPath")
    log_path: str = Field(alias="logPath")
    bridge_path: Optional[str] = Field(default=None, alias="bridgePath")
    provenance_path: Optional[str] = Field(default=None, alias="provenancePath")
    launchable: bool = True
    entry_safe: Optional[bool] = Field(default=None, alias="entrySafe")
    error: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    readiness: Optional[LaunchReadinessGate] = None
    progress: Optional[LaunchProgressRecord] = None

    model_config = {"populate_by_name": True}


class IndexRefreshResult(BaseModel):
    indexed_count: int = Field(alias="indexedCount")
    missing_count: int = Field(alias="missingCount")
    warnings: List[str] = Field(default_factory=list)
    indexed_at: str = Field(alias="indexedAt")

    model_config = {"populate_by_name": True}


def success_envelope(data: Dict[str, Any], meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "ok": True,
        "version": API_VERSION,
        "data": data,
        "meta": meta or {},
    }


def error_envelope(code: str, message: str, status_code: int, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "ok": False,
        "version": API_VERSION,
        "error": {
            "code": code,
            "message": message,
            "status": status_code,
            "details": details or {},
        },
    }
