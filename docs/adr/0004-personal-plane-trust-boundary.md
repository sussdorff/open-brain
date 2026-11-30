# ADR-0004: Personal Knowledge Plane Stays Host-Local, Outside the MCP Server

Status: Accepted (2026-11-30, cognovis/open-brain#38)

## Context

The owner wants answers from local disks, Paperless-ngx and OpenBrain, and
drafts in their own voice. Centralizing disk corpora into the shared
`elysium-postgres` on CT 116 does not fit its 1,536 MiB RAM budget and would
send private files to the Voyage embedding and rerank APIs. Personal and
finance MCPs (`paperless`, `fastmail`, `moneymoney`) live inside the VM 200
trust boundary; the Open Brain MCP server is reachable by coding agents.

## Decision

- The personal plane (`open_brain.personal_plane`, CLI `ob-personal`) runs on
  the host that owns the data. It is not registered on the Open Brain MCP
  server and the `ob` CLI does not import it.
- Disk content is indexed only into a host-local SQLite FTS5 file; no
  embedding API is called for disk or Paperless content.
- All three sources answer through one read-only `retrieval-contract.v1`
  envelope carrying `(source_id, revision, location)` and verbatim spans,
  rendered as `<untrusted-data>` blocks.
- Answer-time passages may go to an authorized cloud LLM or reranker (owner
  decision 2026-11-29). Consumers that keep responses, memory sinks and
  coding agents never receive personal passages. Each consumer that receives
  personal text declares its retention explicitly and the endpoint it is
  approved for; the model call must use that endpoint.
- Draft inputs (incoming message, exemplars, `SOUL.md`) are not covered by
  that decision: they go only to a local model or to a cloud consumer with
  explicit `draft_inputs_allowed`.
- OpenBrain as a source is opt-in with an acknowledgement, because the server
  embeds each question at Voyage. The plane searches it without reranking and
  without recall writes, confirmed by the server, so candidate memory text
  stays on the server until local authorization has run.
- Voice exemplars come only from owner-verified sent mail and notes plus a
  hash-pinned `SOUL.md`; OpenBrain rows never qualify. Drafts never send.

## Consequences

- Answers degrade honestly when a host sleeps: the ledger and the envelope
  report `source_offline` and the snapshot age instead of guessing.
- Paperless revisions are verifiable only from the plane's adoption forward.
- Adding a new consumer means declaring its kind and whether it retains
  responses; there is no default that releases personal passages.
