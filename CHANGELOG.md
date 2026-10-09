# Changelog

All notable changes to this project will be documented in this file.

This file ends with the last SemVer release, 0.34.0. From 2026.10.0 on,
cognovis-release releases open-brain after each landed pull request with a
CalVer version, and its release notes are the texts of the landed pull requests
(see `AGENTS.md`, section "Releasing"). This file receives no new entries.

## [0.34.0] - 2026-09-28

### Added

- `ob --version` reports the installed distribution version and build identity
  without contacting the configured Open Brain service. `ob --print-completion`
  renders static completion scripts for `bash`, `zsh`, and `tcsh`.

### Changed

- `ob search` and `ob concept` print bounded hit summaries (id, bounded title,
  plain-text excerpt of at most 500 characters, scalar search metadata and a
  truncation flag) instead of full records, request 10 hits unless `--limit` is
  given, and reject non-positive `--limit` values. Embedded image and base64 data
  is omitted. `ob get <id>` still returns the complete record; stored memories
  and the MCP search tools are unchanged.
- Open Brain now resolves the shared CLI provenance package through the Cognovis
  PyPI index. Local development and operator installation use a read-only package
  credential; CI uses the same least-privilege access and Docker receives it only
  as an ephemeral BuildKit secret.

## [0.33.0] - 2026-08-23

First wheel published to the Cognovis Forgejo PyPI index from canonical git `cognovis/open-brain`.

### Changed

- *(open-brain-scut)* Operators install the `open-brain` wheel from the Cognovis Forgejo PyPI index. Origin and development git is `https://git.cognovis.de/cognovis/open-brain`; `https://github.com/sussdorff/open-brain` is a public read-only mirror only.

### Security

- *(open-brain-m8p)* **Dependency security upgrades** — Six packages updated to resolve known CVEs:
  - `cryptography` 47.0.0 → 49.0.0 (GHSA-537c-gmf6-5ccf)
  - `idna` 3.13 → 3.15 (PYSEC-2026-215)
  - `pydantic-settings` 2.14.0 → 2.14.2 (GHSA-4xgf-cpjx-pc3j)
  - `pyjwt` 2.12.1 → 2.13.0 (PYSEC-2026-175/176/177/178/179)
  - `python-multipart` 0.0.26 → 0.0.31 (CVE-2026-42561/53538/53539/53540)
  - `starlette` 1.0.0 → 1.3.1 (PYSEC-2026-161/248/249, CVE-2026-48817/48818)

### Added

- *(open-brain-nc7d)* **Stateless MCP 2026-07-28 support** — The Python server now uses MCP Python SDK v2 and serves the final stateless protocol, including `server/discover` and per-request protocol metadata, without issuing protocol session IDs to modern clients. The same endpoint retains SDK-provided compatibility with supported 2025-era clients, and the existing API-key, URL-token, OAuth, and scope-filtered tool boundaries remain in place.

- *(open-brain-rup9)* **OAuth login for the `ob` CLI** — New `ob auth login`,
  `status`, and `logout` commands provide OAuth discovery, dynamic public-client
  registration, browser authorization with loopback callback, state validation,
  and PKCE-S256. OAuth sessions are atomically persisted in the XDG config
  directory with mode `0600`, refreshed before expiry, and retried once after an
  authentication `401`. Stored OAuth identity takes precedence over legacy API
  key and URL-token configuration, is never sent to a different server origin,
  and status output never contains token material. The server now enforces exact
  registered redirect URIs, validates the PKCE verifier during code exchange,
  binds refresh tokens to the registered client, and rotates refresh tokens.

- *(open-brain-m9e)* **Second Brain cutover verifier** — `scripts/verify_second_brain_cutover.py` is a pre-archival gate that operators and agents run before archiving the legacy Second Brain vault. It checks four independent gates, each of which fails closed:
  - `open_brain_capabilities` — verifies all seven prerequisite Open Brain capabilities are live (canonical entities, vocabulary, capture inbox, daily/weekly review, Paperless resolution, vault import, portable backup).
  - `paperless_references` — resolves a caller-supplied list of Paperless document IDs against the live Paperless-ngx instance.
  - `migration_reconciliation` — dry-runs the vault importer and asserts no importable notes, unresolved wikilinks, unresolved attachments, or skipped notes remain.
  - `backup_round_trip` — exports data to a temporary bundle, restores it, and verifies round-trip integrity via an injected restore-safe store; the shipped CLI does not yet wire this factory, so it always reports red by design (fail-closed default — the live production database is never a restore target) until a safe store is wired in a follow-up.
  - On any successful run the verifier writes a durable `cutover-report.v1` JSON report (redacted aggregate counts only — no PII, tokens, or raw content) to a caller-specified path. The committed evidence artifact lives at `artifacts/second-brain-cutover-report.json`.

- *(open-brain-5qo)* **Agent knowledge workflows and daily review** — Agents can now use Open Brain as a full replacement for Obsidian capture and periodic reviews without adding a graphical note-taking surface.
  - New `daily_review` MCP tool returns date-bounded entries for a selected calendar day, source references from `metadata.url`, `metadata.source_ref`, `metadata.paperless_reference.document_id`, or `session_ref`, unresolved inbox captures for the same day, and counts by type. This is a base memory-scope operation (no evolution gate), analogous to `search` and `timeline`.
  - New `ob daily [DATE] [--project P]` CLI command exposes the same daily review to humans and operator scripts.
  - `weekly_briefing` extended with two new fields: `canonical_entities` (relevant canonical entities active in the briefing window) and `inbox_state` (inbox summary with total unresolved count and a representative sample).
  - Agent capture and inbox-review workflows documented in `docs/features/agent-knowledge-workflows.md`. No new capture surface — reuses `save_memory`, `capture_router`, and `set_capture_status` primitives.

- *(open-brain-jhg)* **Portable knowledge backup and restore** — New `ob export <bundle>`, `ob restore <bundle>`, and `ob verify <bundle>` commands create a vendor-neutral bundle for Open Brain memories, metadata, relationships, and Paperless references. Bundles include a versioned manifest, deterministic JSONL files, per-file SHA-256 hashes, explicit no-binary/no-credential assertions, id-preserving restore into empty stores, safe same-bundle reruns, and round-trip integrity reports covering content hashes, full-record hashes, relationship edge sets, and canonical entity ids.
- *(capture-inbox)* **Capture inbox triage** — `save_memory` calls that set `capture_status` are now first-class inbox items. A new `set_capture_status(memory_id, capture_status, lifecycle_status=None)` MCP tool transitions a capture through `inbox` → `processed` / `dismissed` without touching the existing knowledge-lifecycle `metadata.status` field unless `lifecycle_status` is explicitly passed. The `search` tool gains an optional `capture_status` filter (exact-match, independent of `metadata_filter`) applied inside the SQL ranking function so it correctly filters before candidate-ranking truncation. New CLI commands: `ob inbox` (list captures with `capture_status=inbox`) and `ob capture set-status` (transition a capture). Legacy memories without a `capture_status` key are excluded from inbox listings but remain fully searchable.
- *(open-brain-brt)* **Second Brain vault importer** — Deterministic bulk importer for historical Obsidian/Markdown vault notes via `python -m open_brain.second_brain_import <vault_path> [--apply] [--paperless-map <json>] [--output <report.json>]`.
  - Dry-run mode (default, no `--apply`) reports importable, duplicate, skipped, and unresolved items without any database writes.
  - Notes import idempotently: source path, filesystem timestamps, YAML frontmatter type metadata, and full content are preserved; re-running on an already-imported vault skips duplicates cleanly.
  - Obsidian wikilinks (`[[Target]]`) are resolved against the vault index and written as typed Open Brain relationships; unresolvable targets are listed in the reconciliation report.
  - Attachment references (embedded images, PDFs, office files) import as verified Paperless-ngx document references when a `--paperless-map` JSON mapping is supplied; unresolved attachments are reported and skipped without blocking the rest of the import.
  - The importer emits a machine-readable JSON reconciliation report (stdout + optional `--output` file) covering every note's disposition (`import`, `duplicate`, `skip`) and unresolved wikilink and attachment names.
  - New `references` relationship link type added to the typed-relationship vocabulary.
  - `ingest_status` data-layer query now accepts an optional `memory_type` filter for efficient duplicate detection by type.

### Fixed

- *(open-brain-li7d)* **Session-learning backlog analysis now survives transport loss and advances by cursor** — `ob learnings analyze` creates a durable run UUID before starting the bounded LLM work, returns quickly at the MCP layer, and persists completed or failed reports in `session_learning_analysis_runs`. `ob learnings show <run-id>` retrieves results after disconnects, `--detach` returns immediately, and caller-supplied run IDs are idempotent. An opaque composite cursor orders summaries by `(created_at, id)` without gaps across tied timestamps. Reports retain source-summary provenance and surface read-only lexical matches to existing learning memories without triggering recall side effects. PostgreSQL advisory locks prevent duplicate execution when workers race or a running ID is retried.

- *(open-brain-mkvw)* **Lifecycle pipeline is now idempotent and staging-only** — `run_lifecycle_pipeline` no longer invokes materialization actions that can write files, create beads, or archive memories. Triage proposals are reserved before classification and stored in a dedicated `memory_lifecycle_actions` ledger with a unique `(memory_id, policy_version)` key and explicit review states. `list_lifecycle_actions` and `set_lifecycle_action_state` expose a consumable human-review queue. Repeating the same policy run skips previously classified memories, dry runs remain read-only previews, and priority boosts have a 24-hour repeat guard.
- *(open-brain-p7ws)* **Lifecycle rollout and recovery semantics hardened** — Dry-runs now preview the full eligible scope, including previously staged memories, while remaining write-free. Incomplete or crashed owned reservations move to `failed` immediately, and the review state `resolved` replaces the misleading `applied` label. Operator documentation now requires preview → non-dry staging → queue inspection → trigger activation and identifies the 24-hour priority-boost throttle as an independent decay behavior. A real-PostgreSQL `asyncio.gather` test verifies overlapping runs stage exactly one proposal per memory.

- *(open-brain-ceb3)* **`save_memory` session-summary upsert no longer corrupts unrelated memory types** — The upsert lookup for `type='session_summary'` saves (both append and replace mode) now scopes its existing-row match by memory type and project, in addition to `session_ref`. Previously, appending a session summary could match *any* memory sharing the same `session_ref` — including a `learning` or `debrief` — and silently retitle it and concatenate content into it. Session summaries with the same `session_ref` and project still update idempotently in place; memories of other types or projects are never touched.

- *(open-brain-cd79)* **Second Brain cutover accepts an empty canonical-entity set when filtering works** — The `open_brain_capabilities` gate now verifies the canonical-entity filter query itself and reports its full result total. A successful zero-count query is green, while an unavailable, broken, or malformed query remains red.

- *(open-brain-bv5f)* **Second Brain cutover reconciliation now reaches a truthful green state** — Dry-run reconciliation mirrors apply-time content-hash deduplication across different source references, including duplicate bodies within one vault batch. External HTTP(S) web-clip images, including single-slash `https:/` references, no longer count as Paperless attachments, while local attachment failures and genuinely new content still keep the migration gate red.

- *(open-brain-9fo)* **Portable backup restore preserves Unicode line-separator content** — JSONL readers now split records strictly on LF, so U+2028, U+2029, and U+0085 inside valid JSON strings no longer fragment backup, migration, or transcript records. Portable export, restore, and round-trip verification regression coverage confirms the characters survive unchanged.

- *(open-brain-2w8)* **`ob export` and `ob verify` skip redundant migration battery** — Both read-only CLI commands now call `suppress_migrations()` before constructing `PostgresDataLayer()`, so they no longer run the full migration battery on each invocation. Write-capable paths (`ob restore`, `ob people enrich --apply`) retain the default migrating behavior unchanged.

- *(open-brain-y4b)* **Second Brain importer dry-run no longer writes to the database** — `get_pool()` previously fused connection-pool acquisition with the idempotent-but-data-mutating migration battery, causing every one-shot CLI invocation (including dry-run mode) to execute an `UPDATE memories ...` statement. The migration battery is now decoupled via `suppress_migrations()` (process-level opt-out) and an optional `run_migrations` parameter on `get_pool()`. The importer's dry-run path calls `suppress_migrations()` before any database access; `--apply` mode retains the default migrating behavior so writes never run against a stale schema. The MCP server startup path is unchanged.

- *(open-brain-ccd)* **Canonical entity protection** — Memories can now be marked as canonical entities via `metadata.canonical_entity=true` + `metadata.canonical_kind` (one of `person`, `project`, `organization`, `concept`). Protected canonical entities are immune to automated demotion, deletion, and merging by decay, compaction, refine, triage, and materialize/archive operations.
  - Read tools (`search`, `timeline`, `get_observations`, `search_by_concept`) now include a `canonical_entity: {id, kind}` identity object in the response payload for protected entities, enabling callers to detect canonical entities without inspecting raw metadata.
  - New MCP tool `approved_canonical_entity_update` provides the sanctioned maintenance path for protected entities: explicit updates and soft-archival are applied with a required `actor` and `note`, and every change is appended to an immutable `metadata.audit` trail. **Canonical entity protection** — Memories can now be marked as canonical entities via `metadata.canonical_entity=true` + `metadata.canonical_kind` (one of `person`, `project`, `organization`, `concept`). Protected canonical entities are immune to automated demotion, deletion, and merging by decay, compaction, refine, triage, and materialize/archive operations.
  - Read tools (`search`, `timeline`, `get_observations`, `search_by_concept`) now include a `canonical_entity: {id, kind}` identity object in the response payload for protected entities, enabling callers to detect canonical entities without inspecting raw metadata.
  - New MCP tool `approved_canonical_entity_update` provides the sanctioned maintenance path for protected entities: explicit updates and soft-archival are applied with a required `actor` and `note`, and every change is appended to an immutable `metadata.audit` trail.
- *(open-brain-hws)* **Canonical personal-knowledge vocabulary** — The capture router now classifies raw memories into six additional types beyond the original `decision`, `meeting`, `person_context`, `insight`, `event`, and `learning`: `project` (name, status, goals, next actions, repository, due date), `resource` (title, URL, source type, author, summary, published date), `concept` (name, domain, summary, related concepts), `journal` (entry date, mood, themes, reflection), `correspondence` (participants, channel, direction, subject, summary, occurred at, follow-up needed), and `prompt` (purpose, prompt text, target model, variables, constraints, last used). The canonical vocabulary is surfaced in the `save_memory` tool description so agents can use explicit types without guessing. Type aliases (`note`→`journal`, `email`→`correspondence`, `idea`→`concept`, etc.) are resolved before classification, so callers using informal names are silently normalized.
- *(open-brain-hws)* **Classified type persisted to the `type` column** — For raw captures (no caller-supplied `capture_template`), the classifier result is now written into the memory's `type` column so type-based retrieval, `stats()`, and the people machinery see the inferred type rather than finding it only in `metadata.capture_template`. `person_context` captures are intentionally excluded from this write to avoid auto-activating the people pipeline for incidental person mentions. An explicit caller-supplied `type` is never overwritten by a divergent classifier result.
- *(open-brain-amq)* **Paperless-ngx document references** — New `resolve_paperless_reference` MCP tool lets agents associate memories with Paperless-ngx documents and retrieve their metadata and retrieval URLs on demand. Only identity and provenance are stored in memory (title, MIME type, added date, download/preview/thumb URLs) — document binaries are never persisted. Missing or inaccessible references return an explicit, non-destructive status (`not_found`, `unauthorized`, `not_configured`, `transport_error`) rather than raising. Configured via two new optional environment variables: `PAPERLESS_BASE_URL` and `PAPERLESS_API_TOKEN`. A new `paperless_reference` domain-metadata schema is documented for use in `save_memory` / `update_memory` calls.
- *(open-brain-75l)* **Migration battery no longer leaves orphaned SQL function overloads** — `get_pool()`'s idempotent migration battery used `CREATE OR REPLACE FUNCTION` for `hybrid_search` and `decay_unused_priorities` without a preceding `DROP FUNCTION`. On databases still carrying a legacy signature of either function this produced a stale orphaned overload, causing an `is not unique` error on any subsequent `hybrid_search()` call. Fixed by adding `DROP FUNCTION IF EXISTS` for both the legacy and current signatures before each `CREATE OR REPLACE FUNCTION`, wrapped in `async with conn.transaction()` so concurrent connections never observe an undefined-function window during migration.
- *(open-brain-fhb)* **Integration test schema bootstrap** — A new `scripts/bootstrap_test_schema.sql` one-shot DDL script provisions a complete Postgres+pgvector schema (all tables, indexes, functions, and extensions) on any fresh empty database. The `integration_database_url` pytest fixture in `python/tests/conftest.py` applies this script automatically before integration tests run, so the `@pytest.mark.integration` tier (~27+ tests) is now fully runnable without manual schema authoring. See `python/tests/README.md` for the one-liner Docker + `psql` bootstrap workflow.

## [0.32.0] - 2026-06-15

### Bug Fixes

- *(capture-router)* Fix `JSONDecodeError: Unterminated string` in metadata classification. The capture call was capped at `max_tokens=512`, which truncated the JSON response mid-string for memories with larger per-template field sets; classification metadata was then silently dropped. Raised to 2048 and now enforce a complete object via `response_format={"type": "json_object"}`

### Features

- *(llm)* OpenRouter calls now support structured outputs (`response_format`) and provider routing for privacy. New config `OPENROUTER_DATA_COLLECTION` (default `deny` — routes only to zero-prompt-retention providers) and `OPENROUTER_PROVIDER_ORDER` (preferred provider slugs). Entity extraction uses a strict JSON schema; reasoning is disabled on these classification/extraction calls so thinking tokens cannot consume the output budget

## [0.31.0] - 2026-05-16

### Bug Fixes

- *(open-brain-3lr)* Address review findings iteration 1
- *(open-brain-3lr)* Address codex adversarial findings

### Features

- *(open-brain-di6)* **Skill fleet consolidation phase 4** — Removed `ob-smart-search`, `ob-smart-outline`, `ob-smart-unfold` skills along with the source scripts `hooks/scripts/smart_{search,outline,unfold}.py` and their test files. These were pure AST/tree-sitter code-intelligence tools with no functional relationship to open-brain memory — they were colocated for historical reasons because the scripts lived in this repo. Migrated to `cognovis-core` as one consolidated `code-navigator` skill (see `cognovis-core` bead `clc-9e9`); the three operations chain naturally (`smart_outline → smart_search → smart_unfold`) and share a single trigger surface, which collapses three system-prompt descriptions into one. README install table updated to reflect the new layout

### Features

- *(open-brain-3z2)* **Skill fleet consolidation phase 3** — Extracted open-brain memory status lifecycle conventions (status field taxonomy `open`/`materialized`/`discarded`/`archived`, companion fields like `materialized_to`/`discard_reason`, retrieval filter, `run_lifecycle_pipeline` invocation contract, MCP error message format, `update_memory` status-write patterns) into standard `standards/open-brain/memory-status-conventions.md`. Both `ob-triage` and `memory-heartbeat` now declare `requires_standards: [open-brain/cli-routing, open-brain/memory-status-conventions]` and reference the shared error message and update-patterns instead of duplicating them. Re-evaluated original merge plan: kept the two skills separate because they have fundamentally opposite UX models — `ob-triage` is human-in-loop with `AskUserQuestion` per action, `memory-heartbeat` is autonomous cron-driven and silent in QUIET mode. Merging would conflate manual-interactive and scheduled-silent into one skill. Both descriptions rewritten in two-contracts shape (use when / NOT for / boundary). `ob-triage` bumped 0.2.0 → 0.3.0; `memory-heartbeat` introduced version 0.2.0
- *(open-brain-e7t)* **Skill fleet consolidation phase 2** — Extracted shared open-brain memory write conventions (idempotency via `duplicate_of`, preview-before-save, summary format, capture-router contract, source attribution, pre-write duplicate check) into standard `standards/open-brain/memory-write-patterns.md`. Both `ob-migrate` and `ingest-content` now declare `requires_standards: [open-brain/cli-routing, open-brain/memory-write-patterns]` and inherit the patterns rather than duplicating them in each skill body. Re-evaluated original merge plan: kept the two skills separate because they share zero code path (JSONL/Markdown parsing vs URL extraction + content-type detection) and merging would push the body past the thin-shell rule. Fixes: dropped forbidden `model: sonnet` from `ingest-content` frontmatter (skills are harness-agnostic); removed BLOCKING extractable code finding from `ob-migrate`. Both descriptions rewritten in two-contracts shape (use when / NOT for / boundary)
- *(open-brain-rc9)* **Skill fleet consolidation phase 1** — Removed deprecated `learnings-pipeline` skill (functionality lives in `learning-extractor` agent + `/ob-triage`). Promoted `ob-cli` skill to Library standard `standards/open-brain/cli-routing.md`; the routing rule (CLI vs MCP) and subcommand reference now load on-demand via `requires_standards: [open-brain/cli-routing]` rather than occupying system prompt tokens for every session. Triggers (`ob search`, `ob save`, `open-brain memory`, etc.) are preserved in `standards/open-brain/_triggers.yml`
- *(wake-up-pack)* Drop "Decisions" bucket from wake-up pack output. Decision-typed memories were dominating SessionStart context with tactical, session-scoped calls that were not durable enough to justify their token cost. The classifier still recognises `type=decision` / `metadata.category=decision`, so existing memories are preserved — they are simply no longer surfaced at session start. Restoring the bucket later is a one-line `CATEGORY_ORDER` edit
- *(ob-triage)* Route promote to library marketplaces via `lib catalog match` and matching `*-forge` skill; drop CLAUDE.md/AGENTS.md as primary promote destinations (skill bumped 0.1.0 → 0.2.0)
- *(open-brain-3lr)* Green — implement people enrichment pipeline
- *(open-brain-3lr)* Add opt-in person enrichment pipeline for transcript mentions
- *(open-brain-3lr)* **Person enrichment** command for opt-in metadata lookup via SearXNG web search — lists candidates with name only, queries transcript context for disambiguation, displays org/role/profile URL with confidence scores and provenance snippets, and applies approved enrichments non-interactively with `--auto-apply --min-confidence` (hard floor 0.6)

### Miscellaneous

- Resolve committed `<<<<<<< Updated upstream` / `>>>>>>> Stashed changes` markers in CHANGELOG.md. Merged the two parallel unreleased blocks into one and folded the orphaned `[2026.04.31]` draft heading into the existing `[0.29.0]` release entry below (same date, same release)

## [0.29.0] - 2026-04-30

### Bug Fixes

- *(transcript-dedup)* Improve LLM-confirm prompt with PKM context
- *(merge-persons)* Add explicit type casts on jsonb_build_object params
- *(merge-persons)* Handle directory-style person records in --list

### Features

- *(merge-persons)* Add --list discovery mode + fix alias double-encoding

### Miscellaneous

- Resolve CHANGELOG merge conflict — merge 8yh and mx1 unreleased entries
- Bump version to 0.29.0

## [0.28.0] - 2026-04-30

### Bug Fixes

- *(open-brain-9rn)* Confirm partial person-name containment
- *(open-brain-8yh)* Address review findings iteration 1
- *(open-brain-8yh)* Address codex adversarial findings
- *(open-brain-mx1)* Address review findings iteration 1
- *(open-brain-mx1)* Address codex adversarial findings

### Features

- *(open-brain-8yh)* Green — one-shot person-merge CLI tool with full test suite
- *(open-brain-8yh)* One-shot person-merge tool for pre-existing duplicate pairs
- *(open-brain-mx1)* Green — wire llm_confirm callback in _resolve_person
- *(open-brain-mx1)* Wire llm_confirm callback in transcript _resolve_person
- *(open-brain-mx1)* Wire llm_confirm callback in transcript _resolve_person

### Miscellaneous

- *(open-brain-8yh)* Update changelog
- Merge CHANGELOG entries from concurrent beads (pre-merge mx1)
- *(open-brain-mx1)* Update changelog
- Bump version to 0.28.0

## [0.27.0] - 2026-04-30

### Bug Fixes

- *(open-brain-3bm)* Green — name-containment auto_merge for first-name/full-name dedup
- *(open-brain-3bm)* Address review findings iteration 1
- *(open-brain-3bm)* Address codex adversarial findings

### Miscellaneous

- *(open-brain-3bm)* Update changelog for person dedup name-variation fix
- *(open-brain-3bm)* Session close — person dedup name-variation fix
- Bump version to 0.27.0

## [2026.04.30] - 2026-04-30

### Bug Fixes

- *(open-brain-c5e)* Address review findings iteration 1
- *(open-brain-c5e)* Address codex adversarial findings
- *(open-brain-8i5)* Green — remove double-encoding of metadata JSONB params
- *(open-brain-8i5)* Address review findings iteration 1
- *(open-brain-8i5)* Address codex adversarial findings

### Features

- *(open-brain-c5e)* Green — direct-mode for ob ingest transcript --direct

### Miscellaneous

- *(open-brain-c5e)* Update changelog for direct-mode ob ingest transcript
- Stage CHANGELOG update for 8i5 (pre-merge)
- *(open-brain-8i5)* Update changelog for JSONB double-encoding fix
- *(open-brain-8i5)* Session close — JSONB metadata double-encoding fix

## [0.26.0] - 2026-04-29

### Features

- *(open-brain-57q)* Add ob ingest transcript CLI subcommand

### Miscellaneous

- *(open-brain-57q)* Update changelog for ob ingest transcript
- Bump version to 0.26.0

## [0.25.0] - 2026-04-29

### Bug Fixes

- *(open-brain-95v)* Add _ensure_metadata_column migration for memory_relationships

### Miscellaneous

- *(open-brain-95v)* Update changelog for metadata column migration
- Bump version to 0.25.0

## [2026.04.29] - 2026-04-29

### Bug Fixes

- *(open-brain-eip)* Address codex adversarial findings — compute duration_ms before error path to enable slow-WARNING on failed calls

### Documentation

- *(open-brain-eip)* Update CHANGELOG for granular logging in TranscriptIngestor + LLM extraction

### Features

- *(open-brain-eip)* Green — granular phase-boundary logging in TranscriptIngestor, extract.py, llm.py

### Miscellaneous

- Bump version to 0.25.0

### Testing

- *(open-brain-eip)* Red — granular logging tests for TranscriptIngestor, extract.py, llm.py

## [0.24.1] - 2026-04-29

### Bug Fixes

- *(open-brain-eip)* Address review findings iteration 1
- *(open-brain-eip)* Address codex adversarial findings
- *(open-brain-47f)* Drop legacy CHECK on relation_type to allow all VALID_LINK_TYPES

### Documentation

- *(open-brain-47f)* Update CHANGELOG for schema drift fix

### Features

- *(open-brain-eip)* Green — granular logging in TranscriptIngestor + LLM extraction
- *(open-brain-eip)* Granular logging in TranscriptIngestor + LLM extraction

### Miscellaneous

- Bump version to 0.24.1

### Testing

- *(open-brain-eip)* Red — granular logging tests for TranscriptIngestor + LLM

## [0.24.0] - 2026-04-29

### Bug Fixes

- *(compact)* Honour do_not_compact metadata flag in compaction and triage
- *(open-brain-bt9)* Address review findings iteration 1
- *(open-brain-bt9)* Address codex adversarial findings

### Documentation

- *(open-brain-bt9)* Update CHANGELOG for structured logging + MCP instrumentation

### Features

- *(open-brain-bt9)* Green — structured logging + MCP tool instrumentation

### Miscellaneous

- Bump version to 0.24.0

## [0.23.0] - 2026-04-25

### Bug Fixes

- *(open-brain-5ye)* Address review findings iteration 1
- *(open-brain-5ye)* Address codex adversarial findings

### Documentation

- *(open-brain-zdm)* Extend ADR-0001 with Helper Modules vs. Top-Level Adapters section
- *(open-brain-zdm)* Update CHANGELOG for ADR-0001 helper-vs-adapter documentation
- *(open-brain-5ye)* Update CHANGELOG for IMAPEmailIngestor Protocol compliance

### Features

- *(open-brain-5ye)* Green — IMAPEmailIngestor ADR-0001 protocol compliance

### Miscellaneous

- *(open-brain-5ye)* Session close — IMAPEmailIngestor ADR-0001 compliance
- Bump version to 0.23.0

## [0.22.3] - 2026-04-25

### Miscellaneous

- Bump version to 0.22.3

## [0.22.2] - 2026-04-25

### Bug Fixes

- *(open-brain-va9)* Pass run_id through ingest(); extract entry_id from TranscriptRef

### Miscellaneous

- *(open-brain-va9)* Register MacWhisperConnector in ADAPTERS — add name attr, Protocol methods, test
- *(open-brain-va9)* Register MacWhisperConnector in ADAPTERS per ADR-0001
- *(open-brain-va9)* Update changelog for MacWhisperConnector ADAPTERS registration
- *(open-brain-va9)* Register MacWhisperConnector in ADAPTERS per ADR-0001
- Bump version to 0.22.2

## [0.22.1] - 2026-04-25

### Bug Fixes

- *(open-brain-672)* Address review findings — dict[str,str] type, tautological assertion, docstring clarity

### Miscellaneous

- Bump version to 0.23.0
- Bump version to 0.22.1

## [2026.04.24] - 2026-04-25

### Miscellaneous

- Bump version to 0.22.0

## [0.21.1] - 2026-04-25

### Miscellaneous

- Bump version to 0.21.1

## [0.22.0] - 2026-04-25

### Bug Fixes

- *(open-brain-672)* Remove credentials() from Protocol (optional per ADR-0001), clarify registry note
- *(open-brain-672)* Correct register() docstring — registrations are not automatic
- *(open-brain-353)* Address review findings iteration 1
- *(open-brain-353)* Address codex adversarial findings
- *(open-brain-p6e)* Skip integration tests in CI environments

### Documentation

- *(open-brain-672)* Update changelog for Protocol reconciliation
- *(open-brain-353)* Add changelog entry for email ingest CLI/MCP tool

### Features

- *(open-brain-353)* Green — wire IMAPEmailIngestor into CLI + MCP tool
- *(open-brain-353)* Wire IMAPEmailIngestor into CLI and MCP tool

### Miscellaneous

- *(open-brain-bbt)* Upgrade Python dependencies — resolve pytest CVE-2025-71176
- Bump version to 0.22.0

### Refactoring

- *(open-brain-672)* Reconcile IngestAdapter Protocol with ADR-0001 and add ADAPTERS registry

### Testing

- *(open-brain-p6e)* Add real-device integration tests for MacWhisperConnector
- *(open-brain-p6e)* Add MacWhisperConnector integration tests with CI guards

## [2026.04.23] - 2026-04-25

### Bug Fixes

- *(open-brain-cr3.4)* Address review findings iteration 1
- *(open-brain-cr3.4)* Address codex adversarial findings

### Documentation

- *(open-brain-cr3.8)* Update changelog for ingest_transcript MCP tool release
- *(open-brain-cr3.4)* Pre-stage changelog entry for email IMAP ingestor
- *(open-brain-cr3.4)* Update changelog for email IMAP ingestor release

### Features

- *(open-brain-cr3.4)* Green — IMAPEmailIngestor with CommandRunner DI, idempotency, Haiku extraction

### Miscellaneous

- Bump version to 0.21.0

### Testing

- *(open-brain-cr3.4)* Red — email IMAP ingestor tests (all 7 ACs, 16 failing tests)

## [0.20.0] - 2026-04-25

### Miscellaneous

- *(open-brain-cr3.16)* Resolve CHANGELOG merge conflict after first merge from main
- Bump version to 0.20.0

## [0.19.0] - 2026-04-25

### Bug Fixes

- *(open-brain-cr3.8)* Unique source_ref + try/finally cleanup in e2e integration test
- *(open-brain-cr3.8)* Allow external run_id injection for safe integration test cleanup
- *(open-brain-cr3.16)* Address review findings iteration 1
- *(open-brain-cr3.16)* Address codex adversarial findings
- *(open-brain-cr3.11)* Address review findings iteration 1
- *(open-brain-cr3.11)* Address codex adversarial findings

### Features

- *(open-brain-cr3.8)* Expose ingest_transcript MCP tool + PoC e2e test + findings doc
- *(open-brain-cr3.16)* Green — ingest observability metrics
- *(open-brain-cr3.11)* Green — MacWhisperConnector with TDD (all ACs pass)

### Miscellaneous

- *(open-brain-cr3.16)* Update changelog for ingest observability metrics
- *(open-brain-cr3.11)* Update changelog for MacWhisper CLI + history connector release
- Bump version to 0.19.0

### Testing

- *(open-brain-cr3.11)* Red — MacWhisperConnector tests (all ACs)

## [0.17.1] - 2026-04-25

### Bug Fixes

- *(open-brain-cr3.17)* Replace Unicode box-drawing chars with pure ASCII in diagram

### Documentation

- *(open-brain-cr3.17)* Add people-aware-memory.md hub document
- *(open-brain-cr3.17)* Update changelog for people-aware-memory hub release

### Miscellaneous

- Bump version to 0.17.1

## [0.18.0] - 2026-04-24

### Miscellaneous

- *(open-brain-cr3.9)* Update changelog for people-aware queries release
- Bump version to 0.18.0

## [0.17.0] - 2026-04-24

### Bug Fixes

- *(cr3.13)* Address review findings iteration 1
- *(cr3.13)* Address codex adversarial findings
- *(cr3.13)* Address verification advisory items (skip guard + metadata is not None)

### Features

- *(cr3.13)* Green — ingest run IDs + delete-by-source rollback

### Miscellaneous

- *(open-brain-cr3.13)* Update changelog for ingest run IDs + delete-by-source rollback release
- Bump version to 0.17.0

## [0.16.0] - 2026-04-24

### Miscellaneous

- *(open-brain-cr3.3)* Update changelog for TranscriptIngestor release
- Bump version to 0.16.0

## [0.15.0] - 2026-04-24

### Bug Fixes

- *(open-brain-cr3.10)* Address review findings iteration 1
- *(open-brain-cr3.10)* Address codex adversarial findings
- *(open-brain-cr3.9)* Address review findings iteration 1
- *(open-brain-cr3.9)* Address codex adversarial findings
- *(open-brain-cr3.3)* Address review findings iteration 1
- *(open-brain-cr3.3)* Address codex adversarial findings
- *(cr3.12)* Address review findings iteration 1
- *(cr3.12)* Address codex adversarial findings — preserve existing aliases in normalize
- *(cr3.12)* Re-add --dry-run flag as documented alias for default mode (AK1 literal compliance)

### Features

- *(open-brain-cr3.10)* Green — typed-relationship API + backcompat migration
- *(open-brain-cr3.9)* Green — people_discussed_with, people_stale_contacts, people_mentions_window
- *(open-brain-cr3.9)* Add skill and docs for people-aware queries
- *(open-brain-cr3.3)* Green — TranscriptIngestor with full TDD suite
- *(cr3.12)* Green — person memory migration to people-v1 schema

### Miscellaneous

- Resolve CHANGELOG.md merge conflict — merge cr3.2 and main entries
- *(open-brain-cr3.10)* Update changelog for typed-relationship API release
- *(open-brain-cr3.9)* Update changelog for people-aware queries release
- *(open-brain-cr3.12)* Update changelog for person memory migration release
- Bump version to 0.15.0

## [0.14.0] - 2026-04-24

### Miscellaneous

- *(open-brain-cr3.15)* Update changelog
- Bump version to 0.14.0

## [0.13.2] - 2026-04-24

### Bug Fixes

- *(open-brain-cr3.14)* Address review findings iteration 1
- *(open-brain-cr3.14)* Address codex adversarial findings
- *(open-brain-cr3.2)* Address review findings iteration 1
- *(open-brain-cr3.2)* Address codex adversarial findings
- *(open-brain-cr3.1)* Correct docs inconsistency — schema count in prose vs code block
- *(open-brain-cr3.15)* Fix section numbering in ADR 0002 decision block
- *(open-brain-cr3.5)* Align Protocol Shape run_id signature with run_id Contract

### CI/CD

- Bump docker/* actions to Node 24 runtimes (#2)
- Ignore transient cache-export errors in docker-publish (#3)

### Documentation

- *(open-brain-cr3.1)* Add mention + interaction schema documentation
- *(open-brain-cr3.15)* Add ADR 0002 — credentials and privacy policy
- *(open-brain-cr3.5)* Add ADR-0001 ingest-adapter interface

### Features

- *(open-brain-cr3.14)* Add fixture pack — macwhisper transcripts, emails, people JSON
- *(open-brain-cr3.2)* Green — people dedup library with 3-stage scorer
- *(open-brain-cr3.1)* Green — add MentionMetadata + InteractionMetadata TypedDicts with validation

### Miscellaneous

- *(ci)* Bump actions to Node 24 runtimes (#1)
- *(open-brain-cr3.14)* Update changelog for fixture pack release
- *(open-brain-cr3.2)* Update changelog
- *(open-brain-cr3.1)* Update changelog
- *(open-brain-cr3.5)* Session close — update changelog
- Bump version to 0.13.2

## [2026.04.22] - 2026-04-22

### Bug Fixes

- *(open-brain-l5l)* Fix 3 regressions from Codex review
- *(open-brain-l5l)* Update provenance_check.py docstring to safe printf pattern

### Miscellaneous

- *(open-brain-l5l)* Update changelog

### Refactoring

- *(open-brain-l5l)* Extract memory-heartbeat inline code to plugin/scripts

## [0.13.1] - 2026-04-22

### Bug Fixes

- *(open-brain-pi9)* Add PEP 723 inline metadata to plugin scripts for tree-sitter dep

### Miscellaneous

- *(open-brain-pi9)* Update changelog
- Bump version to 0.13.1

## [0.13.0] - 2026-04-22

### Miscellaneous

- Bump version to 0.13.0

## [0.12.3] - 2026-04-22

### Bug Fixes

- *(open-brain-rxz)* Normalize index_id in content-hash dedup to match insert path

### Miscellaneous

- *(open-brain-rxz)* Update changelog
- Bump version to 0.12.3

## [0.12.2] - 2026-04-22

### Bug Fixes

- *(open-brain-g3z)* Address review findings — Go/Rust spec, cleanup dead code, type safety
- *(open-brain-2nr)* Replace local _importance_rank with interface.rank_importance

### Features

- *(open-brain-g3z)* Green — tree-sitter library integration for smart_* tools

### Miscellaneous

- *(open-brain-g3z)* Add tree-sitter-language-pack>=1.6.2 dependency
- *(open-brain-g3z)* Update changelog
- *(open-brain-2nr)* Update changelog
- Bump version to 0.12.2

## [0.12.1] - 2026-04-21

### Bug Fixes

- *(open-brain-7n0)* Guard materialize_archive against critical/high importance memories

### Miscellaneous

- *(open-brain-7n0)* Update changelog
- Bump version to 0.12.1

## [0.12.0] - 2026-04-21

### Miscellaneous

- Bump version to 0.12.0

## [0.11.0] - 2026-04-21

### Bug Fixes

- *(open-brain-9md)* Address review findings — batch recall decay, behavioral tests, last_decay_at in selects

### Documentation

- *(open-brain-9md)* Update architecture.md with importance-based decay mechanics and last_decay_at field

### Features

- *(open-brain-9md)* Importance-based memory decay with 24h race guard

### Miscellaneous

- Pre-merge CHANGELOG sync for open-brain-9md
- *(open-brain-9md)* Update changelog
- Bump version to 0.11.0

## [0.10.0] - 2026-04-21

### Bug Fixes

- *(open-brain-qrw)* Address review findings iteration 1
- *(open-brain-qrw)* Address codex adversarial findings
- *(open-brain-hhw)* Address review findings iteration 1

### Documentation

- *(open-brain-qrw)* Document dedup_mode=merge semantic deduplication in architecture.md

### Features

- *(open-brain-qrw)* Add auto-deduplication at store time (dedup_mode=merge)
- *(open-brain-hhw)* Green — wake_up.py + Memory.project_name + get_wake_up_memories (AK7/AK8/AK9/AK2)
- *(open-brain-hhw)* Green — get_wake_up_pack MCP tool + /api/wake_up_pack REST endpoint (AK1/AK5)
- *(open-brain-hhw)* Green — update context_inject.py to call /api/wake_up_pack (AK6)

### Miscellaneous

- *(open-brain-qrw)* Update changelog
- Pre-merge CHANGELOG sync for open-brain-hhw
- *(open-brain-hhw)* Remove unused rank_importance import
- *(open-brain-hhw)* Update changelog
- Bump version to 0.10.0

## [0.9.0] - 2026-04-21

### Bug Fixes

- *(open-brain-jpz)* Address review findings iteration 1

### Documentation

- *(open-brain-jpz)* Add importance axis to architecture.md memory fields table

### Features

- *(open-brain-jpz)* Green — importance contract & schema migration

### Miscellaneous

- *(open-brain-jpz)* Update changelog
- Update changelog
- Bump version to 0.9.0

### Testing

- *(open-brain-jpz)* Red — importance contract test suite

## [0.8.4] - 2026-04-21

### Miscellaneous

- Update changelog
- Bump version to 0.8.4

## [0.8.3] - 2026-04-21

### Miscellaneous

- Update changelog
- Bump version to 0.8.3

## [0.8.2] - 2026-04-21

### Miscellaneous

- *(open-brain-d8x)* AST-scan test for session_summary source allowlist
- *(open-brain-058)* Add source='worktree-session-summary' marker to session_summary writer
- *(open-brain-2co)* Bump cryptography, pygments, pyjwt, python-multipart to CVE-patched versions
- Bump version to 0.8.2

## [0.8.1] - 2026-04-21

### Miscellaneous

- *(open-brain-pfn)* Fleet-wide compact_memories run + decision doc
- Update changelog
- Bump version to 0.8.1

## [0.8.0] - 2026-04-21

### Miscellaneous

- Bump version to 0.8.0

## [0.7.1] - 2026-04-21

### Bug Fixes

- *(open-brain-v76)* Address review findings iteration 1

### Features

- *(open-brain-v76)* Green — transcript-based session-summary regeneration

### Miscellaneous

- *(open-brain-9j3)* Remove summarize.py from Stop+SubagentStop hooks, delete /api/summarize endpoint
- Update changelog
- Bump version to 0.7.1

### Testing

- *(open-brain-v76)* Red — transcript-based session-summary regeneration

## [0.7.0] - 2026-04-21

### Miscellaneous

- Update changelog
- Bump version to 0.7.0

## [0.6.0] - 2026-04-21

### Bug Fixes

- *(open-brain-52g)* Address review findings iteration 1
- *(open-brain-52g)* Address codex adversarial findings
- *(open-brain-d4n)* Address review findings iteration 1

### Documentation

- *(open-brain-d4n)* Update changelog

### Features

- *(open-brain-52g)* Green — compact_memories MCP tool
- *(open-brain-d4n)* Green — SessionEnd hook safety-net writer

### Miscellaneous

- Bump version to 0.6.0

## [0.5.2] - 2026-04-17

### Documentation

- Document production host (LXC116 on elysium) in CLAUDE.md

### Miscellaneous

- Update changelog
- Bump version to 0.5.2

### Refactoring

- *(llm)* Enable LLM_MODEL env var and add LLM_MODEL_CAPTURE tier

## [0.5.1] - 2026-04-17

### Bug Fixes

- *(open-brain-e0k)* Use POST /v1/embeddings for Voyage health check
- *(open-brain-e0k)* Add TTL cache to Voyage health check to limit quota burn
- *(open-brain-e0k)* Remove Voyage check from /health, keep live POST in doctor() only

### Documentation

- Add canonical schema doc for /api/worktree-session-summary

### Miscellaneous

- Update changelog
- Bump version to 0.5.1

## [0.5.0] - 2026-04-17

### Miscellaneous

- Update changelog
- Bump version to 0.5.0

## [0.4.0] - 2026-04-17

### Bug Fixes

- *(open-brain-9tt)* Address review findings iteration 1
- *(open-brain-9tt)* Address review findings iteration 2
- *(open-brain-9tt)* Worktree field relative to main repo root
- *(open-brain-x7s)* Address review findings iteration 1
- *(open-brain-x7s)* Prompt truncation and valid_turns guard for robustness
- *(open-brain-x7s)* Use head+tail truncation to preserve session outcome in prompt

### Documentation

- Update feature documentation for open-brain-9tt

### Features

- *(open-brain-9tt)* Green — worktree_turn_log hook (19/19 tests passing)
- *(open-brain-x7s)* Green — implement POST /api/worktree-session-summary

### Miscellaneous

- Update changelog
- Update changelog
- Bump version to 0.4.0

## [0.3.0] - 2026-04-11

### Features

- *(plugin)* Add ingest-content, learnings-pipeline, memory-heartbeat skills
- *(plugin)* Add sync-claude-memories Stop hook and standalone migration script

### Miscellaneous

- Bump version to 2026.04.21
- Update changelog
- Bump version to 2026.04.22
- *(plugin)* Sync version to CalVer 2026.04.22
- Switch to SemVer, set version 0.3.0

## [2026.04.21] - 2026-04-06

### Miscellaneous

- Bump version to 2026.04.20
- Update changelog

### Refactoring

- *(triage)* Rewrite triage_ccmem.py v2 with two-phase LLM classification

## [2026.04.20] - 2026-04-06

### Bug Fixes

- *(open-brain-0rd)* Address review findings iteration 1
- *(open-brain-0rd)* Address cmux review findings — server.py scope doc + no second LLM call in execute mode
- *(open-brain-0rd)* Remove dead dry_run param, unused TriageParams import, move Memory import out of loop

### Features

- *(open-brain-0rd)* Green — add session_ref: scope to triage_memories
- *(open-brain-0rd)* Add triage_ccmem.py script for session_ref:ccmem: triage

### Miscellaneous

- Bump version to 2026.04.19
- Update changelog

## [2026.04.19] - 2026-04-06

### Bug Fixes

- *(scripts)* Address review findings in migrate_claude_memories.py

### Miscellaneous

- Update changelog

## [2026.04.18] - 2026-04-06

### Bug Fixes

- *(open-brain-2jg)* Metadata_filter als Pre-Condition in hybrid_search SQL-Funktion
- *(open-brain-2jg)* Tighten metadata_filter test assertion — remove tautological or-clause
- *(open-brain-2jg)* Browse path metadata_filter uses @> containment like hybrid path

### Miscellaneous

- Bump version to 2026.04.17
- Update changelog
- Bump version to 2026.04.18

## [2026.04.17] - 2026-04-06

### Documentation

- Add url-based token auth feature documentation

### Features

- *(scripts)* Add Claude Code memory migration script

### Miscellaneous

- Bump version to 2026.04.16
- Update changelog

## [2026.04.16] - 2026-04-06

### Documentation

- Rewrite installation guide for pre-built image + URL token auth
- *(deploy)* Update compose comment to reflect CI image workflow

### Miscellaneous

- Bump version to 2026.04.15
- *(deploy)* Switch from op run to plain .env file for secrets
- *(deploy)* Pull pre-built image from GHCR instead of building on server
- Update changelog

### Security

- Harden codebase for public GHCR image

## [2026.04.15] - 2026-04-06

### Bug Fixes

- *(open-brain-pg4)* Address review findings iteration 1
- *(open-brain-pg4)* Address review findings iteration 2
- *(open-brain-pg4)* Address cmux review panel findings
- *(open-brain-pg4)* Address cmux review panel findings iteration 2

### Features

- *(open-brain-pg4)* Green — URL-based token auth (AK1-AK7)

### Miscellaneous

- Update changelog

## [2026.04.14] - 2026-04-06

### Bug Fixes

- *(open-brain-vro)* Address review findings iteration 1
- *(open-brain-vro)* Address review findings iteration 2

### Features

- *(open-brain-vro)* Green — deploy.sh health check exits with code 1 on failure
- *(open-brain-vro)* Green — add scripts/install-hooks.sh to install pytest pre-commit hook
- *(open-brain-vro)* Green — add nightly test runner script and Claude Code schedule trigger
- *(open-brain-vro)* Green — add post-deploy smoke checks for OAuth endpoints to deploy.sh

### Miscellaneous

- Update changelog
- Bump version to 2026.04.14

### Testing

- *(open-brain-vro)* Red — deploy.sh health check must exit on failure
- *(open-brain-vro)* Red — install-hooks.sh must exist and install pytest pre-commit hook
- *(open-brain-vro)* Red — nightly test runner script must exist and run full suite
- *(open-brain-vro)* Red — deploy.sh must have post-deploy smoke checks on API endpoints

## [2026.04.13] - 2026-04-06

### Miscellaneous

- Bump version to 2026.04.12
- Update changelog
- Bump version to 2026.04.13

## [2026.04.12] - 2026-04-06

### Bug Fixes

- *(open-brain-9o6)* Address review findings iteration 1
- *(open-brain-9o6)* Address review findings iteration 2 — patch asyncio.create_task in test_search
- *(open-brain-9o6)* Address review panel findings iter 1 — BIGSERIAL, logged_at index, rate-limit after guard, MAX=0 disables, race comment
- *(open-brain-m4t)* Address review findings iteration 1
- *(open-brain-m4t)* Address review findings iteration 2 — tuple types and precise exception in tests
- *(open-brain-m4t)* Address review panel findings — ScopeDeniedError, API key comment, remove redundant test, scope check assertion, docs error surface
- *(open-brain-m4t)* Address review panel findings iter 2 — ScopeDeniedError in docs code example

### Documentation

- Update feature documentation for open-brain-9o6
- Update feature documentation for open-brain-m4t — scope-gated tool pool

### Features

- *(open-brain-9o6)* Green — token budget: embed_with_usage, stats embedding metrics, daily guard, rate limit
- *(open-brain-m4t)* Green — scope-gated MCP tool list via ScopedFastMCP + ContextVar

### Miscellaneous

- Update changelog

### Testing

- *(open-brain-9o6)* Red — token budget: embed_with_usage, stats embedding metrics, daily guard, rate limit
- *(open-brain-m4t)* Red — scope-gated tool list and runtime enforcement

## [2026.04.11] - 2026-04-06

### Bug Fixes

- *(open-brain-qba)* Address review findings iteration 1
- *(open-brain-qba)* Address review findings iteration 2
- *(open-brain-qba)* Address review panel findings — fetchval side_effect, server_start_time None-safe, log level consistency, docs GET/POST
- *(open-brain-qba)* Address review panel findings iter 2 — docs log level, shared mock pool, rename test class, concurrency test

### Documentation

- Add health-and-diagnostics feature documentation for open-brain-qba

### Features

- *(open-brain-qba)* Green — enhanced /health + doctor MCP tool

### Miscellaneous

- Bump version to 2026.04.10
- Update changelog

### Testing

- *(open-brain-qba)* Red — health 503, doctor tool, version/uptime tests

## [2026.04.10] - 2026-04-03

### Bug Fixes

- *(open-brain-9h1)* Green — duplicate save skips enrichment + cross-project uses index_id
- *(open-brain-9h1)* Trust boundary docstring, parameterized dedup SQL, remove redundant import
- *(open-brain-9h1)* Address review findings iteration 1
- *(open-brain-9h1)* Save-first then LLM, None guard for index_id, assert no LLM on duplicate

### Miscellaneous

- Bump version to 2026.04.9
- Update changelog
- Update changelog

### Testing

- *(open-brain-9h1)* Red — duplicate save skips enrichment + cross-project uses index_id

## [2026.04.9] - 2026-04-03

### Miscellaneous

- Bump version to 2026.04.8
- Update changelog

## [2026.04.8] - 2026-04-03

### Bug Fixes

- *(open-brain-q9y)* Address review findings iteration 1
- *(open-brain-q9y)* Address review findings iteration 2
- *(open-brain-q9y)* Validation, dry_run comments, protected rename, test call_args
- *(open-brain-q9y)* Boost_threshold validation, recent_memories docstring, params validation test
- *(open-brain-dxd)* Address review findings iteration 1
- *(open-brain-dxd)* Address review findings iteration 2
- *(open-brain-dxd)* Address cmux review panel findings iteration 1

### Documentation

- Update feature documentation for open-brain-q9y
- Update feature documentation for open-brain-dxd

### Features

- *(open-brain-q9y)* Green — memory decay AK1-AK5 all passing
- *(open-brain-q9y)* Integrate decay_memories into run_lifecycle_pipeline
- *(open-brain-dxd)* Green — evolution engagement tracking + behavior proposals

### Miscellaneous

- Bump version to 2026.04.7
- Update changelog

### Testing

- *(open-brain-q9y)* Red — memory decay AK1-AK5 failing tests
- *(open-brain-dxd)* Red — evolution engagement tracking + behavior proposals

## [2026.04.7] - 2026-04-03

### Bug Fixes

- *(open-brain-jrq)* Address review findings iteration 1
- *(open-brain-jrq)* Address cmux review panel findings iteration 1

### Features

- *(open-brain-jrq)* Green — weekly briefing digest with all 6 AK

### Miscellaneous

- Bump version to 2026.04.6
- *(open-brain-jrq)* Remove unused field import
- Update changelog

### Refactoring

- Address 7 code review findings from wave 2-3 review

### Testing

- *(open-brain-jrq)* Red — weekly briefing all 6 acceptance criteria

## [2026.04.6] - 2026-04-03

### Miscellaneous

- Bump version to 2026.04.5
- Update changelog

## [2026.04.5] - 2026-04-03

### Bug Fixes

- *(open-brain-3u2)* Address review findings iteration 1
- *(open-brain-3u2)* Address review findings iteration 2
- *(open-brain-3u2)* Address cmux review findings — rename TestCaptureRouterSkillFormat, error-branch test, remove dead blank-line check, document Markdown parsing approach
- *(open-brain-17x)* Address review findings iteration 1
- *(open-brain-17x)* Rename type→memory_type in validate_domain_metadata signature
- *(open-brain-17x)* Update docs to reflect memory_type rename in validate_domain_metadata

### Documentation

- Add periodic learnings extraction feature documentation
- Update feature documentation for open-brain-3u2
- Update feature documentation for open-brain-17x

### Features

- *(open-brain-3u2)* Green — ob-migrate skill with interactive+batch+idempotency
- *(open-brain-17x)* Green — domain TypedDicts, validate_domain_metadata, save_memory warnings

### Miscellaneous

- Bump version to 2026.04.4
- Update changelog

### Testing

- *(open-brain-3u2)* Red — ob-migrate skill format, batch mode parsing, and idempotency
- *(open-brain-17x)* Red — domain schema validation and TypedDict tests

## [2026.04.4] - 2026-04-03

### Miscellaneous

- Bump version to 2026.04.3
- Update changelog

## [2026.04.2] - 2026-04-03

### Bug Fixes

- *(open-brain-dg9)* Address review findings iteration 1
- *(open-brain-dg9)* Address cmux review findings — remove redundant guard, add cross-ref comments, document deferred integ tests
- *(open-brain-dg9)* Remove unused imports (logging, timedelta, logger)
- *(open-brain-qt9)* Address review findings iteration 1
- *(open-brain-qt9)* Address review findings iteration 2 — explicit None check + remove duplicate bypass logic
- *(open-brain-qt9)* Address review findings iteration 3 — bypass guard, text truncation, return type, realistic test mocks, new edge case tests
- *(open-brain-90p)* Address review findings iteration 1
- *(open-brain-90p)* Address review findings iteration 2
- *(open-brain-90p)* Address review panel findings iteration 1
- *(open-brain-90p)* Address review panel findings iteration 2

### Documentation

- Update feature documentation for open-brain-qt9 capture router
- Update feature documentation for open-brain-90p entity extraction

### Features

- *(open-brain-dg9)* Green — learnings state helper and periodic dedup tests
- *(open-brain-qt9)* Green — capture router with LLM classification + concurrent save integration
- *(open-brain-90p)* Green — entity extraction on save_memory via Haiku

### Miscellaneous

- Bump version to 2026.04.1
- Update changelog
- Update changelog
- Bump version to 2026.04.2

### Testing

- *(open-brain-dg9)* Red — periodic learnings state and dedup tests
- *(open-brain-qt9)* Red — capture router classification + server integration tests
- *(open-brain-90p)* Red — entity extraction tests for all 6 acceptance criteria

## [2026.04.1] - 2026-04-03

### Bug Fixes

- *(open-brain-z8p)* Update test mock for dedup fetchrow sequence

### Miscellaneous

- Update changelog

## [2026.04.0] - 2026-04-03

### Bug Fixes

- *(open-brain-z8p)* Address review findings iteration 1
- *(open-brain-z8p)* Add @pytest.mark.asyncio to integration test
- *(open-brain-z8p)* Address review findings iteration 1
- *(open-brain-z8p)* Remove unused HASH_B constant
- *(open-brain-3qa)* Register JSONB codec + robust metadata parsing in _row_to_memory
- *(open-brain-3qa)* Register JSONB codec + robust metadata parsing in _row_to_memory
- *(open-brain-3qa)* Remove unused import json in test_metadata_from_json_string

### Features

- *(api)* /api/context since parameter für Session-Delta Filtering
- *(open-brain-z8p)* Green — content-hash dedup on save_memory

### Miscellaneous

- *(changelog)* Update for v2026.03.26
- *(changelog)* Update for v2026.04.03
- Bump version to 2026.04.0

### Testing

- *(open-brain-z8p)* Red — TestContentHashDedup (7 tests for content hash dedup)
- *(open-brain-3qa)* Red — metadata_from_json_string fails for str input
- *(open-brain-3qa)* Red — metadata_from_json_string fails for str input

## [2026.03.26] - 2026-03-12

### Features

- *(cli)* Add ob CLI wrapper for open-brain MCP tools

## [2026.03.25] - 2026-03-12

### Miscellaneous

- *(deps)* Bun update — fix express-rate-limit high vuln, hono moderate vuln
- *(changelog)* Update for v2026.03.25

## [2026.03.24] - 2026-03-12

### Bug Fixes

- *(deploy)* Mount users.json into container for multi-user auth

### Miscellaneous

- *(changelog)* Update for v2026.03.24

## [2026.03.23] - 2026-03-12

### Bug Fixes

- *(auth)* Use hmac.compare_digest for constant-time password comparison, eliminate redundant verify_token call
- *(search)* Pre-constrain author filter in hybrid_search DB function

### Features

- *(auth)* Multi-user support with shared memory and user attribution
- *(auth)* Replace USERS env var with users.json file for multi-user auth
- *(auth)* Bcrypt hashing for users.json passwords

### Miscellaneous

- *(changelog)* Update for v2026.03.22
- *(changelog)* Update for v2026.03.23

## [2026.03.22] - 2026-03-12

### Bug Fixes

- *(triage)* Nuanced learning classification prompt
- *(triage)* Exclude materialized/discarded memories from triage queries
- *(tests)* Update context endpoint tests to match search-based implementation

### Features

- *(context)* Narrative summary instead of raw table for session startup

### Miscellaneous

- *(oss)* Prepare repository for public release

## [2026.03.21] - 2026-03-12

### Bug Fixes

- *(tests)* Update minimal_entry test to expect content-hash session_ref
- *(triage)* Fix LLM classification — increase max_tokens and handle string IDs

### Miscellaneous

- *(changelog)* Update for v2026.03.21

## [2026.03.20] - 2026-03-12

### Bug Fixes

- *(scripts)* Improve migrate_learnings.py idempotency for non-lrn prefixed IDs

### Features

- *(plugin)* Add ob-smart-explore skills (search/outline/unfold)

### Miscellaneous

- *(changelog)* Update for v2026.03.19
- *(changelog)* Update for v2026.03.19

## [2026.03.19] - 2026-03-12

### Bug Fixes

- *(plugin)* Remove duplicate hooks reference from plugin.json

### Documentation

- *(ob-triage)* Document learning lifecycle in SKILL.md

### Features

- *(data-layer)* Add metadata parameter to save_memory, update_memory, and search
- *(ob-triage)* Add status tracking after promote/discard actions
- *(scripts)* Add migrate_learnings.py with complete JSONL→open-brain field mapping

### Miscellaneous

- *(changelog)* Update for v2026.03.18

## [2026.03.18] - 2026-03-12

### Features

- *(api)* Add /api/session-capture endpoint for auto-capture hooks

### Miscellaneous

- Add .gitleaksignore for test JWT secret false positive

## [2026.03.17] - 2026-03-12

### Miscellaneous

- *(beads)* Research yju — AST feature spec for ob-smart-explore

## [2026.03.16] - 2026-03-10

### Features

- *(plugin)* Add ob-triage skill with HITL convention
- *(plugin)* Ob-triage uses AskUserQuestion for HITL decisions

### Miscellaneous

- *(changelog)* Update for v2026.03.16

## [2026.03.15] - 2026-03-10

### Features

- *(triage)* Add memory lifecycle triage and materialization pipeline

### Miscellaneous

- *(changelog)* Update for v2026.03.15

## [2026.03.14] - 2026-03-10

### Bug Fixes

- *(api)* Move delete_memories into PostgresDataLayer class

### Features

- *(refine)* Drop merge actions with similarity < 0.4 as false positives
- *(ci)* Publish Docker image to ghcr.io/sussdorff/open-brain

### Miscellaneous

- *(changelog)* Update for v2026.03.13
- *(deps)* Update legacy TS deps to latest (audit fix attempt)
- *(changelog)* Update for next release

## [2026.03.13] - 2026-03-10

### Bug Fixes

- *(plugin)* Remove PostToolUse hook — only keep session/agent summaries
- *(refine)* Propagate similarity + skip_llm_merge to output actions
- *(refine)* Compute pairwise similarity on-demand for LLM merge groups

### Features

- *(api)* Add DELETE /api/memories endpoint for bulk memory cleanup

### Performance

- *(refine)* Parallelize merge actions + skip LLM merge for high-similarity duplicates

## [2026.03.12] - 2026-03-10

### Features

- *(plugin)* Add marketplace.json for Claude Code plugin distribution

### Miscellaneous

- *(changelog)* Update for v2026.03.11

## [2026.03.11] - 2026-03-10

### Features

- *(reranker)* Add Voyage Rerank-2.5 second-pass reranker

### Miscellaneous

- *(changelog)* Update for Voyage Rerank-2.5 feature

## [2026.03.10] - 2026-03-10

### Bug Fixes

- *(deploy)* Load OP service account token from /etc/op-service-account-token

### Features

- *(deploy)* Migrate to Docker Compose on services (LXC 116)

### Miscellaneous

- *(changelog)* Update for Docker Compose deployment

## [2026.03.9] - 2026-03-10

### Features

- *(plugin)* Add Claude Code plugin for automatic memory capture

### Miscellaneous

- Add __pycache__ and *.pyc to .gitignore
- *(changelog)* Update for next release

## [2026.03.8] - 2026-03-09

### Features

- Add Docker setup, CI, and README for public release

### Miscellaneous

- *(changelog)* Update for v2026.03.8

## [2026.03.7] - 2026-03-09

### Bug Fixes

- Add missing columns to duplicates query in refine_memories
- Four refine_memories improvements
- Instruct LLM to use each memory ID in at most one action
- Batch large memory sets for LLM analysis + robust JSON parsing
- Filter empty-ID actions from refine_memories response
- Raise priority floor from 0.01 to 0.05 to prevent infinite demotion

### Documentation

- *(memory)* Clarify content vs narrative field semantics

### Features

- LLM-powered merge in refine_memories combines content before deleting
- *(memory)* Add session_ref field + upsert for session_summary type
- *(memory)* Add is_test flag to save_memory to prevent test artifact persistence

### Miscellaneous

- Add MCP reconnect reminder to deploy script output
- *(changelog)* Update for v2026.03.7

## [2026.03.6] - 2026-03-09

### Bug Fixes

- Timeline anchor mode passed orphaned param to asyncpg query

### Features

- Add OAuth protected resource metadata (RFC 9728) for Claude.ai MCP discovery

### Miscellaneous

- Bump version to v2026.03.5
- Sync uv.lock
- Update changelog for v2026.03.6

## [2026.03.5] - 2026-03-09

### Bug Fixes

- Add uv to PATH in deploy script
- Parse ISO date strings to datetime for asyncpg compatibility
- Handle metadata as string in _row_to_memory

### Features

- Search browse mode, timeline date window, type taxonomy, tool guidance

## [2026.03.4] - 2026-03-09

### Documentation

- Update CLAUDE.md with deployment runbook

### Features

- Add update_memory MCP tool and deploy scripts

### Miscellaneous

- Bump version to v2026.03.4

## [2026.03.3] - 2026-03-08

### Features

- Add /health endpoint to Python MCP server

### Miscellaneous

- Bump version to v2026.03.3

### Refactoring

- Remove legacy TypeScript server, add delta-migration script

## [2026.03.2] - 2026-03-05

### Features

- *(migration)* SQLite→Postgres migration for real claude-mem schema
- Python MCP server port with TDD

### Miscellaneous

- Add .gitignore for python directory
- Remove cached pycache files
- Update CHANGELOG.md
- Bump version to v2026.03.2

## [2026.03.1] - 2026-03-05

### Features

- Configurable embedding + LLM provider (Anthropic/OpenRouter)
- Align schema + queries with plan

### Miscellaneous

- Update CHANGELOG.md

## [2026.03.0] - 2026-03-05

### Features

- Copy MCP server code and create schema migrations (Phase 1)
- Voyage-4 embeddings + hybrid search integration (Phase 3)
- SQLite migration + prune scripts (Phase 3b)
- Auto-linking + priority decay + usage logging (Phase 4a)
- Refine_memories MCP tool with Haiku analysis (Phase 4b)

### Miscellaneous

- Add cliff.toml + generate initial CHANGELOG
- Tag v2026.03.0

### Init

- Scaffold open-brain repo with TypeScript + MCP server structure
