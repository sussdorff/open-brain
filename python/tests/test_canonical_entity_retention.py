"""Tests for canonical entity retention during automated maintenance."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from open_brain.data_layer.interface import (
    DecayParams,
    Memory,
)
from open_brain.data_layer.postgres import PostgresDataLayer


def _pool(conn: AsyncMock) -> MagicMock:
    @asynccontextmanager
    async def fake_acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = fake_acquire
    return pool


def _row(
    memory_id: int,
    *,
    access_count: int = 0,
    metadata: dict | None = None,
    memory_type: str = "observation",
) -> MagicMock:
    data = {
        "id": memory_id,
        "index_id": 1,
        "session_id": None,
        "type": memory_type,
        "title": f"Memory {memory_id}",
        "subtitle": None,
        "narrative": None,
        "content": "shared content",
        "metadata": metadata or {},
        "priority": 0.5,
        "stability": "stable",
        "access_count": access_count,
        "last_accessed_at": None,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "importance": "medium",
    }
    row = MagicMock()
    row.__getitem__ = lambda self, key: data[key]
    row.get = lambda key, default=None: data.get(key, default)
    return row


def _id_row(memory_id: int) -> MagicMock:
    row = MagicMock()
    row.__getitem__ = lambda self, key: memory_id if key == "id" else None
    return row


def _sim_row(id1: int, id2: int, similarity: float = 0.95) -> MagicMock:
    data = {"id1": id1, "id2": id2, "similarity": similarity}
    row = MagicMock()
    row.__getitem__ = lambda self, key: data[key]
    return row


def _memory(memory_id: int, *, metadata: dict | None = None) -> Memory:
    return Memory(
        id=memory_id,
        index_id=1,
        session_id=None,
        type="observation",
        title="Duplicate title",
        subtitle=None,
        narrative=None,
        content="Duplicate content",
        metadata=metadata or {},
        priority=0.5,
        stability="stable",
        access_count=0,
        last_accessed_at=None,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        user_id=None,
        importance="medium",
    )


def _canonical_metadata(kind: str = "concept") -> dict:
    return {"canonical_entity": True, "canonical_kind": kind}


def test_shared_sql_guard_uses_metadata_canonical_entity_marker() -> None:
    """All SQL sites should reuse the canonical metadata protection predicate."""
    from open_brain.data_layer.postgres import canonical_entity_protection_predicate

    assert canonical_entity_protection_predicate() == (
        "(metadata->>'canonical_entity') IS DISTINCT FROM 'true'"
    )
    assert canonical_entity_protection_predicate("m") == (
        "(m.metadata->>'canonical_entity') IS DISTINCT FROM 'true'"
    )


@pytest.mark.asyncio
async def test_decay_dry_run_excludes_and_counts_protected_canonical_entities() -> None:
    """Decay dry-runs exclude canonical entities and report skipped candidates."""
    conn = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=[1, 0, 0, 2])
    dl = PostgresDataLayer()

    with patch("open_brain.data_layer.postgres.get_pool", return_value=_pool(conn)):
        result = await dl.decay_memories(DecayParams(dry_run=True))

    decay_sql = conn.fetchval.call_args_list[0].args[0]
    protected_sql = conn.fetchval.call_args_list[3].args[0]
    assert "canonical_entity" in decay_sql
    assert "canonical_entity" in protected_sql
    assert result.protected_canonical_entities == 2


@pytest.mark.asyncio
async def test_recall_decay_update_has_canonical_mutation_guard() -> None:
    """Recall-triggered decay must guard the UPDATE mutation site."""
    conn = AsyncMock()
    dl = PostgresDataLayer()

    await dl._apply_recall_decay(conn, memory_id=42, importance="medium", access_count=0)

    sql = conn.execute.call_args.args[0]
    assert "canonical_entity" in sql


@pytest.mark.asyncio
async def test_materialize_archive_skips_canonical_entity_at_mutation_site() -> None:
    """materialize_archive must guard canonical entities at the mutation site.

    A canonical entity (non-critical importance) must be skipped as a success
    without invoking the archive/update callback, while an ordinary,
    non-critical memory is archived (priority -> 0.1) as before.
    """
    from open_brain.data_layer.materialize import materialize_archive

    update_fn = AsyncMock()

    canonical = _memory(80, metadata=_canonical_metadata("concept"))
    canonical_result = await materialize_archive(canonical, update_fn)

    assert canonical_result.success is True
    assert canonical_result.detail == "skipped: protected canonical entity"
    update_fn.assert_not_awaited()

    ordinary = _memory(81)
    ordinary_result = await materialize_archive(ordinary, update_fn)

    assert ordinary_result.success is True
    assert ordinary_result.detail == "Priority set to 0.1"
    update_fn.assert_awaited_once_with(81, 0.1)


