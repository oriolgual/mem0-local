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
├── config.env.example
├── server.py
├── autostart.sh
└── hooks/
    ├── _common.py
    ├── session_start.py
    ├── user_prompt.py
    └── pre_compact.py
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

Assumptions:

- Claude Code is already installed if you want Claude integration.
- Codex CLI is already installed if you want Codex integration.
- You are on macOS for the LaunchAgent autostart section. The mem0 server and
  MCP shim are not macOS-specific.

## 1. Install mem0 OSS

Prerequisites:

- Docker and Docker Compose
- Python 3.11+
- One LLM provider key for mem0, such as `OPENAI_API_KEY`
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
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

In `server/.env`, set the provider key and JWT secret:

```dotenv
OPENAI_API_KEY=<your-provider-key>
JWT_SECRET=<the-generated-secret>
```

Then comment out the empty Postgres override lines so the Docker Compose
defaults are used:

```bash
perl -0pi -e 's/^(POSTGRES_(HOST|PORT|DB|USER|PASSWORD|COLLECTION_NAME)=)/# \1/mg' .env
```

You can use another provider if your mem0 server configuration supports it.
The important part is that the server has a working LLM and embedder provider
before you bootstrap it.

### Optional dashboard Dockerfile patch

Some mem0 checkouts build the dashboard with Node 20 while Corepack selects a
newer pnpm release that requires a newer Node runtime. If `make up` or
`make bootstrap` fails while building the dashboard with a pnpm/Node version
error, pin pnpm inside `server/dashboard/Dockerfile`:

```diff
-  elif [ -f pnpm-lock.yaml ]; then corepack enable pnpm && pnpm i; \
+  elif [ -f pnpm-lock.yaml ]; then corepack enable && corepack prepare pnpm@10.15.0 --activate && pnpm i; \
```

This is the local install patch used by the checkout this guide was tested
against. Skip it if your upstream mem0 checkout already builds cleanly.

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

`autostart.sh` starts Docker Desktop if needed, waits for the Docker daemon,
then runs:

```bash
docker compose -f "$MEM0_COMPOSE_FILE" up -d
```

The example `config.env` points autostart at the mem0 server checkout from
step 1:

```dotenv
MEM0_COMPOSE_FILE=${HOME}/code/mem0/server/docker-compose.yaml
```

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
| Server returns `502` or memory extraction fails | The mem0 server cannot reach its configured LLM/embedder provider. Check `server/.env` and Docker logs. |
| Pre-compact hook times out | Transcript files can be large. Lower `MAX_TURNS` or `MAX_CONTENT_CHARS` in `hooks/pre_compact.py`. |
| Autostart exits with code `1` | Check `autostart.log`; common causes are missing Docker CLI, Docker Desktop not starting within the timeout, or a wrong `MEM0_COMPOSE_FILE`. |
