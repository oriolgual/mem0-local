# Upgrading the upstream Mem0 stack

`mem0-local` and the upstream `mem0ai/mem0` checkout are separate repositories.
Updating this helper does not silently update the server checkout because an upstream
update can also change the PostgreSQL image and require a data migration.

Use the explicit upgrade operation:

```bash
cd "$MEM0_LOCAL_DIR"
git pull --ff-only
./install.py --non-interactive --user-id "$USER" --bootstrap skip --upgrade-mem0
```

Add `--migrate-embedder` to the same command if the installation also needs the
explicit mxbai-to-BGE-M3 vector migration.

## What the automated upgrade does

The installer:

1. Fetches `origin/main` in the upstream Mem0 checkout and verifies that the
   checkout can fast-forward.
2. Refuses to continue if tracked files contain changes it does not own. The
   recognized changes are the Ollama server patch and the old dashboard pnpm patch.
3. Starts PostgreSQL if necessary, stops the API and dashboard to stop writes, and
   records the live memory row count.
4. Creates a mode-`0600` `pg_dumpall` backup containing every database, role,
   memory, API key, user, and configuration row. It rejects an empty or malformed
   dump. Backups default to `~/.local/share/mem0-local/backups/`, outside the
   upstream checkout and Docker build context. Override this with `--backup-dir`
   or `MEM0_LOCAL_BACKUP_DIR`.
5. Stops the old stack without deleting its volume, removes only recognized local
   source patches, and fast-forwards the checkout to upstream `origin/main`.
6. Reapplies the environment-driven Ollama server configuration and installs the
   action-aware Ollama embedding patch at container startup.
7. If the PostgreSQL major version changed, removes the old volume only after the
   verified dump exists, starts the new PostgreSQL container by itself, and restores
   the full cluster before starting the API.
8. Starts the complete stack and requires the restored memory count to match the
   pre-upgrade count.

The PostgreSQL 15 to 17 change is why a plain `git pull && docker compose up` is
unsafe for older installations. PostgreSQL 17 cannot open a PostgreSQL 15 data
directory. The logical dump is also the rollback artifact.

The backup contains private memory data and authentication material. Keep its
`0600` permissions, do not commit it, and move it to encrypted storage if it must
be retained off-host.

## Patch status

Current upstream Mem0 pins pnpm in `server/dashboard/package.json` and uses
`127.0.0.1` in the dashboard healthcheck, so the historical dashboard Dockerfile
patch is no longer needed after an upgrade.

Two Ollama changes remain local:

- The self-hosted server still defaults to OpenAI and does not expose Ollama as an
  environment-selected bundled provider. `ollama/mem0-server-ollama.patch` adds
  that configuration.
- The upstream Ollama embedder accepts `memory_action` but still sends add and
  search text to Ollama unchanged. `ollama/patch_mem0_ollama_embedder.py` preserves
  raw BGE-M3 text and supplies model-specific asymmetric prompts where required.

The installer checks the source patch before applying it. If upstream changes the
same code, the upgrade stops instead of guessing how to merge it.

## Dry run

Use a dry run to inspect the source update and planned operations without stopping
containers, writing backups, changing Git state, or deleting volumes:

```bash
./install.py --non-interactive --user-id "$USER" --bootstrap skip \
  --upgrade-mem0 --dry-run
```

## Manual rollback

Do not delete the `mem0_cluster_pre_upgrade_*.sql` file. If verification fails,
leave the API stopped and inspect `docker compose logs postgres mem0` first. The
restore can be retried because the SQL dump is independent of the deleted Docker
volume.

To return to the previous PostgreSQL 15 stack:

1. Stop the stack with `docker compose down -v`.
2. Restore the upstream source revision printed before the upgrade and reapply the
   local Ollama setup.
3. Set the Postgres image back to `ankane/pgvector:v0.5.1`.
4. Start only PostgreSQL.
5. Restore the backup with:

   ```bash
   docker compose exec -T postgres psql -U postgres -d postgres \
     < "$HOME/.local/share/mem0-local/backups/mem0_cluster_pre_upgrade_<timestamp>.sql"
   ```

6. Start the API and dashboard, then compare the memory count and run an authenticated
   search before resuming normal use.

The archived PostgreSQL 15 image is suitable only as a temporary rollback target.
Once the upgraded stack has been verified and used normally, remain on the official
`pgvector/pgvector` image.
