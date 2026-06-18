#!/usr/bin/env bash
# Bootstrap mem0-local from a curl-pipe install command, then run install.py.

set -euo pipefail

REPO_URL="${MEM0_LOCAL_REPO:-https://github.com/oriolgual/mem0-local.git}"
INSTALL_DIR="${MEM0_LOCAL_DIR:-$HOME/code/mem0-local}"
REF="${MEM0_LOCAL_REF:-main}"

log() {
  printf '[mem0-local bootstrap] %s\n' "$*"
}

need() {
  if ! command -v "$1" >/dev/null 2>&1; then
    log "ERROR: required command not found: $1"
    exit 1
  fi
}

need git
need python3

if [ ! -e "$INSTALL_DIR/.git" ]; then
  if [ -e "$INSTALL_DIR" ]; then
    log "ERROR: $INSTALL_DIR exists but is not a git checkout"
    log "Set MEM0_LOCAL_DIR to another location or move the existing path aside."
    exit 1
  fi
  mkdir -p "$(dirname "$INSTALL_DIR")"
  log "cloning $REPO_URL into $INSTALL_DIR"
  git clone --branch "$REF" "$REPO_URL" "$INSTALL_DIR"
else
  log "using existing checkout at $INSTALL_DIR"
  if [ "${MEM0_LOCAL_UPDATE:-0}" = "1" ]; then
    if ! git -C "$INSTALL_DIR" diff --quiet || ! git -C "$INSTALL_DIR" diff --cached --quiet; then
      log "ERROR: $INSTALL_DIR has local changes; refusing to update"
      exit 1
    fi
    log "updating existing checkout"
    git -C "$INSTALL_DIR" pull --ff-only
  fi
fi

if [ ! -f "$INSTALL_DIR/install.py" ]; then
  log "ERROR: install.py not found in $INSTALL_DIR"
  exit 1
fi

chmod +x "$INSTALL_DIR/install.py" 2>/dev/null || true
if { true </dev/tty; } 2>/dev/null; then
  exec python3 "$INSTALL_DIR/install.py" "$@" </dev/tty
fi

exec python3 "$INSTALL_DIR/install.py" "$@"
