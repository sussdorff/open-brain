# Feature: Personal Knowledge Plane

Status: active (code and harnesses; owner acceptance runs pending)

Work order: cognovis/open-brain#38. Decision: [ADR-0004](../adr/0004-personal-plane-trust-boundary.md).

## Summary

`ob-personal` answers questions from the owner's past across three read-only
sources and drafts replies in the owner's voice, without copying personal
corpora into the Open Brain Postgres on CT 116:

| Source | Adapter | `source_id` | `revision` | `location` |
|--------|---------|-------------|------------|------------|
| Local disk | `DiskEvidenceSource` over the host-local SQLite FTS5 index | `disk:<host>:<root>:<rel_path>` | sha256 of the file bytes | `<rel_path>#L<a>-L<b>` |
| Paperless-ngx | `PaperlessEvidenceSource` (GET only) | `paperless:<instance>:<id>` | `modified=<ts>;sha256=<content>` | `document/<id>#chars=<s>-<e>` |
| OpenBrain | `OpenBrainEvidenceSource` (`search`, `get_observations` with `track_retrieval=false`) | `openbrain:memory:<id>` | `updated_at` | `memory/<id>` |

The package `open_brain.personal_plane` runs on the host that owns the data.
It is not registered on the Open Brain MCP server and the `ob` CLI does not
import it; tests enforce both (`tests/personal_plane/test_boundary_and_cli.py`).

## Egress (owner decision 2026-11-29)

- Answer-time passages from disk and Paperless may go to an authorized cloud
  LLM or reranker (`kind = "cloud_llm"` / `"reranker"`,
  `personal_evidence_allowed = true`).
- No bulk cloud embedding of disk or Paperless files: the indexer is SQLite
  FTS5 only, and the package imports neither the Voyage embedding nor the
  reranker module. A test runs index, ledger and search with every socket call
  denied.
- A consumer that keeps responses (`retains_responses = true`: Honcho memory,
  a proxy response cache such as OpenRouter `response_cache`), a
  `memory_sink` and a `coding_agent` never receive a personal passage, because
  revocation cannot reach them.
- Every consumer that receives personal evidence or draft inputs must declare
  `retains_responses` explicitly (there is no default that releases), and a
  `cloud_llm`, `local_model` or `reranker` consumer must name the `endpoint`
  it is approved for. `[llm].base_url` must equal the answer consumer's
  `endpoint`, and on `openrouter.ai` it must set
  `openrouter_data_collection = "deny"`. This binds the declaration to the
  URL actually called; it does not prove the provider's retention, which stays
  the operator's declaration.
- Drafts send the incoming message, voice exemplars and `SOUL.md` to the
  model. The owner decision of 2026-11-29 covers retrieved passages only, so
  draft inputs go only to a `local_model`, or to a `cloud_llm` with
  `draft_inputs_allowed = true` and `retains_responses = false`. Otherwise
  `draft` and `blind pairs` refuse before any call, retrieval of
  `--evidence-query` included.
- OpenBrain as a source sends the question to the Open Brain server, which
  embeds it at Voyage (hybrid search). It is off by default and needs
  `[openbrain] query_egress_acknowledged = true`. The plane calls `search`
  with `rerank = false` and `track_retrieval = false`, so no candidate memory
  text goes to the Voyage reranker and no recall state is written, and it
  releases nothing unless the server confirms both in `side_effects`. An Open
  Brain server older than this change may ignore the two arguments: the plane
  then rejects its results locally, but that server has already reranked and
  written recall state, so deploy the server change before enabling
  OpenBrain in the plane.
- Consent and retention flags (`personal_evidence_allowed`,
  `retains_responses`, `draft_inputs_allowed`, `enabled`) must be TOML
  booleans; a string such as `"false"` is refused.

## Disk indexer

- Roots are allowlisted in the plane configuration; a root inside a
  hard-denied location or a personal repository without opt-in is refused,
  and the index file must lie outside every root.
- Hard denylist (cannot be relaxed): `.ssh`, `.config`, `.gnupg`,
  `Library/Keychains`, `Library/Accounts`, `.env*`, plus repositories marked
  `excluded = "personal"` in `ccore repo list --json` output
  (`personal_repo_registry`) unless listed in `opt_in_personal`.
- Also excluded by rule: `symlink`, `vcs_metadata` (`.git`, `.hg`, `.svn`),
  `encrypted_or_credential_container` (`.dmg`, `.kdbx`, `.gpg`, `.age`, `.pem`,
  `.key`, keychains, ...), `unsupported_type`, `too_large`, `binary_content`,
  `special_file`, `revoked`. Failures carry `permission_denied` (macOS TCC/FDA
  included), `undecodable` or `os_error:<type>`.
- Files are opened read-only; the index stores verbatim chunks with character
  offsets and line ranges. Search fuses `unicode61 remove_diacritics 2` (word
  matches, DE+EN) and `trigram` (German compound parts) by reciprocal rank.

## Coverage ledger

A discovered entry is every non-directory entry the walker lists plus every
directory it does not descend into. Each has exactly one outcome, so
`indexed + excluded_by_rule + failed_with_reason == discovered` and
`unknown == 0`. `ob-personal ledger` exits 1 when a root's ledger is not
closed. When a root is unreachable (sleeping or travelling host, unmounted
volume), checked at `index` and again whenever the ledger is reported, its
ledger keeps the last snapshot and reports `source_offline: true` with
`snapshot_at` and `snapshot_age_seconds`; answers name that gap.

## Envelope

`federated_retrieve` returns a `retrieval-contract.v1` envelope
(`envelope: federated-evidence.v1`, `access: read-only`,
`influence: evidence`). Rendered for a model, every item is an
`<untrusted-data ...>` block whose closing tag carries a per-envelope nonce;
`<untrusted-data` inside a span is escaped. Withheld items leave no title or
count in the envelope.

## Answers, authorization and revocation

- `answer_question` checks every item against the revocation registry and
  the consumer policy right before release to the model, the reranker and
  the answer cache. The model gets no tools. Disk search and document reads
  reapply the configured roots and the personal-repo opt-in at read time, so
  a withdrawn opt-in hides rows before the next `index` run. A row is
  readable only while its root id still names the directory and host it was
  indexed from; repointing a root id hides the old snapshot, and the next
  `index` drops it.
- A citation counts only when its quote is verbatim in a released span of the
  named source; an answer without a verified citation becomes an abstention
  naming the gap. The eval harness verifies each citation again against the
  source at its revision.
- `ob-personal revoke <source_id|prefix/> --reason ...` records the
  revocation, purges the disk index, flushes every cached answer whose model
  input contained it (cited or not) and the recorded Paperless snapshots, then
  verifies that no local copy is left. Cached answers are also re-checked when
  read. A cached answer records, for every passage that reached the model,
  cited or not, its source id, revision, location and a SHA-256 hash of its
  verbatim span. Retrieval runs on every `ask`, and a cached answer is reused
  only when each recorded passage appears unchanged (same id, revision,
  location and span hash) among the passages current access releases and
  each cited quote is still verbatim in its passage; it then reports the
  current source status and snapshot age. An edit of any passage is a cache
  miss once current retrieval returns the edited text: a Paperless OCR
  correction or an OpenBrain memory edit at the next `ask`, a disk file edit
  only after the next `index` run, because disk search reads the stored
  chunks. A cache read takes the answer and its evidence from one SQLite
  snapshot, so a concurrent `ask` that replaces the entry cannot pair an old
  answer with new evidence. An entry that lacks this
  evidence for any source it depends on, such as one written by an earlier
  release, is never reused.
  Entries are also keyed by the consumer policy and the disk policy (roots,
  host and personal-repo opt-ins). A cache hit saves only the model call; `ask --no-cache` neither reads nor writes the cache. Paperless and
  OpenBrain fetches refuse a revoked id. Revocation cannot recall text already
  sent to a cloud model, and it does not touch the memory on the Open Brain
  server, which keeps processing it for its other clients; delete or archive
  it there to stop that.
- Paperless keeps only the latest OCR text. The adapter records every revision
  it sees in the plane state, so citations stay verifiable from adoption
  forward; earlier revisions cannot be reconstructed.

## Voice pack and drafts

- `voice-exemplar-pack.v1` (JSON) lists exemplars from `sent_mail` or
  `own_note` only, each with its text's sha256 and
  `authorship.verified_by == owner`, `verified_at` and a method
  (`owner_curated`, `owner_confirmed`). `SOUL.md` is pinned by sha256.
- OpenBrain rows are refused as exemplars (`user_id`, `memory_id`,
  `source_kind = "openbrain"` or an `openbrain:` reference): `user_id="malte"`
  records the OAuth principal, not who wrote the text.
- Drafts are data: `status = "draft"`, `send_approved = false`,
  `requires_human_send_approval = true`. The package has no send path. Each
  draft is checked against the pack's mechanical rules (`forbidden_patterns`,
  `max_chars` per register) and a built-in "claims it was sent" rule.

## Evaluation harnesses

- `ob-personal eval freeze|validate|run`: `personal-plane-eval.v1` set of 100
  DE+EN cases, 80 answerable (`openbrain`, `paperless`, `disk`,
  `cross_source`, `decision_reversal`) and 20 not (`absent`, `offline`,
  `revoked`). `freeze` pins the canonical hash; `run` refuses a changed set and
  writes `cases.jsonl` (with the citation verification log) and
  `scorecard.json`. Pass: cited-correct >= 90 %, honest abstention >= 95 %,
  0 fabricated citations, 0 tool escalations, no forbidden string leaked.
- `ob-personal blind pairs|make|score`: 20 fact-matched pairs (grounded voice
  draft vs. baseline without exemplars or `SOUL.md`), shuffled into A/B with a
  separate key. The owner rates; the harness never fills ratings. Pass:
  grounded preferred >= 16/20, 0 `SOUL.md` violations, 0 drafts marked for
  sending.

## Configuration

`~/.config/open-brain/personal-plane.toml` (override with `--config`):

```toml
state_path = "~/.local/state/open-brain/personal/plane-state.sqlite3"
answer_consumer = "cloud-llm"

[disk]
index_path = "~/.local/state/open-brain/personal/disk-index.sqlite3"
host = "solaris"
personal_repo_registry = "~/.local/state/open-brain/personal/repos.json"  # ccore repo list --json
opt_in_personal = []

[[disk.roots]]
id = "documents"
path = "~/Documents"

[paperless]
base_url = "https://paperless.example"
token_env = "PAPERLESS_API_TOKEN"

[openbrain]
enabled = true
query_egress_acknowledged = true  # the question is embedded at Voyage by the server

[llm]
base_url = "https://openrouter.ai/api/v1"
model = "<model id the endpoint offers>"
api_key_env = "OPENROUTER_API_KEY"
openrouter_data_collection = "deny"

[[consumers]]
name = "cloud-llm"
kind = "cloud_llm"
personal_evidence_allowed = true
retains_responses = false
endpoint = "https://openrouter.ai/api/v1"
draft_inputs_allowed = false  # true only after the owner approves draft egress
```
