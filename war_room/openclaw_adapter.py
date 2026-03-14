from __future__ import annotations

import json
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .contracts import SessionMessage, SessionRecord, utc_now_iso


def _iso_from_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def _extract_text(payload: Dict[str, Any]) -> str:
    texts: List[str] = []
    for container in (payload.get("result", {}), payload):
        for item in container.get("payloads", []) or []:
            text = item.get("text")
            if text:
                texts.append(str(text))
    return "\n\n".join(texts).strip()


class OpenClawError(RuntimeError):
    pass


class OpenClawAdapter:
    def __init__(self, executable: str = "openclaw"):
        self.executable = executable

    def list_sessions(self) -> List[SessionRecord]:
        payload = self._run_json(["sessions", "--all-agents", "--json"])
        sessions = []
        for item in payload.get("sessions", []) or []:
            session_id = str(item.get("sessionId") or item.get("key"))
            updated = int(item.get("updatedAt") or 0)
            sessions.append(
                SessionRecord(
                    id=session_id,
                    openclawSessionId=session_id,
                    openclawKey=item.get("key"),
                    agentId=str(item.get("agentId") or "main"),
                    label=str(item.get("key") or session_id),
                    sessionType=str(item.get("kind") or "direct"),
                    status="live",
                    createdAt=_iso_from_ms(updated) if updated else utc_now_iso(),
                    updatedAt=_iso_from_ms(updated) if updated else utc_now_iso(),
                    attachedRunIds=[],
                )
            )
        return sessions

    def get_visible_messages(self, session_id: str, openclaw_key: Optional[str] = None, limit: int = 200) -> List[SessionMessage]:
        entry = self._find_session_entry(session_id=session_id, openclaw_key=openclaw_key)
        if not entry:
            return []
        session_file = entry.get("sessionFile")
        if not session_file:
            return []
        path = Path(str(session_file))
        if not path.exists():
            return []

        messages: List[SessionMessage] = []
        for raw_line in path.read_text().splitlines():
            if not raw_line.strip():
                continue
            try:
                event = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "message":
                continue
            message = event.get("message") or {}
            role = str(message.get("role") or "").strip()
            if role not in {"user", "assistant"}:
                continue
            text_parts = []
            for item in message.get("content", []) or []:
                if item.get("type") == "text":
                    text = str(item.get("text") or "").strip()
                    if text:
                        text_parts.append(text)
            text = "\n\n".join(text_parts).strip()
            if not text:
                continue
            messages.append(
                SessionMessage(
                    id=str(event.get("id") or uuid.uuid4()),
                    role=role,
                    text=text,
                    timestamp=str(event.get("timestamp") or utc_now_iso()),
                )
            )
        if limit > 0:
            messages = messages[-limit:]
        return messages

    def create_session(self, agent_id: str, label: str, session_type: str = "war-room", parent_session_id: Optional[str] = None) -> SessionRecord:
        session_id = str(uuid.uuid4())
        now = utc_now_iso()
        return SessionRecord(
            id=session_id,
            openclawSessionId=session_id,
            agentId=agent_id,
            label=label,
            sessionType=session_type,
            status="provisioned",
            createdAt=now,
            updatedAt=now,
            attachedRunIds=[],
            parentSessionId=parent_session_id,
        )

    def fork_session(self, source: Dict[str, Any], label: Optional[str] = None) -> SessionRecord:
        fork_label = label or f"{source['label']} (Fork)"
        return self.create_session(
            agent_id=source["agentId"],
            label=fork_label,
            session_type="fork",
            parent_session_id=source["id"],
        )

    def send_message(self, session: Dict[str, Any], message: str, thinking: Optional[str] = None) -> Dict[str, Any]:
        command = [
            "agent",
            "--agent",
            session["agentId"],
            "--session-id",
            session["openclawSessionId"],
            "--message",
            message,
            "--json",
        ]
        if thinking:
            command.extend(["--thinking", thinking])
        payload = self._run_json(command)
        result = payload.get("result", payload)
        return {
            "sessionId": session["id"],
            "openclawSessionId": session["openclawSessionId"],
            "text": _extract_text(payload),
            "raw": payload,
            "status": result.get("status") or payload.get("status") or "ok",
            "model": (((result.get("meta") or {}).get("agentMeta") or {}).get("model")),
            "provider": (((result.get("meta") or {}).get("agentMeta") or {}).get("provider")),
            "updatedAt": utc_now_iso(),
        }

    def health(self) -> Dict[str, Any]:
        return self._run_json(["health", "--json"])

    def status(self) -> Dict[str, Any]:
        return self._run_json(["status", "--json"])

    def _find_session_entry(self, session_id: str, openclaw_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
        payload = self._run_json(["sessions", "--all-agents", "--json"])
        for store in payload.get("stores", []) or []:
            store_path = Path(str(store.get("path") or "")).expanduser()
            if not store_path.exists():
                continue
            try:
                store_payload = json.loads(store_path.read_text())
            except json.JSONDecodeError:
                continue
            for key, entry in store_payload.items():
                candidate_id = str(entry.get("sessionId") or "")
                if candidate_id == session_id or (openclaw_key and key == openclaw_key):
                    merged = dict(entry)
                    merged["sessionKey"] = key
                    merged["agentId"] = store.get("agentId") or entry.get("agentId") or "main"
                    return merged
        return None

    def _run_json(self, args: List[str]) -> Dict[str, Any]:
        command = [self.executable, *args]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise OpenClawError(result.stderr.strip() or f"OpenClaw command failed: {' '.join(command)}")
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise OpenClawError(f"OpenClaw returned invalid JSON: {exc}") from exc
