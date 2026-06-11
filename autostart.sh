#!/bin/bash
# Auto-start the self-hosted mem0 stack on login.
# Invoked by ~/Library/LaunchAgents/dev.local.mem0.autostart.plist

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${MEM0_LOCAL_CONFIG:-$SCRIPT_DIR/config.env}"

if [ -f "$CONFIG_FILE" ]; then
  # shellcheck disable=SC1090
  set -a
  . "$CONFIG_FILE"
  set +a
fi

COMPOSE_FILE="${MEM0_COMPOSE_FILE:-$HOME/code/mem0/server/docker-compose.yaml}"
LOG="${MEM0_AUTOSTART_LOG:-$SCRIPT_DIR/autostart.log}"
# "docker-desktop" or "colima". Volumes are NOT shared between the two
# runtimes: booting the stack on the wrong one gets you an empty database
# and a misleading first-admin setup screen.
RUNTIME="${MEM0_CONTAINER_RUNTIME:-docker-desktop}"
DOCKER_WAIT_SECS=180

log() {
  printf '%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$*" >> "$LOG"
}

# Ensure docker CLI on PATH (LaunchAgents start with a minimal PATH).
export PATH="/usr/local/bin:/opt/homebrew/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"

if ! command -v docker >/dev/null 2>&1; then
  log "ERROR: docker CLI not found on PATH=$PATH"
  exit 1
fi

if [ ! -f "$COMPOSE_FILE" ]; then
  log "ERROR: compose file missing at $COMPOSE_FILE"
  exit 1
fi

log "starting; runtime=$RUNTIME; waiting for Docker daemon (up to ${DOCKER_WAIT_SECS}s)"

case "$RUNTIME" in
  colima)
    if ! command -v colima >/dev/null 2>&1; then
      log "ERROR: MEM0_CONTAINER_RUNTIME=colima but colima not found on PATH"
      exit 1
    fi
    if ! colima status >/dev/null 2>&1; then
      log "colima not running; starting it"
      colima start >> "$LOG" 2>&1 || { log "ERROR: colima start failed"; exit 1; }
    fi
    DOCKER=(docker --context colima)
    ;;
  *)
    if ! docker info >/dev/null 2>&1; then
      if [ -d /Applications/Docker.app ]; then
        log "Docker Desktop not running; launching it"
        open -ga Docker || log "warn: open -a Docker returned non-zero"
      fi
    fi
    DOCKER=(docker)
    ;;
esac

# Poll until the daemon answers or we time out.
deadline=$(( $(date +%s) + DOCKER_WAIT_SECS ))
while ! "${DOCKER[@]}" info >/dev/null 2>&1; do
  if [ "$(date +%s)" -ge "$deadline" ]; then
    log "ERROR: Docker daemon did not become ready within ${DOCKER_WAIT_SECS}s"
    exit 1
  fi
  sleep 3
done

# An explicit -f disables compose's auto-loading of docker-compose.override.yaml,
# so include it explicitly when present (the Ollama setup relies on it).
COMPOSE_ARGS=(-f "$COMPOSE_FILE")
OVERRIDE_FILE="$(dirname "$COMPOSE_FILE")/docker-compose.override.yaml"
if [ -f "$OVERRIDE_FILE" ]; then
  COMPOSE_ARGS+=(-f "$OVERRIDE_FILE")
fi

log "Docker ready; bringing stack up via ${COMPOSE_ARGS[*]}"
if "${DOCKER[@]}" compose "${COMPOSE_ARGS[@]}" up -d >> "$LOG" 2>&1; then
  log "compose up -d: ok"
else
  log "ERROR: compose up -d failed (exit $?)"
  exit 1
fi

# Quick health probe — non-blocking, just for the log.
sleep 5
api_status=$(curl -s -o /dev/null -w '%{http_code}' http://localhost:8888/auth/setup-status || echo '???')
dash_status=$(curl -s -o /dev/null -w '%{http_code}' http://localhost:3000/api/health || echo '???')
log "health: api=$api_status dashboard=$dash_status"
log "done"
