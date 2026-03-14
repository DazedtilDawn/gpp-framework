from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fastapi.middleware.cors import CORSMiddleware
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .contracts import (
    LaunchRunRequest,
    LearningApplyRequest,
    LearningRefreshRequest,
    LearningPreviewRequest,
    SessionAttachRunRequest,
    SessionCreateRequest,
    SessionForkRequest,
    SessionMessageRequest,
    SessionRecord,
    error_envelope,
    success_envelope,
)
from .indexer import ArtifactIndexer
from .launch_service import LaunchService, LaunchServiceError
from .learning_service import LearningService, LearningServiceError
from .openclaw_adapter import OpenClawAdapter, OpenClawError
from .registry import Registry
from .settings import WarRoomSettings, default_settings


def create_app(
    settings: Optional[WarRoomSettings] = None,
    adapter: Optional[OpenClawAdapter] = None,
    registry: Optional[Registry] = None,
    indexer: Optional[ArtifactIndexer] = None,
    learning_service: Optional[LearningService] = None,
    launch_service: Optional[LaunchService] = None,
) -> FastAPI:
    settings = settings or default_settings()
    settings.ensure_directories()
    registry = registry or Registry(settings.db_path)
    registry.initialize()
    indexer = indexer or ArtifactIndexer(settings)
    adapter = adapter or OpenClawAdapter(settings.openclaw_executable)
    learning_service = learning_service or LearningService(settings)
    launch_service = launch_service or LaunchService(settings, registry, indexer)

    app = FastAPI(title="War Room Backend", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.settings = settings
    app.state.registry = registry
    app.state.indexer = indexer
    app.state.adapter = adapter
    app.state.learning_service = learning_service
    app.state.launch_service = launch_service
    indexer.refresh_registry(registry)

    @app.exception_handler(OpenClawError)
    async def openclaw_error_handler(_: Request, exc: OpenClawError) -> JSONResponse:
        return JSONResponse(
            status_code=502,
            content=error_envelope("openclaw_error", str(exc), 502),
        )

    @app.exception_handler(LearningServiceError)
    async def learning_error_handler(_: Request, exc: LearningServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content=error_envelope("learning_error", str(exc), 503),
        )

    @app.exception_handler(LaunchServiceError)
    async def launch_error_handler(_: Request, exc: LaunchServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content=error_envelope("launch_error", str(exc), 503),
        )

    @app.exception_handler(HTTPException)
    async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_envelope(
                "http_error",
                str(exc.detail),
                exc.status_code,
            ),
        )

    @app.get(f"{settings.api_prefix}/system/status")
    def get_system_status() -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        adapter_obj: OpenClawAdapter = app.state.adapter
        learning_obj: LearningService = app.state.learning_service
        launch_obj: LaunchService = app.state.launch_service
        index_state = registry_obj.get_app_state("last_indexed_at")
        openclaw_status: Dict[str, Any]
        openclaw_health: Dict[str, Any]
        openclaw_ok = True
        openclaw_error = None
        try:
            openclaw_status = adapter_obj.status()
            openclaw_health = adapter_obj.health()
        except OpenClawError as exc:
            openclaw_status = {}
            openclaw_health = {}
            openclaw_ok = False
            openclaw_error = str(exc)

        return success_envelope(
            {
                "backend": {
                    "ok": True,
                    "dbPath": str(settings.db_path),
                    "runsRoot": str(settings.runs_root),
                    "legacyArtifactRoots": [str(path) for path in settings.legacy_artifact_roots],
                    "lastIndexedAt": index_state,
                },
                "openclaw": {
                    "ok": openclaw_ok,
                    "error": openclaw_error,
                    "status": openclaw_status,
                    "health": openclaw_health,
                },
                "registry": {
                "runCount": len(registry_obj.list_runs()),
                "sessionCount": len(registry_obj.list_sessions()),
            },
            "learning": learning_obj.status(),
            "launch": launch_obj.status(),
        }
    )

    @app.post(f"{settings.api_prefix}/index/refresh")
    def refresh_index() -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        indexer_obj: ArtifactIndexer = app.state.indexer
        result = indexer_obj.refresh_registry(registry_obj)
        return success_envelope({"refresh": result.model_dump(mode="json", by_alias=True)})

    @app.get(f"{settings.api_prefix}/runs")
    def list_runs() -> Dict[str, Any]:
        runs = app.state.registry.list_runs()
        return success_envelope({"runs": runs}, meta={"count": len(runs)})

    @app.get(f"{settings.api_prefix}/launch/slates")
    def list_launch_slates() -> Dict[str, Any]:
        launch_obj: LaunchService = app.state.launch_service
        payload = launch_obj.list_slates()
        slates = payload.get("slates", []) or []
        return success_envelope(payload, meta={"count": len(slates)})

    @app.post(f"{settings.api_prefix}/launch/runs")
    def create_launch_run(request: LaunchRunRequest) -> Dict[str, Any]:
        launch_obj: LaunchService = app.state.launch_service
        payload = launch_obj.launch_run(request)
        return success_envelope(payload)

    @app.get(f"{settings.api_prefix}/launch/runs/{{run_id}}")
    def get_launch_run(run_id: str) -> Dict[str, Any]:
        launch_obj: LaunchService = app.state.launch_service
        payload = launch_obj.get_launch(run_id)
        return success_envelope(payload)

    @app.get(f"{settings.api_prefix}/runs/{{run_id}}")
    def get_run(run_id: str) -> Dict[str, Any]:
        run = app.state.registry.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        return success_envelope({"run": run})

    @app.get(f"{settings.api_prefix}/runs/{{run_id}}/artifact")
    def get_run_artifact(run_id: str, name: str = Query(..., min_length=1)) -> Dict[str, Any]:
        run = app.state.registry.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        artifact = next((item for item in run.get("artifactList", []) if item["name"] == name), None)
        if artifact is None:
            raise HTTPException(status_code=404, detail=f"Artifact not found on run {run_id}: {name}")
        path = Path(artifact["path"])
        content = path.read_text()
        return success_envelope(
            {
                "artifact": {
                    **artifact,
                    "content": content,
                }
            }
        )

    @app.get(f"{settings.api_prefix}/runs/{{run_id}}/logs")
    def get_run_logs(run_id: str) -> Dict[str, Any]:
        run = app.state.registry.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        candidates = [item for item in run.get("artifactList", []) if item["name"].endswith((".log", ".txt", ".jsonl"))]
        if not candidates:
            raise HTTPException(status_code=404, detail=f"No logs found for run {run_id}")
        artifact = candidates[0]
        return success_envelope(
            {
                "log": {
                    **artifact,
                    "content": Path(artifact["path"]).read_text(),
                }
            }
        )

    @app.get(f"{settings.api_prefix}/sessions")
    def list_sessions() -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        adapter_obj: OpenClawAdapter = app.state.adapter
        for session in adapter_obj.list_sessions():
            registry_obj.upsert_session(_merge_live_session(registry_obj.get_session(session.id), session))
        sessions = registry_obj.list_sessions()
        return success_envelope({"sessions": sessions}, meta={"count": len(sessions)})

    @app.get(f"{settings.api_prefix}/sessions/{{session_id}}")
    def get_session(session_id: str) -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        adapter_obj: OpenClawAdapter = app.state.adapter
        session = registry_obj.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        messages = [
            message.model_dump(mode="json") if hasattr(message, "model_dump") else dict(message)
            for message in adapter_obj.get_visible_messages(
                session_id=session["openclawSessionId"],
                openclaw_key=session.get("openclawKey"),
            )
        ]
        return success_envelope(
            {
                "session": session,
                "messages": messages,
            }
        )

    @app.post(f"{settings.api_prefix}/sessions")
    def create_session(request: SessionCreateRequest) -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        adapter_obj: OpenClawAdapter = app.state.adapter
        if request.attached_run_id and registry_obj.get_run(request.attached_run_id) is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {request.attached_run_id}")
        session = adapter_obj.create_session(
            agent_id=request.agent,
            label=request.label,
            session_type=request.session_type,
        )
        if request.attached_run_id:
            session.attached_run_ids.append(request.attached_run_id)
        registry_obj.upsert_session(session)
        return success_envelope({"session": registry_obj.get_session(session.id)})

    @app.post(f"{settings.api_prefix}/sessions/{{session_id}}/fork")
    def fork_session(session_id: str, request: SessionForkRequest) -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        adapter_obj: OpenClawAdapter = app.state.adapter
        source = registry_obj.get_session(session_id)
        if source is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        forked = adapter_obj.fork_session(source, label=request.label)
        forked.attached_run_ids = list(source.get("attachedRunIds", []))
        registry_obj.upsert_session(forked)
        return success_envelope({"session": registry_obj.get_session(forked.id)})

    @app.post(f"{settings.api_prefix}/sessions/{{session_id}}/attach-run")
    def attach_run(session_id: str, request: SessionAttachRunRequest) -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        if registry_obj.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        if registry_obj.get_run(request.run_id) is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {request.run_id}")
        registry_obj.attach_run(session_id, request.run_id)
        return success_envelope({"session": registry_obj.get_session(session_id)})

    @app.post(f"{settings.api_prefix}/sessions/{{session_id}}/message")
    def send_session_message(session_id: str, request: SessionMessageRequest) -> Dict[str, Any]:
        registry_obj: Registry = app.state.registry
        adapter_obj: OpenClawAdapter = app.state.adapter
        session = registry_obj.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        response = adapter_obj.send_message(session, request.message, thinking=request.thinking)
        session["status"] = "live"
        session["updatedAt"] = response["updatedAt"]
        registry_obj.upsert_session(SessionRecord.model_validate(session))
        refreshed = registry_obj.get_session(session_id)
        if refreshed is None:
            refreshed = session
        return success_envelope({"session": refreshed, "reply": response})

    @app.get(f"{settings.api_prefix}/learning/recommendations")
    def list_learning_recommendations() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.list_recommendations()
        recommendations = payload.get("recommendations", []) or []
        return success_envelope(payload, meta={"count": len(recommendations)})

    @app.get(f"{settings.api_prefix}/learning/recommendations/{{learning_id}}")
    def get_learning_recommendation(learning_id: str) -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        try:
            payload = learning_obj.get_recommendation(learning_id)
        except LearningServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return success_envelope(payload)

    @app.get(f"{settings.api_prefix}/learning/inbox")
    def list_learning_inbox() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.list_inbox()
        items = payload.get("items", []) or []
        return success_envelope(payload, meta={"count": len(items)})

    @app.get(f"{settings.api_prefix}/learning/inbox/{{learning_id}}")
    def get_learning_inbox_item(learning_id: str) -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        try:
            payload = learning_obj.get_inbox_item(learning_id)
        except LearningServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return success_envelope(payload)

    @app.post(f"{settings.api_prefix}/learning/preview-decision")
    def preview_learning_decision(request: LearningPreviewRequest) -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.preview_decision(request.decision_contract.model_dump(mode="json", by_alias=True))
        return success_envelope(payload)

    @app.post(f"{settings.api_prefix}/learning/refresh-review")
    def refresh_learning_review(request: LearningRefreshRequest) -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        try:
            payload = learning_obj.refresh_review(
                request.learning_id,
                target_status=request.target_status,
            )
        except LearningServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return success_envelope(payload)

    @app.post(f"{settings.api_prefix}/learning/apply-decision")
    def apply_learning_decision(request: LearningApplyRequest) -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.apply_decision(
            request.decision_contract.model_dump(mode="json", by_alias=True),
            reason=request.reason,
            operator=str(request.operator or "War Room"),
        )
        return success_envelope(payload)

    @app.get(f"{settings.api_prefix}/learning/operations/summary")
    def get_learning_operations_summary() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.operations_summary()
        return success_envelope(payload)

    @app.get(f"{settings.api_prefix}/learning/operations/escalations")
    def get_learning_operations_escalations() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.operations_escalations()
        escalations = payload.get("escalations", []) or []
        return success_envelope(payload, meta={"count": len(escalations)})

    @app.get(f"{settings.api_prefix}/learning/operations/followups")
    def get_learning_operations_followups() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.operations_follow_ups()
        follow_ups = payload.get("followUps", []) or []
        return success_envelope(payload, meta={"count": len(follow_ups)})

    @app.get(f"{settings.api_prefix}/learning/operations/health")
    def get_learning_operations_health() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.operations_health()
        return success_envelope(payload)

    @app.post(f"{settings.api_prefix}/learning/operations/refresh-stale")
    def post_learning_operations_refresh_stale() -> Dict[str, Any]:
        learning_obj: LearningService = app.state.learning_service
        payload = learning_obj.refresh_stale_operations()
        return success_envelope(payload)

    return app


def _merge_live_session(existing: Optional[Dict[str, Any]], live: SessionRecord) -> SessionRecord:
    if existing is None:
        return live
    existing_label = str(existing.get("label") or "").strip()
    existing_key = str(existing.get("openclawKey") or "").strip()
    label = existing_label
    if not label or label == existing_key:
        label = live.label
    return SessionRecord(
        id=existing["id"],
        openclawSessionId=live.openclaw_session_id,
        openclawKey=live.openclaw_key,
        agentId=live.agent_id,
        label=label,
        sessionType=existing.get("sessionType") or live.session_type,
        status=live.status,
        createdAt=existing.get("createdAt") or live.created_at,
        updatedAt=live.updated_at,
        attachedRunIds=list(existing.get("attachedRunIds", [])),
        parentSessionId=existing.get("parentSessionId"),
    )


app = create_app()
