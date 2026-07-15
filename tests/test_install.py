import contextlib
import io
import json
from unittest import mock
import tempfile
import unittest
from pathlib import Path

import install


class InstallHelpersTest(unittest.TestCase):
    def test_upsert_env_text_replaces_existing_and_appends_missing(self):
        text = "A=old\n# B=commented\nC=keep\n"

        result = install.upsert_env_text(text, {"A": "new", "B": "added"})

        self.assertEqual(result, "A=new\n# B=commented\nC=keep\nB=added\n")

    def test_replace_managed_block_is_idempotent(self):
        first = install.replace_managed_block("prefix\n", "# begin", "# end", "# begin\nvalue=1\n# end\n")
        second = install.replace_managed_block(first, "# begin", "# end", "# begin\nvalue=2\n# end\n")

        self.assertEqual(second, "prefix\n\n# begin\nvalue=2\n# end\n")
        self.assertEqual(second.count("# begin"), 1)

    def test_render_codex_block_contains_expected_paths_and_env(self):
        block = install.render_codex_block(Path("/tmp/mem0-local"), "m0sk_key", "http://localhost:8888", "oriol")

        self.assertIn("[mcp_servers.mem0-local]", block)
        self.assertIn('command = "/tmp/mem0-local/.venv/bin/python"', block)
        self.assertIn('args = ["/tmp/mem0-local/server.py"]', block)
        self.assertIn('MEM0_API_KEY = "m0sk_key"', block)
        self.assertTrue(block.startswith(install.CODEX_BEGIN))
        self.assertTrue(block.rstrip().endswith(install.CODEX_END))

    def test_render_claude_hooks_preserves_expected_events(self):
        hooks = install.render_claude_hooks(Path("/tmp/mem0-local"))["hooks"]

        self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "PreCompact"})
        self.assertIn("/tmp/mem0-local/hooks/session_start.py", hooks["SessionStart"][0]["hooks"][0]["command"])
        self.assertEqual(hooks["PreCompact"][0]["hooks"][0]["timeout"], 15)

    def test_extract_api_key_from_json_or_text(self):
        self.assertEqual(install.extract_api_key(json.dumps({"api_key": "m0sk_json"})), "m0sk_json")
        self.assertEqual(install.extract_api_key("created key m0sk_text-123"), "m0sk_text-123")
        self.assertEqual(install.extract_api_key("{}"), "")

    def test_is_placeholder_secret(self):
        self.assertTrue(install.is_placeholder_secret(""))
        self.assertTrue(install.is_placeholder_secret("<your-provider-key>"))
        self.assertTrue(install.is_placeholder_secret("fake-vm-key"))
        self.assertTrue(install.is_placeholder_secret("change-me"))
        self.assertFalse(install.is_placeholder_secret("sk-realish"))

    def test_resolve_container_runtime_auto_detects_colima(self):
        self.assertEqual(install.resolve_container_runtime("auto", docker_context="colima"), "colima")
        self.assertEqual(install.resolve_container_runtime("auto", docker_host="unix:///Users/me/.colima/default/docker.sock"), "colima")
        self.assertEqual(install.resolve_container_runtime("auto", docker_context="desktop-linux"), "docker-desktop")
        self.assertEqual(install.resolve_container_runtime("docker-desktop", docker_context="colima"), "docker-desktop")

    def test_openai_provider_requires_real_key_before_starting_stack_in_non_interactive_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ns = install.parse_args(
                [
                    "--non-interactive",
                    "--skip-shim",
                    "--user-id",
                    "oriol",
                    "--mem0-local-dir",
                    tmp,
                    "--mem0-dir",
                    str(root / "mem0"),
                    "--provider",
                    "openai",
                    "--openai-api-key",
                    "fake-vm-key",
                ]
            )
            cfg = install.build_config(ns)

        with self.assertRaises(SystemExit) as raised:
            install.Installer(cfg).ensure_provider_config()
        self.assertIn("OPENAI_API_KEY is required", str(raised.exception))

    def test_openai_provider_reuses_existing_server_env_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server_dir = root / "mem0" / "server"
            server_dir.mkdir(parents=True)
            (server_dir / ".env").write_text("OPENAI_API_KEY=sk-existing\n")
            ns = install.parse_args(
                [
                    "--non-interactive",
                    "--skip-shim",
                    "--user-id",
                    "oriol",
                    "--mem0-local-dir",
                    tmp,
                    "--mem0-dir",
                    str(root / "mem0"),
                    "--provider",
                    "openai",
                ]
            )
            cfg = install.build_config(ns)

            with contextlib.redirect_stdout(io.StringIO()):
                install.Installer(cfg).ensure_provider_config()

        self.assertEqual(cfg.openai_api_key, "sk-existing")

    def test_browser_bootstrap_prompts_for_mem0_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, bootstrap="browser")

            with mock.patch("install.prompt", return_value="m0sk_from_dashboard"), contextlib.redirect_stdout(io.StringIO()):
                install.Installer(cfg).bootstrap_admin()

        self.assertEqual(cfg.api_key, "m0sk_from_dashboard")

    def test_write_local_config_preserves_existing_mem0_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_dir = root / "mem0-local"
            local_dir.mkdir()
            (local_dir / "config.env.example").write_text("MEM0_API_KEY=<your-mem0-api-key>\n")
            (local_dir / "config.env").write_text("MEM0_API_KEY=m0sk_existing\n")
            cfg = make_config(root, local_dir=local_dir, api_key="")

            with contextlib.redirect_stdout(io.StringIO()):
                install.Installer(cfg).write_local_config()

            config = install.read_env(local_dir / "config.env")
        self.assertEqual(config["MEM0_API_KEY"], "m0sk_existing")
        self.assertEqual(cfg.api_key, "m0sk_existing")

    def test_ollama_server_env_uses_bge_m3_embedding_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, provider="ollama", openai_api_key="")
            cfg.server_dir.mkdir(parents=True)
            (cfg.server_dir / ".env.example").write_text(
                "POSTGRES_PASSWORD=change-me\nJWT_SECRET=change-me\nADMIN_API_KEY=change-me\n"
            )

            with contextlib.redirect_stdout(io.StringIO()):
                install.Installer(cfg).ensure_server_env()

            environment = install.read_env(cfg.server_env)
        self.assertEqual(environment["MEM0_DEFAULT_EMBEDDER_MODEL"], "bge-m3")
        self.assertEqual(environment["MEM0_EMBEDDER_DIMS"], "1024")
        self.assertEqual(environment["POSTGRES_HOST"], "postgres")
        self.assertEqual(environment["POSTGRES_DB"], "postgres")
        self.assertEqual(environment["POSTGRES_USER"], "postgres")

    def test_pg15_upgrade_preserves_legacy_hardcoded_postgres_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, provider="ollama", openai_api_key="")
            cfg.server_dir.mkdir(parents=True)
            (cfg.server_dir / ".env.example").write_text("")
            installer = install.Installer(cfg)
            installer.legacy_postgres_password = "postgres"

            with contextlib.redirect_stdout(io.StringIO()):
                installer.ensure_server_env()

            environment = install.read_env(cfg.server_env)

        self.assertEqual(environment["POSTGRES_PASSWORD"], "postgres")

    def test_sensitive_server_files_are_excluded_from_docker_build_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root)
            cfg.mem0_dir.mkdir()
            installer = install.Installer(cfg)

            with contextlib.redirect_stdout(io.StringIO()):
                installer.ensure_sensitive_files_ignored()
                installer.ensure_sensitive_files_ignored()

            dockerignore = (cfg.mem0_dir / ".dockerignore").read_text()

        self.assertIn("server/.env", dockerignore)
        self.assertIn("server/backups/", dockerignore)
        self.assertIn("server/*.sql", dockerignore)
        self.assertEqual(dockerignore.count(install.DOCKERIGNORE_BEGIN), 1)

    def test_server_env_backup_is_private_and_outside_docker_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root)
            cfg.server_dir.mkdir(parents=True)
            cfg.server_env.write_text("JWT_SECRET=sensitive\n")
            cfg.server_env.chmod(0o644)

            with contextlib.redirect_stdout(io.StringIO()):
                install.Installer(cfg).backup(cfg.server_env)

            backups = list((cfg.backup_dir / "managed-files").glob("server__.env.bak.*"))
            backup_count = len(backups)
            backup_mode = backups[0].stat().st_mode & 0o777

        self.assertEqual(backup_count, 1)
        self.assertEqual(backup_mode, 0o600)

    def test_existing_ollama_embedder_is_preserved_until_reembedded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, provider="ollama", openai_api_key="")
            cfg.server_dir.mkdir(parents=True)
            (cfg.server_dir / ".env.example").write_text("")
            cfg.server_env.write_text(
                "POSTGRES_PASSWORD=existing\n"
                "JWT_SECRET=existing\n"
                "ADMIN_API_KEY=existing\n"
                "MEM0_DEFAULT_EMBEDDER_PROVIDER=ollama\n"
                "MEM0_DEFAULT_EMBEDDER_MODEL=mxbai-embed-large\n"
                "MEM0_EMBEDDER_DIMS=1024\n"
            )

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                install.Installer(cfg).ensure_server_env()

            environment = install.read_env(cfg.server_env)
        self.assertEqual(environment["MEM0_DEFAULT_EMBEDDER_MODEL"], "mxbai-embed-large")
        self.assertIn("preserving existing embedder", output.getvalue())
        self.assertIn("requires re-embedding", output.getvalue())

    def test_forced_embedder_migration_builds_verifies_and_swaps_shadow_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(
                root,
                provider="ollama",
                migrate_embedder=True,
                skip_server=False,
                skip_docker=False,
            )
            cfg.server_dir.mkdir(parents=True)
            cfg.server_env.write_text(
                "MEM0_DEFAULT_EMBEDDER_PROVIDER=ollama\n"
                "MEM0_DEFAULT_EMBEDDER_MODEL=mxbai-embed-large\n"
                "MEM0_EMBEDDER_DIMS=1024\n"
            )
            installer = install.Installer(cfg)
            backup = cfg.server_dir / "backups" / "memories.sql"

            with (
                mock.patch.object(installer, "dump_memories", return_value=backup),
                mock.patch.object(installer, "compose", return_value="") as compose,
                mock.patch.object(installer, "postgres_query", side_effect=["t", "2|2|0", ""]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                installer.migrate_embedder()

            environment = install.read_env(cfg.server_env)
            commands = [call.args for call in compose.call_args_list]

        self.assertEqual(environment["MEM0_DEFAULT_EMBEDDER_MODEL"], "bge-m3")
        self.assertTrue(any("--delete-missing" in command for command in commands))
        self.assertIn(("stop", "mem0"), commands)
        self.assertIn(("up", "-d", "mem0"), commands)

    def test_forced_embedder_migration_is_noop_when_already_on_bge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, provider="ollama", migrate_embedder=True)
            cfg.server_dir.mkdir(parents=True)
            cfg.server_env.write_text("MEM0_DEFAULT_EMBEDDER_MODEL=bge-m3\n")
            installer = install.Installer(cfg)
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                installer.migrate_embedder()

        self.assertIn("migration not needed", output.getvalue())

    def test_build_config_non_interactive_defaults_are_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = install.parse_args(
                [
                    "--non-interactive",
                    "--dry-run",
                    "--skip-server",
                    "--skip-shim",
                    "--user-id",
                    "oriol",
                    "--mem0-local-dir",
                    tmp,
                ]
            )

            cfg = install.build_config(ns)

        self.assertEqual(cfg.user_id, "oriol")
        self.assertEqual(cfg.provider, "ollama")
        self.assertEqual(cfg.bootstrap, "skip")
        self.assertFalse(cfg.edit_dotfiles)
        self.assertTrue(cfg.dry_run)
        self.assertFalse(cfg.upgrade_mem0)

    def test_upgrade_mem0_requires_managed_server_and_docker(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp), upgrade_mem0=True, skip_server=True, skip_docker=True)

            with self.assertRaises(SystemExit) as raised:
                install.Installer(cfg).check_prerequisites()

        self.assertIn("--upgrade-mem0 requires", str(raised.exception))

    def test_upgrade_refuses_untracked_files_that_upstream_would_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            installer = install.Installer(make_config(Path(tmp), upgrade_mem0=True))
            installer.mem0_revision_before = "old"
            installer.mem0_revision_after = "new"

            def git_output(*args):
                if args == ("diff", "--name-only"):
                    return ""
                if args == ("ls-files", "--others", "--exclude-standard"):
                    return "server/new-upstream-file.py\n"
                if args == ("diff", "--name-only", "old", "new"):
                    return "server/new-upstream-file.py\n"
                raise AssertionError(args)

            with (
                mock.patch.object(installer, "git_output", side_effect=git_output),
                self.assertRaises(SystemExit) as raised,
            ):
                installer.validate_managed_checkout_changes(source_changed=True)

        self.assertIn("untracked files collide", str(raised.exception))

    def test_upgrade_start_restores_before_starting_and_verifies_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, skip_server=False, skip_docker=False, upgrade_mem0=True)
            installer = install.Installer(cfg)
            installer.cluster_backup = root / "cluster.sql"
            installer.postgres_major_upgrade = True
            installer.upgrade_memory_count = 12
            events = []

            with (
                mock.patch.object(installer, "ensure_container_runtime"),
                mock.patch.object(
                    installer,
                    "restore_cluster_for_postgres_upgrade",
                    side_effect=lambda: events.append("restore"),
                ),
                mock.patch.object(
                    installer,
                    "run_cmd",
                    side_effect=lambda *args, **kwargs: events.append("start") or "",
                ),
                mock.patch.object(installer, "memory_count", return_value=12),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                installer.start_stack()

        self.assertEqual(events, ["restore", "start"])

    def test_build_config_interactive_defaults_to_cli_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = install.parse_args(["--mem0-local-dir", tmp, "--openai-api-key", ""])
            answers = iter(["oriol", "", "", "oriol@example.com", "password", "Oriol", "n", "n", "n"])

            with (
                mock.patch("builtins.input", side_effect=lambda _message: next(answers)),
                mock.patch("install.shutil.which", return_value="/usr/bin/tool"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cfg = install.build_config(ns)

        self.assertEqual(cfg.bootstrap, "cli")
        self.assertEqual(cfg.provider, "ollama")
        self.assertEqual(cfg.admin_email, "oriol@example.com")
        self.assertEqual(cfg.admin_password, "password")
        self.assertEqual(cfg.admin_name, "Oriol")

    def test_interactive_ollama_default_can_offer_homebrew_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = install.parse_args(["--mem0-local-dir", tmp])
            answers = iter(["oriol", "", "", "oriol@example.com", "password", "Oriol", "n", "n", "n", ""])

            with (
                mock.patch("builtins.input", side_effect=lambda _message: next(answers)),
                mock.patch("install.shutil.which", return_value=None),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cfg = install.build_config(ns)

        self.assertEqual(cfg.provider, "ollama")
        self.assertTrue(cfg.install_ollama)

    def test_claude_hook_merge_preserves_unrelated_hook_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / "settings.json"
            settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": []}]}, "theme": "dark"}))
            cfg = install.InstallerConfig(
                mem0_dir=root / "mem0",
                local_dir=root / "mem0-local",
                backup_dir=root / "backups",
                base_url="http://localhost:8888",
                dashboard_url="http://localhost:3000",
                user_id="oriol",
                provider="openai",
                openai_api_key="",
                api_key="m0sk_key",
                admin_email="",
                admin_password="",
                admin_name="",
                bootstrap="skip",
                container_runtime="docker-desktop",
                with_claude=False,
                with_codex=False,
                with_hooks=True,
                with_autostart=False,
                skip_server=True,
                skip_docker=True,
                skip_shim=True,
                skip_venv=True,
                edit_dotfiles=True,
                apply_dashboard_patch=False,
                install_ollama=False,
                migrate_embedder=False,
                upgrade_mem0=False,
                non_interactive=True,
                dry_run=False,
                yes=False,
                claude_settings=settings,
                claude_instructions=root / "CLAUDE.md",
                codex_config=root / "config.toml",
            )

            with contextlib.redirect_stdout(io.StringIO()):
                install.Installer(cfg).configure_claude_hooks()

            updated = json.loads(settings.read_text())
        self.assertEqual(updated["theme"], "dark")
        self.assertIn("Stop", updated["hooks"])
        self.assertIn("SessionStart", updated["hooks"])


def make_config(root: Path, **overrides):
    values = dict(
        mem0_dir=root / "mem0",
        local_dir=overrides.pop("local_dir", root / "mem0-local"),
        backup_dir=overrides.pop("backup_dir", root / "backups"),
        base_url="http://localhost:8888",
        dashboard_url="http://localhost:3000",
        user_id="oriol",
        provider="openai",
        openai_api_key="sk-test",
        api_key="",
        admin_email="",
        admin_password="",
        admin_name="",
        bootstrap="skip",
        container_runtime="docker-desktop",
        with_claude=False,
        with_codex=False,
        with_hooks=False,
        with_autostart=False,
        skip_server=True,
        skip_docker=True,
        skip_shim=True,
        skip_venv=True,
        edit_dotfiles=False,
        apply_dashboard_patch=False,
        install_ollama=False,
        migrate_embedder=False,
        upgrade_mem0=False,
        non_interactive=False,
        dry_run=False,
        yes=False,
        claude_settings=root / "settings.json",
        claude_instructions=root / "CLAUDE.md",
        codex_config=root / "config.toml",
    )
    values.update(overrides)
    return install.InstallerConfig(**values)


if __name__ == "__main__":
    unittest.main()
