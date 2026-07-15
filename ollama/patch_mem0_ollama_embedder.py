#!/usr/bin/env python3
"""Make mem0's Ollama embedder apply model-aware retrieval prefixes.

The upstream embedder accepts a ``memory_action`` argument but currently sends
the input to Ollama unchanged. Several embedding models are asymmetric: stored
documents must remain plain text while search queries need a model-specific
instruction. This startup patch keeps that distinction without maintaining a
fork of the full mem0 package.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path


MARKER = "# mem0-local: action-aware Ollama embedding prompts"
IMPORT_ANCHOR = "import subprocess\n"
CALL_ANCHOR = "        response = self.client.embed(model=self.config.model, input=text)\n"

HELPERS = '''

# mem0-local: action-aware Ollama embedding prompts
_DEFAULT_SEARCH_PREFIXES = {
    "mxbai-embed-large": "Represent this sentence for searching relevant passages: ",
    "qwen3-embedding": (
        "Instruct: Given a user request, retrieve personal and project memories "
        "that would help answer it\\nQuery: "
    ),
    "nomic-embed-text-v2-moe": "search_query: ",
    "nomic-embed-text": "search_query: ",
}
_DEFAULT_DOCUMENT_PREFIXES = {
    "nomic-embed-text-v2-moe": "search_document: ",
    "nomic-embed-text": "search_document: ",
}


def _embedding_prefix(model, memory_action):
    model = (model or "").lower()
    if memory_action == "search":
        configured = os.environ.get("MEM0_EMBEDDER_SEARCH_PREFIX")
        defaults = _DEFAULT_SEARCH_PREFIXES
    elif memory_action in {"add", "update"}:
        configured = os.environ.get("MEM0_EMBEDDER_DOCUMENT_PREFIX")
        defaults = _DEFAULT_DOCUMENT_PREFIXES
    else:
        return ""

    if configured is not None:
        return configured
    for model_fragment, prefix in defaults.items():
        if model_fragment in model:
            return prefix
    return ""
'''

PREFIXED_CALL = '''        prefix = _embedding_prefix(self.config.model, memory_action)
        if prefix and isinstance(text, str) and not text.startswith(prefix):
            text = prefix + text
        response = self.client.embed(model=self.config.model, input=text)
'''


def patch_source(source: str) -> tuple[str, bool]:
    """Return patched source and whether a change was made."""
    if MARKER in source:
        return source, False
    if IMPORT_ANCHOR not in source:
        raise RuntimeError("mem0 Ollama embedder import anchor was not found")
    if CALL_ANCHOR not in source:
        raise RuntimeError("mem0 Ollama embedder call anchor was not found")

    source = source.replace(IMPORT_ANCHOR, IMPORT_ANCHOR + "import os\n", 1)
    source = source.replace("\n\nclass OllamaEmbedding", HELPERS + "\n\nclass OllamaEmbedding", 1)
    source = source.replace(CALL_ANCHOR, PREFIXED_CALL, 1)
    return source, True


def find_embedder_path() -> Path:
    spec = importlib.util.find_spec("mem0.embeddings.ollama")
    if spec is None or spec.origin is None:
        raise RuntimeError("installed mem0.embeddings.ollama module was not found")
    return Path(spec.origin)


def main() -> int:
    target = find_embedder_path()
    source = target.read_text()
    patched, changed = patch_source(source)
    if changed:
        target.write_text(patched)
        print(f"patched action-aware embedding prompts into {target}")
    else:
        print(f"action-aware embedding prompts already present in {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
