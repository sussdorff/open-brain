---
name: daily-brief
description: Produce an evidence-based daily or date-range project brief from Git, hosted issues and Open Brain, and save it in Open Brain.
argument-hint: "[project or all] [date or range] [detailed]"
---

# Daily project brief

Open Brain is the primary store for briefs. Produce one brief per project for a
date or date range from actual activity and explicit open decisions. Read
[configuration](references/config-schema.md) for project selection and
[source authority](references/data-sources.md) for collection and interpretation.

## Resolve the request

Use the requested project, dates and detail level. Otherwise use the current
repository and yesterday in the user's timezone (Europe/Berlin when unspecified).
Run `date` before calculating dates. Resolve repository keys and paths through
`ccore repo resolve`; never bootstrap guessed projects or machine-specific paths.
Existing `~/.claude/daily-brief.yml` preferences may select registered projects.

Before generating, search Open Brain for the project and stable brief reference:
`daily-brief-<slug>-<YYYY-MM-DD>` for a day, or
`daily-brief-<slug>-<START>..<END>` for a rollup. Fetch only a matching record's
full content and return that cached brief. Do not overwrite it without an explicit
request.

For new records, use MCP `search(project=<slug>, type="daily_brief",
metadata_filter={"brief_ref": <stable-reference>}, limit=5)` for an exact cache
lookup. For older records without that metadata, search the project/date title,
fetch selected candidates and compare their `session_ref`. If the cache query
fails or its coverage is incomplete, report the gap and do not save a duplicate.

## Collect bounded evidence

Collect Git commits in the requested local date window, hosted issues through
`ccore tracker`, and Open Brain sessions, learnings, decisions and follow-ups.
Use supported project and time filters. CLI search is bounded; MCP search exposes
date filters when the CLI does not. Read the source reference before choosing a
mode. Record evidence IDs, SHAs, issue URLs, truncation and missing sources.

A failed query is a source warning, not an empty successful query. Do not invent
activities, capabilities or decisions when sources are unavailable. An open issue
snapshot describes query time; it does not establish historical state.

## Write the brief

Default to German, observational third-person prose in the past tense. Use about
150 words per project, or 300 for detailed output, with these sections:

1. Executive Summary: material activity and source coverage.
2. What Changed: completed work or commits, with evidence.
3. Why It Matters: supported effect or learning; omit when none is evidenced.
4. Open Loops: work still open at query time.
5. Decisions Needed: explicitly pending decisions or `Decide:` / `Need input:`
   follow-ups. Ordinary `Follow-up:` items do not belong here.
6. Drift and Rework: actual revert/regression evidence, distinct from unfinished work.
7. Next Best Moves: at most three supported actions, with blockers preserved.
8. Evidence: source references, query time, warnings and coverage limits.

Never infer a pending decision from commits or general session prose. With none,
use `Keine offenen Entscheidungen erfasst.` An empty day with successful source
reads can say `Keine belegten Aktivitäten im Zeitraum.` Unavailable sources stay
visible instead of producing that empty-day claim.

A range produces one compressed rollup per project: one summary, changes grouped
by date, a union of explicit decisions and rework evidence, and one current
open-work snapshot. Do not silently create per-day records or files.

## Persist in Open Brain

Use the administrative MCP route when metadata and `session_ref` are needed;
`ob save` currently does not expose those fields. Discover the available tool
schema before calling `save_memory` with:

- `text`: full brief; `type`: `daily_brief`; `project`: configured slug.
- `title`: project, date/range and stable reference; `session_ref`: that reference.
- `metadata`: `{do_not_compact: true, schema_version: "1.5", brief_ref: <stable-reference>}`.
- `provenance`: `{producer: "daily-brief", source_ref: "daily-brief:<slug>:<date-or-range>"}`.

Recheck the stable reference immediately before saving to reduce duplicate writes;
this is not a claim of atomic uniqueness. Report the returned memory ID. If the
store or persistence fails, show the brief and failure without claiming it was
saved. Disk export is opt-in to an explicit destination, never a silent persistence
fallback. Preserve existing exports and snapshots.

Use supported Git, tracker and Open Brain interfaces directly. The former
skill-local orchestrator and migration scripts are not required; new reusable
runtime behavior belongs in the owning tool.
