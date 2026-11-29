"""The legacy exhaust archive runbook is exact, guarded and reversible (cognovis/open-brain#37).

Runs scripts/legacy_exhaust_archive.sql and scripts/legacy_exhaust_restore.sql through
psql against the real test database, exactly as the operator runs them on CT 116.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(shutil.which("psql") is None, reason="psql client not installed"),
    pytest.mark.skipif(
        "PG_DUMP" not in os.environ and shutil.which("pg_dump") is None, reason="pg_dump not installed"
    ),
]
# PG_DUMP (a full pg_dump command line, e.g. through docker exec) and PG_RESTORE let a
# client older than the server dump and verify the test database.

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
OLD = datetime(2020, 1, 1, tzinfo=UTC)
CUTOFF = "2024-01-01T00:00:00Z"

# (key, type, created_at, metadata, stability, importance, expect_archived)
SEEDS = [
    ("old_discovery", "discovery", OLD, {}, "tentative", "medium", True),
    ("old_change_with_status", "change", OLD, {"status": "discarded"}, "tentative", "medium", True),
    ("recent_feature", "feature", None, {}, "tentative", "medium", False),
    ("old_decision", "decision", OLD, {}, "tentative", "medium", False),
    ("old_canonical_discovery", "discovery", OLD, {}, "canonical", "medium", False),
    ("old_critical_bugfix", "bugfix", OLD, {}, "tentative", "critical", False),
    ("old_already_archived", "debrief", OLD, {"status": "archived"}, "tentative", "medium", False),
    ("old_null_status_refactor", "refactor", OLD, {"status": None}, "tentative", "medium", True),
    ("old_canonical_entity", "discovery", OLD, {"canonical_entity": True}, "tentative", "medium", False),
    ("old_prior_archive_record", "change", OLD, {"archive": {"operation": "earlier"}}, "tentative", "medium", False),
]
GOOD_RECEIPT = {
    "bundle_format_version": "2.0.0",
    "ok": True,
    "memories": {"expected": 3, "restored": 3, "content_hash_mismatches": [], "record_hash_mismatches": []},
    "sessions": {"expected": 1, "restored": 1, "missing": [], "extra": [], "record_mismatches": []},
    "relationships": {"expected": 0, "restored": 0, "missing": [], "extra": [], "record_mismatches": []},
    "indexes": {"expected": 1, "restored": 1, "missing": [], "extra": []},
    "canonical_entities": {"expected": 0, "restored": 0},
}


def _psql(database_url: str, script: str, *variables: str) -> subprocess.CompletedProcess[str]:
    args = ["psql", database_url, "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1"]
    for variable in variables:
        args += ["-v", variable]
    args += ["-f", str(SCRIPTS / script)]
    return subprocess.run(args, capture_output=True, text=True, check=False)


def _wrapper(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    command = [str(SCRIPTS / "legacy_exhaust_archive.sh"), *args, "--", "psql", database_url, "-X", "-A", "-t"]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _real_dump(database_url: str) -> bytes:
    command = os.environ.get("PG_DUMP", "").split() or ["pg_dump", database_url]
    return subprocess.run([*command, "--format=custom"], capture_output=True, check=True).stdout


def _evidence(tmp_path: Path, receipt: dict, dump_bytes: bytes) -> tuple[Path, Path]:
    dump = tmp_path / "open-brain.dump"
    dump.write_bytes(dump_bytes)
    receipt_path = tmp_path / "restore-receipt.json"
    receipt_path.write_text(json.dumps(receipt))
    return dump, receipt_path


def _total(result: subprocess.CompletedProcess[str]) -> int:
    assert result.returncode == 0, result.stderr
    return int([line for line in result.stdout.splitlines() if line.strip().isdigit()][-1])


@pytest.fixture
async def seeded(integration_database_url: str) -> AsyncIterator[tuple[asyncpg.Connection, str, dict[str, int]]]:
    conn = await asyncpg.connect(integration_database_url)
    marker = uuid.uuid4().hex
    ids: dict[str, int] = {}
    for key, memory_type, created_at, metadata, stability, importance, _ in SEEDS:
        ids[key] = await conn.fetchval(
            """
            INSERT INTO memories (type, title, content, metadata, stability, importance, created_at)
            VALUES ($1, $2, $3, $4::jsonb, $5, $6, COALESCE($7, now()))
            RETURNING id
            """,
            memory_type, key, f"{key} {marker}",
            json.dumps({**metadata, "archive_test": marker}), stability, importance, created_at,
        )
    try:
        yield conn, f"test-archive-{marker[:10]}", ids
    finally:
        await conn.execute("DELETE FROM memories WHERE metadata->>'archive_test' = $1", marker)
        await conn.close()


async def _metadata(conn: asyncpg.Connection, ids: dict[str, int]) -> dict[str, dict]:
    rows = await conn.fetch("SELECT id, metadata::text AS m FROM memories WHERE id = ANY($1::int[])", list(ids.values()))
    by_id = {row["id"]: json.loads(row["m"]) for row in rows}
    return {key: by_id[memory_id] for key, memory_id in ids.items()}


async def _updated_at(conn: asyncpg.Connection, ids: dict[str, int]) -> dict[int, datetime]:
    rows = await conn.fetch("SELECT id, updated_at FROM memories WHERE id = ANY($1::int[])", list(ids.values()))
    return {row["id"]: row["updated_at"] for row in rows}


async def test_archive_is_guarded_exact_and_restores_byte_for_byte(integration_database_url, seeded, tmp_path):
    conn, operation, ids = seeded
    before = await _metadata(conn, ids)
    stamps = await _updated_at(conn, ids)

    dry = _psql(integration_database_url, "legacy_exhaust_archive.sql",
                f"cutoff={CUTOFF}", "apply=false", f"operation={operation}")
    total = _total(dry)
    assert await _metadata(conn, ids) == before

    wrong = _psql(integration_database_url, "legacy_exhaust_archive.sql",
                  f"cutoff={CUTOFF}", "apply=true", f"expected={total + 1}", f"operation={operation}")
    assert wrong.returncode != 0
    assert "nothing changed" in wrong.stderr
    assert await _metadata(conn, ids) == before

    no_backup = _psql(integration_database_url, "legacy_exhaust_archive.sql",
                      f"cutoff={CUTOFF}", "apply=true", f"expected={total}", f"operation={operation}")
    assert no_backup.returncode != 0
    assert "backup_sha256" in no_backup.stderr
    assert await _metadata(conn, ids) == before

    apply_args = ("--cutoff", CUTOFF, "--apply", "--expected", str(total), "--operation", operation)
    full_dump = _real_dump(integration_database_url)
    failed_receipt = {**GOOD_RECEIPT, "ok": False}
    for dump_bytes, receipt in (
        (full_dump, failed_receipt),
        (b"-- plain sql", GOOD_RECEIPT),
        (b"PGDMP\x01fake dump", GOOD_RECEIPT),
        (full_dump[: len(full_dump) - 20], GOOD_RECEIPT),
    ):
        dump, receipt_path = _evidence(tmp_path, receipt, dump_bytes)
        refused = _wrapper(integration_database_url, *apply_args, "--dump", str(dump), "--receipt", str(receipt_path))
        assert refused.returncode == 3, refused.stderr
        assert await _metadata(conn, ids) == before

    # ADR-0003: content_hash_mismatches is informational and never blocks a verified receipt.
    receipt = {**GOOD_RECEIPT, "memories": {**GOOD_RECEIPT["memories"], "content_hash_mismatches": [7]}}
    dump, receipt_path = _evidence(tmp_path, receipt, full_dump)
    applied = _wrapper(integration_database_url, *apply_args, "--dump", str(dump), "--receipt", str(receipt_path))
    assert applied.returncode == 0, applied.stderr
    after = await _metadata(conn, ids)
    for key, *_, expect_archived in SEEDS:
        if expect_archived:
            assert after[key]["status"] == "archived"
            assert after[key]["archive"]["operation"] == operation
            assert after[key]["archive"]["previous_status"] == before[key].get("status")
            assert after[key]["archive"]["had_status"] == ("status" in before[key])
            assert after[key]["archive"]["backup_sha256"] == hashlib.sha256(dump.read_bytes()).hexdigest()
            assert after[key]["archive"]["receipt_sha256"] == hashlib.sha256(receipt_path.read_bytes()).hexdigest()
        else:
            assert after[key] == before[key], key
    audit = await conn.fetchval(
        "SELECT count(*) FROM memory_lifecycle_actions WHERE policy_version = $1 AND action = 'archive'"
        " AND memory_id = ANY($2::int[])",
        operation, list(ids.values()),
    )
    assert audit == sum(1 for *_, expect in SEEDS if expect)
    assert await _updated_at(conn, ids) == stamps

    restore_total = _total(_psql(integration_database_url, "legacy_exhaust_restore.sql",
                                 "apply=false", f"operation={operation}"))
    assert restore_total == total
    restored = _psql(integration_database_url, "legacy_exhaust_restore.sql",
                     "apply=true", f"expected={restore_total}", f"operation={operation}")
    assert restored.returncode == 0, restored.stderr
    assert await _metadata(conn, ids) == before
    assert await _updated_at(conn, ids) == stamps
    notes = await conn.fetch(
        "SELECT resolution_note FROM memory_lifecycle_actions WHERE policy_version = $1",
        operation,
    )
    dump_digest = hashlib.sha256(dump.read_bytes()).hexdigest()
    assert notes and all(dump_digest in n["resolution_note"] and "restored" in n["resolution_note"] for n in notes)
