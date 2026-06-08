"""MCP shim that exposes the self-hosted Mem0 REST API as MCP tools.

Reads MEM0_API_KEY and MEM0_BASE_URL (default http://localhost:8888) from env.
MEM0_DEFAULT_USER_ID is used when a tool call omits user_id/agent_id/run_id.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

BASE_URL = os.environ.get("MEM0_BASE_URL", "http://localhost:8888").rstrip("/")
API_KEY = os.environ.get("MEM0_API_KEY", "")
DEFAULT_USER_ID = os.environ.get("MEM0_DEFAULT_USER_ID", "default")

if not API_KEY:
    raise SystemExit(
        "MEM0_API_KEY is required. Set it in the Claude Code MCP config "
        "(or export it before launching the server)."
    )

mcp = FastMCP("mem0-local")


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=BASE_URL,
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        timeout=60.0,
    )


def _scope(user_id: str | None, agent_id: str | None, run_id: str | None) -> dict[str, str]:
    if not any([user_id, agent_id, run_id]):
        user_id = DEFAULT_USER_ID
    return {k: v for k, v in {"user_id": user_id, "agent_id": agent_id, "run_id": run_id}.items() if v}


@mcp.tool()
def add_memory(
    messages: list[dict[str, str]],
    user_id: str | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Any:
    """Store new memories from a list of {role, content} messages.

    Provide at least one of user_id/agent_id/run_id; defaults user_id to
    MEM0_DEFAULT_USER_ID if all three are omitted.
    """
    body: dict[str, Any] = {"messages": messages, **_scope(user_id, agent_id, run_id)}
    if metadata is not None:
        body["metadata"] = metadata
    with _client() as c:
        r = c.post("/memories", json=body)
        r.raise_for_status()
        return r.json()


@mcp.tool()
def search_memories(
    query: str,
    user_id: str | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
    top_k: int | None = None,
    threshold: float | None = None,
) -> Any:
    """Semantic search across memories. Scoped by user_id/agent_id/run_id."""
    filters = _scope(user_id, agent_id, run_id)
    body: dict[str, Any] = {"query": query, "filters": filters}
    if top_k is not None:
        body["top_k"] = top_k
    if threshold is not None:
        body["threshold"] = threshold
    with _client() as c:
        r = c.post("/search", json=body)
        r.raise_for_status()
        return r.json()


@mcp.tool()
def get_memories(
    user_id: str | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
) -> Any:
    """List memories, optionally filtered by user_id/agent_id/run_id."""
    params = _scope(user_id, agent_id, run_id) if any([user_id, agent_id, run_id]) else {}
    with _client() as c:
        r = c.get("/memories", params=params or None)
        r.raise_for_status()
        return r.json()


@mcp.tool()
def get_memory(memory_id: str) -> Any:
    """Retrieve a single memory by ID."""
    with _client() as c:
        r = c.get(f"/memories/{memory_id}")
        r.raise_for_status()
        return r.json()


@mcp.tool()
def update_memory(memory_id: str, text: str, metadata: dict[str, Any] | None = None) -> Any:
    """Overwrite an existing memory's text by ID."""
    body: dict[str, Any] = {"text": text}
    if metadata is not None:
        body["metadata"] = metadata
    with _client() as c:
        r = c.put(f"/memories/{memory_id}", json=body)
        r.raise_for_status()
        return r.json()


@mcp.tool()
def delete_memory(memory_id: str) -> Any:
    """Delete a single memory by ID."""
    with _client() as c:
        r = c.delete(f"/memories/{memory_id}")
        r.raise_for_status()
        return r.json()


@mcp.tool()
def delete_all_memories(
    user_id: str | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
) -> Any:
    """Delete all memories matching the given scope. At least one identifier required."""
    scope = _scope(user_id, agent_id, run_id)
    if not scope:
        return {"error": "At least one of user_id, agent_id, run_id is required."}
    with _client() as c:
        r = c.delete("/memories", params=scope)
        r.raise_for_status()
        return r.json()


@mcp.tool()
def memory_history(memory_id: str) -> Any:
    """Retrieve change history for a memory."""
    with _client() as c:
        r = c.get(f"/memories/{memory_id}/history")
        r.raise_for_status()
        return r.json()


if __name__ == "__main__":
    mcp.run()
