"""materialize: promote hands off, scaffold and archive write reviewed files, actions execute."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from open_brain.data_layer.interface import (
    Memory,
    TriageAction,
)
from open_brain.data_layer.materialize import (
    PROMOTE_HANDOFF_DETAIL,
    execute_triage_actions,
    materialize_archive,
    materialize_promote,
    materialize_scaffold,
)


def _make_memory(
    id: int,
    mem_type: str = "observation",
    title: str | None = "Test Memory",
    content: str = "Some content about something",
    priority: float = 0.5,
) -> Memory:
    return Memory(
        id=id,
        index_id=1,
        session_id=None,
        type=mem_type,
        title=title,
        subtitle=None,
        narrative=None,
        content=content,
        metadata={},
        priority=priority,
        stability="stable",
        access_count=3,
        last_accessed_at=None,
        created_at="2026-01-01",
        updated_at="2026-01-01",
    )


class TestMaterializePromote:
    def test_promote_ignores_materialize_path_and_writes_nothing(self, tmp_path):
        """promote hands off; a metadata.materialize_path is never created."""
        target = tmp_path / "nested" / "MEMORY.md"
        memory = _make_memory(1, "learning", title="Test Title", content="Test content here")
        memory.metadata["materialize_path"] = str(target)

        result = materialize_promote(memory)

        assert result.success is True
        assert result.action == "promote"
        assert result.memory_id == 1
        assert result.detail == PROMOTE_HANDOFF_DETAIL.format(memory_id=1)
        assert not target.exists()
        assert not target.parent.exists()

    def test_promote_leaves_existing_materialize_path_unchanged(self, tmp_path):
        """An existing file named by metadata.materialize_path keeps its bytes."""
        target = tmp_path / "MEMORY.md"
        target.write_text("# Existing Content\n")
        memory = _make_memory(1, title="New Memory", content="New content")
        memory.metadata["materialize_path"] = str(target)

        materialize_promote(memory)

        assert target.read_text() == "# Existing Content\n"

    def test_promote_handoff_names_memory_and_reviewed_route(self):
        """The handoff names the memory ID, the reviewed PR and the promotion ledger."""
        result = materialize_promote(_make_memory(42))

        assert "memory 42" in result.detail
        assert "pull request" in result.detail
        assert "memory-promotion.v1" in result.detail
        assert "promote_memory_authority" in result.detail

    def test_promote_does_not_touch_the_filesystem(self, tmp_path, monkeypatch):
        """No open or mkdir happens, even for a home-relative materialize_path."""
        monkeypatch.setenv("HOME", str(tmp_path))
        memory = _make_memory(3)
        memory.metadata["materialize_path"] = "~/.claude/CLAUDE.md"

        with patch("pathlib.Path.mkdir") as mkdir, patch("pathlib.Path.open") as path_open, \
                patch("builtins.open") as builtin_open:
            materialize_promote(memory)

        mkdir.assert_not_called()
        path_open.assert_not_called()
        builtin_open.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_execute_triage_actions_promote_writes_nothing(self, tmp_path):
        """The promote branch of execute_triage_actions returns the handoff only."""
        target = tmp_path / "MEMORY.md"
        memory = _make_memory(7, "learning", title="Task")
        memory.metadata["materialize_path"] = str(target)
        action = TriageAction(action="promote", memory_id=7, reason="learning",
                              memory_type="learning", memory_title="Task")

        results = await execute_triage_actions([action], {7: memory}, AsyncMock())

        assert [(r.memory_id, r.action, r.success) for r in results] == [(7, "promote", True)]
        assert results[0].detail == PROMOTE_HANDOFF_DETAIL.format(memory_id=7)
        assert not target.exists()

    def test_materialize_tool_description_documents_promote_handoff(self):
        """The MCP tool description says promote hands off and writes no file."""
        from open_brain.server import mcp

        tool = next(t for t in mcp._tool_manager.list_tools() if t.name == "materialize_memories")
        assert "promote→returns a handoff" in tool.description
        assert "MEMORY.md" in tool.description
        assert "materialize_path" in tool.description
        assert "promote→writes" not in tool.description


class TestMaterializeScaffold:
    def test_scaffold_delegates_issue_creation_without_running_a_process(self):
        """scaffold creates no work item itself; it hands off to a hosted issue."""
        memory = _make_memory(1, title="Fix the thing", content="We should fix the thing")

        with patch("subprocess.run") as mock_run:
            result = materialize_scaffold(memory)

        mock_run.assert_not_called()
        assert result.success is True
        assert result.action == "scaffold"
        assert result.memory_id == 1
        assert "ccore tracker create" in result.detail

    @pytest.mark.asyncio
    async def test_execute_triage_actions_scaffold_spawns_no_process(self):
        """The scaffold branch of execute_triage_actions shells out to nothing."""
        memory = _make_memory(7, title="Task")
        action = TriageAction(action="scaffold", memory_id=7, reason="todo",
                              memory_type="observation", memory_title="Task")

        with patch("subprocess.run") as mock_run:
            results = await execute_triage_actions([action], {7: memory}, AsyncMock())

        mock_run.assert_not_called()
        assert [(r.action, r.success) for r in results] == [("scaffold", True)]
        assert "ccore tracker create" in results[0].detail


class TestMaterializeArchive:
    @pytest.mark.asyncio
    async def test_archive_calls_update_fn(self):
        """archive action calls update_fn with priority=0.1."""
        memory = _make_memory(99)
        update_fn = AsyncMock()

        result = await materialize_archive(memory, update_fn)

        assert result.success is True
        assert result.action == "archive"
        update_fn.assert_awaited_once_with(99, 0.1)

    @pytest.mark.asyncio
    async def test_archive_handles_update_error(self):
        """archive returns failure when update_fn raises."""
        memory = _make_memory(99)
        update_fn = AsyncMock(side_effect=RuntimeError("DB error"))

        result = await materialize_archive(memory, update_fn)

        assert result.success is False
        assert "Archive failed" in result.detail

    @pytest.mark.asyncio
    async def test_archive_skips_critical_importance(self):
        """archive does NOT call update_fn for critical importance memories."""
        memory = _make_memory(42)
        memory.importance = "critical"
        update_fn = AsyncMock()

        result = await materialize_archive(memory, update_fn)

        update_fn.assert_not_awaited()
        assert result.success is True
        assert result.action == "archive"
        assert result.detail == "skipped: protected importance"

    @pytest.mark.asyncio
    async def test_archive_skips_high_importance(self):
        """archive does NOT call update_fn for high importance memories."""
        memory = _make_memory(43)
        memory.importance = "high"
        update_fn = AsyncMock()

        result = await materialize_archive(memory, update_fn)

        update_fn.assert_not_awaited()
        assert result.success is True
        assert result.action == "archive"
        assert result.detail == "skipped: protected importance"

    @pytest.mark.asyncio
    async def test_archive_proceeds_for_medium_importance(self):
        """archive calls update_fn normally for medium importance memories."""
        memory = _make_memory(44)
        memory.importance = "medium"
        update_fn = AsyncMock()

        result = await materialize_archive(memory, update_fn)

        update_fn.assert_awaited_once_with(44, 0.1)
        assert result.success is True
        assert result.detail == "Priority set to 0.1"

    @pytest.mark.asyncio
    async def test_archive_proceeds_for_low_importance(self):
        """archive calls update_fn normally for low importance memories."""
        memory = _make_memory(45)
        memory.importance = "low"
        update_fn = AsyncMock()

        result = await materialize_archive(memory, update_fn)

        update_fn.assert_awaited_once_with(45, 0.1)
        assert result.success is True
        assert result.detail == "Priority set to 0.1"


class TestExecuteTriageActions:
    @pytest.mark.asyncio
    async def test_keep_is_noop(self):
        """keep action produces a success no-op result."""
        memory = _make_memory(1)
        action = TriageAction(
            action="keep", memory_id=1, reason="Fine", memory_type="observation", memory_title="T"
        )

        results = await execute_triage_actions(
            [action], {1: memory}, AsyncMock()
        )

        assert results[0].success is True
        assert results[0].action == "keep"
        assert "No-op" in results[0].detail

    @pytest.mark.asyncio
    async def test_missing_memory_produces_failure(self):
        """Actions for missing memory IDs produce failure results."""
        action = TriageAction(
            action="keep", memory_id=999, reason="Missing", memory_type="observation", memory_title=None
        )

        results = await execute_triage_actions([action], {}, AsyncMock())

        assert results[0].success is False
        assert "not found" in results[0].detail

    @pytest.mark.asyncio
    async def test_merge_is_not_executed(self):
        """merge is retired: the action reports failure and changes nothing."""
        memory = _make_memory(1)
        action = TriageAction(
            action="merge", memory_id=1, reason="Dup", memory_type="observation", memory_title="T"
        )

        results = await execute_triage_actions([action], {1: memory}, AsyncMock())

        assert results[0].success is False
        assert "retired" in results[0].detail

