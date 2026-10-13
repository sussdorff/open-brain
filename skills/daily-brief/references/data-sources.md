# Daily brief source authority

| Evidence | Authoritative source | Limit |
|---|---|---|
| Commits | Bounded Git log in the local date window | A commit does not prove acceptance or deployment |
| Closed issues | Closed tracker list and selected show records | Verify close timestamps fall inside the window |
| Open work | Open tracker list | Snapshot at query time, not historical state |
| Ready / blocked work | Explicit issue signals and `Blocked by:` edges | Do not infer readiness from open state |
| Sessions / learnings / decisions | Project and date-filtered Open Brain searches | Read full content for selected useful IDs |
| Pending decisions | Explicit pending status, `Decide:` or `Need input:` | Never infer from ordinary activity |
| Rework | Revert commits or supported regression records | Distinct from unfinished work |

Resolve `ccore repo resolve <key> --json`, handle typed errors before projecting
`.data.repository`, then use `ccore tracker resolve --repo <key>`. Start with
compact bounded issue windows:

```bash
ccore tracker list --repo <key> --state open --detail compact --limit 30
ccore tracker list --repo <key> --state closed --since <UTC-date> --detail compact --limit 30
```

Respect `truncated` and `next_offset`; bound further pages and state unreached
coverage. Read selected `ccore tracker show <owner/repo#N>` records for dates,
dependencies or decision signals. Skip pull requests if the backend includes them.
UTC filtering is a coarse lower bound; apply the local window to close timestamps.

For Git, resolve timezone-aware start/end instants and use an exclusive end. Bound
output to SHA, date and subject; inspect selected bodies only. A `Revert "..."`
subject is a signal, not proof that all related work regressed.

Prefer `ob --json search <query> --project <slug> --type <type> --limit 10` in a
coding session. It lacks date flags: filter returned dates and disclose incomplete
coverage instead of treating top hits as exhaustive history. When an available MCP
route is needed for coverage, `search` supports `project`, `type`, `date_start`,
`date_end`, `limit` and `offset`. Use its advertised schema, bounded pages and
selected full observations. Deduplicate narrative claims by memory ID while
retaining relevant type classifications.

Each failed source gets a warning with redacted error and query scope. Successful
empty queries and unavailable queries stay distinct. Evidence includes query time
because issue state and memory can change.
