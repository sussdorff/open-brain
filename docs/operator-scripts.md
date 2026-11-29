# Operator Script Promotion Policy

Reviewed for bead `open-brain-b6a` on 2026-04-30.

The `ob` CLI is for recurring human/operator workflows that can run against a
remote open-brain server. Scripts remain the right home for one-shot migrations,
developer checks, local batch jobs, and Claude Code hook internals.

## Promoted

| Source | Stable surface | Rationale |
|---|---|---|
| `scripts/merge_persons.py` | MCP tools `people_list` and `people_merge`; CLI commands `ob people list` and `ob people merge` | Person deduplication is a recurring operator workflow, but remote CLI installs do not have `DATABASE_URL`. The merge must therefore execute server-side. The root script now remains only as a checkout-local compatibility wrapper. |

## Kept As Scripts

| Area | Files | Decision |
|---|---|---|
| One-shot data migrations | `scripts/migrate_*.py`, `scripts/migrate-*.ts`, `scripts/delta-migrate.py`, `scripts/migrate-from-sqlite.ts` | Keep as scripts. They encode historical schema/data corrections and should not become long-lived user commands. |
| Local maintenance batches | `scripts/embed-missing.ts`, `scripts/decay-priorities.ts`, `scripts/triage_ccmem.py` | Keep as scripts until a specific workflow is reused enough to deserve MCP auth, rate limiting, and documentation. |
| Reversible archive of legacy exhaust | `scripts/legacy_exhaust_archive.sh`, `scripts/legacy_exhaust_archive.sql`, `scripts/legacy_exhaust_restore.sql` | Keep as reviewed psql runbooks (cognovis/open-brain#37): a dry run prints counts. The apply runs only through `legacy_exhaust_archive.sh`, which first has `pg_restore` (`PG_RESTORE`, on CT 116 through `docker exec -i elysium-postgres`) read the whole `pg_dump -Fc` and find the data of `memories`, `sessions`, `memory_relationships` and `memory_indexes`, and checks that the ADR-0003 round-trip receipt reports `ok` with every count restored, then runs one transaction that aborts unless the approved count matches and records both digests. The restore reverses one operation exactly and appends to the audit notes, which keep that evidence. They replace the hard-delete scripts `fleet-compact.py` and `prune-discoveries.ts`; their hard-delete paths are gone, and only the explicit `delete_memories` tool remains. |
| Hook installation and test helpers | `scripts/install-hooks.sh`, `scripts/test_install_hooks.sh`, `scripts/run-nightly-tests.sh`, `scripts/test_nightly_schedule.sh` | Keep as repo/developer scripts. They operate on checkout state rather than a remote server API. |
| Server bootstrap | `python/scripts/create_user.py` | Keep as a server-local bootstrap helper. Promote later only if an authenticated admin API is introduced. |
| Hook runtime (Claude Code) | `hooks/scripts/*` | Keep as hook internals. Human-facing behavior belongs in skills or `ob`; hook plumbing should not be exposed as stable CLI. |

The TypeScript scripts (`scripts/*.ts`) run on the latest released Bun, not
Node: install dependencies with `bun install`, run a script with
`bun scripts/<name>.ts`, and keep Bun current with `bun upgrade`.
`bunx --bun tsc --noEmit -p tsconfig.json` type-checks them against `@types/bun`.

## Promotion Criteria

Promote a script into `ob` when all are true:

- A human/operator repeats the workflow across sessions.
- The workflow can be expressed through server-side MCP tools or existing HTTP APIs.
- Remote CLI users should not need filesystem paths, checkout state, or direct database credentials.
- The command has stable arguments, JSON output, and tests.

Keep a script when any are true:

- It is a one-shot migration or historical repair.
- It is coupled to Claude Code hook execution.
- It needs unchecked direct database access and has no authenticated server API yet.
- It is a developer-only test helper.
