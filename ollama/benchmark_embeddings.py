#!/usr/bin/env python3
"""Benchmark local Ollama embedding models against the live mem0 corpus.

Run this inside the mem0 container, where numpy, psycopg, and ollama are
already installed. The generated query set may contain private memory text and
must be written to a gitignored location such as this repository's .context
directory.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import psycopg
from ollama import Client


QWEN_SEARCH_PREFIX = (
    "Instruct: Given a user request, retrieve personal and project memories "
    "that would help answer it\nQuery: "
)
MXBAI_SEARCH_PREFIX = "Represent this sentence for searching relevant passages: "


@dataclass(frozen=True)
class Candidate:
    name: str
    model: str
    search_prefix: str = ""
    document_prefix: str = ""
    expected_dimensions: int = 1024


CANDIDATES = (
    Candidate("mxbai-raw", "mxbai-embed-large"),
    Candidate("mxbai-prefixed", "mxbai-embed-large", MXBAI_SEARCH_PREFIX),
    Candidate("qwen3-0.6b-raw", "qwen3-embedding:0.6b"),
    Candidate("qwen3-0.6b-instructed", "qwen3-embedding:0.6b", QWEN_SEARCH_PREFIX),
    Candidate("bge-m3", "bge-m3"),
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries-file", type=Path)
    parser.add_argument("--write-queries", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-count", type=int, default=180)
    parser.add_argument("--seed", type=int, default=20260715)
    parser.add_argument("--generator-model", default="llama3.1:8b")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--candidate", action="append", choices=[c.name for c in CANDIDATES])
    parser.add_argument("--queries-only", action="store_true")
    return parser.parse_args()


def scope_for(payload: dict) -> tuple[str, str, str]:
    return tuple(str(payload.get(key) or "") for key in ("user_id", "agent_id", "run_id"))


def normalized_text(text: str) -> str:
    """Canonicalize text so duplicate rows count as equivalent targets."""
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def shared_ngrams(left: str, right: str, size: int = 4) -> set[str]:
    left_tokens = normalized_text(left).split()
    right_tokens = normalized_text(right).split()
    if len(left_tokens) < size or len(right_tokens) < size:
        return set()
    phrases = {tuple(left_tokens[index : index + size]) for index in range(len(left_tokens) - size + 1)}
    return {
        " ".join(right_tokens[index : index + size])
        for index in range(len(right_tokens) - size + 1)
        if tuple(right_tokens[index : index + size]) in phrases
    }


def has_shared_ngram(left: str, right: str, size: int = 4) -> bool:
    return bool(shared_ngrams(left, right, size))


def load_corpus() -> list[dict]:
    connection = psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname=os.environ.get("POSTGRES_DB", "postgres"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
    )
    with connection, connection.cursor() as cursor:
        cursor.execute("SELECT id::text, payload FROM memories WHERE coalesce(payload->>'data', '') <> ''")
        rows = cursor.fetchall()
    corpus = []
    for memory_id, payload in rows:
        corpus.append(
            {
                "id": memory_id,
                "text": payload["data"],
                "normalized_text": normalized_text(payload["data"]),
                "scope": scope_for(payload),
            }
        )
    corpus.sort(key=lambda item: item["id"])
    return corpus


def choose_targets(corpus: list[dict], count: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    unique_by_scope: dict[tuple[str, str, str], dict[str, dict]] = defaultdict(dict)
    for item in corpus:
        unique_by_scope[item["scope"]].setdefault(item["normalized_text"], item)

    eligible = {
        scope: list(items.values())
        for scope, items in unique_by_scope.items()
        if len(items) >= 8
    }
    population = [item for items in eligible.values() for item in items]
    if not population:
        raise RuntimeError("no scopes contain enough memories for retrieval evaluation")

    # Preserve the real scope distribution while ensuring smaller scopes are
    # represented. Start with up to three examples per scope, then fill from
    # the remaining pooled population.
    selected: list[dict] = []
    selected_ids: set[str] = set()
    for scope in sorted(eligible):
        seed_items = rng.sample(eligible[scope], min(3, len(eligible[scope])))
        selected.extend(seed_items)
        selected_ids.update(item["id"] for item in seed_items)
    remaining = [item for item in population if item["id"] not in selected_ids]
    rng.shuffle(remaining)
    selected.extend(remaining[: max(0, count - len(selected))])
    selected = selected[:count]
    rng.shuffle(selected)
    return selected


def language_for(index: int) -> str:
    bucket = index % 10
    if bucket == 8:
        return "Spanish"
    if bucket == 9:
        return "Catalan"
    return "English"


def request_queries(
    client: Client,
    model: str,
    requested: list[dict],
    seed: int,
    temperature: float = 0,
) -> dict[str, dict]:
    singular = len(requested) == 1
    noun = "memory" if singular else "memory below"
    prompt = f"""Create one realistic future retrieval query for each {noun}.

The query should be something a user might ask an assistant when the memory would be useful. Paraphrase indirectly. A query is invalid if any four consecutive words also occur consecutively in the memory, so compare the query against its memory before returning it. If an input has `forbidden_phrases` or a `rejected_query`, avoid them completely and use a different sentence structure. Preserve a proper noun only when it is necessary to identify the subject. Write the query in the requested language. Do not mention that a memory or benchmark exists.

Return valid JSON only with this shape:
{{"queries":[{{"id":"the input id","query":"the query","language":"the requested language"}}]}}

Inputs:
{json.dumps(requested, ensure_ascii=False)}
"""
    response = client.chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        format="json",
        think=False,
        options={"temperature": temperature, "seed": seed, "num_predict": 2200},
    )
    try:
        parsed = json.loads(response.message.content)
        rows = parsed.get("queries", [])
    except (json.JSONDecodeError, AttributeError):
        rows = []
    return {
        str(row.get("id")): row
        for row in rows
        if isinstance(row, dict) and row.get("id") and str(row.get("query", "")).strip()
    }


def generate_queries(
    client: Client,
    targets: list[dict],
    model: str,
    seed: int,
    checkpoint: Path | None = None,
) -> list[dict]:
    generated: list[dict] = []
    if checkpoint and checkpoint.exists():
        generated = json.loads(checkpoint.read_text()).get("queries", [])
        expected_ids = [target["id"] for target in targets[: len(generated)]]
        actual_ids = [query.get("target_id") for query in generated]
        if actual_ids != expected_ids:
            raise RuntimeError("query checkpoint does not match the selected target sequence")
        if any(
            has_shared_ngram(target["text"], query["query"])
            for target, query in zip(targets, generated)
        ):
            raise RuntimeError("query checkpoint contains copied four-word spans")
        print(f"resuming generated queries: {len(generated)}/{len(targets)}", flush=True)
    seen_queries = {normalized_text(query["query"]) for query in generated}
    if len(seen_queries) != len(generated):
        raise RuntimeError("query checkpoint contains duplicate queries")
    batch_size = 10
    for offset in range(len(generated), len(targets), batch_size):
        batch = targets[offset : offset + batch_size]
        retries = 0
        requested = [
            {
                "id": item["id"],
                "memory": item["text"],
                "language": language_for(offset + index),
            }
            for index, item in enumerate(batch)
        ]
        by_id = request_queries(client, model, requested, seed + offset)
        for index, target in enumerate(batch):
            row = by_id.get(target["id"])
            query_text = str(row.get("query", "")).strip() if row else ""
            invalid = (
                not query_text
                or has_shared_ngram(target["text"], query_text)
                or normalized_text(query_text) in seen_queries
            )
            if invalid:
                # Small local chat models occasionally omit, duplicate, or
                # copy part of an item in a JSON batch. Retry that item alone.
                single = requested[index]
                forbidden: set[str] = set()
                for attempt in range(24):
                    retries += 1
                    forbidden.update(shared_ngrams(target["text"], query_text))
                    retry_input = dict(single)
                    if query_text:
                        retry_input["rejected_query"] = query_text
                    if forbidden:
                        retry_input["forbidden_phrases"] = sorted(forbidden)
                    row = request_queries(
                        client,
                        model,
                        [retry_input],
                        seed + offset + index + attempt + 1,
                        temperature=min(0.9, 0.3 + attempt * 0.05),
                    ).get(target["id"])
                    query_text = str(row.get("query", "")).strip() if row else ""
                    if (
                        query_text
                        and not has_shared_ngram(target["text"], query_text)
                        and normalized_text(query_text) not in seen_queries
                    ):
                        break
            if (
                not query_text
                or has_shared_ngram(target["text"], query_text)
                or normalized_text(query_text) in seen_queries
            ):
                raise RuntimeError(f"query generator repeatedly produced an invalid query at offset {offset}")
            seen_queries.add(normalized_text(query_text))
            generated.append(
                {
                    "target_id": target["id"],
                    "scope": target["scope"],
                    "query": query_text,
                    "language": language_for(offset + index),
                }
            )
        print(f"generated queries: {len(generated)}/{len(targets)} (individual retries: {retries})", flush=True)
        if checkpoint:
            checkpoint.write_text(json.dumps({"queries": generated}, indent=2, ensure_ascii=False))
    return generated


def embed_texts(client: Client, model: str, texts: list[str], prefix: str, batch_size: int) -> tuple[np.ndarray, float]:
    started = time.perf_counter()
    batches: list[np.ndarray] = []
    for offset in range(0, len(texts), batch_size):
        inputs = [
            prefix + text if prefix and not text.startswith(prefix) else text
            for text in texts[offset : offset + batch_size]
        ]
        response = client.embed(model=model, input=inputs, truncate=True, keep_alive="10m")
        embeddings = np.asarray(response.embeddings, dtype=np.float32)
        if embeddings.ndim != 2 or embeddings.shape[0] != len(inputs):
            raise RuntimeError(f"unexpected embedding shape from {model}: {embeddings.shape}")
        batches.append(embeddings)
    matrix = np.concatenate(batches, axis=0)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix = matrix / np.maximum(norms, 1e-12)
    return matrix, time.perf_counter() - started


def summarize_ranks(ranks: list[int]) -> dict:
    array = np.asarray(ranks, dtype=np.int32)
    return {
        "queries": len(ranks),
        "recall_at_1": float(np.mean(array <= 1)),
        "recall_at_3": float(np.mean(array <= 3)),
        "recall_at_5": float(np.mean(array <= 5)),
        "recall_at_10": float(np.mean(array <= 10)),
        "mrr": float(np.mean(1.0 / array)),
        "mean_rank": float(np.mean(array)),
        "median_rank": float(np.median(array)),
        "ndcg": float(np.mean(1.0 / np.log2(array + 1))),
    }


def summarize_queries(corpus: list[dict], queries: list[dict]) -> dict:
    corpus_by_id = {item["id"]: item for item in corpus}
    lengths = [len(query["query"]) for query in queries]
    normalized_queries = [normalized_text(query["query"]) for query in queries]
    copied = 0
    for query in queries:
        target = corpus_by_id[query["target_id"]]
        copied += has_shared_ngram(target["text"], query["query"])
    return {
        "four_word_target_overlap": copied,
        "duplicate_queries": len(normalized_queries) - len(set(normalized_queries)),
        "minimum_characters": min(lengths),
        "median_characters": float(np.median(lengths)),
        "maximum_characters": max(lengths),
    }


def evaluate_candidate(
    candidate: Candidate,
    client: Client,
    corpus: list[dict],
    queries: list[dict],
    batch_size: int,
    document_cache: dict[tuple[str, str], tuple[np.ndarray, float]],
) -> dict:
    cache_key = (candidate.model, candidate.document_prefix)
    if cache_key not in document_cache:
        document_cache[cache_key] = embed_texts(
            client,
            candidate.model,
            [item["text"] for item in corpus],
            candidate.document_prefix,
            batch_size,
        )
    documents, document_seconds = document_cache[cache_key]
    if documents.shape[1] != candidate.expected_dimensions:
        raise RuntimeError(
            f"{candidate.name} returned {documents.shape[1]} dimensions; expected {candidate.expected_dimensions}"
        )

    query_vectors, query_seconds = embed_texts(
        client,
        candidate.model,
        [item["query"] for item in queries],
        candidate.search_prefix,
        batch_size,
    )
    indices_by_scope: dict[tuple[str, str, str], np.ndarray] = {}
    for scope in {tuple(item["scope"]) for item in queries}:
        indices_by_scope[scope] = np.asarray(
            [index for index, memory in enumerate(corpus) if memory["scope"] == scope], dtype=np.int32
        )
    corpus_index = {item["id"]: index for index, item in enumerate(corpus)}
    equivalent_indices: dict[tuple[tuple[str, str, str], str], set[int]] = defaultdict(set)
    for index, item in enumerate(corpus):
        equivalent_indices[(item["scope"], item["normalized_text"])].add(index)

    ranks: list[int] = []
    ranks_by_language: dict[str, list[int]] = defaultdict(list)
    per_query = []
    for query, vector in zip(queries, query_vectors):
        scope_indices = indices_by_scope[tuple(query["scope"])]
        scores = documents[scope_indices] @ vector
        order = np.argsort(-scores)
        ranked_indices = scope_indices[order]
        target = corpus[corpus_index[query["target_id"]]]
        relevant = equivalent_indices[(target["scope"], target["normalized_text"])]
        matches = [position for position, index in enumerate(ranked_indices) if int(index) in relevant]
        if not matches:
            raise RuntimeError(f"target {query['target_id']} is outside its declared scope")
        rank = int(matches[0]) + 1
        ranks.append(rank)
        ranks_by_language[query["language"]].append(rank)
        per_query.append(
            {
                "target_id": query["target_id"],
                "rank": rank,
                "language": query["language"],
                "equivalent_targets": len(relevant),
            }
        )

    return {
        "candidate": candidate.name,
        "model": candidate.model,
        "dimensions": int(documents.shape[1]),
        "document_embedding_seconds": document_seconds,
        "query_embedding_seconds": query_seconds,
        "overall": summarize_ranks(ranks),
        "by_language": {language: summarize_ranks(values) for language, values in sorted(ranks_by_language.items())},
        "per_query": per_query,
    }


def main() -> int:
    args = parse_args()
    corpus = load_corpus()
    client = Client(host=os.environ.get("OLLAMA_BASE_URL", "http://host.docker.internal:11434"))

    if args.queries_file:
        queries = json.loads(args.queries_file.read_text())["queries"]
    else:
        targets = choose_targets(corpus, args.target_count, args.seed)
        queries = generate_queries(client, targets, args.generator_model, args.seed, args.write_queries)
        if args.write_queries:
            args.write_queries.write_text(json.dumps({"queries": queries}, indent=2, ensure_ascii=False))

    if args.queries_only:
        args.output.write_text(
            json.dumps(
                {
                    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "corpus_size": len(corpus),
                    "unique_scoped_memories": len(
                        {(item["scope"], item["normalized_text"]) for item in corpus}
                    ),
                    "query_count": len(queries),
                    "query_quality": summarize_queries(corpus, queries),
                    "seed": args.seed,
                    "results": [],
                },
                indent=2,
            )
        )
        return 0

    selected = set(args.candidate or [candidate.name for candidate in CANDIDATES])
    candidates = [candidate for candidate in CANDIDATES if candidate.name in selected]
    results = []
    document_cache: dict[tuple[str, str], tuple[np.ndarray, float]] = {}
    for candidate in candidates:
        print(f"benchmarking {candidate.name} ({candidate.model})", flush=True)
        result = evaluate_candidate(candidate, client, corpus, queries, args.batch_size, document_cache)
        results.append(result)
        print(json.dumps(result["overall"], sort_keys=True), flush=True)

    output = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "corpus_size": len(corpus),
        "unique_scoped_memories": len(
            {(item["scope"], item["normalized_text"]) for item in corpus}
        ),
        "query_count": len(queries),
        "query_quality": summarize_queries(corpus, queries),
        "seed": args.seed,
        "results": results,
    }
    args.output.write_text(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
