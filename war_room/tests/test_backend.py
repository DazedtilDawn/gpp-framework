from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from war_room.app import create_app
from war_room.contracts import RunManifestV1, SessionRecord
from war_room.indexer import ArtifactIndexer
from war_room.launch_service import LaunchCandidate, LaunchService
from war_room.registry import Registry
from war_room.settings import WarRoomSettings


class FakeOpenClawAdapter:
    def __init__(self) -> None:
        self.sent_messages = []
        self.live_session = SessionRecord(
            id="live-session-1",
            openclawSessionId="live-session-1",
            openclawKey="agent:main:live-session-1",
            agentId="main",
            label="agent:main:live-session-1",
            sessionType="direct",
            status="live",
            createdAt="2026-03-11T00:00:00Z",
            updatedAt="2026-03-11T00:00:00Z",
            attachedRunIds=[],
        )

    def list_sessions(self):
        return [self.live_session]

    def create_session(self, agent_id: str, label: str, session_type: str = "war-room", parent_session_id=None):
        return SessionRecord(
            id=f"{label.lower().replace(' ', '-')}-id",
            openclawSessionId=f"{label.lower().replace(' ', '-')}-id",
            agentId=agent_id,
            label=label,
            sessionType=session_type,
            status="provisioned",
            createdAt="2026-03-11T00:00:00Z",
            updatedAt="2026-03-11T00:00:00Z",
            attachedRunIds=[],
            parentSessionId=parent_session_id,
        )

    def fork_session(self, source, label=None):
        return self.create_session(
            agent_id=source["agentId"],
            label=label or "Forked Session",
            session_type="fork",
            parent_session_id=source["id"],
        )

    def send_message(self, session, message: str, thinking=None):
        self.sent_messages.append((session["id"], message, thinking))
        return {
            "sessionId": session["id"],
            "openclawSessionId": session["openclawSessionId"],
            "text": f"Echo: {message}",
            "raw": {"status": "ok"},
            "status": "ok",
            "model": "gpt-5.4",
            "provider": "openai-codex",
            "updatedAt": "2026-03-11T00:05:00Z",
        }

    def status(self):
        return {"gateway": {"mode": "local", "reachable": True}}

    def health(self):
        return {"ok": True}

    def get_visible_messages(self, session_id: str, openclaw_key=None, limit: int = 200):
        return [
            {
                "id": "m1",
                "role": "user",
                "text": "Summarize this run",
                "timestamp": "2026-03-11T00:00:00Z",
                "source": "openclaw",
            },
            {
                "id": "m2",
                "role": "assistant",
                "text": "Echo: Summarize this run",
                "timestamp": "2026-03-11T00:05:00Z",
                "source": "openclaw",
            },
        ]


def make_settings(root: Path) -> WarRoomSettings:
    project_root = root / "gpp_framework"
    zeus_root = root / "zeus"
    data_root = project_root / "data" / "war_room"
    slates_root = project_root / "data" / "slates"
    artifacts_root = project_root / "data" / "artifacts"
    runs_root = data_root / "runs"
    learning_root = project_root / "data" / "learning"
    return WarRoomSettings(
        project_root=project_root,
        workspace_root=root,
        zeus_root=zeus_root,
        data_root=data_root,
        slates_root=slates_root,
        artifacts_root=artifacts_root,
        runs_root=runs_root,
        db_path=data_root / "war_room.db",
        backtest_db_path=project_root / "data" / "stats" / "backtest.db",
        linestar_db_path=project_root / "data" / "stats" / "linestar_v2.db",
        learning_root=learning_root,
        learning_ledger_path=learning_root / "learning_ledger.jsonl",
        learning_report_json_path=learning_root / "upgrade_candidate_report.json",
        learning_report_md_path=learning_root / "upgrade_candidate_report.md",
        learning_decisions_root=learning_root / "decisions",
        learning_activity_path=learning_root / "learning_activity.jsonl",
        legacy_artifact_roots=(project_root / "data" / "artifacts", zeus_root / "missions"),
    )


class FakeSlateClient:
    def __init__(self, status: str = "safe") -> None:
        self.status = status
        self.candidate = LaunchCandidate(
            draftgroup_id=143648,
            period_id=2525,
            label="Late Swap, Main",
            slate_bucket="main",
            game_count=6,
            player_count=3,
            start_time=datetime(2026, 3, 12, 0, 0, tzinfo=timezone.utc),
            slate_date=datetime(2026, 3, 11, 19, 0, tzinfo=timezone.utc).date(),
            dk_state={
                "draftgroup_id": 143648,
                "players": [
                    {
                        "name": "Nikola Jokic",
                        "team": "DEN",
                        "position": "C",
                        "salary": 12100,
                        "status": "NONE",
                        "isDisabled": False,
                        "draftAlerts": [],
                        "projection": 64.9,
                        "game": "HOU @ DEN",
                    },
                    {
                        "name": "Anthony Edwards",
                        "team": "MIN",
                        "position": "SG",
                        "salary": 9500,
                        "status": "NONE",
                        "isDisabled": False,
                        "draftAlerts": [],
                        "projection": 45.1,
                        "game": "MIN @ LAC",
                    },
                    {
                        "name": "Grant Williams",
                        "team": "CHA",
                        "position": "PF",
                        "salary": 4100,
                        "status": "OUT",
                        "isDisabled": True,
                        "draftAlerts": [],
                        "projection": 0.0,
                        "game": "CHA @ ATL",
                    },
                ],
                "games": {
                    "HOU @ DEN": {"name": "HOU @ DEN", "startTime": "2026-03-12T02:00:00Z"},
                    "MIN @ LAC": {"name": "MIN @ LAC", "startTime": "2026-03-12T02:30:00Z"},
                },
                "game_count": 2,
                "player_count": 3,
                "slot_count": 8,
                "is_classic": True,
                "start_time": datetime(2026, 3, 12, 0, 0, tzinfo=timezone.utc),
                "fetched_at": "2026-03-11T23:30:00Z",
            },
            linestar_period_name="Mar 11, 2026",
            linestar_slate_name="Late Swap, Main",
            linestar_matched=True,
            warnings=[],
            issues=[],
        )

    def discover_slates(self, now_utc=None):
        return [self.candidate.to_record()]

    def load_candidate(self, draftgroup_id: int, period_id=None):
        return self.candidate

    def fetch_linestar_period(self, period_id: int, allow_missing: bool = False):
        return {"_period": {"Id": period_id, "Name": "Mar 11, 2026"}, "_fetchedAt": "2026-03-11T23:31:00Z"}

    def build_linestar_overlay(self, period_payload, draftgroup_id: int):
        if self.status == "thin_signal":
            return {
                "period_id": 2525,
                "period_name": "Mar 11, 2026",
                "slate_name": "",
                "fetched_at": "2026-03-11T23:31:00Z",
                "matched": False,
                "players_by_key": {},
                "players_by_name": {},
                "ownership_by_salary_id": {},
            }
        return {
            "period_id": 2525,
            "period_name": "Mar 11, 2026",
            "slate_name": "Late Swap, Main",
            "fetched_at": "2026-03-11T23:31:00Z",
            "matched": True,
            "players_by_key": {
                ("nikola jokic", "DEN"): {
                    "name": "Nikola Jokic",
                    "team": "DEN",
                    "position": "C",
                    "projection": 64.9,
                    "floor": 50.71,
                    "ceiling": 76.07,
                    "ppg": 64.9,
                    "ownership": 38.3,
                    "game": "HOU @ DEN",
                },
                ("anthony edwards", "MIN"): {
                    "name": "Anthony Edwards",
                    "team": "MIN",
                    "position": "SG",
                    "projection": 45.1,
                    "floor": 32.47,
                    "ceiling": 57.73,
                    "ppg": 45.1,
                    "ownership": 12.0,
                    "game": "MIN @ LAC",
                },
            },
            "players_by_name": {},
            "ownership_by_salary_id": {1: 38.3, 2: 12.0},
        }


class FakeLaunchService(LaunchService):
    def __init__(self, settings: WarRoomSettings, registry: Registry, indexer: ArtifactIndexer, *, status: str = "safe") -> None:
        super().__init__(
            settings,
            registry,
            indexer,
            slate_client=FakeSlateClient(status=status),
            background_launch=False,
        )
        self.status_mode = status

    def _execute_front_door(self, run_dir: Path, bridge_path: Path, options, log_path: Path) -> None:
        latest_research = {
            "date": "2026-03-11T23:40:00Z",
            "slate_path": str(bridge_path),
            "db_path": str(self.settings.backtest_db_path),
            "lineups": [
                {
                    "index": 0,
                    "players": ["Nikola Jokic", "Anthony Edwards"] if self.status_mode != "quarantine" else ["Grant Williams"],
                    "confidence_score": 70,
                    "fragility_score": 55,
                    "slot_assignment": {
                        "PG": "Anthony Edwards",
                        "C": "Nikola Jokic",
                    },
                }
            ],
            "player_cards": [
                {"name": "Nikola Jokic", "team": "DEN", "position": "C", "base_positions": ["C"], "salary": 12100, "projected": 64.9, "floor": 50.7, "ceiling": 76.1, "bust_pct": 9.0, "optimal_pct": 20.0, "leverage": 5.0, "proj_own": 38.3},
                {"name": "Anthony Edwards", "team": "MIN", "position": "SG", "base_positions": ["SG"], "salary": 9500, "projected": 45.1, "floor": 32.5, "ceiling": 57.7, "bust_pct": 11.0, "optimal_pct": 14.0, "leverage": 8.0, "proj_own": 12.0},
            ],
            "story_cards": [],
            "leverage_plays": [],
            "games": {"keys": ["HOU@DEN", "MIN@LAC"]},
            "field_filters": {"junkValueFilteredCount": 0, "junkValueFilteredPlayers": []},
            "trust_settings": {"trustAware": True},
        }
        (run_dir / "latest_research.json").write_text(json.dumps(latest_research), encoding="utf-8")
        (run_dir / "slate_brief.md").write_text("# Slate Brief\n\nPrimary shell.\n", encoding="utf-8")
        self._append_log(log_path, f"[fake-front-door] {bridge_path.name}")

    def _execute_portfolio(self, run_dir: Path, log_path: Path, candidate: LaunchCandidate) -> List[str]:
        (run_dir / "portfolio_view.md").write_text("# Portfolio View\n", encoding="utf-8")
        (run_dir / "portfolio_view.json").write_text(json.dumps({"portfolio": "ok"}), encoding="utf-8")
        self._append_log(log_path, "[fake-portfolio] portfolio_view generated")
        return []

    def _execute_run_compare(self, run_dir: Path, log_path: Path, candidate: LaunchCandidate) -> List[str]:
        (run_dir / "run_compare.md").write_text("# Run Compare\n", encoding="utf-8")
        (run_dir / "run_compare.json").write_text(json.dumps({"compare": "ok"}), encoding="utf-8")
        self._append_log(log_path, "[fake-portfolio] run_compare generated")
        return []

    def _execute_supporting_artifacts(self, run_dir: Path, candidate: LaunchCandidate, log_path: Path) -> List[str]:
        (run_dir / "prelock_status.json").write_text(json.dumps({"hardCount": 0, "warnCount": 0}), encoding="utf-8")
        (run_dir / "prelock_swap_watch.json").write_text(json.dumps({"lineups": []}), encoding="utf-8")
        (run_dir / "late_swap_report.md").write_text("# Late Swap Report\n", encoding="utf-8")
        (run_dir / "late_swap_inventory.md").write_text("# Lock Inventory\n", encoding="utf-8")
        (run_dir / "late_swap_inventory.json").write_text(json.dumps({"lineups": []}), encoding="utf-8")
        (run_dir / "late_swap_recommendations.json").write_text(json.dumps({"lineups": []}), encoding="utf-8")
        self._append_log(log_path, "[fake-portfolio] supporting artifacts generated")
        return []


class OfflineLaunchService(LaunchService):
    def _fetch_official_source_health(self) -> dict:
        return {
            "generatedAt": "2026-03-13T18:00:00Z",
            "sources": [],
            "availableCount": 0,
            "missingCount": 0,
            "errorCount": 0,
            "allUnavailable": True,
        }


def write_latest_research(path: Path, confidence=(66, 70), fragility=(53, 65)) -> None:
    payload = {
        "date": "2026-03-10T22:10:56",
        "lineups": [
            {"confidence_score": confidence[0], "fragility_score": fragility[0]},
            {"confidence_score": confidence[1], "fragility_score": fragility[1]},
        ],
    }
    path.write_text(json.dumps(payload))


def write_learning_ledger(path: Path) -> None:
    events = [
        {
            "event_id": "recorded-validate-a",
            "event_type": "recorded",
            "learning_id": "learning-validate",
            "timestamp": "2026-03-11T07:00:00Z",
            "status": "observe",
            "status_reason": "Initial observe.",
            "run": {"artifact_path": "/tmp/run-a.json", "slate_date": "2026-03-01"},
            "slate": {"games_count": 6},
            "lane": "engine",
            "category": "fragility",
            "type": "engine_candidate",
            "claim": "Repeated fragility signal.",
            "evidence": {"fragility_hits": [1]},
            "source_artifact": "/tmp/postmortem-a.json",
            "source_section": "observations.candidate_observations[0]",
            "source_verdict_confidence": "medium",
            "learning_confidence": "medium",
        },
        {
            "event_id": "recorded-validate-b",
            "event_type": "recorded",
            "learning_id": "learning-validate",
            "timestamp": "2026-03-12T07:00:00Z",
            "status": "observe",
            "status_reason": "Still observe.",
            "run": {"artifact_path": "/tmp/run-b.json", "slate_date": "2026-03-02"},
            "slate": {"games_count": 7},
            "lane": "engine",
            "category": "fragility",
            "type": "engine_candidate",
            "claim": "Repeated fragility signal.",
            "evidence": {"fragility_hits": [2]},
            "source_artifact": "/tmp/postmortem-b.json",
            "source_section": "observations.candidate_observations[0]",
            "source_verdict_confidence": "high",
            "learning_confidence": "medium",
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(event, sort_keys=True) for event in events) + "\n", encoding="utf-8")


def write_operations_learning_ledger(path: Path) -> None:
    events = [
        {
            "event_id": "recorded-swap-a",
            "event_type": "recorded",
            "learning_id": "learning-swap",
            "timestamp": "2026-03-11T07:00:00Z",
            "status": "observe",
            "status_reason": "Initial observe.",
            "run": {"artifact_path": "/tmp/swap-run-a.json", "slate_date": "2026-03-01"},
            "slate": {"games_count": 6},
            "lane": "swap",
            "category": "late_swap_contract",
            "type": "swap_candidate",
            "claim": "Late swap contract needs a structured artifact.",
            "evidence": {"swap_gap": [1]},
            "source_artifact": "/tmp/postmortem-swap-a.json",
            "source_section": "observations.candidate_observations[0]",
            "source_verdict_confidence": "medium",
            "learning_confidence": "medium",
        },
        {
            "event_id": "recorded-swap-b",
            "event_type": "recorded",
            "learning_id": "learning-swap",
            "timestamp": "2026-03-12T07:00:00Z",
            "status": "observe",
            "status_reason": "Repeated observe.",
            "run": {"artifact_path": "/tmp/swap-run-b.json", "slate_date": "2026-03-02"},
            "slate": {"games_count": 7},
            "lane": "swap",
            "category": "late_swap_contract",
            "type": "swap_candidate",
            "claim": "Late swap contract needs a structured artifact.",
            "evidence": {"swap_gap": [2]},
            "source_artifact": "/tmp/postmortem-swap-b.json",
            "source_section": "observations.candidate_observations[0]",
            "source_verdict_confidence": "high",
            "learning_confidence": "medium",
        },
        {
            "event_id": "recorded-process-a",
            "event_type": "recorded",
            "learning_id": "learning-process",
            "timestamp": "2026-03-11T08:00:00Z",
            "status": "observe",
            "status_reason": "Initial observe.",
            "run": {"artifact_path": "/tmp/process-run-a.json", "slate_date": "2026-03-01"},
            "slate": {"games_count": 6},
            "lane": "process",
            "category": "playbook",
            "type": "process_candidate",
            "claim": "Need a stronger pre-lock checklist.",
            "evidence": {"checklist_gap": [1]},
            "source_artifact": "/tmp/postmortem-process-a.json",
            "source_section": "observations.candidate_observations[1]",
            "source_verdict_confidence": "medium",
            "learning_confidence": "low",
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(event, sort_keys=True) for event in events) + "\n", encoding="utf-8")


class BackendScaffoldTests(unittest.TestCase):
    def test_indexer_tolerates_legacy_artifact_dir_without_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            legacy_dir = settings.project_root / "data" / "artifacts" / "live_20260306_multi"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            write_latest_research(legacy_dir / "latest_research.json")
            (legacy_dir / "slate_brief.md").write_text("# Brief\n")

            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            result = indexer.refresh_registry(registry)
            runs = registry.list_runs()

            self.assertEqual(result.indexed_count, 1)
            self.assertEqual(runs[0]["sourceType"], "legacy")
            self.assertEqual(runs[0]["status"], "complete")
            self.assertEqual(runs[0]["summary"]["lineupCount"], 2)

    def test_indexer_flags_gui_run_without_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            bad_dir = settings.runs_root / "broken-run"
            bad_dir.mkdir(parents=True, exist_ok=True)
            (bad_dir / "slate_brief.md").write_text("# Missing manifest\n")

            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            indexer.refresh_registry(registry)
            run = registry.list_runs()[0]

            self.assertEqual(run["sourceType"], "gui")
            self.assertEqual(run["status"], "invalid")
            self.assertTrue(any("run.json" in issue for issue in run["issues"]))

    def test_provisioned_gui_manifest_is_indexable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            manifest = RunManifestV1(
                manifestVersion="v1",
                id="run-20260310-2146-live-night",
                label="Night slate live 4-game",
                createdAt="2026-03-10T21:46:00Z",
                artifactDir=str(settings.runs_root / "run-20260310-2146-live-night"),
                slatePath=str(settings.project_root / "data" / "slates" / "tonight.csv"),
                dbPath=str(settings.project_root / "data" / "stats" / "backtest.db"),
                draftgroupId="143560",
            )
            run_dir = indexer.provision_gui_run(manifest)
            write_latest_research(run_dir / "latest_research.json")

            indexer.refresh_registry(registry)
            run = registry.get_run("run-20260310-2146-live-night")

            self.assertIsNotNone(run)
            self.assertEqual(run["status"], "partial")
            self.assertEqual(run["draftgroupId"], "143560")
            self.assertTrue((run_dir / "run.json").exists())

    def test_api_endpoints_return_stable_envelopes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            legacy_dir = settings.project_root / "data" / "artifacts" / "live_20260306_multi"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            write_latest_research(legacy_dir / "latest_research.json")
            (legacy_dir / "slate_brief.md").write_text("# Brief\n")

            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            indexer.refresh_registry(registry)
            app = create_app(settings=settings, adapter=FakeOpenClawAdapter(), registry=registry, indexer=indexer)

            client = TestClient(app)
            status = client.get("/api/v1/system/status")
            runs = client.get("/api/v1/runs")
            run_id = runs.json()["data"]["runs"][0]["id"]
            detail = client.get(f"/api/v1/runs/{run_id}")
            artifact = client.get(f"/api/v1/runs/{run_id}/artifact", params={"name": "slate_brief.md"})

            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()["ok"])
            self.assertTrue(runs.json()["ok"])
            self.assertTrue(detail.json()["ok"])
            self.assertEqual(artifact.json()["data"]["artifact"]["content"], "# Brief\n")

    def test_launch_endpoints_discover_and_complete_entry_safe_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            launch_service = FakeLaunchService(settings, registry, indexer, status="safe")

            app = create_app(
                settings=settings,
                adapter=adapter,
                registry=registry,
                indexer=indexer,
                launch_service=launch_service,
            )
            client = TestClient(app)

            slates = client.get("/api/v1/launch/slates")
            self.assertEqual(slates.status_code, 200)
            slate = slates.json()["data"]["slates"][0]
            self.assertEqual(slate["draftgroupId"], 143648)
            self.assertEqual(slate["slateBucket"], "main")

            launched = client.post(
                "/api/v1/launch/runs",
                json={"draftgroupId": 143648, "periodId": 2525},
            )
            self.assertEqual(launched.status_code, 200)
            payload = launched.json()["data"]
            launch = payload["launch"]
            self.assertEqual(launch["status"], "completed_entry_safe")
            self.assertTrue(launch["entrySafe"])
            self.assertEqual(launch["progress"]["currentPhase"], "complete")
            self.assertTrue(launch["progress"]["terminal"])
            self.assertTrue(any("[complete]" in line for line in launch["progress"]["logTail"]))
            self.assertTrue(Path(launch["provenancePath"]).exists())
            provenance = json.loads(Path(launch["provenancePath"]).read_text(encoding="utf-8"))
            self.assertEqual(provenance["draftgroupId"], 143648)
            self.assertEqual(len(provenance["filteredOutPlayers"]), 1)
            self.assertEqual(launch["readiness"]["signalQuality"], "high")
            self.assertIsNone(launch["readiness"]["runQualityBanner"])
            self.assertTrue(Path(launch["bridgePath"]).exists())
            self.assertTrue((Path(launch["artifactDir"]) / "bridge_audit.json").exists())
            self.assertTrue((Path(launch["artifactDir"]) / "prelock_status.json").exists())
            self.assertTrue((Path(launch["artifactDir"]) / "late_swap_inventory.json").exists())
            self.assertTrue((Path(launch["artifactDir"]) / "run_compare.md").exists())

            run = client.get(f"/api/v1/runs/{launch['id']}")
            self.assertEqual(run.status_code, 200)
            self.assertEqual(run.json()["data"]["run"]["status"], "completed_entry_safe")
            self.assertEqual(run.json()["data"]["run"]["readiness"]["signalQuality"], "high")
            self.assertIsNone(run.json()["data"]["run"]["readiness"]["runQualityBanner"])

    def test_launch_can_be_entry_safe_while_signal_quality_is_degraded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            launch_service = FakeLaunchService(settings, registry, indexer, status="thin_signal")

            app = create_app(
                settings=settings,
                adapter=adapter,
                registry=registry,
                indexer=indexer,
                launch_service=launch_service,
            )
            client = TestClient(app)

            launched = client.post(
                "/api/v1/launch/runs",
                json={"draftgroupId": 143648, "periodId": 2525},
            )
            self.assertEqual(launched.status_code, 200)
            launch = launched.json()["data"]["launch"]
            self.assertTrue(launch["entrySafe"])
            self.assertEqual(launch["readiness"]["signalQuality"], "low")
            self.assertEqual(launch["readiness"]["runQualityLevel"], "degraded")
            self.assertIn("Signal quality degraded", launch["readiness"]["runQualityBanner"])
            run = client.get(f"/api/v1/runs/{launch['id']}")
            self.assertEqual(run.status_code, 200)
            self.assertEqual(run.json()["data"]["run"]["readiness"]["signalQuality"], "low")
            self.assertIn("Signal quality degraded", run.json()["data"]["run"]["readiness"]["runQualityBanner"])

    def test_bridge_hard_excludes_suspicious_single_source_cheap_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            launch_service = OfflineLaunchService(
                settings,
                registry,
                indexer,
                slate_client=FakeSlateClient(status="thin_signal"),
                background_launch=False,
            )
            candidate = LaunchCandidate(
                draftgroup_id=143648,
                period_id=2525,
                label="Late Swap, Main",
                slate_bucket="main",
                game_count=2,
                player_count=2,
                start_time=datetime(2026, 3, 12, 0, 0, tzinfo=timezone.utc),
                slate_date=datetime(2026, 3, 11, 19, 0, tzinfo=timezone.utc).date(),
                dk_state={
                    "draftgroup_id": 143648,
                    "players": [
                        {
                            "name": "Ghost Punt",
                            "team": "NOP",
                            "position": "PG",
                            "salary": 3800,
                            "status": "NONE",
                            "isDisabled": False,
                            "draftAlerts": [],
                            "projection": 20.0,
                            "game": "NOP @ SAS",
                        },
                        {
                            "name": "Stable Stud",
                            "team": "SAS",
                            "position": "C",
                            "salary": 9800,
                            "status": "NONE",
                            "isDisabled": False,
                            "draftAlerts": [],
                            "projection": 46.0,
                            "game": "NOP @ SAS",
                        },
                    ],
                    "games": {"NOP @ SAS": {"name": "NOP @ SAS", "startTime": "2026-03-12T02:00:00Z"}},
                    "game_count": 1,
                    "player_count": 2,
                    "slot_count": 8,
                    "is_classic": True,
                    "start_time": datetime(2026, 3, 12, 0, 0, tzinfo=timezone.utc),
                    "fetched_at": "2026-03-11T23:30:00Z",
                },
                warnings=[],
                issues=[],
            )
            overlay = {
                "matched": False,
                "period_id": 2525,
                "period_name": "Mar 11, 2026",
                "slate_name": "",
                "fetched_at": "2026-03-11T23:31:00Z",
                "players_by_key": {},
                "players_by_name": {},
                "ownership_by_salary_id": {},
            }

            bridge = launch_service._build_bridge(candidate, overlay, settings.runs_root / "ghost-gate-test")
            excluded = {
                str(item.get("name")): str(item.get("exclusionReason"))
                for item in bridge.get("filteredOutPlayers", []) or []
            }

            self.assertEqual(excluded.get("Ghost Punt"), "ghost_player_gate")
            self.assertGreaterEqual(bridge["participationTrustSummary"]["ghostPlayerExcludedCount"], 1)
            self.assertEqual(bridge["rowCount"], 1)

    def test_bridge_official_conflict_overrides_manual_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            override_path = settings.data_root / "participation_trust_overrides.json"
            override_path.parent.mkdir(parents=True, exist_ok=True)
            override_path.write_text(json.dumps({"manualAllow": ["Ghost Punt"]}), encoding="utf-8")
            launch_service = OfflineLaunchService(
                settings,
                registry,
                indexer,
                slate_client=FakeSlateClient(status="thin_signal"),
                background_launch=False,
            )
            candidate = LaunchCandidate(
                draftgroup_id=143648,
                period_id=2525,
                label="Late Swap, Main",
                slate_bucket="main",
                game_count=2,
                player_count=1,
                start_time=datetime(2026, 3, 12, 0, 0, tzinfo=timezone.utc),
                slate_date=datetime(2026, 3, 11, 19, 0, tzinfo=timezone.utc).date(),
                dk_state={
                    "draftgroup_id": 143648,
                    "players": [
                        {
                            "name": "Ghost Punt",
                            "team": "NOP",
                            "position": "PG",
                            "salary": 3800,
                            "status": "NONE",
                            "isDisabled": False,
                            "draftAlerts": [],
                            "projection": 20.0,
                            "game": "NOP @ SAS",
                        }
                    ],
                    "games": {"NOP @ SAS": {"name": "NOP @ SAS", "startTime": "2026-03-12T02:00:00Z"}},
                    "game_count": 1,
                    "player_count": 1,
                    "slot_count": 8,
                    "is_classic": True,
                    "start_time": datetime(2026, 3, 12, 0, 0, tzinfo=timezone.utc),
                    "fetched_at": "2026-03-11T23:30:00Z",
                    "official_participation": {
                        "ghost punt": [
                            {
                                "source": "gleague_news",
                                "status": "conflict",
                                "detail": "Assigned to G League",
                                "fetchedAt": "2026-03-11T22:45:00Z",
                            }
                        ]
                    },
                },
                warnings=[],
                issues=[],
            )
            overlay = {
                "matched": False,
                "period_id": 2525,
                "period_name": "Mar 11, 2026",
                "slate_name": "",
                "fetched_at": "2026-03-11T23:31:00Z",
                "players_by_key": {},
                "players_by_name": {},
                "ownership_by_salary_id": {},
            }

            bridge = launch_service._build_bridge(candidate, overlay, settings.runs_root / "official-conflict-test")
            excluded = {
                str(item.get("name")): str(item.get("exclusionReason"))
                for item in bridge.get("filteredOutPlayers", []) or []
            }

            self.assertEqual(excluded.get("Ghost Punt"), "official_participation_conflict")

    def test_launch_quarantines_technically_completed_run_that_fails_entry_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            launch_service = FakeLaunchService(settings, registry, indexer, status="quarantine")

            app = create_app(
                settings=settings,
                adapter=adapter,
                registry=registry,
                indexer=indexer,
                launch_service=launch_service,
            )
            client = TestClient(app)

            launched = client.post(
                "/api/v1/launch/runs",
                json={"draftgroupId": 143648, "periodId": 2525},
            )
            self.assertEqual(launched.status_code, 200)
            launch = launched.json()["data"]["launch"]
            self.assertEqual(launch["status"], "completed_but_quarantined")
            self.assertFalse(launch["entrySafe"])
            self.assertEqual(launch["progress"]["currentPhase"], "complete")
            reason_codes = launch["readiness"]["reasonCodes"]
            self.assertIn("entry_status_validation", reason_codes)

            detail = client.get(f"/api/v1/launch/runs/{launch['id']}")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["data"]["launch"]["status"], "completed_but_quarantined")

    def test_session_endpoints_track_registry_and_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()

            legacy_dir = settings.project_root / "data" / "artifacts" / "live_20260306_multi"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            write_latest_research(legacy_dir / "latest_research.json")
            (legacy_dir / "slate_brief.md").write_text("# Brief\n")
            indexer.refresh_registry(registry)
            run_id = registry.list_runs()[0]["id"]

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)

            sessions = client.get("/api/v1/sessions")
            created = client.post(
                "/api/v1/sessions",
                json={"agent": "main", "label": "DFS War Room", "attachedRunId": run_id},
            )
            session_id = created.json()["data"]["session"]["id"]
            attached = client.post(
                f"/api/v1/sessions/{session_id}/attach-run",
                json={"runId": run_id},
            )
            replied = client.post(
                f"/api/v1/sessions/{session_id}/message",
                json={"message": "Summarize this run", "thinking": "medium"},
            )
            detail = client.get(f"/api/v1/sessions/{session_id}")

            self.assertEqual(sessions.status_code, 200)
            self.assertEqual(created.status_code, 200)
            self.assertEqual(attached.status_code, 200)
            self.assertEqual(replied.status_code, 200)
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(replied.json()["data"]["reply"]["text"], "Echo: Summarize this run")
            self.assertEqual(detail.json()["data"]["messages"][0]["role"], "user")

    def test_live_session_sync_preserves_existing_label_and_attachments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()

            legacy_dir = settings.project_root / "data" / "artifacts" / "live_20260306_multi"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            write_latest_research(legacy_dir / "latest_research.json")
            (legacy_dir / "slate_brief.md").write_text("# Brief\n")
            indexer.refresh_registry(registry)
            run_id = registry.list_runs()[0]["id"]

            registry.upsert_session(
                SessionRecord(
                    id="live-session-1",
                    openclawSessionId="live-session-1",
                    openclawKey="agent:main:live-session-1",
                    agentId="main",
                    label="Axiom War Room",
                    sessionType="war-room",
                    status="provisioned",
                    createdAt="2026-03-11T00:00:00Z",
                    updatedAt="2026-03-11T00:00:00Z",
                    attachedRunIds=[run_id],
                )
            )

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)
            sessions = client.get("/api/v1/sessions").json()["data"]["sessions"]
            synced = next(item for item in sessions if item["id"] == "live-session-1")

            self.assertEqual(synced["label"], "Axiom War Room")
            self.assertEqual(synced["attachedRunIds"], [run_id])

    def test_learning_endpoints_preview_and_apply_against_live_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            write_learning_ledger(settings.learning_ledger_path)

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)

            listing = client.get("/api/v1/learning/recommendations")
            self.assertEqual(listing.status_code, 200)
            recommendation = listing.json()["data"]["recommendations"][0]
            self.assertEqual(recommendation["recommendation"], "promote_validate")
            self.assertEqual(recommendation["legalActions"][0]["targetStatus"], "validate")

            detail = client.get(f"/api/v1/learning/recommendations/{recommendation['id']}")
            self.assertEqual(detail.status_code, 200)

            decision_contract = {
                **recommendation["reviewContext"],
                "learningId": recommendation["id"],
                "targetStatus": recommendation["legalActions"][0]["targetStatus"],
            }
            preview = client.post(
                "/api/v1/learning/preview-decision",
                json={"decisionContract": decision_contract},
            )
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.json()["data"]["resultCode"], "preview_ready")
            self.assertFalse(preview.json()["data"]["staleReview"])

            applied = client.post(
                "/api/v1/learning/apply-decision",
                json={
                    "decisionContract": preview.json()["data"]["decisionContract"],
                    "reason": "Reviewed and approved for validation work.",
                    "operator": "Zeus",
                },
            )
            self.assertEqual(applied.status_code, 200)
            self.assertEqual(applied.json()["data"]["resultCode"], "applied")
            self.assertTrue(applied.json()["data"]["applied"])
            self.assertTrue(settings.learning_report_json_path.exists())

            refreshed = client.get(f"/api/v1/learning/recommendations/{recommendation['id']}")
            self.assertEqual(refreshed.status_code, 200)
            self.assertEqual(refreshed.json()["data"]["recommendation"]["currentStatus"], "validate")

            inbox_detail = client.get(f"/api/v1/learning/inbox/{recommendation['id']}")
            self.assertEqual(inbox_detail.status_code, 200)
            self.assertEqual(inbox_detail.json()["data"]["item"]["bucket"], "recently_changed")
            timeline_types = [entry["type"] for entry in inbox_detail.json()["data"]["timeline"]]
            self.assertIn("status_changed", timeline_types)
            self.assertIn("decision_artifact", timeline_types)

    def test_learning_inbox_classifies_stale_refresh_and_ready_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            write_learning_ledger(settings.learning_ledger_path)

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)

            inbox = client.get("/api/v1/learning/inbox")
            self.assertEqual(inbox.status_code, 200)
            item = inbox.json()["data"]["items"][0]
            self.assertEqual(item["bucket"], "ready_now")
            self.assertEqual(item["dispositionReason"], "ready_recommendation_supported")

            preview = client.post(
                "/api/v1/learning/preview-decision",
                json={
                    "decisionContract": {
                        **item["reviewContext"],
                        "learningId": item["id"],
                        "targetStatus": item["legalActions"][0]["targetStatus"],
                    }
                },
            )
            self.assertEqual(preview.status_code, 200)
            self.assertTrue(settings.learning_activity_path.exists())

            stale_event = {
                "event_id": "recorded-validate-c",
                "event_type": "recorded",
                "learning_id": "learning-validate",
                "timestamp": "2026-03-13T07:00:00Z",
                "status": "observe",
                "status_reason": "Another observe.",
                "run": {"artifact_path": "/tmp/run-c.json", "slate_date": "2026-03-03"},
                "slate": {"games_count": 7},
                "lane": "engine",
                "category": "fragility",
                "type": "engine_candidate",
                "claim": "Repeated fragility signal.",
                "evidence": {"fragility_hits": [3]},
                "source_artifact": "/tmp/postmortem-c.json",
                "source_section": "observations.candidate_observations[0]",
                "source_verdict_confidence": "high",
                "learning_confidence": "medium",
            }
            with settings.learning_ledger_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(stale_event, sort_keys=True) + "\n")

            stale_detail = client.get(f"/api/v1/learning/inbox/{item['id']}")
            self.assertEqual(stale_detail.status_code, 200)
            self.assertEqual(stale_detail.json()["data"]["item"]["bucket"], "needs_refresh")
            self.assertTrue(stale_detail.json()["data"]["item"]["staleReason"])

            refreshed = client.post(
                "/api/v1/learning/refresh-review",
                json={"learningId": item["id"]},
            )
            self.assertEqual(refreshed.status_code, 200)
            self.assertTrue(refreshed.json()["data"]["refreshed"])
            self.assertEqual(refreshed.json()["data"]["preview"]["resultCode"], "preview_ready")
            self.assertEqual(refreshed.json()["data"]["item"]["bucket"], "ready_now")

    def test_learning_operations_summary_exposes_health_escalations_and_followups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            write_operations_learning_ledger(settings.learning_ledger_path)

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)

            summary = client.get("/api/v1/learning/operations/summary")
            self.assertEqual(summary.status_code, 200)
            payload = summary.json()["data"]
            self.assertEqual(payload["queueHealth"]["byBucket"]["ready_now"], 1)
            self.assertEqual(payload["queueHealth"]["byBucket"]["blocked"], 1)
            escalation_codes = [item["reasonCode"] for item in payload["escalations"]]
            self.assertIn("ready_high_priority_lane", escalation_codes)
            followup_types = [item["actionType"] for item in payload["followUps"]]
            self.assertIn("apply_validate", followup_types)
            self.assertTrue(payload["health"]["ok"])

    def test_learning_operations_sweep_refreshes_stale_without_mutating_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            write_operations_learning_ledger(settings.learning_ledger_path)

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)

            recommendation = client.get("/api/v1/learning/recommendations").json()["data"]["recommendations"][0]
            preview = client.post(
                "/api/v1/learning/preview-decision",
                json={
                    "decisionContract": {
                        **recommendation["reviewContext"],
                        "learningId": recommendation["id"],
                        "targetStatus": recommendation["legalActions"][0]["targetStatus"],
                    }
                },
            )
            self.assertEqual(preview.status_code, 200)

            stale_event = {
                "event_id": "recorded-swap-c",
                "event_type": "recorded",
                "learning_id": "learning-swap",
                "timestamp": "2026-03-13T07:00:00Z",
                "status": "observe",
                "status_reason": "Repeated observe.",
                "run": {"artifact_path": "/tmp/swap-run-c.json", "slate_date": "2026-03-03"},
                "slate": {"games_count": 8},
                "lane": "swap",
                "category": "late_swap_contract",
                "type": "swap_candidate",
                "claim": "Late swap contract needs a structured artifact.",
                "evidence": {"swap_gap": [3]},
                "source_artifact": "/tmp/postmortem-swap-c.json",
                "source_section": "observations.candidate_observations[0]",
                "source_verdict_confidence": "high",
                "learning_confidence": "medium",
            }
            with settings.learning_ledger_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(stale_event, sort_keys=True) + "\n")

            stale_detail = client.get("/api/v1/learning/inbox/learning-swap")
            self.assertEqual(stale_detail.status_code, 200)
            self.assertEqual(stale_detail.json()["data"]["item"]["bucket"], "needs_refresh")
            ledger_before = len(settings.learning_ledger_path.read_text(encoding="utf-8").splitlines())

            sweep = client.post("/api/v1/learning/operations/refresh-stale")
            self.assertEqual(sweep.status_code, 200)
            sweep_payload = sweep.json()["data"]
            self.assertEqual(sweep_payload["changedCount"], 1)
            self.assertEqual(sweep_payload["ledgerLineCountBefore"], ledger_before)
            self.assertEqual(sweep_payload["ledgerLineCountAfter"], ledger_before)
            self.assertEqual(sweep_payload["results"][0]["currentBucket"], "ready_now")
            self.assertTrue(settings.learning_activity_path.exists())

    def test_learning_operations_health_flags_broken_decision_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = make_settings(root)
            registry = Registry(settings.db_path)
            registry.initialize()
            indexer = ArtifactIndexer(settings)
            adapter = FakeOpenClawAdapter()
            write_operations_learning_ledger(settings.learning_ledger_path)
            settings.learning_decisions_root.mkdir(parents=True, exist_ok=True)
            (settings.learning_decisions_root / "broken-decision.json").write_text(
                json.dumps(
                    {
                        "timestamp": "2026-03-13T09:00:00Z",
                        "decisionId": "broken-decision",
                        "resultCode": "applied",
                        "resultMessage": "Broken decision artifact.",
                        "statusEventId": "missing-status-event",
                        "decisionContract": {
                            "learningId": "learning-swap",
                            "targetStatus": "validate",
                            "expectedFingerprint": "reco-bad",
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            app = create_app(settings=settings, adapter=adapter, registry=registry, indexer=indexer)
            client = TestClient(app)

            health = client.get("/api/v1/learning/operations/health")
            self.assertEqual(health.status_code, 200)
            payload = health.json()["data"]["health"]
            self.assertEqual(payload["status"], "error")
            issue_codes = [item["code"] for item in payload["issues"]]
            self.assertIn("decision_status_event_missing", issue_codes)


if __name__ == "__main__":
    unittest.main()
