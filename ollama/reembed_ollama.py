#!/usr/bin/env python3
"""Re-embed a mem0 collection into a rollback-friendly shadow table.

Run inside the mem0 container. The source table is never modified and reruns
skip IDs already present in the target table.
"""

from __future__ import annotations

import argparse
import json
import os
import re

import psycopg
from ollama import Client
from psycopg import sql


IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def table_name(value: str) -> str:
    if not IDENTIFIER.fullmatch(value):
        raise argparse.ArgumentTypeError("table names may contain only letters, digits, and underscores")
    return value


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-table", type=table_name, required=True)
    parser.add_argument("--target-table", type=table_name, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--dimensions", type=int, required=True)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--ollama-url", default=os.environ.get("OLLAMA_BASE_URL", "http://host.docker.internal:11434"))
    parser.add_argument("--skip-index", action="store_true")
    parser.add_argument("--delete-missing", action="store_true")
    return parser.parse_args()


def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname=os.environ.get("POSTGRES_DB", "postgres"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
    )


def ensure_target(connection: psycopg.Connection, table: str, dimensions: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("CREATE TABLE IF NOT EXISTS {} (id uuid PRIMARY KEY, vector vector({}), payload jsonb)").format(
                sql.Identifier(table), sql.Literal(dimensions)
            )
        )
        cursor.execute(
            """
            SELECT format_type(attribute.atttypid, attribute.atttypmod)
            FROM pg_attribute attribute
            JOIN pg_class relation ON relation.oid = attribute.attrelid
            WHERE relation.relname = %s AND attribute.attname = 'vector' AND NOT attribute.attisdropped
            """,
            (table,),
        )
        row = cursor.fetchone()
    connection.commit()
    expected = f"vector({dimensions})"
    if not row or row[0] != expected:
        actual = row[0] if row else "missing"
        raise SystemExit(f"target {table} has vector type {actual}; expected {expected}")


def pending_rows(connection: psycopg.Connection, source: str, target: str) -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "SELECT source.id, source.payload FROM {} source "
                "WHERE coalesce(source.payload->>'data', '') <> '' "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM {} target "
                "  WHERE target.id = source.id AND target.payload = source.payload"
                ") "
                "ORDER BY source.id"
            ).format(sql.Identifier(source), sql.Identifier(target))
        )
        return cursor.fetchall()


def delete_missing_rows(connection: psycopg.Connection, source: str, target: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "DELETE FROM {} target WHERE NOT EXISTS ("
                "SELECT 1 FROM {} source WHERE source.id = target.id"
                ")"
            ).format(sql.Identifier(target), sql.Identifier(source))
        )
        deleted = cursor.rowcount
    connection.commit()
    return deleted


def embed_batch(client: Client, model: str, texts: list[str], dimensions: int) -> list[list[float]]:
    response = client.embed(model=model, input=texts, truncate=True, keep_alive="10m")
    embeddings = response.embeddings
    if len(embeddings) != len(texts):
        raise SystemExit(f"embedder returned {len(embeddings)} rows for a batch of {len(texts)}")
    for embedding in embeddings:
        if len(embedding) != dimensions:
            raise SystemExit(f"embedder returned {len(embedding)} dimensions; expected {dimensions}")
    return embeddings


def create_index(connection: psycopg.Connection, table: str) -> None:
    index = f"{table}_hnsw_idx"
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("CREATE INDEX IF NOT EXISTS {} ON {} USING hnsw (vector vector_cosine_ops)").format(
                sql.Identifier(index), sql.Identifier(table)
            )
        )
    connection.commit()


def main() -> int:
    args = parse_args()
    if args.source_table == args.target_table:
        raise SystemExit("source and target tables must differ")
    if args.dimensions <= 0 or args.batch_size <= 0:
        raise SystemExit("dimensions and batch size must be positive")

    connection = connect()
    client = Client(host=args.ollama_url)
    ensure_target(connection, args.target_table, args.dimensions)
    if args.delete_missing:
        deleted = delete_missing_rows(connection, args.source_table, args.target_table)
        print(f"deleted stale target rows: {deleted}", flush=True)
    rows = pending_rows(connection, args.source_table, args.target_table)
    print(f"rows pending: {len(rows)}", flush=True)

    for offset in range(0, len(rows), args.batch_size):
        batch = rows[offset : offset + args.batch_size]
        embeddings = embed_batch(
            client,
            args.model,
            [payload["data"] for _, payload in batch],
            args.dimensions,
        )
        values = [
            (memory_id, json.dumps(embedding), json.dumps(payload))
            for (memory_id, payload), embedding in zip(batch, embeddings)
        ]
        with connection.cursor() as cursor:
            cursor.executemany(
                sql.SQL(
                    "INSERT INTO {} (id, vector, payload) VALUES (%s, %s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET vector = EXCLUDED.vector, payload = EXCLUDED.payload"
                ).format(sql.Identifier(args.target_table)),
                values,
            )
        connection.commit()
        print(f"embedded: {min(offset + len(batch), len(rows))}/{len(rows)}", flush=True)

    if not args.skip_index:
        create_index(connection, args.target_table)
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(args.target_table)))
        count = cursor.fetchone()[0]
    print(f"target rows: {count}", flush=True)
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
