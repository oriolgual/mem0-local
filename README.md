# Self-hosted mem0 for Claude Code and Codex

This project wires Claude Code, and optionally OpenAI Codex CLI, to a
locally-running mem0 OSS server.

The mem0 stack provides the REST API, dashboard, Postgres, and pgvector. This
repo provides:

1. **MCP shim** - a stdio MCP server that exposes the local mem0 REST API as
   tools such as `add_memory`, `search_memories`, and `get_memories`.
2. **Claude Code hooks** - optional lifecycle hooks that search or save mem0
   memories on `SessionStart`, `UserPromptSubmit`, and `PreCompact`.
3. **Autostart script** - optional macOS LaunchAgent target for starting the
   mem0 Docker Compose stack on login.

Codex can use the same MCP shim, but Codex does not currently have Claude
Code-style lifecycle hooks. Use Codex instructions, such as `AGENTS.md`, to
tell it when to call the mem0 tools.

For the upstream mem0 server setup, see the official docs:

- https://docs.mem0.ai/open-source/setup
- https://github.com/mem0ai/mem0

## Repository Files

```text
mem0-local/
├── README.md
├── install.sh
├── install.py
├── config.env.example
├── server.py
├── autostart.sh
├── docs/
│   └── upgrading-mem0.md
├── hooks/
│   ├── _common.py
│   ├── session_start.py
│   ├── user_prompt.py
│   └── pre_compact.py
└── ollama/
    ├── benchmark_embeddings.py
    ├── mem0-server-ollama.patch
    ├── docker-compose.override.yaml
    ├── patch_mem0_ollama_embedder.py
    └── reembed_ollama.py
```

Do not commit your real `config.env`; it contains your mem0 API key.

## What this guide sets up

Following this README sets up:

- mem0 OSS server, dashboard, Postgres, and pgvector via Docker Compose.
- A mem0 admin account and API key.
- The local MCP shim and Python environment.
- Claude Code MCP registration.
- Optional Claude Code lifecycle hooks.
- Optional Codex MCP registration.
- Optional macOS login autostart.
- Optional fully local LLM and embedder via Ollama (section 8).

Assumptions:

- Claude Code is already installed if you want Claude integration.
- Codex CLI is already installed if you want Codex integration.
- You are on macOS for the LaunchAgent autostart section. The mem0 server and
  MCP shim are not macOS-specific.

## Quick start: installer

The easiest path is the classic curl-to-bash bootstrapper:

```bash
curl -fsSL https://raw.githubusercontent.com/oriolgual/mem0-local/main/install.sh | bash
```

Pass installer flags after `bash -s --`:

```bash
curl -fsSL https://raw.githubusercontent.com/oriolgual/mem0-local/main/install.sh | bash -s -- --dry-run
curl -fsSL https://raw.githubusercontent.com/oriolgual/mem0-local/main/install.sh | bash -s -- --with-codex --with-claude
```

The bootstrapper clones this repo into `~/code/mem0-local` by default, then
runs `install.py`. Override that location with `MEM0_LOCAL_DIR=/path/to/clone`.
Set `MEM0_LOCAL_UPDATE=1` to fast-forward an existing clean checkout before
running the installer:

```bash
curl -fsSL https://raw.githubusercontent.com/oriolgual/mem0-local/main/install.sh | MEM0_LOCAL_UPDATE=1 bash
```

From a local checkout, run the installer directly:

```bash
./install.py
```

Useful non-interactive variants:

```bash
./install.py --dry-run
./install.py --non-interactive --user-id "$USER" --install-ollama
./install.py --with-claude --with-codex --with-hooks --with-autostart
OPENAI_API_KEY=sk-... ./install.py --provider openai --non-interactive --user-id "$USER"
./install.py --skip-server --with-codex
./install.py --non-interactive --user-id "$USER" --bootstrap skip --upgrade-mem0
```

By default, the installer:

- Clones the upstream mem0 server into `~/code/mem0` if needed.
- Creates or updates `server/.env` with generated local secrets.
- Uses Ollama by default for local fact extraction and embeddings.
- Creates this repo's `.venv`, installs the MCP shim dependencies, and writes
  `config.env`.
- Creates the first mem0 admin account and API key directly through the
  upstream CLI bootstrap, then stores the `m0sk_...` key in `config.env`.
- Optionally registers Claude Code MCP, installs Claude Code hooks, configures
  Codex MCP, creates the macOS LaunchAgent, and enables Ollama mode.
- Backs up dotfiles before editing them. Use `--no-edit-dotfiles` to print the
  Claude/Codex config blocks instead.

The Docker runtime defaults to `auto`: if your active Docker context or
`DOCKER_HOST` points at Colima, the installer starts Colima before running the
mem0 compose stack. Override with `--container-runtime docker-desktop` or
`--container-runtime colima` when needed.

Ollama mode is the default. If `ollama` is not installed during an interactive
macOS run, the installer asks whether to install and start it with Homebrew. In
non-interactive mode, pass `--install-ollama` or install Ollama first.

OpenAI mode is still available with `--provider openai`; it requires a real
`OPENAI_API_KEY` before the stack starts. The installer reuses one already
present in `~/code/mem0/server/.env`, prompts for one interactively when
missing, and writes it into the server env. In non-interactive mode, pass
`--openai-api-key` or export `OPENAI_API_KEY`.
Use `--bootstrap browser` if you prefer the dashboard setup wizard. In that
mode, the installer prompts for the dashboard's `m0sk_...` API key and writes it
into `config.env` before configuring MCP.

The installer does not replace an existing embedding model during a normal
rerun. When it finds an existing Ollama model in `server/.env`, it preserves
that model, pulls the new default, installs the migration helper, and prints a
warning. Pass `--migrate-embedder` to explicitly authorize the backup, shadow
re-embedding, verification, atomic cutover, and restart. Without that flag,
rerunning the installer never mixes vectors from different models.

The installer also does not silently update an existing upstream Mem0 checkout.
Pass `--upgrade-mem0` to authorize a verified full-cluster backup, upstream
fast-forward, local patch reapplication, and any required PostgreSQL major-version
dump/restore. See [Upgrading the upstream Mem0 stack](docs/upgrading-mem0.md) for
the safeguards, expected downtime, and rollback procedure.

SQL and managed-file backups default to
`~/.local/share/mem0-local/backups/`, deliberately outside the upstream Docker
build context. Override that location with `--backup-dir` or
`MEM0_LOCAL_BACKUP_DIR`.

The rest of this README is the manual equivalent of the installer workflow and
the troubleshooting reference.

## 1. Install mem0 OSS

Prerequisites:

- Docker and Docker Compose
- Python 3.11+
- Ollama for the default local provider, or one cloud LLM provider key for
  mem0, such as `OPENAI_API_KEY`, if using `--provider openai`
- Free local ports `8888` for the API and `3000` for the dashboard

Clone mem0:

```bash
mkdir -p "$HOME/code"
git clone https://github.com/mem0ai/mem0.git "$HOME/code/mem0"
cd "$HOME/code/mem0/server"
```

Create and edit the server environment:

```bash
cp .env.example .env
for _ in 1 2 3; do python3 -c 'import secrets; print(secrets.token_urlsafe(48))'; done
```

In `server/.env`, fill in the four values the compose stack requires before it
will start. Use one freshly generated secret per slot; reusing one across all
three is fine for local-only setups but not advised:

```dotenv
OPENAI_API_KEY=<your-provider-key>     # leave blank if going fully local via Ollama (section 8)
POSTGRES_PASSWORD=<generated-secret>   # docker-compose refuses to start without this
JWT_SECRET=<generated-secret>
ADMIN_API_KEY=<generated-secret>
```

The other `POSTGRES_*` entries in `.env.example` (`HOST`, `PORT`, `DB`, `USER`,
`COLLECTION_NAME`) already match the bundled compose stack — leave them as-is.

You can use another LLM provider if your mem0 server configuration supports it.
The important part is that the server has a working LLM and embedder provider
before you bootstrap it.

Current upstream Mem0 pins its pnpm version in `server/dashboard/package.json`.
The old local dashboard Dockerfile workaround is no longer required. The installer
retains `--apply-dashboard-patch` only for old checkouts and skips it automatically
when the upstream pin is present.

You have two supported ways to create the first admin account and API key.

### Option A: CLI bootstrap

Start the stack, create the first admin, and create an API key in one command:

```bash
make bootstrap EMAIL=you@example.com PASSWORD='change-me' NAME='Your Name'
```

The API key is printed once. Copy the `m0sk_...` value; the MCP shim and
hooks use it as `MEM0_API_KEY`.

If you want machine-readable output:

```bash
make up
OUTPUT=json EMAIL=you@example.com PASSWORD='change-me' NAME='Your Name' make seed
```

The JSON output includes `api_key`.

### Option B: Browser setup wizard

Start the stack:

```bash
make up
```

Open `http://localhost:3000`. On a fresh install, the dashboard redirects to
the one-time setup wizard. Complete the steps:

1. Create the first admin account.
2. Confirm the LLM/embedder configuration.
3. Generate the first API key.

Copy the full `m0sk_...` value immediately. mem0 only shows it once.

### Create another API key later

Use the dashboard:

1. Open `http://localhost:3000`.
2. Log in as your admin user.
3. Go to **API Keys**.
4. Create a key, give it a label such as `claude-code`, and copy the full
   `m0sk_...` value.

You can also create a key from the REST API:

```bash
TOKEN="$(
  curl -fsS -X POST http://localhost:8888/auth/login \
    -H 'Content-Type: application/json' \
    -d '{"email":"you@example.com","password":"change-me"}' \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'
)"

curl -fsS -X POST http://localhost:8888/api-keys \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"label":"claude-code"}'
```

The response includes `key`. Copy that value into this project's
`config.env` as `MEM0_API_KEY`.

After setup:

- API: `http://localhost:8888`
- Dashboard: `http://localhost:3000`
- Compose file: `$HOME/code/mem0/server/docker-compose.yaml`

## 2. Install this MCP shim

Clone this helper repo wherever you want to keep it, then record that clone
path in `MEM0_LOCAL_DIR`:

```bash
git clone https://github.com/oriolgual/mem0-local.git
cd mem0-local
export MEM0_LOCAL_DIR="$PWD"
python3 -m venv .venv
.venv/bin/pip install 'mcp>=1.2.0' 'httpx>=0.27'
cp config.env.example config.env
chmod 600 config.env
```

> **Python 3.14 note.** On Python 3.14, `python3 -m venv .venv` can fail in
> `ensurepip` and silently leave a venv with no `pip` binary — the next
> `.venv/bin/pip install` then crashes with `no such file or directory`. If
> `python3 --version` reports 3.14, create the venv with an explicit older
> interpreter (3.11–3.13 all work):
>
> ```bash
> python3.13 -m venv .venv
> ```

Run future setup commands from that clone directory. If you open a new
terminal, first `cd` into the clone and set:

```bash
export MEM0_LOCAL_DIR="$PWD"
```

Edit `config.env`:

```dotenv
MEM0_BASE_URL=http://localhost:8888
MEM0_API_KEY=<your-mem0-api-key>
MEM0_DEFAULT_USER_ID=<your-user-id>
MEM0_DEFAULT_AGENT_ID=claude-code
MEM0_COMPOSE_FILE=${HOME}/code/mem0/server/docker-compose.yaml
```

Recommended scoping convention:

| Field | Suggested value |
|---|---|
| `user_id` | Your stable username, such as `alex` |
| `agent_id` | `claude-code` for Claude Code, `codex` for Codex |
| `run_id` | `proj-<basename(cwd)>`, derived automatically by the hooks |

This keeps memories project-scoped while still allowing cross-agent searches
when you omit `agent_id`.

## 3. Register Claude Code MCP

Register the shim as a user-scoped MCP server:

```bash
cd "$MEM0_LOCAL_DIR"
claude mcp add mem0-local \
  --scope user \
  -e MEM0_API_KEY=<your-mem0-api-key> \
  -e MEM0_BASE_URL=http://localhost:8888 \
  -e MEM0_DEFAULT_USER_ID=<your-user-id> \
  -- "$MEM0_LOCAL_DIR/.venv/bin/python" "$MEM0_LOCAL_DIR/server.py"
```

Verify:

```bash
claude mcp list
```

`mem0-local` should show as connected after the mem0 Docker stack is running.

## 4. Add Claude Code hooks

The hooks are optional. They make Claude Code use memory automatically:

- `session_start.py` lists project-scoped memories at session startup/resume.
- `user_prompt.py` searches memories relevant to each prompt.
- `pre_compact.py` stores durable facts from recent transcript turns before
  compaction.

Generate a hook block from your actual clone path:

```bash
python3 - <<'PY'
import json
import os

root = os.environ["MEM0_LOCAL_DIR"]

def command(script: str) -> str:
    return f'/bin/sh -lc \'exec "{root}/.venv/bin/python" "{root}/hooks/{script}"\''

print(json.dumps({
    "hooks": {
        "SessionStart": [{
            "matcher": "startup|resume",
            "hooks": [{
                "type": "command",
                "command": command("session_start.py"),
                "timeout": 8,
            }],
        }],
        "UserPromptSubmit": [{
            "hooks": [{
                "type": "command",
                "command": command("user_prompt.py"),
                "timeout": 8,
            }],
        }],
        "PreCompact": [{
            "hooks": [{
                "type": "command",
                "command": command("pre_compact.py"),
                "timeout": 15,
            }],
        }],
    }
}, indent=2))
PY
```

Add the printed `hooks` object to `~/.claude/settings.json`.

## 5. Add Claude Code memory instructions

Add a short global instruction to `~/.claude/CLAUDE.md`:

```markdown
# Memory: use self-hosted mem0

Persistent cross-session memory lives in the local mem0 MCP server.

Use `mem0-local.search_memories` at the start of tasks where prior context is
likely relevant. Use `mem0-local.add_memory` for durable user preferences,
validated feedback, project facts that are not derivable from code, and stable
external references.

Scope memory calls as:

| Field | Value |
|---|---|
| `user_id` | `<your-user-id>` |
| `agent_id` | `claude-code` |
| `run_id` | `proj-<basename(cwd)>` |

Do not save derivable code patterns, git history, or ephemeral task state.
If a remembered path, function, or flag is important, verify it still exists
before acting on it.
```

## 6. Configure Codex

Codex can reuse the same MCP shim. Generate a config block from your actual
clone path:

```bash
python3 - <<'PY'
import os

root = os.environ["MEM0_LOCAL_DIR"]
print(f'''[mcp_servers.mem0-local]
command = "{root}/.venv/bin/python"
args = ["{root}/server.py"]

[mcp_servers.mem0-local.env]
MEM0_API_KEY = "<your-mem0-api-key>"
MEM0_BASE_URL = "http://localhost:8888"
MEM0_DEFAULT_USER_ID = "<your-user-id>"
''')
PY
```

Add the printed block to `~/.codex/config.toml`.

Add a global or project-level `AGENTS.md` instruction:

```markdown
# Memory: use self-hosted mem0

Persistent cross-session memory lives in the `mem0-local` MCP server.

Call `mem0-local.search_memories` at the start of tasks where prior context
likely matters. Call `mem0-local.add_memory` for durable user preferences,
validated feedback, project facts that are not derivable from code, and stable
external references.

Use:

| Field | Value |
|---|---|
| `user_id` | `<your-user-id>` |
| `agent_id` | `codex` |
| `run_id` | `proj-<basename(cwd)>` |
```

Codex has no hook system, so memory search/save is driven by instructions and
explicit MCP tool calls.

## 7. Optional macOS autostart

`autostart.sh` starts the container runtime if needed, waits for the Docker
daemon, then runs `docker compose up -d` against your compose file (plus
`docker-compose.override.yaml` when one sits next to it).

The example `config.env` points autostart at the mem0 server checkout from
step 1:

```dotenv
MEM0_COMPOSE_FILE=${HOME}/code/mem0/server/docker-compose.yaml
# "docker-desktop" (default) or "colima"
MEM0_CONTAINER_RUNTIME=docker-desktop
```

Pick the runtime you actually created the stack on and stay on it. Docker
Desktop and Colima keep separate volume storage: booting the stack on the
other runtime starts from an empty database, and the dashboard greets you
with the first-admin setup wizard as if your data were gone. It is not —
it lives in the other runtime's VM.

Create a LaunchAgent:

```bash
cat > "$HOME/Library/LaunchAgents/dev.local.mem0.autostart.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>dev.local.mem0.autostart</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$MEM0_LOCAL_DIR/autostart.sh</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$MEM0_LOCAL_DIR/autostart.log</string>
  <key>StandardErrorPath</key>
  <string>$MEM0_LOCAL_DIR/autostart.log</string>
</dict>
</plist>
PLIST

launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/dev.local.mem0.autostart.plist"
launchctl kickstart -k "gui/$(id -u)/dev.local.mem0.autostart"
```

Manage it:

```bash
launchctl print "gui/$(id -u)/dev.local.mem0.autostart"
launchctl bootout "gui/$(id -u)/dev.local.mem0.autostart"
bash "$MEM0_LOCAL_DIR/autostart.sh"
tail -20 "$MEM0_LOCAL_DIR/autostart.log"
```

## 8. Optional: fully local LLM and embedder via Ollama

By default the mem0 server calls OpenAI for two jobs: an LLM that extracts
facts on every `add_memory`, and an embedder that vectorizes text on every
add and search. Both can run locally through [Ollama](https://ollama.com),
removing the cloud dependency and per-call cost. The `ollama/` directory in
this repo holds the runtime patch, migration helper, and benchmark tooling.

### Where to run Ollama: host, not container

On macOS, run Ollama natively on the host (`brew install ollama`). A
containerized Ollama lives inside a Linux VM with no access to the Apple
GPU, which is fine for a small embedding model but makes an 8B-class LLM
crawl at a few tokens per second. On the host, Ollama uses Metal and an
8B model answers an extraction call in under a second warm.

```bash
brew install ollama
brew services start ollama   # launchd service, survives reboots
ollama pull bge-m3        # embedder, 1024 dims, ~1.2GB
ollama pull llama3.1:8b  # extraction LLM, ~4.9GB
```

Model guidance: pick a non-thinking instruct model for the LLM. mem0's
Ollama driver cannot disable thinking modes, so a model like `qwen3:8b`
burns hundreds of hidden reasoning tokens (roughly 10 extra seconds) per
extraction call before emitting its JSON. `llama3.1:8b` has no thinking
mode and matches mem0's own defaults.

### Benchmark embedding models on your memories

`ollama/benchmark_embeddings.py` compares `mxbai-embed-large`, Qwen3
Embedding 0.6B, and BGE-M3 against the text already stored in `memories`. It
generates indirect English, Spanish, and Catalan queries, evaluates retrieval
inside each memory's exact user/agent/run scope, treats duplicate rows as
equivalent results, and rejects queries that copy four-word spans from their
target. Query generation checkpoints after every batch so an interrupted run
can resume.

The generated query file is derived from private memories. Keep it under
`.context`, `/tmp`, or another gitignored location.

```bash
ollama pull mxbai-embed-large
ollama pull qwen3-embedding:0.6b
ollama pull bge-m3

cd "$HOME/code/mem0/server"
docker compose cp "$MEM0_LOCAL_DIR/ollama/benchmark_embeddings.py" mem0:/tmp/
docker compose exec -T mem0 python /tmp/benchmark_embeddings.py \
  --target-count 240 \
  --write-queries /tmp/embedding_queries.json \
  --output /tmp/embedding_results.json
```

On the 15 July 2026 local corpus (1,133 rows, 734 distinct scoped memories,
240 leakage-checked queries), BGE-M3 was the clear upgrade over the previous
`mxbai-embed-large` default: recall@5 rose from 72.1% to 78.8%, recall@10
from 79.6% to 85.8%, and MRR from 0.559 to 0.622. The paired 95% confidence
interval for the recall@5 improvement was +2.1 to +11.3 percentage points.
Qwen3 Embedding 0.6B with a query instruction placed second at 75.8%
recall@5. BGE-M3 is therefore the default for fresh local installs.

### Patch the mem0 server

The stock server hardcodes OpenAI as the only configured provider and
gates others behind `BUNDLED_*_PROVIDERS`. Apply this repo's patch to make
provider selection env-driven:

```bash
cd "$HOME/code/mem0"
git apply "$MEM0_LOCAL_DIR/ollama/mem0-server-ollama.patch"
```

Copy the compose override and startup patch next to the server compose file:

```bash
cp "$MEM0_LOCAL_DIR/ollama/docker-compose.override.yaml" "$HOME/code/mem0/server/"
cp "$MEM0_LOCAL_DIR/ollama/patch_mem0_ollama_embedder.py" "$HOME/code/mem0/server/"
cp "$MEM0_LOCAL_DIR/ollama/reembed_ollama.py" "$HOME/code/mem0/server/"
```

The override maps `host.docker.internal` to the host, installs the Ollama
client, and applies the action-aware embedder patch at startup. The patch is
needed because upstream mem0 currently accepts a search/add action but sends
both to Ollama unchanged. Models that require asymmetric prompts can now use a
search-only prefix while stored documents remain raw. Defaults are included
for `mxbai-embed-large`, Qwen3 Embedding, and Nomic; the environment variables
`MEM0_EMBEDDER_SEARCH_PREFIX` and `MEM0_EMBEDDER_DOCUMENT_PREFIX` override them
(an explicitly empty value disables a default).

`docker compose` auto-loads the override when you run it from the server
directory without `-f`; if you script compose with an explicit `-f`, pass both
files (this repo's `autostart.sh` does).

Then set the providers in `server/.env`:

```dotenv
MEM0_DEFAULT_LLM_PROVIDER=ollama
MEM0_DEFAULT_LLM_MODEL=llama3.1:8b
MEM0_DEFAULT_EMBEDDER_PROVIDER=ollama
MEM0_DEFAULT_EMBEDDER_MODEL=bge-m3
MEM0_EMBEDDER_DIMS=1024
OLLAMA_BASE_URL=http://host.docker.internal:11434
```

On a fresh install, that is everything: continue with the bootstrap from
section 1 and the stack is fully local from the first memory.

### Upgrading an existing mxbai install to BGE-M3

Rerunning `install.py` is safe: without an explicit migration flag, it keeps
`MEM0_DEFAULT_EMBEDDER_MODEL=mxbai-embed-large` until the stored vectors have
been rebuilt. To have the installer perform the complete rollback-safe
migration, run:

```bash
cd "$MEM0_LOCAL_DIR"
git pull
./install.py --non-interactive --user-id "$USER" --bootstrap skip \
  --migrate-embedder
```

The forced path creates a mode-`0600` SQL backup, synchronizes a BGE shadow
table, stops writes, verifies exact ID and payload parity, atomically swaps the
tables, retains the old collection under a dated rollback name, updates
`server/.env`, and restarts `mem0`. It aborts without switching models if the
shadow copy cannot be verified.

To perform the same process manually, use the steps below. A normal installer
rerun still pulls BGE-M3 and copies the benchmark, startup patch, and migration
helper into the server.

First update this repository and rerun the installer normally. Confirm its
`preserving existing embedder` message, then build the BGE collection in a
shadow table while the old API remains available:

```bash
cd "$MEM0_LOCAL_DIR"
git pull
./install.py --non-interactive --user-id "$USER" --bootstrap skip

cd "$HOME/code/mem0/server"
BACKUP_DIR="${MEM0_LOCAL_BACKUP_DIR:-$HOME/.local/share/mem0-local/backups}"
mkdir -p "$BACKUP_DIR" && chmod 700 "$BACKUP_DIR"
docker compose exec -T postgres pg_dump -U postgres -d postgres -t memories \
  > "$BACKUP_DIR/memories_pre_bge_$(date +%Y%m%d%H%M%S).sql"
chmod 600 "$BACKUP_DIR"/memories_pre_bge_*.sql

docker compose exec -T mem0 python /app/reembed_ollama.py \
  --source-table memories \
  --target-table memories_bge_m3_1024 \
  --model bge-m3 \
  --dimensions 1024 \
  --delete-missing
```

Stop the API and verify that the shadow table has every ID and payload. If the
last value below is not zero, restart the old API, rerun the resumable command
above, and repeat this check before continuing.

```bash
docker compose stop mem0
docker compose exec -T postgres psql -U postgres -d postgres -c \
  "SELECT (SELECT count(*) FROM memories) AS old_rows,
          (SELECT count(*) FROM memories_bge_m3_1024) AS new_rows,
          (SELECT count(*) FROM (
             SELECT id, payload FROM memories
             EXCEPT
             SELECT id, payload FROM memories_bge_m3_1024
           ) missing) AS missing_or_changed;"
```

Set `MEM0_DEFAULT_EMBEDDER_MODEL=bge-m3` in `server/.env`, then atomically swap
the tables and restart. The old vectors remain under a dated table name for
rollback.

```bash
stamp=$(date +%Y%m%d)
docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d postgres -c \
  "BEGIN;
   ALTER TABLE memories RENAME TO memories_mxbai_1024_${stamp};
   ALTER TABLE memories_bge_m3_1024 RENAME TO memories;
   COMMIT;"
docker compose up -d mem0

curl -fsS http://localhost:8888/auth/setup-status
```

Rollback is the reverse: stop `mem0`, rename the active `memories` table out
of the way, rename the retained mxbai table back to `memories`, restore
`MEM0_DEFAULT_EMBEDDER_MODEL=mxbai-embed-large`, and restart. Set
`MEM0_EMBEDDER_SEARCH_PREFIX=` as an empty value if exact pre-upgrade mxbai
query behavior is required.

### Migrating an OpenAI store to Ollama

Swapping the LLM is free — it only touches the write path. Swapping the
embedder is not: vectors from different models are incompatible, and the
pgvector column is fixed-width (OpenAI's `text-embedding-3-small` is 1536
dims, BGE-M3 is 1024). Existing memories must be re-embedded
from their stored text. The raw text survives in the `payload` column, so
nothing is lost — only the vectors are rebuilt.

```bash
cd "$HOME/code/mem0/server"

# 1. Back up, twice: a SQL dump on the host, and the table kept in place.
BACKUP_DIR="${MEM0_LOCAL_BACKUP_DIR:-$HOME/.local/share/mem0-local/backups}"
mkdir -p "$BACKUP_DIR" && chmod 700 "$BACKUP_DIR"
docker compose exec postgres pg_dump -U postgres -d postgres -t memories \
  > "$BACKUP_DIR/memories_pre_ollama.sql"
chmod 600 "$BACKUP_DIR/memories_pre_ollama.sql"

# 2. Stop the API, keep the old table under a new name.
docker compose stop mem0
docker compose exec postgres psql -U postgres -d postgres \
  -c "ALTER TABLE memories RENAME TO memories_openai_1536;"

# 3. Restart with the new env. mem0 creates a fresh collection at the new
#    dimension on first use; trigger it with any search.
docker compose up -d mem0

# 4. Re-embed every old row into the new table. The command is resumable,
#    preserves ids/payloads/timestamps, and creates the HNSW index at the end.
docker compose exec mem0 python /app/reembed_ollama.py \
  --source-table memories_openai_1536 \
  --target-table memories \
  --model bge-m3 \
  --dimensions 1024
```

The script refuses to modify the source table and verifies the target vector
width before inserting anything. Verify with a search through the MCP shim or
the dashboard, then drop `memories_openai_1536` whenever you stop wanting the
rollback path.

### Reverting

Set the `MEM0_DEFAULT_*_PROVIDER` vars back to `openai` and restart. If
you re-embedded, also rename the tables back (`memories` to
`memories_ollama_1024`, `memories_openai_1536` to `memories`) — the old
OpenAI vectors still match the old embedder.

## Verify the Setup

Check the mem0 server:

```bash
curl -fsS http://localhost:8888/auth/setup-status
```

Check the hooks:

```bash
echo "{\"cwd\":\"$PWD\",\"prompt\":\"test memory search\"}" \
  | "$MEM0_LOCAL_DIR/.venv/bin/python" "$MEM0_LOCAL_DIR/hooks/user_prompt.py"
```

If the store is empty, the hook may print nothing. That is expected.

Check REST round-trip:

```bash
KEY="$(grep '^MEM0_API_KEY=' "$MEM0_LOCAL_DIR/config.env" | cut -d= -f2-)"

curl -fsS -X POST http://localhost:8888/memories \
  -H "X-API-Key: $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"[project] mem0 local test memory"}],"user_id":"<your-user-id>","run_id":"proj-test"}'

curl -fsS -X POST http://localhost:8888/search \
  -H "X-API-Key: $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"query":"mem0 local test","filters":{"user_id":"<your-user-id>","run_id":"proj-test"},"top_k":5}'
```

## Maintenance

Rotate the mem0 API key:

```bash
# Update hooks/autostart config.
sed -i '' 's|^MEM0_API_KEY=.*|MEM0_API_KEY=<new-key>|' "$MEM0_LOCAL_DIR/config.env"

# Re-register Claude Code MCP with the new key.
claude mcp remove mem0-local --scope user
claude mcp add mem0-local \
  --scope user \
  -e MEM0_API_KEY=<new-key> \
  -e MEM0_BASE_URL=http://localhost:8888 \
  -e MEM0_DEFAULT_USER_ID=<your-user-id> \
  -- "$MEM0_LOCAL_DIR/.venv/bin/python" "$MEM0_LOCAL_DIR/server.py"

# Update ~/.codex/config.toml if Codex is configured.
```

Update shim dependencies:

```bash
"$MEM0_LOCAL_DIR/.venv/bin/pip" install --upgrade 'mcp' 'httpx'
```

Stop the stack:

```bash
docker compose -f "$HOME/code/mem0/server/docker-compose.yaml" down
```

Remove the integration:

```bash
launchctl bootout "gui/$(id -u)/dev.local.mem0.autostart" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/dev.local.mem0.autostart.plist"
claude mcp remove mem0-local --scope user
rm -rf "$MEM0_LOCAL_DIR"
```

Also remove the hook block from `~/.claude/settings.json`, the memory
instruction from `~/.claude/CLAUDE.md`, and the mem0 blocks from
`~/.codex/config.toml` if you added them.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `mcp list` shows `Failed to connect` for `mem0-local` | The mem0 Docker stack is not running, the API key is stale, or the MCP command path is wrong. |
| Hooks are silent with memories present | Scope mismatch. Confirm `user_id`, `agent_id`, and `run_id` in the dashboard or search without `agent_id`. |
| Hooks fail but Claude Code keeps working | Expected failure mode. Hooks log to stderr and exit cleanly so memory outages do not block prompts. |
| Server returns `401` | `MEM0_API_KEY` is missing/stale or auth was reconfigured in the mem0 server. |
| Server returns `502` or memory extraction fails | The mem0 server cannot reach its configured LLM/embedder provider. Check `server/.env` and Docker logs. For Ollama: confirm `curl localhost:11434/api/version` works on the host and the container resolves `host.docker.internal`. |
| Dashboard shows the first-admin setup wizard but you already created one | The stack booted on the wrong container runtime (Docker Desktop vs Colima). Your data is intact in the other runtime's volumes; switch back (see section 7). |
| `add_memory` is slow with Ollama | First call after idle loads the model into GPU memory (cold start). If every call is slow, you are likely running Ollama inside the VM (CPU-only) or using a thinking model — see section 8. |
| Pre-compact hook times out | Transcript files can be large. Lower `MAX_TURNS` or `MAX_CONTENT_CHARS` in `hooks/pre_compact.py`. |
| Autostart exits with code `1` | Check `autostart.log`; common causes are missing Docker CLI, Docker Desktop not starting within the timeout, or a wrong `MEM0_COMPOSE_FILE`. |
