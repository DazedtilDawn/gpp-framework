from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .contracts import RunArtifactRecord, RunRecord, SessionRecord, utc_now_iso


class Registry:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    source_type TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    label TEXT NOT NULL,
                    status TEXT NOT NULL,
                    artifact_dir TEXT NOT NULL UNIQUE,
                    manifest_path TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    draftgroup_id TEXT,
                    slate_path TEXT,
                    db_path TEXT,
                    artifacts_json TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    issues_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_artifacts (
                    run_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    modified_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, name),
                    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    openclaw_session_id TEXT NOT NULL UNIQUE,
                    openclaw_key TEXT,
                    agent_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    session_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    parent_session_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_run_attachments (
                    session_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    attached_at TEXT NOT NULL,
                    PRIMARY KEY (session_id, run_id),
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE,
                    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def upsert_run(self, run: RunRecord, artifacts: List[RunArtifactRecord]) -> None:
        payload = run.model_dump(by_alias=False, mode="json")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    id, source_type, kind, label, status, artifact_dir, manifest_path,
                    created_at, updated_at, draftgroup_id, slate_path, db_path,
                    artifacts_json, summary_json, issues_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source_type=excluded.source_type,
                    kind=excluded.kind,
                    label=excluded.label,
                    status=excluded.status,
                    artifact_dir=excluded.artifact_dir,
                    manifest_path=excluded.manifest_path,
                    created_at=excluded.created_at,
                    updated_at=excluded.updated_at,
                    draftgroup_id=excluded.draftgroup_id,
                    slate_path=excluded.slate_path,
                    db_path=excluded.db_path,
                    artifacts_json=excluded.artifacts_json,
                    summary_json=excluded.summary_json,
                    issues_json=excluded.issues_json
                """,
                (
                    payload["id"],
                    payload["source_type"],
                    payload["kind"],
                    payload["label"],
                    payload["status"],
                    payload["artifact_dir"],
                    payload.get("manifest_path"),
                    payload["created_at"],
                    payload["updated_at"],
                    payload.get("draftgroup_id"),
                    payload.get("slate_path"),
                    payload.get("db_path"),
                    json.dumps(run.artifacts.model_dump(mode="json", by_alias=True), sort_keys=True),
                    json.dumps(run.summary.model_dump(mode="json", by_alias=True), sort_keys=True),
                    json.dumps(payload["issues"], sort_keys=True),
                ),
            )
            conn.execute("DELETE FROM run_artifacts WHERE run_id = ?", (run.id,))
            conn.executemany(
                """
                INSERT INTO run_artifacts (run_id, name, path, kind, size_bytes, modified_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run.id,
                        artifact.name,
                        artifact.path,
                        artifact.kind,
                        artifact.size_bytes,
                        artifact.modified_at,
                    )
                    for artifact in artifacts
                ],
            )

    def list_runs(self) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY datetime(created_at) DESC, id DESC"
            ).fetchall()
            return [self._row_to_run(row) for row in rows]

    def get_run(self, run_id: str) -> Optional[Dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            run = self._row_to_run(row)
            run["artifactList"] = self.list_run_artifacts(run_id)
            return run

    def list_run_artifacts(self, run_id: str) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT name, path, kind, size_bytes, modified_at
                FROM run_artifacts
                WHERE run_id = ?
                ORDER BY name
                """,
                (run_id,),
            ).fetchall()
            return [
                {
                    "name": row["name"],
                    "path": row["path"],
                    "kind": row["kind"],
                    "sizeBytes": row["size_bytes"],
                    "modifiedAt": row["modified_at"],
                }
                for row in rows
            ]

    def mark_missing_runs(self, present_ids: Iterable[str]) -> int:
        present = set(present_ids)
        changed = 0
        with self._connect() as conn:
            rows = conn.execute("SELECT id, issues_json FROM runs").fetchall()
            for row in rows:
                if row["id"] in present:
                    continue
                issues = json.loads(row["issues_json"])
                if "Artifact directory missing on disk" not in issues:
                    issues.append("Artifact directory missing on disk")
                conn.execute(
                    "UPDATE runs SET status = ?, issues_json = ?, updated_at = ? WHERE id = ?",
                    ("missing", json.dumps(sorted(set(issues))), utc_now_iso(), row["id"]),
                )
                changed += 1
        return changed

    def set_app_state(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_state (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_app_state(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
            return None if row is None else row["value"]

    def upsert_session(self, session: SessionRecord) -> None:
        payload = session.model_dump(by_alias=False, mode="json")
        metadata = {
            "attached_run_ids": payload["attached_run_ids"],
            "parent_session_id": payload.get("parent_session_id"),
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    id, openclaw_session_id, openclaw_key, agent_id, label,
                    session_type, status, parent_session_id, created_at, updated_at, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    openclaw_session_id=excluded.openclaw_session_id,
                    openclaw_key=excluded.openclaw_key,
                    agent_id=excluded.agent_id,
                    label=excluded.label,
                    session_type=excluded.session_type,
                    status=excluded.status,
                    parent_session_id=excluded.parent_session_id,
                    created_at=excluded.created_at,
                    updated_at=excluded.updated_at,
                    metadata_json=excluded.metadata_json
                """,
                (
                    payload["id"],
                    payload["openclaw_session_id"],
                    payload.get("openclaw_key"),
                    payload["agent_id"],
                    payload["label"],
                    payload["session_type"],
                    payload["status"],
                    payload.get("parent_session_id"),
                    payload["created_at"],
                    payload["updated_at"],
                    json.dumps(metadata, sort_keys=True),
                ),
            )
            conn.execute(
                "DELETE FROM session_run_attachments WHERE session_id = ?",
                (session.id,),
            )
            conn.executemany(
                """
                INSERT INTO session_run_attachments (session_id, run_id, attached_at)
                VALUES (?, ?, ?)
                """,
                [
                    (session.id, run_id, utc_now_iso())
                    for run_id in session.attached_run_ids
                ],
            )

    def attach_run(self, session_id: str, run_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO session_run_attachments (session_id, run_id, attached_at)
                VALUES (?, ?, ?)
                """,
                (session_id, run_id, utc_now_iso()),
            )
            conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (utc_now_iso(), session_id),
            )

    def get_session(self, session_id: str) -> Optional[Dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_session(row)

    def list_sessions(self) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY datetime(updated_at) DESC, id DESC"
            ).fetchall()
            return [self._row_to_session(row) for row in rows]

    def _row_to_run(self, row: sqlite3.Row) -> Dict:
        return {
            "id": row["id"],
            "sourceType": row["source_type"],
            "kind": row["kind"],
            "label": row["label"],
            "status": row["status"],
            "artifactDir": row["artifact_dir"],
            "manifestPath": row["manifest_path"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "draftgroupId": row["draftgroup_id"],
            "slatePath": row["slate_path"],
            "dbPath": row["db_path"],
            "artifacts": json.loads(row["artifacts_json"]),
            "summary": json.loads(row["summary_json"]),
            "issues": json.loads(row["issues_json"]),
        }

    def _row_to_session(self, row: sqlite3.Row) -> Dict:
        metadata = json.loads(row["metadata_json"])
        with self._connect() as conn:
            attachment_rows = conn.execute(
                """
                SELECT run_id
                FROM session_run_attachments
                WHERE session_id = ?
                ORDER BY attached_at DESC, run_id
                """,
                (row["id"],),
            ).fetchall()
        attached = [item["run_id"] for item in attachment_rows]
        return {
            "id": row["id"],
            "openclawSessionId": row["openclaw_session_id"],
            "openclawKey": row["openclaw_key"],
            "agentId": row["agent_id"],
            "label": row["label"],
            "sessionType": row["session_type"],
            "status": row["status"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "attachedRunIds": attached or metadata.get("attached_run_ids", []),
            "parentSessionId": row["parent_session_id"] or metadata.get("parent_session_id"),
        }
