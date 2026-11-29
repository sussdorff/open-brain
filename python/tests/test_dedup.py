"""Tests for auto-deduplication at store time (open-brain-qrw).

9 test variants:
1. skip-unchanged (regression): dedup_mode="skip" (default), hybrid_search NOT called.
2. merge-hit: dedup_mode="merge", similarity > threshold → returned id equals existing_id.
3. merge-miss: dedup_mode="merge", similarity below threshold → new row inserted.
4. duplicate_of precedence: SaveMemoryParams(duplicate_of=42, dedup_mode="merge") → embed_query NOT called.
5. access_count invariant: After merge, the UPDATE SQL must NOT include "access_count" or "last_accessed_at".
6. importance rank preservation (higher wins): incoming higher → post-merge uses incoming.
7. importance rank preservation (existing wins): existing higher → post-merge uses existing.
8. updated_at-only constraint: After merge, only updated_at/importance/priority/content may change.
9. default value: SaveMemoryParams(text=...) without dedup_mode → behaves as skip (no embed call).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from open_brain.data_layer.postgres import PostgresDataLayer


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _make_pool(conn: AsyncMock) -> MagicMock:
    """Build a properly structured asyncpg pool mock."""

    @asynccontextmanager
    async def fake_acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = fake_acquire
    return pool


def _make_insert_row(memory_id: int = 99) -> MagicMock:
    """Row returned by INSERT RETURNING id."""
    row = MagicMock()
    row.__getitem__ = lambda self, key: memory_id if key == "id" else None
    return row


def _make_match_row(
    memory_id: int = 42,
    importance: str = "medium",
    priority: float = 0.5,
    content: str = "existing content",
    similarity: float = 0.95,
) -> MagicMock:
    """Row returned by vector similarity SELECT."""
    data = {
        "id": memory_id,
        "importance": importance,
        "priority": priority,
        "content": content,
        "similarity": similarity,
    }
    row = MagicMock()
    row.__getitem__ = lambda self, key: data[key]
    row.get = lambda key, default=None: data.get(key, default)
    return row


# ─── Test 1: skip-unchanged (regression) ─────────────────────────────────────


class TestDedupSkipUnchanged:
    """T1: dedup_mode='skip' (default) — hybrid_search / embed_query NOT called."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 2: merge-hit ────────────────────────────────────────────────────────


class TestDedupMergeHit:
    """T2: dedup_mode='merge', similarity > threshold → returns existing id, no new row."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 3: merge-miss ───────────────────────────────────────────────────────


class TestDedupMergeMiss:
    """T3: dedup_mode='merge', similarity below threshold → new row inserted normally."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 4: duplicate_of precedence ─────────────────────────────────────────


class TestDuplicateOfPrecedence:
    """T4: When duplicate_of is set, dedup_mode='merge' is ignored; embed NOT called."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 5: access_count invariant ──────────────────────────────────────────


class TestMergeAccessCountInvariant:
    """T5: After merge, the UPDATE SQL must NOT include 'access_count' or 'last_accessed_at'."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 6: importance rank preservation (higher wins) ──────────────────────


class TestMergeImportanceHigherWins:
    """T6: When incoming importance > existing importance, post-merge uses incoming."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 7: importance rank preservation (existing wins) ────────────────────


class TestMergeImportanceExistingWins:
    """T7: When existing importance > incoming importance, post-merge uses existing."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 8: updated_at-only constraint ──────────────────────────────────────


class TestMergeUpdatedAtConstraint:
    """T8: After merge, UPDATE SQL must only touch updated_at, importance (not access_count/last_accessed_at/priority)."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

# ─── Test 9: default value (no dedup_mode) ───────────────────────────────────


class TestDedupDefaultValue:
    """T9: SaveMemoryParams without dedup_mode defaults to 'skip' behavior."""

    @pytest.fixture
    def dl(self) -> PostgresDataLayer:
        return PostgresDataLayer()

