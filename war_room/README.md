# War Room v0.1

Local DFS/OpenClaw control room with a FastAPI backend and React/Vite frontend shell.

## Scope

- Versioned API under `/api/v1`
- Immutable GUI-run manifest model via `run.json`
- SQLite metadata registry
- Read-only tolerant legacy artifact indexing
- Separate OpenClaw adapter boundary for sessions and status
- Thin three-pane frontend shell for runs, learning decisions, artifacts, and sessions
- GUI-native DFS launch surface with backend-owned live slate discovery
- Launch readiness gate, entry-safe quarantine, and bridge provenance artifacts
- Learning decision console with backend-owned preview/apply contracts
- Decision inbox with backend-owned workflow buckets, stale-review refresh, and learning timelines
- Decision operations layer with queue health metrics, stale refresh sweeps, escalation rules, follow-up hooks, and projection health checks

## Run Backend

```bash
/Users/axiom/clawd/projects/gpp_framework/.venv/bin/uvicorn war_room.app:app --reload --app-dir /Users/axiom/clawd/projects/gpp_framework
```

## Run Frontend

```bash
cd /Users/axiom/clawd/projects/gpp_framework/war_room/frontend
npm install
npm run dev
```

The frontend defaults to `http://127.0.0.1:8000/api/v1`. Override with `VITE_API_BASE` if the backend is running elsewhere.

## Desktop Launcher

Install a Desktop app with a custom icon:

```bash
/Users/axiom/clawd/projects/gpp_framework/war_room/scripts/install-war-room-app.sh
```

That creates `/Users/axiom/Desktop/War Room.app`, which:

- starts the backend if it is not already healthy
- starts the frontend if it is not already healthy
- writes launcher logs under `data/war_room/logs/`
- opens War Room in the default browser

## Launch API

- `GET /api/v1/launch/slates`
- `POST /api/v1/launch/runs`
- `GET /api/v1/launch/runs/{run_id}`

Launch runs write:

- immutable `run.json`
- `launch_status.json`
- `launch_provenance.json`
- run-local bridge CSV
- Harmony artifacts (`latest_research.json`, `slate_brief.md`, `portfolio_view.md/json`)

Final trust states:

- `completed_entry_safe`
- `completed_but_quarantined`
- `failed`

## Test Backend

```bash
PYTHONPATH=/Users/axiom/clawd/projects/gpp_framework /Users/axiom/clawd/projects/gpp_framework/.venv/bin/python -m unittest discover -s /Users/axiom/clawd/projects/gpp_framework/war_room/tests -p 'test_backend.py'
```

## Test Frontend

```bash
cd /Users/axiom/clawd/projects/gpp_framework/war_room/frontend
npm test
npm run build
```
