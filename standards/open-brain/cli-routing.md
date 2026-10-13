# open-brain CLI Routing

Static routing rule for choosing between the `ob` CLI and the `mcp__open-brain__*`
MCP tools when reading or writing memory.

## Routing Rule

| Context | Tool |
|---|---|
| Coding harness (Claude Code CLI, Codex CLI) | `ob` CLI — direct connection, no MCP round-trip |
| Mobile (claude.ai web, iOS) | `mcp__open-brain__*` tools |
| Admin / bulk operations (ingest, migrate, lifecycle) | MCP or HTTP API |

If you are running inside a coding harness (terminal-launched Claude or Codex),
always prefer `ob` over MCP. MCP is only required when no CLI is available.

## Installation

`ob` is installed via `uv tool install --python 3.14 --index-url https://git.cognovis.de/api/packages/cognovis/pypi/simple open-brain` and lives at `~/.local/bin/ob`.
No `uv run` prefix needed.

Verify: `ob doctor`

## Subcommand Reference

| Subcommand | Purpose | Example |
|---|---|---|
| `ob search <query>` | Hybrid search (vector + FTS) | `ob search "ADR database migration" --limit=5` |
| `ob concept <query>` | Semantic-only (vector) search | `ob concept "authentication patterns"` |
| `ob save <text>` | Save a new observation | `ob save "Decided to use JWT" --type=decision --project=mira --source-ref=agent-session:<harness>:<session-id>` |
| `ob provenance report` | Inspect origin coverage without writes | `ob provenance report` |
| `ob get <id> [<id> ...]` | Fetch full observations by ID | `ob get 27733` |
| `ob context` | Recent session context | `ob context --project=library --limit=10` |
| `ob timeline` | Timeline view of memories | `ob timeline --project=mira` |
| `ob stats` | Database statistics | `ob stats` |
| `ob doctor` | Server diagnostics | `ob doctor` |
| `ob update <id>` | Update existing memory | `ob update 27733 --title="New title"` |
| `ob ingest` | Ingest from external sources | `ob ingest --help` |
| `ob people <sub>` | Manage people memories | `ob people list` |

`--json` is a global option before the subcommand, for example
`ob --json search "query" --limit=5` or `ob --json get 27733`.

## When to Use MCP Instead

Use `mcp__open-brain__*` tools when:

- Running in claude.ai web interface or iOS app (no CLI available)
- Performing admin operations: `mcp__open-brain__run_lifecycle_pipeline`,
  `mcp__open-brain__ingest_transcript`
- The agent prompt explicitly requires MCP tool access (for example,
  `mcpServers: [open-brain]` in frontmatter)

Do NOT configure `mcpServers: [open-brain]` in agent frontmatter for coding
harness agents — they should rely on the `ob` CLI instead.

## Consumers

Skills and agents that need open-brain memory operations declare this standard
via `requires_standards: [open-brain/cli-routing]` in their frontmatter.
Published consumers also declare `requires: [standard:open-brain/cli-routing]`
in the source catalog, so Library installs it at
`.agents/standards/open-brain/cli-routing.md` alongside those consumers.
The owning project's existing `_triggers.yml` remains a legacy local loader
route; catalog consumers do not depend on keyword injection.
