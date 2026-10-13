---
name: ob-cli
description: Search or save open-brain memories with ob in coding sessions; use MCP for mobile and administrative operations.
argument-hint: "[subcommand] [args]"
requires_standards: [open-brain/cli-routing]
---

# ob CLI — open-brain in Coding Harnesses

## Routing and command reference

Read [CLI routing](../../standards/open-brain/cli-routing.md) before memory
operations. That owning standard defines tool selection, installation and
command syntax; Library installs it with this skill in the same scope.

## Bounded Recall

Plain `ob search` prints bounded summaries. JSON responses carry `excerpt` on
newer servers and otherwise only full `content`. Project `.excerpt // .content`,
sanitize image/data payloads, then cap output before fetching selected records:

```bash
# bounded-projection: ob-search
ob --json search "library sync" --limit=5 | jq -c '[.results[]
  | {id, title, excerpt: ((.excerpt // .content // "")
      | gsub("!\\[\\[[^]]*\\]\\]"; "[image]")
      | gsub("data:[^\\s\")]+"; "[inline-data]")
      | .[0:300])}]'
```

Read the excerpts, decide which IDs matter, then fetch only those in full with
`ob --json get <id>`. Never loop a full `get` over an arbitrary result set. There
is no excerpt flag to pass; `ob get --inspect` fetches without logging the
retrieval or changing recall priority. `ob --version` reports the CLI and
`ob --json doctor` reports the store's `server_version` — they are different
things, so record whichever one your claim is about, or just note whether the
response carried `excerpt`.

## Continuing Earlier Work

Before recommending an access change, a deployment or the next step of work
someone already started, recover what that work established: search for the prior
session summary, read bounded excerpts, fetch in full only the few records that
matter, and separate decisions and completed actions from what is still open.

A memory records what was true when it was written. Re-check the live state
before acting on it, and treat a recorded authorization *request* as a request —
never as a granted permission. Keep the recovered scope bound to the exact target
it names.

Read [continuation](references/continuation.md) for the procedure and a worked
example.

## Common Patterns

### Save a session summary (end of a delivery)
```bash
ob save "Implemented X, discovered Y, decided Z because W." \
  --type=session_summary \
  --project=<project-name> \
  --title="cognovis/<repo>#<N>: <outcome>" \
  --producer=session-close \
  --source-ref=agent-session:<harness>:<session-id>
```

### Recall past work before starting
```bash
ob search "topic or feature area" --limit=5
ob context --project=<project-name>
```

### Save an architectural decision
```bash
ob save "Track work in hosted Forgejo issues through ccore tracker — one tracker per repository." \
  --type=decision \
  --project=library \
  --title="ADR: Track work in hosted issues" \
  --source-ref=agent-session:<harness>:<session-id>
```

### Search with filters
```bash
ob search "deployment" --project=mira --type=session_summary --limit=10
```
