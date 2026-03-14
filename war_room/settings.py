from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WarRoomSettings:
    project_root: Path
    workspace_root: Path
    zeus_root: Path
    data_root: Path
    slates_root: Path
    artifacts_root: Path
    runs_root: Path
    db_path: Path
    backtest_db_path: Path
    linestar_db_path: Path
    learning_root: Path
    learning_ledger_path: Path
    learning_report_json_path: Path
    learning_report_md_path: Path
    learning_decisions_root: Path
    learning_activity_path: Path
    legacy_artifact_roots: tuple[Path, ...]
    api_prefix: str = "/api/v1"
    openclaw_executable: str = "openclaw"

    def ensure_directories(self) -> None:
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.slates_root.mkdir(parents=True, exist_ok=True)
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        self.runs_root.mkdir(parents=True, exist_ok=True)
        self.learning_root.mkdir(parents=True, exist_ok=True)
        self.learning_decisions_root.mkdir(parents=True, exist_ok=True)


def default_settings() -> WarRoomSettings:
    project_root = Path(__file__).resolve().parents[1]
    workspace_root = project_root.parents[1]
    zeus_root = workspace_root / "zeus"
    data_root = project_root / "data" / "war_room"
    slates_root = project_root / "data" / "slates"
    artifacts_root = project_root / "data" / "artifacts"
    runs_root = data_root / "runs"
    db_path = data_root / "war_room.db"
    backtest_db_path = project_root / "data" / "stats" / "backtest.db"
    linestar_db_path = project_root / "data" / "stats" / "linestar_v2.db"
    learning_root = project_root / "data" / "learning"
    legacy_roots = (
        artifacts_root,
        zeus_root / "missions",
    )
    return WarRoomSettings(
        project_root=project_root,
        workspace_root=workspace_root,
        zeus_root=zeus_root,
        data_root=data_root,
        slates_root=slates_root,
        artifacts_root=artifacts_root,
        runs_root=runs_root,
        db_path=db_path,
        backtest_db_path=backtest_db_path,
        linestar_db_path=linestar_db_path,
        learning_root=learning_root,
        learning_ledger_path=learning_root / "learning_ledger.jsonl",
        learning_report_json_path=learning_root / "upgrade_candidate_report.json",
        learning_report_md_path=learning_root / "upgrade_candidate_report.md",
        learning_decisions_root=learning_root / "decisions",
        learning_activity_path=learning_root / "learning_activity.jsonl",
        legacy_artifact_roots=legacy_roots,
    )
