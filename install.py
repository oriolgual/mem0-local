#!/usr/bin/env python3
"""Interactive installer for the local mem0 MCP setup."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


MEM0_REPO = "https://github.com/mem0ai/mem0.git"
DEFAULT_BASE_URL = "http://localhost:8888"
DEFAULT_DASHBOARD_URL = "http://localhost:3000"
DOCKER_WAIT_SECS = 180
DEFAULT_OLLAMA_EMBEDDER_MODEL = "bge-m3"
DEFAULT_OLLAMA_EMBEDDER_DIMS = 1024
DEFAULT_OLLAMA_SHADOW_TABLE = "memories_bge_m3_1024"
CODEX_BEGIN = "# >>> mem0-local managed block >>>"
CODEX_END = "# <<< mem0-local managed block <<<"
CLAUDE_INSTRUCTION_BEGIN = "<!-- mem0-local managed block -->"
CLAUDE_INSTRUCTION_END = "<!-- /mem0-local managed block -->"


@dataclass
class InstallerConfig:
    mem0_dir: Path
    local_dir: Path
    base_url: str
    dashboard_url: str
    user_id: str
    provider: str
    openai_api_key: str
    api_key: str
    admin_email: str
    admin_password: str
    admin_name: str
    bootstrap: str
    container_runtime: str
    with_claude: bool
    with_codex: bool
    with_hooks: bool
    with_autostart: bool
    skip_server: bool
    skip_docker: bool
    skip_shim: bool
    skip_venv: bool
    edit_dotfiles: bool
    apply_dashboard_patch: bool
    install_ollama: bool
    migrate_embedder: bool
    non_interactive: bool
    dry_run: bool
    yes: bool
    claude_settings: Path
    claude_instructions: Path
    codex_config: Path

    @property
    def server_dir(self) -> Path:
        return self.mem0_dir / "server"

    @property
    def server_env(self) -> Path:
        return self.server_dir / ".env"

    @property
    def local_config(self) -> Path:
        return self.local_dir / "config.env"

    @property
    def compose_file(self) -> Path:
        return self.server_dir / "docker-compose.yaml"


class Installer:
    def __init__(self, cfg: InstallerConfig):
        self.cfg = cfg

    def run(self) -> None:
        self.check_prerequisites()
        if not self.cfg.skip_server:
            self.ensure_mem0_checkout()
            self.ensure_provider_config()
            self.ensure_server_env()
            if self.cfg.apply_dashboard_patch:
                self.apply_dashboard_patch()
            if self.cfg.provider == "ollama":
                self.setup_ollama()
        if not self.cfg.skip_shim:
            self.ensure_shim()
        if not self.cfg.skip_server and not self.cfg.skip_docker:
            self.start_stack()
            if self.cfg.migrate_embedder:
                self.migrate_embedder()
            self.bootstrap_admin()
        self.write_local_config()
        if self.cfg.with_claude:
            self.configure_claude_mcp()
        if self.cfg.with_hooks:
            self.configure_claude_hooks()
        if self.cfg.with_claude:
            self.configure_claude_instructions()
        if self.cfg.with_codex:
            self.configure_codex()
        if self.cfg.with_autostart:
            self.configure_autostart()
        self.print_finish()

    def check_prerequisites(self) -> None:
        if self.cfg.migrate_embedder and (
            self.cfg.provider != "ollama" or self.cfg.skip_server or self.cfg.skip_docker
        ):
            raise SystemExit("--migrate-embedder requires the Ollama provider and a managed Docker server")
        if not self.cfg.skip_server:
            self.require_command("git")
            if not self.cfg.skip_docker:
                self.require_command("docker")
        if not self.cfg.skip_venv and not self.cfg.skip_shim:
            self.require_command("python3")
            self.require_python_venv()
        if self.cfg.with_claude:
            self.require_command("claude", optional=True)
        if self.cfg.provider == "ollama" and self.cfg.install_ollama:
            self.require_command("brew", optional=True)
        if self.cfg.with_autostart and sys.platform != "darwin":
            raise SystemExit("macOS LaunchAgent autostart is only supported on macOS.")

    def ensure_provider_config(self) -> None:
        if self.cfg.provider != "openai" or self.cfg.dry_run:
            return
        if not is_placeholder_secret(self.cfg.openai_api_key):
            return

        existing_key = read_env(self.cfg.server_env).get("OPENAI_API_KEY", "")
        if not is_placeholder_secret(existing_key):
            self.cfg.openai_api_key = existing_key
            self.say(f"using OPENAI_API_KEY from {self.cfg.server_env}")
            return

        if self.cfg.non_interactive:
            raise SystemExit(
                "OPENAI_API_KEY is required for --provider openai before starting the mem0 stack. "
                "Pass --openai-api-key, export OPENAI_API_KEY, or choose --provider ollama."
            )

        while is_placeholder_secret(self.cfg.openai_api_key):
            self.cfg.openai_api_key = prompt("OpenAI API key for upstream mem0 server", "")
            if is_placeholder_secret(self.cfg.openai_api_key):
                print("OPENAI_API_KEY is required for OpenAI mode. Choose provider 'ollama' to avoid a cloud key.")

    def ensure_mem0_checkout(self) -> None:
        if (self.cfg.mem0_dir / ".git").exists():
            self.say(f"mem0 checkout exists: {self.cfg.mem0_dir}")
            return
        self.run_cmd(["git", "clone", MEM0_REPO, str(self.cfg.mem0_dir)])

    def ensure_server_env(self) -> None:
        example = self.cfg.server_dir / ".env.example"
        if not example.exists():
            if self.cfg.dry_run:
                self.say(f"DRY RUN: would create/update {self.cfg.server_env} after cloning upstream mem0")
                return
            raise SystemExit(f"Missing upstream env example: {example}")
        server_env_existed = self.cfg.server_env.exists()
        existing_environment = read_env(self.cfg.server_env)
        if not server_env_existed:
            self.copy_file(example, self.cfg.server_env)
            self.chmod(self.cfg.server_env, 0o600)

        values = {
            "POSTGRES_PASSWORD": existing_or_secret(self.cfg.server_env, "POSTGRES_PASSWORD"),
            "JWT_SECRET": existing_or_secret(self.cfg.server_env, "JWT_SECRET"),
            "ADMIN_API_KEY": existing_or_secret(self.cfg.server_env, "ADMIN_API_KEY"),
        }
        if self.cfg.provider == "ollama":
            embedder_model = DEFAULT_OLLAMA_EMBEDDER_MODEL
            existing_model = existing_environment.get("MEM0_DEFAULT_EMBEDDER_MODEL", "")
            if server_env_existed and existing_model and existing_model != embedder_model:
                embedder_model = existing_model
                self.say(
                    f"preserving existing embedder {existing_model}; changing to "
                    f"{DEFAULT_OLLAMA_EMBEDDER_MODEL} requires re-embedding (README section 8)"
                )
            values.update(
                {
                    "OPENAI_API_KEY": self.cfg.openai_api_key,
                    "MEM0_DEFAULT_LLM_PROVIDER": "ollama",
                    "MEM0_DEFAULT_LLM_MODEL": "llama3.1:8b",
                    "MEM0_DEFAULT_EMBEDDER_PROVIDER": "ollama",
                    "MEM0_DEFAULT_EMBEDDER_MODEL": embedder_model,
                    "MEM0_EMBEDDER_DIMS": "1024",
                    "OLLAMA_BASE_URL": "http://host.docker.internal:11434",
                }
            )
        else:
            values["OPENAI_API_KEY"] = self.cfg.openai_api_key
        self.upsert_env(self.cfg.server_env, values)

    def apply_dashboard_patch(self) -> None:
        dockerfile = self.cfg.server_dir / "dashboard" / "Dockerfile"
        if not dockerfile.exists():
            self.say(f"dashboard Dockerfile not found, skipping patch: {dockerfile}")
            return
        old = "corepack enable pnpm && pnpm i"
        new = "corepack enable && corepack prepare pnpm@10.15.0 --activate && pnpm i"
        text = read_text(dockerfile)
        if new in text:
            self.say("dashboard pnpm patch already applied")
            return
        if old not in text:
            self.say("dashboard pnpm patch pattern not found, leaving Dockerfile unchanged")
            return
        self.backup(dockerfile)
        self.write_text(dockerfile, text.replace(old, new))

    def setup_ollama(self) -> None:
        if self.cfg.install_ollama:
            self.run_cmd(["brew", "install", "ollama"], check=False)
            self.run_cmd(["brew", "services", "start", "ollama"], check=False)
        if shutil.which("ollama"):
            self.run_cmd(["ollama", "pull", DEFAULT_OLLAMA_EMBEDDER_MODEL], check=False)
            self.run_cmd(["ollama", "pull", "llama3.1:8b"], check=False)
        else:
            self.say("ollama CLI not found; install Ollama and pull bge-m3 and llama3.1:8b")

        patch_file = self.cfg.local_dir / "ollama" / "mem0-server-ollama.patch"
        if patch_file.exists() and not self.cfg.dry_run and self.cfg.mem0_dir.exists():
            check = subprocess.run(
                ["git", "-C", str(self.cfg.mem0_dir), "apply", "--check", str(patch_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if check.returncode == 0:
                self.run_cmd(["git", "-C", str(self.cfg.mem0_dir), "apply", str(patch_file)])
            else:
                self.say("Ollama patch does not apply cleanly; it may already be applied or upstream changed")
        elif patch_file.exists():
            self.say(f"DRY RUN: git -C {self.cfg.mem0_dir} apply {patch_file}")
        self.copy_file(
            self.cfg.local_dir / "ollama" / "docker-compose.override.yaml",
            self.cfg.server_dir / "docker-compose.override.yaml",
            overwrite=True,
        )
        self.copy_file(
            self.cfg.local_dir / "ollama" / "patch_mem0_ollama_embedder.py",
            self.cfg.server_dir / "patch_mem0_ollama_embedder.py",
            overwrite=True,
        )
        self.copy_file(
            self.cfg.local_dir / "ollama" / "reembed_ollama.py",
            self.cfg.server_dir / "reembed_ollama.py",
            overwrite=True,
        )

    def ensure_shim(self) -> None:
        if not self.cfg.skip_venv:
            python = self.cfg.local_dir / ".venv" / "bin" / "python"
            pip = self.cfg.local_dir / ".venv" / "bin" / "pip"
            if not python.exists():
                self.run_cmd(["python3", "-m", "venv", str(self.cfg.local_dir / ".venv")])
            if not pip.exists():
                if self.cfg.dry_run:
                    self.say(f"DRY RUN: would install MCP dependencies with {pip}")
                    return
                raise SystemExit(
                    "The virtualenv has no pip. If python3 is 3.14, rerun with a Python 3.11-3.13 interpreter."
                )
            self.run_cmd([str(pip), "install", "mcp>=1.2.0", "httpx>=0.27"])

    def start_stack(self) -> None:
        self.ensure_container_runtime()
        self.run_cmd(["make", "up"], cwd=self.cfg.server_dir)

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> str:
        return self.run_cmd(
            ["docker", "compose", *args],
            cwd=self.cfg.server_dir,
            capture=capture,
            check=check,
        )

    def postgres_query(self, statement: str) -> str:
        return self.compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-At",
            "-c",
            statement,
            capture=True,
        ).strip()

    def dump_memories(self) -> Path:
        timestamp = time.strftime("%Y%m%d%H%M%S")
        backup = self.cfg.server_dir / "backups" / f"memories_pre_bge_{timestamp}.sql"
        command = [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "pg_dump",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-t",
            "memories",
        ]
        display = " ".join(shell_quote(part) for part in command)
        self.say(("DRY RUN: " if self.cfg.dry_run else "") + f"{display} > {backup}")
        if self.cfg.dry_run:
            return backup

        backup.parent.mkdir(parents=True, exist_ok=True)
        with backup.open("w") as output:
            result = subprocess.run(
                command,
                cwd=str(self.cfg.server_dir),
                stdout=output,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
        if result.returncode != 0:
            backup.unlink(missing_ok=True)
            raise SystemExit(f"Memory backup failed ({result.returncode}): {result.stderr}")
        backup.chmod(0o600)
        return backup

    def migrate_embedder(self) -> None:
        environment = read_env(self.cfg.server_env)
        current_model = environment.get("MEM0_DEFAULT_EMBEDDER_MODEL", "")
        current_provider = environment.get("MEM0_DEFAULT_EMBEDDER_PROVIDER", "")
        if current_model == DEFAULT_OLLAMA_EMBEDDER_MODEL:
            self.say(f"embedder already uses {DEFAULT_OLLAMA_EMBEDDER_MODEL}; migration not needed")
            return
        if not current_model:
            raise SystemExit("Cannot migrate embedder because MEM0_DEFAULT_EMBEDDER_MODEL is not set")
        if current_provider not in {"", "ollama"}:
            raise SystemExit("--migrate-embedder currently supports existing Ollama collections only")

        model_slug = re.sub(r"[^a-z0-9]+", "_", current_model.lower()).strip("_")[:24]
        rollback_table = f"memories_{model_slug}_rollback_{time.strftime('%Y%m%d%H%M%S')}"
        shadow_table = DEFAULT_OLLAMA_SHADOW_TABLE
        self.say(
            f"migrating embedder {current_model} -> {DEFAULT_OLLAMA_EMBEDDER_MODEL} "
            f"through shadow table {shadow_table}"
        )
        backup = self.dump_memories()

        reembed_command = (
            "exec",
            "-T",
            "mem0",
            "python",
            "/app/reembed_ollama.py",
            "--source-table",
            "memories",
            "--target-table",
            shadow_table,
            "--model",
            DEFAULT_OLLAMA_EMBEDDER_MODEL,
            "--dimensions",
            str(DEFAULT_OLLAMA_EMBEDDER_DIMS),
            "--delete-missing",
        )

        if self.cfg.dry_run:
            self.compose(*reembed_command)
            self.compose("stop", "mem0")
            self.say("DRY RUN: would verify exact ID and payload parity between live and shadow tables")
        else:
            exists = self.postgres_query("SELECT to_regclass('public.memories') IS NOT NULL;")
            if exists != "t":
                raise SystemExit("Cannot migrate embedder because the memories table does not exist")

            verified = False
            for attempt in range(3):
                self.compose(*reembed_command)
                self.compose("stop", "mem0")
                state = self.postgres_query(
                    f"""
                    SELECT
                      (SELECT count(*) FROM memories),
                      (SELECT count(*) FROM {shadow_table}),
                      (SELECT count(*) FROM (
                        (SELECT id, payload FROM memories EXCEPT SELECT id, payload FROM {shadow_table})
                        UNION ALL
                        (SELECT id, payload FROM {shadow_table} EXCEPT SELECT id, payload FROM memories)
                      ) differences);
                    """
                )
                try:
                    source_rows, shadow_rows, differences = (int(value) for value in state.split("|"))
                except (TypeError, ValueError) as error:
                    self.compose("up", "-d", "mem0", check=False)
                    raise SystemExit(f"Could not verify shadow collection: {state!r}") from error
                if source_rows == shadow_rows and differences == 0:
                    verified = True
                    break
                self.say(
                    f"shadow changed during migration (source={source_rows}, shadow={shadow_rows}, "
                    f"differences={differences}); retrying"
                )
                self.compose("up", "-d", "mem0")
            if not verified:
                self.compose("up", "-d", "mem0", check=False)
                raise SystemExit("Could not obtain an exact shadow copy after three attempts; old embedder remains active")

        self.upsert_env(
            self.cfg.server_env,
            {
                "MEM0_DEFAULT_EMBEDDER_PROVIDER": "ollama",
                "MEM0_DEFAULT_EMBEDDER_MODEL": DEFAULT_OLLAMA_EMBEDDER_MODEL,
                "MEM0_EMBEDDER_DIMS": str(DEFAULT_OLLAMA_EMBEDDER_DIMS),
            },
        )
        swap = (
            "BEGIN; "
            "LOCK TABLE memories IN ACCESS EXCLUSIVE MODE; "
            f"ALTER TABLE memories RENAME TO {rollback_table}; "
            f"ALTER TABLE {shadow_table} RENAME TO memories; "
            "COMMIT;"
        )
        try:
            self.postgres_query(swap)
        except SystemExit:
            self.upsert_env(self.cfg.server_env, {"MEM0_DEFAULT_EMBEDDER_MODEL": current_model})
            self.compose("up", "-d", "mem0", check=False)
            raise
        self.compose("up", "-d", "mem0")
        self.say(f"embedding migration complete; rollback table: {rollback_table}")
        self.say(f"memory backup: {backup}")

    def ensure_container_runtime(self) -> None:
        if self.docker_info_ok():
            return
        if self.cfg.container_runtime == "colima":
            if not shutil.which("colima"):
                raise SystemExit("Docker context points at Colima, but the colima CLI is not installed.")
            self.run_cmd(["colima", "start"], check=False)
        elif sys.platform == "darwin" and Path("/Applications/Docker.app").exists():
            self.run_cmd(["open", "-ga", "Docker"], check=False)
        self.wait_for_docker()

    def docker_info_ok(self) -> bool:
        if self.cfg.dry_run:
            self.say("DRY RUN: docker info")
            return False
        return subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    def wait_for_docker(self) -> None:
        if self.cfg.dry_run:
            self.say(f"DRY RUN: wait up to {DOCKER_WAIT_SECS}s for Docker daemon")
            return
        deadline = time.monotonic() + DOCKER_WAIT_SECS
        last_output = ""
        while time.monotonic() < deadline:
            result = subprocess.run(["docker", "info"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if result.returncode == 0:
                return
            last_output = result.stdout
            time.sleep(3)
        context = get_docker_context()
        raise SystemExit(
            "Docker daemon did not become ready. "
            f"runtime={self.cfg.container_runtime}, docker_context={context or 'unknown'}\n{last_output}"
        )

    def bootstrap_admin(self) -> None:
        if not is_placeholder_secret(self.cfg.api_key):
            return
        existing_key = read_env(self.cfg.local_config).get("MEM0_API_KEY", "")
        if not is_placeholder_secret(existing_key):
            self.cfg.api_key = existing_key
            self.say(f"using MEM0_API_KEY from {self.cfg.local_config}")
            return
        if self.cfg.bootstrap == "skip":
            return
        if self.cfg.bootstrap == "browser":
            self.say(f"Open {self.cfg.dashboard_url} and create an API key.")
            if self.cfg.non_interactive:
                self.say("MEM0_API_KEY is still needed; rerun interactively or pass --api-key.")
                return
            while is_placeholder_secret(self.cfg.api_key):
                self.cfg.api_key = prompt("Paste the mem0 API key from the dashboard (m0sk_...)", "")
                if is_placeholder_secret(self.cfg.api_key):
                    print("MEM0_API_KEY is required for Claude/Codex MCP config. Press Ctrl-C to stop setup.")
            return
        if not (self.cfg.admin_email and self.cfg.admin_password and self.cfg.admin_name):
            self.say("Skipping CLI bootstrap because admin email, password, or name is missing.")
            return
        env = os.environ.copy()
        env.update(
            {
                "OUTPUT": "json",
                "EMAIL": self.cfg.admin_email,
                "PASSWORD": self.cfg.admin_password,
                "NAME": self.cfg.admin_name,
            }
        )
        self.run_cmd(["make", "up"], cwd=self.cfg.server_dir)
        result = self.run_cmd(["make", "seed"], cwd=self.cfg.server_dir, env=env, capture=True)
        if result:
            key = extract_api_key(result)
            if key:
                self.cfg.api_key = key
                self.say("Captured mem0 API key from bootstrap output.")
            else:
                self.say("Could not parse API key from bootstrap output; copy it into config.env manually.")

    def write_local_config(self) -> None:
        if not self.cfg.local_config.exists():
            example = self.cfg.local_dir / "config.env.example"
            if example.exists():
                self.copy_file(example, self.cfg.local_config)
            else:
                self.write_text(self.cfg.local_config, "")
            self.chmod(self.cfg.local_config, 0o600)
        existing_key = read_env(self.cfg.local_config).get("MEM0_API_KEY", "")
        if is_placeholder_secret(self.cfg.api_key) and not is_placeholder_secret(existing_key):
            self.cfg.api_key = existing_key
        values = {
            "MEM0_BASE_URL": self.cfg.base_url,
            "MEM0_API_KEY": self.cfg.api_key or "<your-mem0-api-key>",
            "MEM0_DEFAULT_USER_ID": self.cfg.user_id,
            "MEM0_DEFAULT_AGENT_ID": "claude-code",
            "MEM0_COMPOSE_FILE": str(self.cfg.compose_file),
            "MEM0_CONTAINER_RUNTIME": self.cfg.container_runtime,
        }
        self.upsert_env(self.cfg.local_config, values)
        self.chmod(self.cfg.local_config, 0o600)

    def configure_claude_mcp(self) -> None:
        if not shutil.which("claude"):
            self.say("claude CLI not found; skipping Claude MCP registration")
            return
        python = self.cfg.local_dir / ".venv" / "bin" / "python"
        self.run_cmd(["claude", "mcp", "remove", "mem0-local", "--scope", "user"], check=False)
        self.run_cmd(
            [
                "claude",
                "mcp",
                "add",
                "mem0-local",
                "--scope",
                "user",
                "-e",
                f"MEM0_API_KEY={self.cfg.api_key or '<your-mem0-api-key>'}",
                "-e",
                f"MEM0_BASE_URL={self.cfg.base_url}",
                "-e",
                f"MEM0_DEFAULT_USER_ID={self.cfg.user_id}",
                "--",
                str(python),
                str(self.cfg.local_dir / "server.py"),
            ]
        )

    def configure_claude_hooks(self) -> None:
        if not self.cfg.edit_dotfiles:
            self.print_claude_hooks()
            return
        settings = {}
        if self.cfg.claude_settings.exists():
            settings = json.loads(read_text(self.cfg.claude_settings) or "{}")
            self.backup(self.cfg.claude_settings)
        hooks = settings.setdefault("hooks", {})
        for event, entries in render_claude_hooks(self.cfg.local_dir)["hooks"].items():
            hooks[event] = entries
        self.write_text(self.cfg.claude_settings, json.dumps(settings, indent=2) + "\n")

    def configure_claude_instructions(self) -> None:
        block = render_claude_instruction(self.cfg.user_id)
        if not self.cfg.edit_dotfiles:
            print(block)
            return
        self.update_managed_block(
            self.cfg.claude_instructions,
            CLAUDE_INSTRUCTION_BEGIN,
            CLAUDE_INSTRUCTION_END,
            block,
        )

    def configure_codex(self) -> None:
        block = render_codex_block(
            self.cfg.local_dir,
            self.cfg.api_key or "<your-mem0-api-key>",
            self.cfg.base_url,
            self.cfg.user_id,
        )
        if not self.cfg.edit_dotfiles:
            print(block)
            return
        self.update_managed_block(self.cfg.codex_config, CODEX_BEGIN, CODEX_END, block)

    def configure_autostart(self) -> None:
        plist = Path.home() / "Library" / "LaunchAgents" / "dev.local.mem0.autostart.plist"
        content = render_launch_agent(self.cfg.local_dir)
        if plist.exists():
            self.backup(plist)
        self.write_text(plist, content)
        self.run_cmd(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], check=False)
        self.run_cmd(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/dev.local.mem0.autostart"], check=False)

    def print_claude_hooks(self) -> None:
        print(json.dumps(render_claude_hooks(self.cfg.local_dir), indent=2))

    def print_finish(self) -> None:
        self.say("Done.")
        self.say(f"API: {self.cfg.base_url}")
        self.say(f"Dashboard: {self.cfg.dashboard_url}")
        self.say(f"Local config: {self.cfg.local_config}")
        if not self.cfg.api_key:
            self.say("MEM0_API_KEY is still a placeholder; create an API key in the dashboard and update config.env.")

    def require_command(self, name: str, *, optional: bool = False) -> None:
        if shutil.which(name):
            return
        msg = f"Required command not found: {name}"
        if optional:
            self.say(f"{msg}; related step will be skipped if needed")
            return
        raise SystemExit(msg)

    def require_python_venv(self) -> None:
        if self.cfg.dry_run:
            self.say("DRY RUN: python3 -c 'import ensurepip'")
            return
        result = subprocess.run(["python3", "-c", "import ensurepip"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            return
        raise SystemExit(
            "python3 venv support is missing because ensurepip is unavailable. "
            "On Debian/Ubuntu, install it with: sudo apt-get install -y python3-venv"
        )

    def run_cmd(
        self,
        cmd: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        check: bool = True,
        capture: bool = False,
    ) -> str:
        display = " ".join(shell_quote(part) for part in cmd)
        if cwd:
            display = f"(cd {cwd} && {display})"
        if self.cfg.dry_run:
            self.say(f"DRY RUN: {display}")
            return ""
        self.say(display)
        result = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            check=False,
            text=True,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
        )
        if check and result.returncode != 0:
            output = result.stdout or ""
            raise SystemExit(f"Command failed ({result.returncode}): {display}\n{output}")
        return result.stdout or ""

    def copy_file(self, src: Path, dest: Path, *, overwrite: bool = False) -> None:
        if dest.exists() and not overwrite:
            self.say(f"exists: {dest}")
            return
        if dest.exists():
            self.backup(dest)
        self.say(("DRY RUN: " if self.cfg.dry_run else "") + f"copy {src} -> {dest}")
        if self.cfg.dry_run:
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)

    def write_text(self, path: Path, text: str) -> None:
        self.say(("DRY RUN: " if self.cfg.dry_run else "") + f"write {path}")
        if self.cfg.dry_run:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def chmod(self, path: Path, mode: int) -> None:
        self.say(("DRY RUN: " if self.cfg.dry_run else "") + f"chmod {oct(mode)} {path}")
        if not self.cfg.dry_run and path.exists():
            path.chmod(mode)

    def backup(self, path: Path) -> None:
        if not path.exists():
            return
        backup = path.with_name(f"{path.name}.bak.{time.strftime('%Y%m%d%H%M%S')}")
        self.say(("DRY RUN: " if self.cfg.dry_run else "") + f"backup {path} -> {backup}")
        if not self.cfg.dry_run:
            shutil.copy2(path, backup)

    def upsert_env(self, path: Path, values: dict[str, str]) -> None:
        original = read_text(path) if path.exists() else ""
        updated = upsert_env_text(original, values)
        if updated != original:
            if path.exists():
                self.backup(path)
            self.write_text(path, updated)

    def update_managed_block(self, path: Path, begin: str, end: str, block: str) -> None:
        original = read_text(path) if path.exists() else ""
        updated = replace_managed_block(original, begin, end, block)
        if updated != original:
            if path.exists():
                self.backup(path)
            self.write_text(path, updated)

    def say(self, message: str) -> None:
        print(f"[mem0-local install] {message}")


def existing_or_secret(path: Path, key: str) -> str:
    value = read_env(path).get(key, "")
    if value and not value.startswith("<"):
        return value
    return secrets.token_urlsafe(48)


def is_placeholder_secret(value: str) -> bool:
    normalized = value.strip().lower()
    if not normalized:
        return True
    if normalized.startswith("<") and normalized.endswith(">"):
        return True
    return normalized in {"fake", "fake-key", "fake-vm-key", "test", "changeme", "change-me", "your-key"}


def read_text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def upsert_env_text(text: str, values: dict[str, str]) -> str:
    seen: set[str] = set()
    lines: list[str] = []
    for line in text.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in values:
            lines.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            lines.append(line)
    for key, value in values.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    return "\n".join(lines).rstrip() + "\n"


def replace_managed_block(text: str, begin: str, end: str, block: str) -> str:
    block = block.strip() + "\n"
    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", re.S)
    if pattern.search(text):
        return pattern.sub(block, text).rstrip() + "\n"
    prefix = text.rstrip()
    return (prefix + "\n\n" if prefix else "") + block


def render_codex_block(local_dir: Path, api_key: str, base_url: str, user_id: str) -> str:
    python = local_dir / ".venv" / "bin" / "python"
    server = local_dir / "server.py"
    return f"""{CODEX_BEGIN}
[mcp_servers.mem0-local]
command = "{python}"
args = ["{server}"]

[mcp_servers.mem0-local.env]
MEM0_API_KEY = "{api_key}"
MEM0_BASE_URL = "{base_url}"
MEM0_DEFAULT_USER_ID = "{user_id}"
{CODEX_END}
"""


def render_claude_hooks(local_dir: Path) -> dict:
    python = local_dir / ".venv" / "bin" / "python"

    def command(script: str) -> str:
        return f'/bin/sh -lc \'exec "{python}" "{local_dir / "hooks" / script}"\''

    return {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [{"type": "command", "command": command("session_start.py"), "timeout": 8}],
                }
            ],
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": command("user_prompt.py"), "timeout": 8}]}
            ],
            "PreCompact": [
                {"hooks": [{"type": "command", "command": command("pre_compact.py"), "timeout": 15}]}
            ],
        }
    }


def render_claude_instruction(user_id: str) -> str:
    return f"""{CLAUDE_INSTRUCTION_BEGIN}
# Memory: use self-hosted mem0

Persistent cross-session memory lives in the local mem0 MCP server.

Use `mem0-local.search_memories` at the start of tasks where prior context is
likely relevant. Use `mem0-local.add_memory` for durable user preferences,
validated feedback, project facts that are not derivable from code, and stable
external references.

Scope memory calls as:

| Field | Value |
|---|---|
| `user_id` | `{user_id}` |
| `agent_id` | `claude-code` |
| `run_id` | `proj-<basename(cwd)>` |

Do not save derivable code patterns, git history, or ephemeral task state. If a
remembered path, function, or flag is important, verify it still exists before
acting on it.
{CLAUDE_INSTRUCTION_END}
"""


def render_launch_agent(local_dir: Path) -> str:
    autostart = local_dir / "autostart.sh"
    log = local_dir / "autostart.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>dev.local.mem0.autostart</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>{autostart}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{log}</string>
  <key>StandardErrorPath</key>
  <string>{log}</string>
</dict>
</plist>
"""


def extract_api_key(output: str) -> str:
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        match = re.search(r"m0sk_[A-Za-z0-9._-]+", output)
        return match.group(0) if match else ""
    if isinstance(parsed, dict):
        for key in ("api_key", "key"):
            if parsed.get(key):
                return str(parsed[key])
    return ""


def shell_quote(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_./:=@%+-]+", value):
        return value
    return "'" + value.replace("'", "'\"'\"'") + "'"


def get_docker_context() -> str:
    if not shutil.which("docker"):
        return ""
    result = subprocess.run(["docker", "context", "show"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def resolve_container_runtime(choice: str, *, docker_context: str = "", docker_host: str = "") -> str:
    if choice != "auto":
        return choice
    if docker_context == "colima" or ".colima" in docker_host:
        return "colima"
    return "docker-desktop"


def prompt(text: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    answer = input(f"{text}{suffix}: ").strip()
    return answer or default


def confirm(text: str, default: bool = False, *, non_interactive: bool = False, yes: bool = False) -> bool:
    if yes:
        return True
    if non_interactive:
        return default
    suffix = "Y/n" if default else "y/N"
    return input(f"{text} [{suffix}]: ").strip().lower() in (["", "y", "yes"] if default else ["y", "yes"])


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install the local mem0 MCP setup described in README.md.")
    parser.add_argument("--mem0-dir", default=str(Path.home() / "code" / "mem0"))
    parser.add_argument("--mem0-local-dir", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--dashboard-url", default=DEFAULT_DASHBOARD_URL)
    parser.add_argument("--user-id", default="")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--provider", choices=["openai", "ollama"], default="")
    parser.add_argument("--openai-api-key", default=os.environ.get("OPENAI_API_KEY", ""))
    parser.add_argument("--admin-email", default="")
    parser.add_argument("--admin-password", default="")
    parser.add_argument("--admin-name", default="")
    parser.add_argument("--bootstrap", choices=["browser", "cli", "skip"], default="")
    parser.add_argument("--container-runtime", choices=["auto", "docker-desktop", "colima"], default="auto")
    parser.add_argument("--with-claude", action="store_true")
    parser.add_argument("--with-codex", action="store_true")
    parser.add_argument("--with-hooks", action="store_true")
    parser.add_argument("--with-autostart", action="store_true")
    parser.add_argument("--skip-server", action="store_true")
    parser.add_argument("--skip-docker", action="store_true")
    parser.add_argument("--skip-shim", action="store_true")
    parser.add_argument("--skip-venv", action="store_true")
    parser.add_argument("--edit-dotfiles", action="store_true")
    parser.add_argument("--no-edit-dotfiles", action="store_true")
    parser.add_argument("--apply-dashboard-patch", action="store_true")
    parser.add_argument("--install-ollama", action="store_true")
    parser.add_argument(
        "--migrate-embedder",
        action="store_true",
        help="Back up and migrate an existing Ollama memory collection to BGE-M3",
    )
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("-y", "--yes", action="store_true")
    parser.add_argument("--claude-settings", default=str(Path.home() / ".claude" / "settings.json"))
    parser.add_argument("--claude-instructions", default=str(Path.home() / ".claude" / "CLAUDE.md"))
    parser.add_argument("--codex-config", default=str(Path.home() / ".codex" / "config.toml"))
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> InstallerConfig:
    non = args.non_interactive
    user_id = args.user_id or (os.environ.get("USER") or "default" if non else prompt("Memory user id", os.environ.get("USER", "default")))
    provider = args.provider or ("ollama" if non else prompt("LLM/embedder provider (ollama or openai)", "ollama"))
    if provider not in {"openai", "ollama"}:
        raise SystemExit("--provider must be openai or ollama")
    bootstrap = args.bootstrap or ("skip" if non else prompt("Bootstrap admin (cli, browser, skip)", "cli"))
    if bootstrap not in {"browser", "cli", "skip"}:
        raise SystemExit("--bootstrap must be browser, cli, or skip")
    api_key = args.api_key
    openai_api_key = args.openai_api_key
    admin_email = args.admin_email
    admin_password = args.admin_password
    admin_name = args.admin_name
    if bootstrap == "cli" and not non:
        admin_email = admin_email or prompt("Admin email")
        admin_password = admin_password or prompt("Admin password")
        admin_name = admin_name or prompt("Admin name", user_id)
    with_claude = args.with_claude or (not non and confirm("Configure Claude Code MCP?", False))
    with_hooks = args.with_hooks or (with_claude and not non and confirm("Install Claude Code hooks?", True))
    with_codex = args.with_codex or (not non and confirm("Configure Codex MCP?", False))
    with_autostart = args.with_autostart or (not non and confirm("Install macOS LaunchAgent autostart?", False))
    install_ollama = args.install_ollama
    if provider == "ollama" and not install_ollama and not non and not shutil.which("ollama"):
        install_ollama = confirm("Install Ollama with Homebrew?", True)
    edit_dotfiles = args.edit_dotfiles
    if args.no_edit_dotfiles:
        edit_dotfiles = False
    elif not args.edit_dotfiles and (with_hooks or with_claude or with_codex):
        edit_dotfiles = confirm("Edit dotfiles directly after making backups?", True, non_interactive=non, yes=args.yes)
    return InstallerConfig(
        mem0_dir=Path(args.mem0_dir).expanduser(),
        local_dir=Path(args.mem0_local_dir).expanduser().resolve(),
        base_url=args.base_url,
        dashboard_url=args.dashboard_url,
        user_id=user_id,
        provider=provider,
        openai_api_key=openai_api_key,
        api_key=api_key,
        admin_email=admin_email,
        admin_password=admin_password,
        admin_name=admin_name,
        bootstrap=bootstrap,
        container_runtime=resolve_container_runtime(
            args.container_runtime,
            docker_context=get_docker_context(),
            docker_host=os.environ.get("DOCKER_HOST", ""),
        ),
        with_claude=with_claude,
        with_codex=with_codex,
        with_hooks=with_hooks,
        with_autostart=with_autostart,
        skip_server=args.skip_server,
        skip_docker=args.skip_docker,
        skip_shim=args.skip_shim,
        skip_venv=args.skip_venv,
        edit_dotfiles=edit_dotfiles,
        apply_dashboard_patch=args.apply_dashboard_patch,
        install_ollama=install_ollama,
        migrate_embedder=args.migrate_embedder,
        non_interactive=non,
        dry_run=args.dry_run,
        yes=args.yes,
        claude_settings=Path(args.claude_settings).expanduser(),
        claude_instructions=Path(args.claude_instructions).expanduser(),
        codex_config=Path(args.codex_config).expanduser(),
    )


def main(argv: list[str] | None = None) -> int:
    cfg = build_config(parse_args(argv or sys.argv[1:]))
    Installer(cfg).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
