"""Answer-time authorization and revocation.

Every passage is checked right before it reaches a model, reranker or cache.
Owner decision of 2026-11-29 on cognovis/open-brain#38: passages from local
disk and Paperless-ngx may go to an authorized cloud LLM or reranker at answer
time. No consumer that keeps responses (Honcho memory, a proxy response cache
such as OpenRouter ``response_cache``) and no coding-agent consumer ever
receives a personal passage, because revocation could not reach it there.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from open_brain.personal_plane.envelope import EvidenceItem
from open_brain.personal_plane.state import PlaneState

if TYPE_CHECKING:
    from open_brain.personal_plane.disk_index import DiskIndex

CONSUMER_KINDS = frozenset(
    {"cloud_llm", "local_model", "reranker", "answer_cache", "memory_sink", "coding_agent"}
)
_NEVER_PERSONAL = frozenset({"memory_sink", "coding_agent"})


class PolicyError(ValueError):
    """Raised for an invalid consumer policy."""


@dataclass(frozen=True)
class ConsumerPolicy:
    """Who receives released text, and what it may receive.

    ``endpoint`` binds the declaration to the URL the plane actually calls.
    ``draft_inputs_allowed`` covers draft inputs (the incoming message, voice
    exemplars, ``SOUL.md``), which the owner decision of 2026-11-29 does not
    cover; it defaults to false, so a cloud consumer drafts nothing unless the
    owner opts in.
    """

    name: str
    kind: str
    personal_evidence_allowed: bool
    retains_responses: bool = False
    endpoint: str | None = None
    draft_inputs_allowed: bool = False

    def __post_init__(self) -> None:
        if self.kind not in CONSUMER_KINDS:
            raise PolicyError(f"unknown consumer kind {self.kind!r}")
        if not self.name:
            raise PolicyError("consumer needs a name")

    @property
    def fingerprint(self) -> str:
        """Cache identity: a changed policy never reuses an answer cached under the old one."""
        return "|".join(
            str(v)
            for v in (self.name, self.kind, self.personal_evidence_allowed, self.retains_responses, self.endpoint, self.draft_inputs_allowed)
        )

    @property
    def may_receive_personal(self) -> bool:
        return (
            self.personal_evidence_allowed
            and not self.retains_responses
            and self.kind not in _NEVER_PERSONAL
        )

    @property
    def may_receive_draft_inputs(self) -> bool:
        if self.retains_responses or self.kind in _NEVER_PERSONAL:
            return False
        return self.kind == "local_model" or (self.kind == "cloud_llm" and self.draft_inputs_allowed)


def authorize(items: list[EvidenceItem] | tuple[EvidenceItem, ...], consumer: ConsumerPolicy, state: PlaneState) -> list[EvidenceItem]:
    """Return the items this consumer may receive now; drop the rest silently."""
    released: list[EvidenceItem] = []
    for item in items:
        if state.is_revoked(item.source_id):
            continue
        if item.personal and not consumer.may_receive_personal:
            continue
        released.append(item)
    return released


@dataclass(frozen=True)
class RevocationReport:
    source_id: str
    purged_documents: int
    flushed_cache_entries: int
    flushed_snapshots: int


def revoke_source(
    source_id: str,
    *,
    state: PlaneState,
    reason: str,
    disk_index: DiskIndex | None = None,
) -> RevocationReport:
    """Record a revocation and flush every local copy of the source."""
    state.revoke(source_id, reason=reason)
    purged = disk_index.purge(source_id) if disk_index is not None and source_id.startswith("disk:") else 0
    return RevocationReport(
        source_id=source_id,
        purged_documents=purged,
        flushed_cache_entries=state.cache_flush(source_id),
        flushed_snapshots=state.snapshot_flush(source_id),
    )


@dataclass(frozen=True)
class RevocationCheck:
    source_id: str
    revoked: bool
    indexed_documents: int
    cache_entries: int
    snapshots: int

    @property
    def ok(self) -> bool:
        return self.revoked and self.indexed_documents == 0 and self.cache_entries == 0 and self.snapshots == 0


def verify_revocation(
    source_id: str, *, state: PlaneState, disk_index: DiskIndex | None = None
) -> RevocationCheck:
    """Prove that no local copy of a revoked source is left."""
    indexed = 0
    if disk_index is not None and source_id.startswith("disk:"):
        indexed = disk_index.count_documents(source_id)
    return RevocationCheck(
        source_id=source_id,
        revoked=state.is_revoked(source_id),
        indexed_documents=indexed,
        cache_entries=state.cache_entries_for(source_id),
        snapshots=state.snapshots_for(source_id),
    )
