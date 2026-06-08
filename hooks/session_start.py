#!/usr/bin/env python3
"""SessionStart hook: load recent mem0 memories scoped to this project."""

from __future__ import annotations

import sys

from _common import default_scope, list_memories, read_hook_input


def main() -> int:
    payload = read_hook_input()
    scope = default_scope(payload)
    memories = list_memories(scope)
    if not memories:
        return 0

    lines = [
        "## mem0 — prior project memories",
        f"(scope: user={scope['user_id']}, project={scope['run_id']})",
        "",
    ]
    for m in memories[:25]:
        text = (m.get("memory") or m.get("text") or "").strip()
        if not text:
            continue
        lines.append(f"- {text}")
    if len(lines) <= 3:
        return 0

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
