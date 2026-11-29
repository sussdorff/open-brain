# Architecture

open-brain is an MCP (Model Context Protocol) server that gives AI assistants persistent, searchable memory across sessions and projects.

## System Overview

```
┌─────────────────────────────────────────────────────────┐
│                    AI Assistant                          │
│              (Claude Code, IDE, etc.)                    │
└──────────────┬──────────────────────┬───────────────────┘
               │ MCP Tools            │ Plugin Hooks
               │ (search, save, ...)  │ (auto-capture)
               ▼                      ▼
┌─────────────────────────────────────────────────────────┐
│                   open-brain Server                      │
│                                                         │
│  ┌──────────┐  ┌──────────┐  ┌───────────┐             │
│  │ MCP API  │  │ REST API │  │   OAuth   │             │
│  │ (tools)  │  │ (hooks)  │  │   2.1     │             │
│  └────┬─────┘  └────┬─────┘  └───────────┘             │
│       │              │                                   │
│  ┌────▼──────────────▼─────┐  ┌───────────────────┐    │
│  │     Data Layer          │  │   LLM Provider    │    │
│  │  (search, CRUD, embed)  │◄─┤ (Anthropic/       │    │
│  │                         │  │  OpenRouter)       │    │
│  └────────────┬────────────┘  └───────────────────┘    │
│               │                                         │
└───────────────┼─────────────────────────────────────────┘
                │
                ▼
┌─────────────────────────────────────────────────────────┐
│              Postgres 17 + pgvector                      │
│                                                         │
│  ┌──────────┐  ┌──────────┐  ┌───────────────────┐     │
│  │ memories │  │ sessions │  │ memory_usage_log  │     │
│  │ (+ FTS)  │  │          │  │ (priority decay)  │     │
│  │ (+ vec)  │  │          │  │                   │     │
│  └──────────┘  └──────────┘  └───────────────────┘     │
│                                                         │
│  Voyage-4 embeddings (1024 dim) stored in pgvector      │
│  Full-text search via tsvector + GIN index              │
└─────────────────────────────────────────────────────────┘
```

## Hybrid Search

open-brain uses **Reciprocal Rank Fusion (RRF)** to combine two independent ranking systems into a single result set:

```
┌────────────┐     ┌──────────────┐
│  User      │     │  Voyage-4    │
│  Query     │────►│  Embedding   │
└─────┬──────┘     └──────┬───────┘
      │                   │
      ▼                   ▼
┌──────────────┐   ┌──────────────┐
│  Full-Text   │   │   Vector     │
│  Search      │   │   Search     │
│  (tsvector)  │   │  (pgvector)  │
│              │   │  cosine sim  │
└──────┬───────┘   └──────┬───────┘
       │ rank_fts         │ rank_vec
       ▼                  ▼
┌─────────────────────────────────┐
│    Reciprocal Rank Fusion       │
│                                 │
│  score = 1/(k + rank_fts)      │
│        + 1/(k + rank_vec)      │
│                                 │
│  k = 60 (default)              │
└────────────┬────────────────────┘
             │
             ▼
┌─────────────────────────────────┐
│   Optional: Voyage Rerank-2.5   │
│   (second-pass reranking)       │
└────────────┬────────────────────┘
             │
             ▼
         Results
```

**Why RRF?** It balances keyword precision (FTS catches exact terms) with semantic understanding (vectors catch meaning). A query like "how does billing work" finds both documents containing "billing" and documents about "claims processing" or "invoicing."

## Memory Lifecycle

Memories flow through a defined lifecycle from creation to long-term storage:

```
  Save                    Embed                    Search
  ─────►  ┌──────────┐  ─────►  ┌──────────┐  ◄─────  queries
          │  memory   │         │ embedding │
          │ + capture │         │ + links   │
          │ + meta    │         │ + entities│
          │ +entities │         │           │
          └──────────┘         └──────────┘
                                     │
                    ┌────────────────┘
                    ▼
              ┌──────────┐     Automatic consolidation
   Refine ──►│  merge    │     (find duplicates, merge
              │  promote  │      similar, adjust priority)
              │  demote   │
              └──────────┘
                    │
                    ▼
              ┌──────────┐     Priority adjustment based on access patterns
   Decay ───►│ reduce    │     (unaccessed memories decay,
              │ priorities│     frequently accessed get boosted)
              │ boost     │
              └──────────┘
                    │
                    ▼
              ┌──────────┐     Human-in-the-loop review
  Triage ───►│ classify  │     (keep, merge, promote,
              │ recommend │      scaffold, archive)
              └──────────┘
                    │
                    ▼
              ┌───────────────┐  Writes no file:
 Materialize─►│ promote       │  - Handoff: reviewed repository PR,
              │   handoff     │    authority via memory-promotion.v1
              │ issue handoff │  - Hosted issue (caller runs ccore tracker)
              │ archive       │  - Priority set to 0.1
              └───────────────┘
```

### Stage Details

| Stage | Tool | Mode | Description |
|-------|------|------|-------------|
| **Save** | `save_memory` | Auto/Manual | Store observation with metadata. Auto-embeds async. **Capture Router** applies templates concurrently. Auto-extracts entities (people, orgs, tech, locations, dates). Optional `dedup_mode="merge"` enables semantic deduplication via vector similarity (see Deduplication section). |
| **Embed** | (internal) | Automatic | Voyage-4 embedding + auto-link to similar memories (cosine > 0.65). |
| **Search** | `search`, `timeline`, `get_observations` | On demand | 3-step funnel: search → context → details. Minimizes token usage. |
| **Refine** | `refine_memories` | Automatic | LLM finds duplicates, merges similar, adjusts priority. Rule-based. |
| **Decay** | `decay_memories` / `run_lifecycle_pipeline` (Step 0) | Automatic | Reduce priority of stale memories using importance-class multipliers (critical=no decay, high=0.5×, medium=1.0×, low=2.0×). Access-count damping: effective rate ÷ (1 + access_count × 0.1). Boost frequently accessed memories. Recall-triggered decay fires on `search()` if `last_decay_at` > 24 h. Critical/high memories protected from pruning. |
| **Triage** | `triage_memories` / `run_lifecycle_pipeline` | Staging-only | LLM classifies eligible memories and stores one proposal per `(memory_id, policy_version)`. Repeated non-dry runs skip memories already classified by the active policy; failed classifications are re-reserved with a new ownership token. Dry runs re-preview the full eligible scope without writing or populating the queue. Incomplete owned reservations fail immediately. `list_lifecycle_actions` and `set_lifecycle_action_state` expose review outcomes without executing proposals. |
| **Materialize** | `materialize_memories` | Semi-auto | Executes approved triage actions without writing host files: `promote` and `scaffold` return handoffs (a reviewed repository pull request or the `memory-promotion.v1` ledger; a hosted issue via `ccore tracker create`), `archive` sets priority to 0.1, `merge` delegates to `refine_memories`, `keep` is a no-op. `metadata.materialize_path` is ignored. |

## Capture Router

The **Capture Router** is an LLM-based classification layer that runs during the **Save** stage. It classifies incoming memory text into domain-specific templates and automatically extracts structured fields—all transparently to the caller.

### How It Works

When `save_memory` is called:

1. **Classify concurrently**: An async LLM task classifies the raw text while the memory is being saved and embedded
2. **Apply template**: Based on the classification, specific structured fields are extracted (e.g., decision fields, meeting attendees)
3. **Merge metadata**: Extracted fields are merged into the memory's metadata and persisted

The classification happens concurrently with save/embed, adding <200ms latency overhead in typical cases.

### Capture Templates

| Template | Trigger | Extracted Fields |
|----------|---------|------------------|
| **decision** | Decision language ("decided", "chosen", "select") | what, context, owner, alternatives, rationale |
| **meeting** | Attendee/meeting keywords | attendees, topic, key_points, action_items |
| **person_context** | References to specific people | person, relationship, detail |
| **insight** | Realization or learning discovery | realization, trigger, domain |
| **event** | Date or event-based entries | what, when, who, where, recurrence |
| **learning** | Feedback or skill-related entries | feedback_type, scope, affected_skills |
| **observation** | Default fallback | (no special fields) |

### Bypass Conditions

Classification is **skipped** (template not applied) when:

- Caller provides `metadata.capture_template` explicitly (pre-structured data is preserved)
- Memory type is `session_summary` (treated as observation)

This ensures that pre-structured metadata and session summaries are not overwritten.

## Authentication Flow

open-brain implements OAuth 2.1 with PKCE for secure client authentication:

```
┌──────────┐                           ┌──────────────┐
│  Client   │  1. GET /authorize        │  open-brain  │
│  (Claude  │ ────────────────────────► │  Server      │
│   Code)   │                           │              │
│           │  2. Login form            │              │
│           │ ◄──────────────────────── │              │
│           │                           │              │
│           │  3. POST /authorize       │              │
│           │     (user + pass + PKCE)  │              │
│           │ ────────────────────────► │              │
│           │                           │              │
│           │  4. Authorization code    │              │
│           │ ◄──────────────────────── │              │
│           │                           │              │
│           │  5. POST /token           │              │
│           │     (code + verifier)     │              │
│           │ ────────────────────────► │              │
│           │                           │              │
│           │  6. Access + Refresh      │              │
│           │     tokens (JWT)          │              │
│           │ ◄──────────────────────── │              │
│           │                           │              │
│           │  7. MCP calls with        │              │
│           │     Bearer token          │              │
│           │ ────────────────────────► │              │
└──────────┘                           └──────────────┘
```

The token endpoint validates the PKCE-S256 verifier and requires the redirect
URI to exactly match the client registration. Refresh tokens are bound to their
client and rotated when used.

The `ob` CLI performs discovery and dynamic client registration through
`ob auth login`, receives the authorization response on an ephemeral
`127.0.0.1` callback, and stores its OAuth session under the XDG configuration
directory with mode `0600`. It refreshes tokens automatically and retries a
request after `401` at most once. Redacted state is available through
`ob auth status`; `ob auth logout` revokes and deletes only the OAuth session.

Clients can also authenticate via API key (`x-api-key` header) for hook/automation use cases.

Dynamic client registration is supported via the `/register` endpoint (RFC 7591).

### Scope-Gated Tool Access

OAuth tokens include scopes that determine which MCP tools are available:

- **`memory` scope** — Core memory operations (search, save, timeline, etc.)
- **`evolution` scope** — Self-improvement loop tools (briefing analysis, suggestions, approvals)
- **`admin` scope** — Administrative tools such as `promote_memory_authority` (also requires `PROMOTION_ADMIN_USERS` membership; API keys and URL tokens never receive it; see `docs/standards/memory-promotion.md`)

The MCP server implements two-layer scope enforcement:

1. **Tool List Filtering** — `/tools/list` returns only tools visible to the client's scopes
2. **Runtime Guards** — Individual tools check scope at invocation time (defense-in-depth)

The server runs on MCP Python SDK v2. Requests using MCP `2026-07-28` are handled as stateless, self-contained requests and do not receive an `Mcp-Session-Id`. The same Streamable HTTP endpoint retains the SDK's handshake-era compatibility for supported 2025 protocol revisions; application state remains explicit in PostgreSQL or ordinary tool arguments rather than protocol sessions.

Unauthenticated requests (no Bearer token) receive HTTP 401 before reaching MCP. See [Tool Pool Assembly](./features/tool-pool-assembly.md) for detailed scope-gating architecture.

## Learnings Extraction

open-brain extracts learnings (structured feedback patterns) from conversation histories in two modes:

### Manual Session-Summary Analysis

The recommended backlog-cleanup entrypoint is the source-memory-neutral
`ob learnings analyze` command. It classifies claims as durable learnings,
concrete work, decisions, standard or skill candidates, duplicate doctrine, or
noise before clustering. Only causally complete learnings enter clustering. Each
bounded run is persisted as operational provenance and can advance through older
summaries with an exclusive composite cursor; source memories remain unchanged.
An explicit `ob learnings review` command
can append one of four cluster-level classifications to a dedicated audit ledger.
That write is keyed to the exact supporting source-memory set and does not mutate
the source memories, retrieval priority, lifecycle state, or governance artifacts.
The write requires an OAuth user identity. Reviewed clusters remain visible in a
separate report queue; ambiguous duplicate source-set keys and canonical-learning
drift fail open into active review. See
[Manual Session Learning Analysis](./features/session-learning-analysis.md).

This command does not enable the periodic or session-close extraction triggers
described below. Scheduler activation remains a separate rollout decision.

### Session-Close Extraction

Triggered at the end of a Claude Code session:
- Analyzes current session conversation only
- Blocks session close until extraction completes
- Saves to open-brain with session-specific metadata

### Periodic Extraction (Every 4 Hours)

> Retired: the `memory-heartbeat` skill that triggered this was dropped
> (cognovis/library#2034, ADR-0052 there); nothing schedules this extraction now.
> This section records how it worked.

Triggered automatically during work hours via the `memory-heartbeat` skill:
- Runs on 4-hour interval (Mon–Fri, 6 AM–5 PM)
- Processes all projects asynchronously (non-blocking)
- Rate-limited via `~/.claude/learnings/processing-state.json`

```
┌──────────────────────────────────┐
│   memory-heartbeat (work hours)  │
│                                  │
│  1. Run lifecycle pipeline        │
│  2. Check: is 4h extraction due? │
│     └─ Load last_learnings_run   │
│     └─ Compute elapsed time      │
│  3. If due:                      │
│     └─ Spawn learning-extractor  │
│        (scope=all-projects)      │
│     └─ Update last_learnings_run │
└──────────────────────────────────┘
```

### Deduplication

#### Content-Hash Deduplication (default)

Both extraction modes use **content-hash deduplication** (SHA-256 of normalized content) to prevent duplicate learnings. When a duplicate is detected within the 30-day dedup window, the response surfaces `duplicate_of: <id>` to indicate the canonical row. This is the default behavior and requires no special parameters.

See [Periodic Learnings Extraction](./features/periodic-learnings-extraction.md) for detailed documentation.

#### Caller-Provided Short-Circuit

If the caller explicitly passes `duplicate_of=<id>` in `save_memory` parameters, the call returns immediately with `id=<id>` and no DB access. This takes precedence over all other dedup modes and upsert paths.

#### Semantic Deduplication (opt-in)

`save_memory` supports an optional `dedup_mode` parameter (`"skip"` | `"merge"`, default `"skip"`):

- **`dedup_mode="skip"`** — identical to the default content-hash path. No vector search, no mutation.
- **`dedup_mode="merge"`** — runs a vector similarity search (Voyage-4 embeddings, cosine similarity) scoped to the same `index_id` and dedup window (30 days). If the best match has similarity ≥ `DEDUP_THRESHOLD` (default 0.85, config-driven), the call **merges into the existing row** rather than inserting a new one.

**Merge rules (when a hit is found):**

| Field | Merge policy |
|-------|--------------|
| `id` | Existing row id is returned (no new row) |
| `importance` | Higher rank wins via `rank_importance()` (critical=3, high=2, medium=1, low=0) |
| `updated_at` | Set to `NOW()` |
| `access_count` | **Unchanged** — merge is a write, not a recall |
| `last_accessed_at` | **Unchanged** — same recall-only rule |
| `priority` | **Unchanged** — preserved from existing row |

The merge path uses only vector similarity (no LLM call). The `duplicate_of` caller-provided short-circuit always wins over semantic dedup: if both are supplied, merge logic is never consulted.

## Retrieval Contract

Read-time consumers declare `retrieval-contract.v1` (see
`docs/standards/retrieval-contract.md`). The contract separates searchable
evidence/context from high-authority influence (`identity`, `constraint`,
`policy`, `system_instruction`).

- High authority requires a current accepted event in the server-issued
  `memory-promotion.v1` ledger (`docs/standards/memory-promotion.md`, active).
  Actor-authored promotion metadata and Judge
  `ALLOW` are never read-time promotion sources.
- MCP `search`, `get_context`, and `get_wake_up_pack` accept an optional
  `retrieval_contract`. When omitted, the constrained compatibility profile
  still returns evidence but never high-authority units.
- `/api/wake_up_pack` defaults to markdown + compatibility; the SessionStart
  hook opts into `format=envelope&profile=claude-wake-up`.
- SessionStart envelopes reference the contract (`contract_ref` + profile)
  so the fixed header does not exhaust the production `token_budget=500`.
- Optional `save_memory(retrieval_contract=...)` enforces write-back rules.
- Embedding and RRF ranking are unchanged; the contract is a provenance and
  influence overlay on retrieved rows.

## Hook Architecture

The hooks bundle (installed via `/library use open-brain-hooks`) provides automatic memory capture without manual MCP tool calls:

```
┌─────────────────────────────────────────┐
│            Claude Code Session          │
│                                         │
│  SessionStart ──► context_inject.py     │
│    Injects a typed retrieved-evidence   │
│    envelope (retrieval-contract.v1);    │
│    never as user/system policy          │
│                                         │
│  SessionEnd ──► session_end_summary.py  │
│    Generates session summary from       │
│    recent observations, saves to        │
│    open-brain                           │
│    └─ Session-close learnings extraction│
└─────────────────────────────────────────┘
```

### Hook Registrations

| Hook | Script | What it does |
|------|--------|-------------|
| `SessionStart` | `context_inject.py` | Fetches the wake-up pack as a typed `retrieval-contract.v1` evidence envelope and injects it as retrieved data (not user-authored or system policy) |
| `SessionEnd` | `session_end_summary.py` | Generates and saves a session summary from recent observations |
| `Stop` | `worktree_turn_log.py` | Appends turn metadata (user input, assistant response, tool calls) to `.worktree-turns.jsonl` for session analytics |
| `SubagentStop` | `worktree_turn_log.py` | Same as Stop, for subagent sessions |

### Hook REST API

The server exposes additional REST endpoints that the hooks (and other HTTP clients) call:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/context` | GET | Fetch recent memories for context injection |
| `/api/session-end` | POST | Generate session summary from transcript turns (SessionEnd hook) |
| `/api/session-capture` | POST | Batch extract observations from conversation |
| `/api/memories` | DELETE | Bulk delete memories by IDs or filter |

## Deployment Options

The canonical origin and development git repository is
`https://git.cognovis.de/cognovis/open-brain`. Operators install the
published wheel from the Cognovis PyPI index.

### 1. Standalone Docker Compose

Includes Postgres + open-brain. Best for getting started:

```bash
docker compose up -d
```

### 2. Service-only (Bring Your Own Postgres)

For embedding into existing stacks:

```bash
docker compose -f docker-compose.service.yml pull
docker compose -f docker-compose.service.yml up -d
```

### 3. Bare Metal

For direct installation without Docker. Keep uv on the latest release (`uv self update`) and Python on the latest 3.14 patch (`uv python upgrade 3.14`) before installing.

```bash
uv tool install --python 3.14 --index-url https://git.cognovis.de/api/packages/cognovis/pypi/simple open-brain
ob server
```

Requires a running Postgres instance with pgvector.

## Database Schema

### Core Tables

| Table | Purpose |
|-------|---------|
| `memories` | Core observation store — content, embedding, metadata, priority, stability |
| `sessions` | Session isolation — groups memories by conversation session |
| `session_summaries` | Session context — summaries generated at session close |
| `memory_relationships` | Auto-linked similar memories (cosine > 0.65) |
| `memory_usage_log` | Usage tracking for priority decay (search_hit, retrieved, cited) |
| `memory_indexes` | Namespace isolation for multi-tenant setups |

### Key Indexes

- **HNSW vector index** on `memories.embedding` (cosine similarity, m=16, ef_construction=64)
- **GIN full-text index** on `to_tsvector('english', title || ' ' || content)`
- **GIN trigram index** on `content` for fuzzy matching
- Standard B-tree indexes on `type`, `created_at`, `priority`

### Memory Fields

| Field | Type | Purpose |
|-------|------|---------|
| `title` | text | Short headline |
| `subtitle` | text | Secondary label / tags |
| `content` | text | Primary searchable body (embedded + searched) |
| `narrative` | text | Supplementary reasoning / context |
| `embedding` | vector(1024) | Voyage-4 embedding |
| `metadata` | jsonb | Arbitrary structured data — includes auto-extracted `entities` (people, orgs, tech, locations, dates), capture templates, custom fields |
| `priority` | real | Decays based on usage; affects ranking. **Orthogonal to importance.** |
| `stability` | text | `tentative` → `stable` → `canonical`. **Orthogonal to importance.** |
| `importance` | text | Caller-declared retention class: `critical` \| `high` \| `medium` (default) \| `low`. Orthogonal to `priority` (dynamic float) and `stability` (lifecycle phase). Use `rank_importance()` to convert to int (critical=3, high=2, medium=1, low=0). `access_count` is a read-only recall counter — it MUST NOT be mutated by write paths. |
| `last_decay_at` | timestamptz | Timestamp of the most recent decay application (NULL = never decayed). Used as an atomic race guard: the `decay_unused_priorities` SQL function and recall-triggered decay both include `AND (last_decay_at IS NULL OR last_decay_at < NOW() - interval '24 hours')`, ensuring concurrent callers skip already-decayed rows without advisory locks. |
| `type` | text | Memory type vocabulary (discovery, learning, session_summary, ...) |
