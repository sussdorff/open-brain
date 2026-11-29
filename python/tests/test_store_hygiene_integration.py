"""Real-database checks for cognovis/open-brain#37 retrieval and write hygiene.

Archived, migration-superseded and people-quarantine rows never reach the four
standard read paths; full-text search matches German and English; repeated
writes do not duplicate while dated and negated decisions stay distinct; and
inserts write no ``similar_to`` relationships.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from open_brain.data_layer import postgres
from open_brain.data_layer.interface import (
    SaveMemoryParams,
    SearchParams,
    TimelineParams,
    UpdateMemoryParams,
)
from open_brain.data_layer.postgres import QUARANTINE_PROJECT, PostgresDataLayer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_VECTOR = [0.01] * 1024
_PROVENANCE = {"producer": "test-suite", "source_ref": "test-suite:store-hygiene"}


@pytest.fixture
async def db(integration_database_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    monkeypatch.setenv("DATABASE_URL", integration_database_url)
    monkeypatch.setenv("RERANK_ENABLED", "false")
    vector = AsyncMock(return_value=(_VECTOR, 1))
    with (
        patch("open_brain.data_layer.postgres.embed_query_with_usage", vector),
        patch("open_brain.data_layer.postgres.embed_with_usage", vector),
    ):
        yield f"hygiene-{uuid.uuid4().hex[:10]}"
    pool = await postgres.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM memories WHERE metadata->>'hygiene_test' = 'true'"
        )
    await postgres.close_pool()


async def _insert(
    project: str,
    content: str,
    metadata: dict,
    created_at: datetime = datetime(2026, 3, 10, 12, tzinfo=UTC),
) -> int:
    pool = await postgres.get_pool()
    async with pool.acquire() as conn:
        index_id = await PostgresDataLayer()._resolve_index_id(conn, project)
        return await conn.fetchval(
            """INSERT INTO memories (index_id, type, title, content, metadata, embedding, created_at)
               VALUES ($1, 'decision', $2, $2, $3::jsonb, $4::vector, $5)
               RETURNING id""",
            index_id,
            content,
            {**metadata, "hygiene_test": "true"},
            postgres.to_pg_vector(_VECTOR),
            created_at,
        )


async def _seed(project: str) -> tuple[int, set[int]]:
    """One active row plus one hidden row of each kind, sharing one search term."""
    term = f"zebracorn{uuid.uuid4().hex[:6]}"
    active = await _insert(project, f"{term} active", {})
    hidden = {
        await _insert(project, f"{term} archived", {"status": "archived"}),
        await _insert(
            project,
            f"{term} superseded",
            {"session_knowledge_migration": {"superseded_by_operation": "op-1"}},
        ),
        await _insert(project, f"{term} pii hint", {"contains_pii_hint": True}),
        await _insert(QUARANTINE_PROJECT, f"{term} quarantined", {}),
    }
    return active, hidden


async def test_hidden_rows_never_reach_search_concept_timeline_or_id_reads(db: str) -> None:
    project = db
    active, hidden = await _seed(project)
    dl = PostgresDataLayer()
    term_row = (await dl.get_observations([active], track_retrieval=False))[0]
    term = term_row.content.split()[0]

    hybrid = await dl.search(SearchParams(query=term, limit=50))
    browse = await dl.search(SearchParams(date_start="2026-03-01", date_end="2026-03-31", limit=500))
    concept = await dl.search_by_concept(term, limit=100)
    window = await dl.timeline(TimelineParams(date_start="2026-03-10", date_end="2026-03-11", depth_before=200, depth_after=200))
    anchored = await dl.timeline(TimelineParams(query=term, depth_before=200, depth_after=200))
    wake_up = await dl.get_wake_up_memories(limit=5000)
    by_id = await dl.get_observations([active, *hidden], track_retrieval=False)

    for name, ids in {
        "get_observations": {m.id for m in by_id},
        "search hybrid": {m.id for m in hybrid.results},
        "search browse": {m.id for m in browse.results},
        "search_by_concept": {m.id for m in concept["results"]},
        "timeline window": {m.id for m in window.results},
        "timeline anchor": {m.id for m in anchored.results},
        "wake-up": {m.id for m in wake_up},
    }.items():
        assert active in ids, name
        assert not ids & hidden, name
    assert anchored.anchor_id == active


async def test_hidden_anchor_returns_no_timeline(db: str) -> None:
    _, hidden = await _seed(db)
    dl = PostgresDataLayer()
    for memory_id in hidden:
        result = await dl.timeline(TimelineParams(anchor=memory_id))
        assert result.results == []


async def test_get_context_skips_quarantined_sessions(db: str) -> None:
    pool = await postgres.get_pool()
    dl = PostgresDataLayer()
    marker = uuid.uuid4().hex
    async with pool.acquire() as conn:
        quarantine_id = await dl._resolve_index_id(conn, QUARANTINE_PROJECT)
        await conn.execute(
            """INSERT INTO sessions (session_id, index_id, project, started_at)
               VALUES ($1, $2, $3, NOW() + interval '1 day')""",
            f"quarantined-{marker}",
            quarantine_id,
            QUARANTINE_PROJECT,
        )
    try:
        context = await dl.get_context(limit=50)
        assert f"quarantined-{marker}" not in {s["session_id"] for s in context["sessions"]}
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM sessions WHERE session_id = $1", f"quarantined-{marker}")


@pytest.mark.parametrize(
    ("stored", "query"),
    [
        ("Wir haben die Verträge mit dem Lieferanten gekündigt", "Lieferant Vertrag"),
        ("The supplier contracts were renewed last spring", "renewing contract"),
    ],
)
async def test_full_text_search_matches_german_and_english(db: str, stored: str, query: str) -> None:
    marker = uuid.uuid4().hex[:8]
    memory_id = await _insert(db, f"{stored} {marker}", {})
    result = await PostgresDataLayer().timeline(
        TimelineParams(query=f"{query} {marker}", project=db, depth_before=0, depth_after=0)
    )
    assert result.anchor_id == memory_id


async def test_replaying_a_memory_ten_times_stores_it_once(db: str) -> None:
    dl = PostgresDataLayer()
    text = f"Replay check {uuid.uuid4().hex}"
    ids = set()
    for attempt in range(10):
        spacing = "  " if attempt % 2 else " "
        result = await dl.save_memory(
            SaveMemoryParams(
                text=text.replace(" ", spacing),
                project=db,
                metadata={"hygiene_test": "true"},
                provenance=_PROVENANCE,
            )
        )
        ids.add(result.id)
    assert len(ids) == 1


async def test_old_content_still_deduplicates(db: str) -> None:
    text = f"Old entry {uuid.uuid4().hex}"
    dl = PostgresDataLayer()
    first = await dl.save_memory(
        SaveMemoryParams(text=text, project=db, metadata={"hygiene_test": "true"}, provenance=_PROVENANCE)
    )
    pool = await postgres.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE memories SET created_at = NOW() - interval '400 days' WHERE id = $1", first.id
        )
    again = await dl.save_memory(
        SaveMemoryParams(text=text, project=db, metadata={"hygiene_test": "true"}, provenance=_PROVENANCE)
    )
    assert again.duplicate_of == first.id


async def test_negated_and_dated_decisions_survive_as_distinct_entries(db: str) -> None:
    dl = PostgresDataLayer()
    suffix = uuid.uuid4().hex[:6]
    texts = [
        f"Renew contract {suffix}",
        f"Do NOT renew contract {suffix}",
        f"2026-01-05: Renew contract {suffix}",
        f"2026-06-05: Renew contract {suffix}",
    ]
    saved = []
    for text in texts:
        result = await dl.save_memory(
            SaveMemoryParams(
                text=text,
                type="decision",
                project=db,
                metadata={"hygiene_test": "true"},
                provenance=_PROVENANCE,
                
            )
        )
        assert result.duplicate_of is None, text
        saved.append(result.id)
    assert len(set(saved)) == len(texts)
    found = await dl.search(SearchParams(query=f"renew contract {suffix}", project=db, limit=20))
    assert set(saved) <= {m.id for m in found.results}


async def test_same_content_from_two_sources_keeps_both_copies(db: str) -> None:
    dl = PostgresDataLayer()
    text = f"Shared paragraph {uuid.uuid4().hex}"
    ids = []
    for source_ref in ("file:notes/a.md", "file:notes/b.md", "file:notes/a.md"):
        result = await dl.save_memory(
            SaveMemoryParams(
                text=text,
                project=db,
                metadata={"hygiene_test": "true", "source_ref": source_ref},
                provenance=_PROVENANCE,
            )
        )
        ids.append(result.id)
    assert ids[0] != ids[1]
    assert ids[2] == ids[0]


async def test_provenance_source_scopes_dedup(db: str) -> None:
    dl = PostgresDataLayer()
    text = f"Provenance scoped {uuid.uuid4().hex}"
    ids = []
    for ref in ("agent-session:test:one", "agent-session:test:two", "agent-session:test:one"):
        result = await dl.save_memory(
            SaveMemoryParams(
                text=text,
                project=db,
                metadata={"hygiene_test": "true"},
                provenance={"producer": "test-suite", "source_ref": ref},
            )
        )
        ids.append(result.id)
    assert ids[0] != ids[1]
    assert ids[2] == ids[0]


async def test_update_refreshes_dedup_hashes(db: str) -> None:
    dl = PostgresDataLayer()
    old_text = f"Before edit {uuid.uuid4().hex}"
    new_text = f"After edit {uuid.uuid4().hex}"
    first = await dl.save_memory(
        SaveMemoryParams(text=old_text, project=db, metadata={"hygiene_test": "true"}, provenance=_PROVENANCE)
    )
    await dl.update_memory(UpdateMemoryParams(id=first.id, text=new_text))
    old_again = await dl.save_memory(
        SaveMemoryParams(text=old_text, project=db, metadata={"hygiene_test": "true"}, provenance=_PROVENANCE)
    )
    new_again = await dl.save_memory(
        SaveMemoryParams(text=new_text, project=db, metadata={"hygiene_test": "true"}, provenance=_PROVENANCE)
    )
    assert old_again.duplicate_of is None
    assert new_again.duplicate_of == first.id


async def test_new_revision_of_one_source_is_stored(db: str) -> None:
    dl = PostgresDataLayer()
    text = f"Revisioned note {uuid.uuid4().hex}"
    first = await dl.save_memory(
        SaveMemoryParams(
            text=text,
            project=db,
            metadata={"hygiene_test": "true", "source_ref": "file:r.md", "revision": "1"},
            provenance=_PROVENANCE,
        )
    )
    second = await dl.save_memory(
        SaveMemoryParams(
            text=text,
            project=db,
            metadata={"hygiene_test": "true", "source_ref": "file:r.md", "revision": "2"},
            provenance=_PROVENANCE,
        )
    )
    assert second.duplicate_of is None
    assert second.id != first.id


async def test_insert_writes_no_similar_to_relationships(db: str) -> None:
    dl = PostgresDataLayer()
    await _insert(db, f"neighbour {uuid.uuid4().hex}", {})
    result = await dl.save_memory(
        SaveMemoryParams(
            text=f"fresh insert {uuid.uuid4().hex}",
            project=db,
            metadata={"hygiene_test": "true"},
            provenance=_PROVENANCE,
        )
    )
    await dl._embed_memory_only(result.id, "fresh insert")
    pool = await postgres.get_pool()
    async with pool.acquire() as conn:
        embedded = await conn.fetchval("SELECT embedding IS NOT NULL FROM memories WHERE id = $1", result.id)
        links = await conn.fetchval(
            """SELECT COUNT(*) FROM memory_relationships
               WHERE relation_type = 'similar_to' AND (source_id = $1 OR target_id = $1)""",
            result.id,
        )
    assert embedded
    assert links == 0


async def test_pii_hint_routes_new_memory_to_quarantine(db: str) -> None:
    dl = PostgresDataLayer()
    result = await dl.save_memory(
        SaveMemoryParams(
            text=f"Private thread {uuid.uuid4().hex}",
            type="correspondence",
            project="people",
            metadata={"hygiene_test": "true", "contains_pii_hint": True},
            provenance=_PROVENANCE,
        )
    )
    pool = await postgres.get_pool()
    async with pool.acquire() as conn:
        project = await conn.fetchval(
            """SELECT mi.name FROM memories m JOIN memory_indexes mi ON mi.id = m.index_id
               WHERE m.id = $1""",
            result.id,
        )
    assert project == QUARANTINE_PROJECT
