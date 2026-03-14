from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .contracts import (
    LOG_ARTIFACT_NAMES,
    PRIMARY_ARTIFACT_NAMES,
    RUN_MANIFEST_NAME,
    IndexRefreshResult,
    RunArtifactRecord,
    RunArtifactsPresence,
    RunManifestV1,
    RunRecord,
    RunSummary,
    utc_now_iso,
)
from .registry import Registry
from .settings import WarRoomSettings


def artifact_kind(path: Path) -> str:
    if path.suffix == ".md":
        return "markdown"
    if path.suffix == ".json":
        return "json"
    if path.suffix == ".csv":
        return "csv"
    if path.suffix == ".log":
        return "log"
    if path.suffix == ".txt":
        return "text"
    return "file"


class ArtifactIndexer:
    def __init__(self, settings: WarRoomSettings):
        self.settings = settings

    def refresh_registry(self, registry: Registry) -> IndexRefreshResult:
        discovered, warnings = self.discover_runs()
        for run, artifacts in discovered:
            registry.upsert_run(run, artifacts)
        missing_count = registry.mark_missing_runs(run.id for run, _ in discovered)
        indexed_at = utc_now_iso()
        registry.set_app_state("last_indexed_at", indexed_at)
        return IndexRefreshResult(
            indexedCount=len(discovered),
            missingCount=missing_count,
            warnings=warnings,
            indexedAt=indexed_at,
        )

    def discover_runs(self) -> Tuple[List[Tuple[RunRecord, List[RunArtifactRecord]]], List[str]]:
        warnings: List[str] = []
        runs: List[Tuple[RunRecord, List[RunArtifactRecord]]] = []
        for run_dir in sorted(self._discover_gui_run_dirs()):
            run, artifacts, issues = self._build_run_record(run_dir, source_type="gui")
            warnings.extend(issues)
            runs.append((run, artifacts))
        for run_dir in sorted(self._discover_legacy_run_dirs()):
            if run_dir.is_relative_to(self.settings.runs_root):
                continue
            run, artifacts, issues = self._build_run_record(run_dir, source_type="legacy")
            warnings.extend(issues)
            runs.append((run, artifacts))
        return runs, warnings

    def provision_gui_run(self, manifest: RunManifestV1) -> Path:
        run_dir = self.settings.runs_root / manifest.id
        run_dir.mkdir(parents=True, exist_ok=False)
        manifest_path = run_dir / RUN_MANIFEST_NAME
        manifest_path.write_text(json.dumps(manifest.model_dump(mode="json", by_alias=True), indent=2, sort_keys=True) + "\n")
        return run_dir

    def _discover_gui_run_dirs(self) -> Set[Path]:
        self.settings.ensure_directories()
        return {child.resolve() for child in self.settings.runs_root.iterdir() if child.is_dir()}

    def _discover_legacy_run_dirs(self) -> Set[Path]:
        candidates: Set[Path] = set()
        for root in self.settings.legacy_artifact_roots:
            if not root.exists():
                continue
            root = root.resolve()
            if self._contains_primary_artifact(root):
                candidates.add(root)
            for artifact_name in PRIMARY_ARTIFACT_NAMES:
                for match in root.rglob(artifact_name):
                    candidates.add(match.parent.resolve())
        return candidates

    def _contains_primary_artifact(self, directory: Path) -> bool:
        return any((directory / name).exists() for name in PRIMARY_ARTIFACT_NAMES)

    def _build_run_record(self, run_dir: Path, source_type: str) -> Tuple[RunRecord, List[RunArtifactRecord], List[str]]:
        issues: List[str] = []
        manifest_path = run_dir / RUN_MANIFEST_NAME
        manifest: Optional[RunManifestV1] = None
        if manifest_path.exists():
            try:
                manifest = RunManifestV1.model_validate_json(manifest_path.read_text())
            except Exception as exc:
                issues.append(f"{run_dir}: invalid run.json manifest ({exc})")

        if source_type == "gui" and manifest is None:
            issues.append(f"{run_dir}: GUI run directory missing valid run.json manifest")

        artifact_records = self._collect_artifacts(run_dir)
        artifacts_presence = RunArtifactsPresence(
            manifest=manifest_path.exists(),
            latestResearch=(run_dir / "latest_research.json").exists(),
            slateBrief=(run_dir / "slate_brief.md").exists(),
            portfolioViewMd=(run_dir / "portfolio_view.md").exists(),
            portfolioViewJson=(run_dir / "portfolio_view.json").exists(),
            runCompareMd=(run_dir / "run_compare.md").exists(),
            runCompareJson=(run_dir / "run_compare.json").exists(),
            bridgeAudit=(run_dir / "bridge_audit.json").exists(),
            prelockStatusJson=(run_dir / "prelock_status.json").exists(),
            prelockSwapWatch=(run_dir / "prelock_swap_watch.json").exists(),
            lateSwapReport=(run_dir / "late_swap_report.md").exists(),
            lateSwapInventory=(run_dir / "late_swap_inventory.md").exists(),
            lateSwapInventoryJson=(run_dir / "late_swap_inventory.json").exists(),
            lateSwapRecommendationsJson=(run_dir / "late_swap_recommendations.json").exists(),
        )

        summary = self._build_summary(run_dir)
        created_at = manifest.created_at if manifest else self._best_timestamp(artifact_records)
        updated_at = self._best_timestamp(artifact_records)
        draftgroup_id = manifest.draftgroup_id if manifest else self._derive_draftgroup(run_dir)
        slate_path = manifest.slate_path if manifest else None
        db_path = manifest.db_path if manifest else None
        label = manifest.label if manifest else self._derive_label(run_dir)
        run_id = manifest.id if manifest else self._derive_legacy_id(run_dir)
        status = self._derive_status(source_type, artifacts_presence, manifest, issues)

        run = RunRecord(
            id=run_id,
            sourceType=source_type,
            kind=manifest.kind if manifest else "dfs-slate-run",
            label=label,
            status=status,
            artifactDir=str(run_dir),
            manifestPath=str(manifest_path) if manifest_path.exists() else None,
            createdAt=created_at,
            updatedAt=updated_at,
            draftgroupId=draftgroup_id,
            slatePath=slate_path,
            dbPath=db_path,
            artifacts=artifacts_presence,
            summary=summary,
            issues=sorted(set(issues)),
        )
        return run, artifact_records, issues

    def _collect_artifacts(self, run_dir: Path) -> List[RunArtifactRecord]:
        names = set(PRIMARY_ARTIFACT_NAMES) | set(LOG_ARTIFACT_NAMES) | {RUN_MANIFEST_NAME}
        extra_suffixes = {".md", ".json", ".log", ".txt", ".csv"}
        records: List[RunArtifactRecord] = []
        for child in sorted(run_dir.iterdir()) if run_dir.exists() else []:
            if not child.is_file():
                continue
            if child.name not in names and child.suffix not in extra_suffixes:
                continue
            stat = child.stat()
            records.append(
                RunArtifactRecord(
                    name=child.name,
                    path=str(child),
                    kind=artifact_kind(child),
                    sizeBytes=stat.st_size,
                    modifiedAt=self._mtime_iso(stat.st_mtime),
                )
            )
        return records

    def _build_summary(self, run_dir: Path) -> RunSummary:
        artifact = run_dir / "latest_research.json"
        if not artifact.exists():
            return RunSummary()
        try:
            payload = json.loads(artifact.read_text())
        except Exception:
            return RunSummary()
        lineups = payload.get("lineups", []) or []
        confidence = [
            float(item.get("confidence_score"))
            for item in lineups
            if item.get("confidence_score") is not None
        ]
        fragility = [
            float(item.get("fragility_score"))
            for item in lineups
            if item.get("fragility_score") is not None
        ]
        return RunSummary(
            lineupCount=len(lineups) or None,
            avgConfidence=round(mean(confidence), 1) if confidence else None,
            avgFragility=round(mean(fragility), 1) if fragility else None,
        )

    def _derive_status(
        self,
        source_type: str,
        artifacts: RunArtifactsPresence,
        manifest: Optional[RunManifestV1],
        issues: List[str],
    ) -> str:
        if source_type == "gui" and manifest is None:
            return "invalid"
        if manifest and manifest.status:
            return manifest.status
        major_count = sum(
            int(flag)
            for flag in (
                artifacts.latest_research,
                artifacts.slate_brief,
                artifacts.portfolio_view_md,
                artifacts.late_swap_report,
            )
        )
        if major_count >= 2 or (artifacts.latest_research and artifacts.portfolio_view_json):
            return "complete"
        if major_count >= 1 or artifacts.manifest:
            return "partial"
        if issues:
            return "invalid"
        return "created"

    def _derive_legacy_id(self, run_dir: Path) -> str:
        digest = hashlib.sha1(str(run_dir).encode("utf-8")).hexdigest()[:10]
        slug = re.sub(r"[^a-z0-9]+", "-", run_dir.name.lower()).strip("-") or "run"
        return f"legacy-{slug}-{digest}"

    def _derive_label(self, run_dir: Path) -> str:
        name = run_dir.name.replace("_", " ").replace("-", " ").strip()
        return " ".join(part.capitalize() for part in name.split()) or "Legacy Run"

    def _derive_draftgroup(self, run_dir: Path) -> Optional[str]:
        names: List[str] = [run_dir.name]
        for child in run_dir.iterdir():
            names.append(child.name)
        for value in names:
            match = re.search(r"dk_(\d+)", value)
            if match:
                return match.group(1)
        return None

    def _best_timestamp(self, artifacts: List[RunArtifactRecord]) -> str:
        if artifacts:
            return max(item.modified_at for item in artifacts)
        return utc_now_iso()

    @staticmethod
    def _mtime_iso(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")
