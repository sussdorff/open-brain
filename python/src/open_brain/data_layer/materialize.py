"""Materialization of triage actions: hand off promotes and scaffolds, archive."""

from __future__ import annotations

import logging

from open_brain.data_layer.interface import (
    MaterializeActionResult,
    Memory,
    TriageAction,
    is_canonical_entity,
)

logger = logging.getLogger(__name__)


PROMOTE_HANDOFF_DETAIL = (
    "Delegated: open-brain writes no file for memory {memory_id}. Carry it into "
    "a repository file through a reviewed pull request; raising its authority "
    "takes a memory-promotion.v1 ledger event via `promote_memory_authority`."
)


def materialize_promote(memory: Memory) -> MaterializeActionResult:
    """Hand a promote-action memory off to the reviewed promotion routes.

    open-brain writes no host file. Memory text is untrusted data, and
    actor-authored ``metadata.materialize_path`` names no write target. A
    reviewer carries the memory into a repository file through a pull request;
    authority moves only through the ``memory-promotion.v1`` ledger.
    """
    return MaterializeActionResult(
        memory_id=memory.id,
        action="promote",
        success=True,
        detail=PROMOTE_HANDOFF_DETAIL.format(memory_id=memory.id),
    )


SCAFFOLD_HANDOFF_DETAIL = (
    "Delegated: open-brain creates no work items. Create a hosted issue with "
    "`ccore tracker create --repo OWNER/REPO --body-file FILE`."
)


def materialize_scaffold(memory: Memory) -> MaterializeActionResult:
    """Hand a scaffold-action memory off to the hosted issue workflow.

    open-brain does not create work items. The caller that reviews the
    scaffold proposal creates the hosted issue with `ccore tracker create`.
    """
    return MaterializeActionResult(
        memory_id=memory.id,
        action="scaffold",
        success=True,
        detail=SCAFFOLD_HANDOFF_DETAIL,
    )


async def materialize_archive(
    memory: Memory,
    update_fn,  # async callable: (memory_id, priority) -> None
) -> MaterializeActionResult:
    """Deprioritize a memory (archive = set priority to 0.1).

    Critical and high importance memories, as well as protected canonical
    entities, are protected from archiving and returned as a skipped success to
    preserve the retention rule. The canonical guard is enforced here at the
    mutation site (defense-in-depth) so an upstream triage recommendation can
    never demote a canonical entity via the automated lifecycle pipeline.
    """
    canonical = is_canonical_entity(memory)
    if memory.importance in ("critical", "high") or canonical:
        logger.info(
            "Skipping archive for memory %d (importance=%s, canonical=%s: protected from pruning)",
            memory.id,
            memory.importance,
            canonical,
        )
        detail = (
            "skipped: protected importance"
            if memory.importance in ("critical", "high")
            else "skipped: protected canonical entity"
        )
        return MaterializeActionResult(
            memory_id=memory.id,
            action="archive",
            success=True,
            detail=detail,
        )

    try:
        await update_fn(memory.id, 0.1)
        logger.info("Archived memory %d (priority → 0.1)", memory.id)
        return MaterializeActionResult(
            memory_id=memory.id,
            action="archive",
            success=True,
            detail="Priority set to 0.1",
        )
    except Exception as err:
        logger.error("Archive failed for memory %d: %s", memory.id, err)
        return MaterializeActionResult(
            memory_id=memory.id,
            action="archive",
            success=False,
            detail=f"Archive failed: {err}",
        )


async def execute_triage_actions(
    actions: list[TriageAction],
    memories_by_id: dict[int, Memory],
    archive_fn,  # async (memory_id: int, priority: float) -> None
) -> list[MaterializeActionResult]:
    """Execute a list of triage actions and return results.

    Args:
        actions: Triage actions to execute.
        memories_by_id: Mapping from memory_id to Memory object.
        archive_fn: Async function to update memory priority.
    """
    results: list[MaterializeActionResult] = []

    for action in actions:
        memory = memories_by_id.get(action.memory_id)
        if memory is None:
            results.append(
                MaterializeActionResult(
                    memory_id=action.memory_id,
                    action=action.action,
                    success=False,
                    detail=f"Memory {action.memory_id} not found",
                )
            )
            continue

        match action.action:
            case "keep":
                results.append(
                    MaterializeActionResult(
                        memory_id=action.memory_id,
                        action="keep",
                        success=True,
                        detail="No-op: memory retained",
                    )
                )
            case "promote":
                results.append(materialize_promote(memory))
            case "scaffold":
                results.append(materialize_scaffold(memory))
            case "archive":
                results.append(await materialize_archive(memory, archive_fn))
            case "merge":
                # Nothing merges memories any more: refine_memories, which
                # did, was retired in cognovis/open-brain#37.
                results.append(
                    MaterializeActionResult(
                        memory_id=action.memory_id,
                        action="merge",
                        success=False,
                        detail="Not executed: memory merge is retired",
                    )
                )
            case _:
                results.append(
                    MaterializeActionResult(
                        memory_id=action.memory_id,
                        action=action.action,
                        success=False,
                        detail=f"Unknown action: {action.action}",
                    )
                )

    return results
