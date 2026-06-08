#!/usr/bin/env python3
"""UserPromptSubmit hook: surface mem0 memories relevant to the prompt."""

from __future__ import annotations

import sys

from _common import default_scope, read_hook_input, search


def main() -> int:
    payload = read_hook_input()
    prompt = (payload.get("prompt") or "").strip()
    if len(prompt) < 4:
        return 0

    scope = default_scope(payload)
    hits = search(prompt, scope=scope, top_k=5)
    if not hits:
        return 0

    lines = ["## mem0 — possibly relevant memories"]
    for m in hits:
        text = (m.get("memory") or m.get("text") or "").strip()
        if not text:
            continue
        score = m.get("score")
        suffix = f" (score={score:.2f})" if isinstance(score, (int, float)) else ""
        lines.append(f"- {text}{suffix}")
    if len(lines) <= 1:
        return 0

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
