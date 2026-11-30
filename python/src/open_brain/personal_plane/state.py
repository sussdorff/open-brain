"""Host-local plane state: revocations, the answer cache and source snapshots.

One SQLite file on the host that runs the plane. Revocation entries match a
source id exactly, or every source id under an entry ending in ``/``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS revocations (
    source_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    revoked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS answer_cache (
    cache_key TEXT PRIMARY KEY,
    consumer TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS answer_cache_sources (
    cache_key TEXT NOT NULL REFERENCES answer_cache(cache_key) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    PRIMARY KEY (cache_key, source_id)
);
CREATE TABLE IF NOT EXISTS answer_cache_inputs (
    cache_key TEXT NOT NULL REFERENCES answer_cache(cache_key) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    location TEXT NOT NULL,
    span_sha256 TEXT NOT NULL,
    PRIMARY KEY (cache_key, source_id, revision, location, span_sha256)
);
CREATE TABLE IF NOT EXISTS snapshots (
    source_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    content TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    PRIMARY KEY (source_id, revision)
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def matches(entry: str, source_id: str) -> bool:
    """True when a revocation entry covers a source id."""
    return source_id == entry or (entry.endswith("/") and source_id.startswith(entry))


@dataclass(frozen=True)
class ModelInput:
    """One passage that reached the model: its source, revision, location and a hash of its verbatim span."""

    source_id: str
    revision: str
    location: str
    span_sha256: str


@dataclass(frozen=True)
class CachedAnswer:
    payload: dict[str, Any]
    depends_on: tuple[str, ...]
    inputs: tuple[ModelInput, ...]


class PlaneState:
    """Revocation registry, answer cache and point-in-time snapshot store."""

    def __init__(self, path: Path) -> None:
        self._path = path.expanduser()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(_SCHEMA)
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # -- revocation -------------------------------------------------------

    def revoke(self, source_id: str, *, reason: str) -> None:
        if not source_id or not reason:
            raise ValueError("revoke needs a source id and a reason")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO revocations(source_id, reason, revoked_at) VALUES (?, ?, ?) "
                "ON CONFLICT(source_id) DO UPDATE SET reason = excluded.reason",
                (source_id, reason, _now()),
            )

    def revocations(self) -> list[tuple[str, str, str]]:
        with self._connect() as conn:
            return list(conn.execute("SELECT source_id, reason, revoked_at FROM revocations ORDER BY source_id"))

    def is_revoked(self, source_id: str) -> bool:
        with self._connect() as conn:
            entries = [row[0] for row in conn.execute("SELECT source_id FROM revocations")]
        return any(matches(entry, source_id) for entry in entries)

    # -- answer cache -----------------------------------------------------

    @staticmethod
    def cache_key(consumer_key: str, question: str) -> str:
        normalized = " ".join(question.lower().split())
        return hashlib.sha256(f"{consumer_key}\x00{normalized}".encode()).hexdigest()

    def cache_put(
        self, consumer_key: str, question: str, payload: dict[str, Any], inputs: Sequence[ModelInput]
    ) -> None:
        """Cache an answer with every passage that reached the model, cited or not."""
        key = self.cache_key(consumer_key, question)
        with self._connect() as conn:
            conn.execute("DELETE FROM answer_cache WHERE cache_key = ?", (key,))
            conn.execute(
                "INSERT INTO answer_cache(cache_key, consumer, payload, created_at) VALUES (?, ?, ?, ?)",
                (key, consumer_key, json.dumps(payload), _now()),
            )
            conn.executemany(
                "INSERT OR IGNORE INTO answer_cache_sources(cache_key, source_id) VALUES (?, ?)",
                [(key, source_id) for source_id in dict.fromkeys(i.source_id for i in inputs)],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO answer_cache_inputs(cache_key, source_id, revision, location, span_sha256) "
                "VALUES (?, ?, ?, ?, ?)",
                [(key, i.source_id, i.revision, i.location, i.span_sha256) for i in inputs],
            )

    def cache_get(self, consumer_key: str, question: str) -> CachedAnswer | None:
        """Return a cached answer only when none of the sources it depends on is revoked now."""
        key = self.cache_key(consumer_key, question)
        with self._connect() as conn:
            # One read transaction: the payload and its evidence come from the same
            # snapshot, so a concurrent cache_put cannot pair an old answer with new rows.
            conn.execute("BEGIN")
            row = conn.execute("SELECT payload FROM answer_cache WHERE cache_key = ?", (key,)).fetchone()
            if row is None:
                return None
            depends_on = tuple(
                r[0] for r in conn.execute("SELECT source_id FROM answer_cache_sources WHERE cache_key = ?", (key,))
            )
            inputs = tuple(
                ModelInput(*r)
                for r in conn.execute(
                    "SELECT source_id, revision, location, span_sha256 FROM answer_cache_inputs WHERE cache_key = ?",
                    (key,),
                )
            )
            entries = [r[0] for r in conn.execute("SELECT source_id FROM revocations")]
            if any(matches(entry, source_id) for entry in entries for source_id in depends_on):
                # End the read snapshot before the eviction write: upgrading it while a
                # concurrent revoke flush holds the write lock fails as "database is locked".
                conn.commit()
                conn.execute("DELETE FROM answer_cache WHERE cache_key = ?", (key,))
                return None
        return CachedAnswer(payload=json.loads(row[0]), depends_on=depends_on, inputs=inputs)

    def cache_flush(self, entry: str) -> int:
        """Delete every cached answer that depends on a source the entry covers."""
        with self._connect() as conn:
            keys = {
                key
                for key, source_id in conn.execute("SELECT cache_key, source_id FROM answer_cache_sources")
                if matches(entry, source_id)
            }
            conn.executemany("DELETE FROM answer_cache WHERE cache_key = ?", [(k,) for k in keys])
        return len(keys)

    def cache_entries_for(self, entry: str) -> int:
        with self._connect() as conn:
            return len(
                {
                    key
                    for key, source_id in conn.execute("SELECT cache_key, source_id FROM answer_cache_sources")
                    if matches(entry, source_id)
                }
            )

    # -- snapshots --------------------------------------------------------

    def record_snapshot(self, source_id: str, revision: str, content: str) -> None:
        if self.is_revoked(source_id):
            return
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO snapshots(source_id, revision, content, first_seen) VALUES (?, ?, ?, ?)",
                (source_id, revision, content, _now()),
            )

    def snapshot(self, source_id: str, revision: str) -> str | None:
        if self.is_revoked(source_id):
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT content FROM snapshots WHERE source_id = ? AND revision = ?", (source_id, revision)
            ).fetchone()
        return row[0] if row else None

    def snapshot_flush(self, entry: str) -> int:
        with self._connect() as conn:
            rows = [
                (source_id, revision)
                for source_id, revision in conn.execute("SELECT source_id, revision FROM snapshots")
                if matches(entry, source_id)
            ]
            conn.executemany("DELETE FROM snapshots WHERE source_id = ? AND revision = ?", rows)
        return len(rows)

    def snapshots_for(self, entry: str) -> int:
        with self._connect() as conn:
            return sum(1 for (source_id,) in conn.execute("SELECT source_id FROM snapshots") if matches(entry, source_id))
