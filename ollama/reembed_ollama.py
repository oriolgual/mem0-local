"""One-shot: regenerate vectors for memories_openai_1536 -> memories using Ollama.

Run inside the mem0 container: python /app/reembed_ollama.py
Idempotent: skips ids already present in the target table.
"""

import json

import psycopg
from ollama import Client

MODEL = "mxbai-embed-large"
EXPECTED_DIMS = 1024

ollama = Client(host="http://ollama:11434")
conn = psycopg.connect(host="postgres", dbname="postgres", user="postgres", password="postgres")

with conn.cursor() as cur:
    cur.execute(
        "SELECT o.id, o.payload FROM memories_openai_1536 o "
        "WHERE NOT EXISTS (SELECT 1 FROM memories m WHERE m.id = o.id) ORDER BY o.id"
    )
    rows = cur.fetchall()

print(f"to re-embed: {len(rows)}")
done = failed = 0
for mem_id, payload in rows:
    text = payload.get("data")
    if not text:
        print(f"SKIP {mem_id}: no data key")
        failed += 1
        continue
    emb = ollama.embeddings(model=MODEL, prompt=text)["embedding"]
    if len(emb) != EXPECTED_DIMS:
        raise SystemExit(f"ABORT {mem_id}: got {len(emb)} dims, expected {EXPECTED_DIMS}")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO memories (id, vector, payload) VALUES (%s, %s, %s)",
            (mem_id, json.dumps(emb), json.dumps(payload)),
        )
    conn.commit()
    done += 1
    if done % 25 == 0:
        print(f"  {done}/{len(rows)}")

print(f"done={done} failed={failed}")
with conn.cursor() as cur:
    cur.execute("SELECT count(*) FROM memories")
    print("target table count:", cur.fetchone()[0])
conn.close()
