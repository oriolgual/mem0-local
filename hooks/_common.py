"""Shared helpers for Claude Code -> self-hosted mem0 hooks."""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.env"
CONFIG_PATH = Path(os.environ.get("MEM0_LOCAL_CONFIG", DEFAULT_CONFIG_PATH))


def load_config() -> dict[str, str]:
    cfg: dict[str, str] = {}
    if CONFIG_PATH.is_file():
        for line in CONFIG_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
    for k in ("MEM0_BASE_URL", "MEM0_API_KEY", "MEM0_DEFAULT_USER_ID", "MEM0_DEFAULT_AGENT_ID"):
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    cfg.setdefault("MEM0_BASE_URL", "http://localhost:8888")
    cfg.setdefault("MEM0_DEFAULT_USER_ID", "default")
    cfg.setdefault("MEM0_DEFAULT_AGENT_ID", "claude-code")
    return cfg


def _main_worktree_root(cwd: str) -> str:
    """Return the main worktree root; falls back to cwd if not a git repo."""
    import subprocess
    try:
        out = subprocess.check_output(
            ["git", "worktree", "list", "--porcelain"],
            cwd=cwd, stderr=subprocess.DEVNULL, text=True,
        )
        # First entry is always the main worktree
        for line in out.splitlines():
            if line.startswith("worktree "):
                return line[len("worktree "):]
    except Exception:
        pass
    return cwd


def project_id_from_cwd(cwd: str | None) -> str:
    if not cwd:
        cwd = os.getcwd()
    root = _main_worktree_root(str(Path(cwd).resolve()))
    base = Path(root).name or "default"
    return "proj-" + re.sub(r"[^a-zA-Z0-9_-]+", "-", base)[:48].strip("-").lower()


def _request(method: str, path: str, *, body: dict | None = None, params: dict | None = None) -> Any:
    cfg = load_config()
    if not cfg.get("MEM0_API_KEY"):
        return None
    url = cfg["MEM0_BASE_URL"].rstrip("/") + path
    if params:
        query = "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in params.items() if v)
        if query:
            url = url + ("?" + query)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "X-API-Key": cfg["MEM0_API_KEY"],
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read() or b"null")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as e:
        print(f"[mem0-local hook] {method} {path} failed: {e}", file=sys.stderr)
        return None


def search(query: str, *, scope: dict[str, str], top_k: int = 5) -> list[dict]:
    result = _request("POST", "/search", body={"query": query, "filters": scope, "top_k": top_k})
    if not result:
        return []
    if isinstance(result, dict) and "results" in result:
        return result["results"] or []
    return result if isinstance(result, list) else []


def list_memories(scope: dict[str, str]) -> list[dict]:
    params = {k: v for k, v in scope.items() if v}
    result = _request("GET", "/memories", params=params)
    if not result:
        return []
    if isinstance(result, dict) and "results" in result:
        return result["results"] or []
    return result if isinstance(result, list) else []


def add_memory(messages: list[dict], *, scope: dict[str, str], metadata: dict | None = None) -> dict | None:
    body: dict[str, Any] = {"messages": messages, **scope}
    if metadata:
        body["metadata"] = metadata
    return _request("POST", "/memories", body=body)


def read_hook_input() -> dict:
    if sys.stdin.isatty():
        return {}
    try:
        return json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return {}


def default_scope(payload: dict) -> dict[str, str]:
    cfg = load_config()
    return {
        "user_id": cfg["MEM0_DEFAULT_USER_ID"],
        "agent_id": cfg["MEM0_DEFAULT_AGENT_ID"],
        "run_id": project_id_from_cwd(payload.get("cwd")),
    }
