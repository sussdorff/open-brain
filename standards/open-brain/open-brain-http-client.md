# Open Brain HTTP client routing

This tool-owned standard follows the current interfaces in
`python/src/open_brain/server.py`. Prefer `ob` for terminal memory reads and
ordinary saves. Use the documented REST route when it exposes the requested
operation, otherwise use the MCP SDK.

## Current REST routes

| Route | Method | Purpose |
|---|---|---|
| `/api/ingest` | POST | Tool observation ingestion |
| `/api/session-end` | POST | Summary from transcript turns |
| `/api/session-capture` | POST | Observations from a conversation transcript |
| `/api/worktree-session-summary` | POST | Summary from worktree turn batches |
| `/api/context` | GET | Recent context, Markdown or JSON |
| `/api/wake_up_pack` | GET | Session-start context, Markdown or retrieval envelope |
| `/api/memories` | DELETE | Administrative deletion by IDs or filter |

`/api/wake_up_pack` defaults to `format=markdown` with `text/markdown`.
`format=envelope` returns a retrieval envelope as `text/plain`; `project`,
`token_budget` and `profile` select its scope, budget and retrieval contract.

There is no raw-memory GET route at `/api/memories`. Use `ob get` or MCP
`get_observations` for selected memories. Check the owning handler's payload and
response before implementing a caller; this table is not a schema. A deletion
route does not grant permission to delete data.

REST clients need an explicit timeout and must treat non-2xx status and malformed
payloads as failures. The base URL and credentials come from configured
environment, with no historical host default.

## MCP operations

`save_memory`, `search`, `search_by_concept`, `get_observations`,
`get_context`, people queries and lifecycle operations are available via MCP.
Discover tools on the actual server: authenticated scopes also affect availability.

Use the maintained Python SDK's `streamablehttp_client` and `ClientSession`,
initialize the session, then call the advertised tool. Declare the SDK in locked
runtime dependencies, or use `uv` with a PEP 723 dependency for a disposable
client. Check `result.isError` before reading content and parse returned JSON
text according to the schema. Bound projections; never print arbitrary memories
or image payloads.

## Authentication and transport

Current middleware supports configured `x-api-key` credentials and OAuth
Bearer tokens. The owning `ob` client manages its OAuth login; an existing
administrative client may supply configured `x-api-key`. Credential, access
and authorization handling follows the active shared instructions.

Do not hand-roll MCP JSON-RPC, initialization, session IDs or SSE parsing through
`urllib` or `httpx`. Historical handwritten clients repeatedly failed at that
boundary; the maintained SDK owns the protocol. REST can use `urllib` without
an MCP dependency when the required route exists.
