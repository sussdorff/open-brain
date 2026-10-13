---
name: people-query
description: Query open-brain people-aware MCP tools to find discussions, stale contacts, and mentions for a named person.
tier: light
---

# Skill: people-query

**Tier**: light (<1000 tokens)
**Triggers**: "worüber habe ich mit", "what did I discuss with", "stale contacts", "wen habe ich seit", "mentions of", "who mentioned"

## Purpose

Thin passthrough to the three people-aware MCP tools. This skill NEVER interprets results — it only parses the user request, resolves names to IDs, calls the appropriate tool, and formats the raw dict output as a markdown table.

## Step 1: Parse the request

Identify which tool to call:

| User phrase | Tool |
|---|---|
| "what did I discuss with …" / "worüber habe ich mit … gesprochen" | `people_discussed_with` |
| "stale contacts" / "wen habe ich lange nicht gesehen" / "wen habe ich seit … nicht kontaktiert" | `people_stale_contacts` |
| "mentions of …" / "who mentioned …" / "wie oft wurde … erwähnt" | `people_mentions_window` |

Extract:
- Person name or time window from the phrase
- Optional `since` date (ISO format, e.g. `2026-01-01`)
- Optional `days`, `min_days`, `min_count` from the phrase

## Step 2: Resolve person name → person_id

If the tool requires `person_id`, call the open-brain `search` tool:

```
search(query="<name>", type="person", limit=5)
```

Use an unambiguous returned person ID. If several people match, resolve the ambiguity with the user before calling the person-specific tool. If no match is found, tell the user and stop. Do NOT retry with guessed IDs.

## Step 3: Call the MCP tool

Call with the resolved args. Pass args exactly as parsed — no massaging.

```
# Example calls:
people_discussed_with(person_id=42, since="2026-01-01", limit=20)
people_stale_contacts(min_days=90, limit=50)
people_mentions_window(days=30, min_count=2)
```

If the tool returns an error, surface the error message verbatim. Do NOT retry with different args.

## Step 4: Format output as markdown

Format the raw dict list as a markdown table. Do not add interpretation or commentary.

### people_discussed_with → table

| Date | Title | Link Type |
|------|-------|-----------|
| 2026-04-15 | Meeting with Alice | attended_by |
| 2026-03-10 | Project mention | mentioned_in |

### people_stale_contacts → table

| Person | Last Contact | Days Stale |
|--------|-------------|------------|
| Bob | — | — |
| Carol | 2024-06-15 | 679 |

### people_mentions_window → table

| Person ID | Mentions | Last Mentioned |
|-----------|----------|----------------|
| 300 | 5 | 2026-04-20 |
| 301 | 3 | 2026-04-18 |

If a field is `null` / `None`, render it as `—`.

## Constraints

- NEVER interpret results (e.g. do not say "you should reach out to Bob")
- NEVER retry a failed tool call with different arguments
- NEVER invent person_ids — always resolve via search first
- If the user asks a follow-up that requires interpretation, answer plainly without calling additional tools
