#!/usr/bin/env python3
"""PreCompact hook: capture recent conversation turns into mem0 before compaction."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from _common import add_memory, default_scope, read_hook_input

MAX_TURNS = 40
MAX_CONTENT_CHARS = 4000


def _coerce_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" and item.get("text"):
                    parts.append(item["text"])
                elif item.get("type") == "tool_use":
                    parts.append(f"[tool_use: {item.get('name', '?')}]")
        return "\n".join(parts)
    return ""


def load_transcript(path_str: str | None) -> list[dict[str, str]]:
    if not path_str:
        return []
    path = Path(path_str)
    if not path.is_file():
        return []
    messages: list[dict[str, str]] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = entry.get("message") if isinstance(entry, dict) else None
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _coerce_text(msg.get("content")).strip()
        if not text:
            continue
        if len(text) > MAX_CONTENT_CHARS:
            text = text[:MAX_CONTENT_CHARS] + "…"
        messages.append({"role": role, "content": text})
    return messages[-MAX_TURNS:]


def main() -> int:
    payload = read_hook_input()
    transcript_path = payload.get("transcript_path")
    messages = load_transcript(transcript_path)
    if len(messages) < 2:
        return 0
    scope = default_scope(payload)
    metadata = {
        "source": "claude-code-pre-compact",
        "trigger": payload.get("trigger") or "auto",
        "session_id": payload.get("session_id"),
    }
    add_memory(messages, scope=scope, metadata={k: v for k, v in metadata.items() if v is not None})
    return 0


if __name__ == "__main__":
    sys.exit(main())
