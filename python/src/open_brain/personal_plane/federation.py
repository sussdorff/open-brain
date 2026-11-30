"""Federated retrieval across evidence sources into one authorized envelope."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from open_brain.personal_plane.authz import ConsumerPolicy, authorize
from open_brain.personal_plane.envelope import EvidenceEnvelope, EvidenceItem, SourceStatus
from open_brain.personal_plane.sources import EvidenceSource, SourceResult
from open_brain.personal_plane.state import PlaneState


async def federated_retrieve(
    query: str,
    sources: Sequence[EvidenceSource],
    consumer: ConsumerPolicy,
    state: PlaneState,
    *,
    limit_per_source: int = 5,
) -> EvidenceEnvelope:
    """Search every source concurrently and release only authorized items.

    Withheld items (revoked, or personal for a consumer that may not see them)
    leave no trace in the envelope: no title, no count.
    """
    outcomes = await asyncio.gather(
        *(source.search(query, limit_per_source) for source in sources), return_exceptions=True
    )
    items: list[EvidenceItem] = []
    statuses: list[SourceStatus] = []
    for source, outcome in zip(sources, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            statuses.append(SourceStatus(source.kind, source.name, "error", detail=outcome.__class__.__name__))
            continue
        assert isinstance(outcome, SourceResult)
        statuses.append(outcome.status)
        items.extend(outcome.items)
    return EvidenceEnvelope(
        query=query,
        consumer=consumer.name,
        items=tuple(authorize(items, consumer, state)),
        sources=tuple(statuses),
    )
