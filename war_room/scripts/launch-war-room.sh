#!/bin/zsh

set -euo pipefail

PROJECT_ROOT="/Users/axiom/clawd/projects/gpp_framework"
WAR_ROOM_ROOT="${PROJECT_ROOT}/war_room"
FRONTEND_ROOT="${WAR_ROOM_ROOT}/frontend"
PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
UVICORN_BIN="${PROJECT_ROOT}/.venv/bin/uvicorn"
BACKEND_HOST="127.0.0.1"
BACKEND_PORT="8000"
FRONTEND_HOST="127.0.0.1"
FRONTEND_PORT="5173"
BACKEND_HEALTH_URL="http://localhost:${BACKEND_PORT}/api/v1/system/status"
FRONTEND_URL="http://localhost:${FRONTEND_PORT}/"
LOG_ROOT="${PROJECT_ROOT}/data/war_room/logs"
STATE_ROOT="${PROJECT_ROOT}/data/war_room/launcher"
TIMESTAMP="$(date +"%Y%m%d-%H%M%S")"
LAUNCH_LOG="${LOG_ROOT}/launcher-${TIMESTAMP}.log"

mkdir -p "${LOG_ROOT}" "${STATE_ROOT}"
ln -sfn "${LAUNCH_LOG}" "${LOG_ROOT}/last-launch.log"
exec >>"${LAUNCH_LOG}" 2>&1

log() {
  print -r -- "[$(date +"%Y-%m-%d %H:%M:%S")] $*"
}

notify() {
  local title="$1"
  local message="$2"
  /usr/bin/osascript <<EOF >/dev/null 2>&1 || true
display notification "$(print -r -- "${message}" | sed 's/"/\\"/g')" with title "$(print -r -- "${title}" | sed 's/"/\\"/g')"
EOF
}

alert_failure() {
  local message="$1"
  log "FAIL: ${message}"
  /usr/bin/osascript <<EOF >/dev/null 2>&1 || true
display alert "War Room Launcher Failed" message "$(print -r -- "${message}" | sed 's/"/\\"/g')" as critical
EOF
  exit 1
}

load_shell_env() {
  export PATH="${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"
  local shell_file
  for shell_file in "${HOME}/.zprofile" "${HOME}/.zshrc" "${HOME}/.profile" "${HOME}/.bash_profile"; do
    if [[ -f "${shell_file}" ]]; then
      source "${shell_file}" >/dev/null 2>&1 || true
    fi
  done
}

find_binary() {
  local binary_name="$1"
  shift
  local candidate
  for candidate in "$@"; do
    if [[ -x "${candidate}" ]]; then
      print -r -- "${candidate}"
      return 0
    fi
  done

  candidate="$(command -v "${binary_name}" 2>/dev/null || true)"
  if [[ -n "${candidate}" && -x "${candidate}" ]]; then
    print -r -- "${candidate}"
    return 0
  fi

  return 1
}

url_ready() {
  local url="$1"
  /usr/bin/curl -fsS --connect-timeout 1 --max-time 8 "${url}" >/dev/null 2>&1
}

port_in_use() {
  local port="$1"
  /usr/sbin/lsof -nP -iTCP:"${port}" -sTCP:LISTEN >/dev/null 2>&1
}

wait_for_url() {
  local label="$1"
  local url="$2"
  local retries="$3"
  local sleep_seconds="$4"
  local log_path="$5"
  local attempt=1

  while (( attempt <= retries )); do
    if url_ready "${url}"; then
      log "${label} is healthy at ${url}"
      return 0
    fi
    sleep "${sleep_seconds}"
    (( attempt += 1 ))
  done

  alert_failure "${label} did not become ready. Check ${log_path}"
}

start_backend() {
  local backend_log="${LOG_ROOT}/backend-${TIMESTAMP}.log"
  ln -sfn "${backend_log}" "${LOG_ROOT}/last-backend.log"
  log "Starting backend -> ${backend_log}"

  nohup /bin/zsh -lc "
    export PATH='${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:\$PATH'
    for shell_file in '${HOME}/.zprofile' '${HOME}/.zshrc' '${HOME}/.profile' '${HOME}/.bash_profile'; do
      [[ -f \"\$shell_file\" ]] && source \"\$shell_file\" >/dev/null 2>&1 || true
    done
    cd '${PROJECT_ROOT}'
    exec '${UVICORN_BIN}' war_room.app:app --reload --app-dir '${PROJECT_ROOT}' --host '${BACKEND_HOST}' --port '${BACKEND_PORT}'
  " >>"${backend_log}" 2>&1 &

  print -r -- "$!" > "${STATE_ROOT}/backend.pid"
  wait_for_url "Backend" "${BACKEND_HEALTH_URL}" 90 1 "${backend_log}"
}

start_frontend() {
  local npm_bin="$1"
  local frontend_log="${LOG_ROOT}/frontend-${TIMESTAMP}.log"
  ln -sfn "${frontend_log}" "${LOG_ROOT}/last-frontend.log"
  log "Starting frontend -> ${frontend_log}"

  nohup /bin/zsh -lc "
    export PATH='${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:\$PATH'
    for shell_file in '${HOME}/.zprofile' '${HOME}/.zshrc' '${HOME}/.profile' '${HOME}/.bash_profile'; do
      [[ -f \"\$shell_file\" ]] && source \"\$shell_file\" >/dev/null 2>&1 || true
    done
    cd '${FRONTEND_ROOT}'
    if [[ ! -d node_modules ]]; then
      '${npm_bin}' install
    fi
    exec '${npm_bin}' run dev -- --host '${FRONTEND_HOST}' --port '${FRONTEND_PORT}' --strictPort
  " >>"${frontend_log}" 2>&1 &

  print -r -- "$!" > "${STATE_ROOT}/frontend.pid"
  wait_for_url "Frontend" "${FRONTEND_URL}" 90 1 "${frontend_log}"
}

main() {
  load_shell_env

  if [[ ! -x "${PYTHON_BIN}" ]]; then
    alert_failure "Missing Python runtime at ${PYTHON_BIN}"
  fi

  if [[ ! -x "${UVICORN_BIN}" ]]; then
    alert_failure "Missing uvicorn runtime at ${UVICORN_BIN}"
  fi

  local npm_bin
  npm_bin="$(find_binary npm "${HOME}/.local/bin/npm" "/opt/homebrew/bin/npm" "/usr/local/bin/npm")" || alert_failure "Could not find npm. Install Node.js tooling first."

  log "Launcher start"
  log "Using npm at ${npm_bin}"

  if url_ready "${BACKEND_HEALTH_URL}"; then
    log "Backend already healthy"
  else
    if port_in_use "${BACKEND_PORT}"; then
      alert_failure "Port ${BACKEND_PORT} is already in use, but the backend health check failed."
    fi
    start_backend
  fi

  if url_ready "${FRONTEND_URL}"; then
    log "Frontend already healthy"
  else
    if port_in_use "${FRONTEND_PORT}"; then
      alert_failure "Port ${FRONTEND_PORT} is already in use, but the frontend health check failed."
    fi
    start_frontend "${npm_bin}"
  fi

  /usr/bin/open "${FRONTEND_URL}"
  notify "War Room" "War Room is ready."
  log "Opened ${FRONTEND_URL}"
}

main "$@"
